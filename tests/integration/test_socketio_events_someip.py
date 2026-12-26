"""SOME/IP -> Proxy -> Socket.IO telemetry integration tests, driven by the manifest.

Launches a real simulator (127.0.0.2) + ``srp-app`` (127.0.0.1) stack in which every event of
every service carries a distinct value (``manifest_helpers.telemetry_samples``), and verifies:
- the exact ``connected`` greeting on every namespace, and nothing else
- Request/response polling contract (``emit(event, 'Requesting event data')``)
- Every event served with its exact value and type: divided by the overlay divisor, structs as lists in
  field order, signed values negative, multi-byte integers past 255, bools as strict ``True``/``False``
- Multi-client ``room=sid`` isolation, client disconnect/reconnect, dynamic transitions and the unpopulated ``None``
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import socketio

from tests import manifest_helpers
from tests.conftest import POLL_REQUEST, LiveSomeIpStack, poll_events, start_live_someip_stack
from tests.manifest_helpers import TelemetrySample, first_sample, is_scaled, raw_value, telemetry_sample, typed

pytestmark = [pytest.mark.integration, pytest.mark.someip]

ALL_NAMESPACES: tuple[str, ...] = manifest_helpers.namespaces()
SAMPLES: tuple[TelemetrySample, ...] = manifest_helpers.telemetry_samples()
TELEMETRY_SCENARIO: dict[str, list[dict[str, Any]]] = manifest_helpers.telemetry_scenario(SAMPLES)
NO_EXTRA_REPLY_WAIT_S = 0.35
DYNAMIC_TIMEOUT_S = 15.0
GREETING_TIMEOUT_S = 10.0
GREETING_POLL_S = 0.05
UNKNOWN_EVENT = "not_in_the_manifest"


@pytest.fixture(scope="class")
def telemetry_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[LiveSomeIpStack]:
    """Class-scoped live SOME/IP stack in which every manifest event carries its sample value."""
    work_dir = tmp_path_factory.mktemp("telemetry_stack")
    with start_live_someip_stack(
        scenario=TELEMETRY_SCENARIO,
        loop=True,
        work_dir=work_dir,
    ) as stack:
        yield stack


def make_client() -> socketio.AsyncClient:
    return socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)


def typed_reply(payload: Any) -> Any:
    return {**payload, "response": typed(payload["response"])} if isinstance(payload, dict) and "response" in payload else payload


def greeting(service_slug: str) -> tuple[str, dict[str, str]]:
    return "connected", {"message": f"Connected to {service_slug} namespace"}


def expected_reply(sample: TelemetrySample) -> dict[str, Any]:
    return {"event_name": sample.event.slug, "response": typed(sample.served)}


async def _greetings(base_url: str, namespaces: tuple[str, ...]) -> dict[str, list[tuple[str, Any]]]:
    """Everything each namespace sends one client right after it connects."""
    client = make_client()
    received: dict[str, list[tuple[str, Any]]] = {namespace: [] for namespace in namespaces}
    for namespace in namespaces:

        async def _on_any(event: str, *payload: Any, namespace: str = namespace) -> None:
            received[namespace].append((event, *payload))

        client.on("*", _on_any, namespace=namespace)
    try:
        await client.connect(base_url, namespaces=list(namespaces), transports=["websocket"])
        deadline = asyncio.get_running_loop().time() + GREETING_TIMEOUT_S
        while not all(received.values()) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(GREETING_POLL_S)
        await asyncio.sleep(NO_EXTRA_REPLY_WAIT_S)
    finally:
        if client.connected:
            await client.disconnect()
    return received


async def _replies_of_two_clients(base_url: str, sample: TelemetrySample) -> list[tuple[str, Any]]:
    """Client A polls, then client B polls; every message either receives, labelled with the client: greetings first."""
    namespace, event_name = sample.key
    received: list[tuple[str, Any]] = []
    clients = {"A": make_client(), "B": make_client()}
    for label, client in clients.items():

        async def _on_any(event: str, *payload: Any, label: str = label) -> None:
            received.append((label, (event, *(typed_reply(item) for item in payload))))

        client.on("*", _on_any, namespace=namespace)
    try:
        for client in clients.values():
            await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        await asyncio.sleep(NO_EXTRA_REPLY_WAIT_S)
        for client in clients.values():
            await client.emit(event_name, POLL_REQUEST, namespace=namespace)
            await asyncio.sleep(NO_EXTRA_REPLY_WAIT_S)
    finally:
        for client in clients.values():
            if client.connected:
                await client.disconnect()
    return sorted(received, key=lambda message: (message[1][0] != "connected", message[0]))


async def _messages_after_emitting(base_url: str, namespace: str, event: str) -> list[str]:
    client = make_client()
    received: list[str] = []

    @client.on("*", namespace=namespace)
    async def _on_any(name: str, *_payload: Any) -> None:
        received.append(name)

    try:
        await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        await client.emit(event, POLL_REQUEST, namespace=namespace)
        await asyncio.sleep(NO_EXTRA_REPLY_WAIT_S * 3)
    finally:
        if client.connected:
            await client.disconnect()
    return received


class TestTelemetryEveryService:
    """Every namespace and event of the manifest, multi-client isolation and reconnects."""

    async def test_should_greet_every_namespace_by_name_when_one_client_connects_to_all(self, telemetry_stack: LiveSomeIpStack) -> None:
        # given
        expected = {
            f"/{service.slug}": [("connected", {"message": f"Connected to {service.slug} namespace"})]
            for service in manifest_helpers.services()
        }

        # when
        greetings = await _greetings(telemetry_stack.base_url, ALL_NAMESPACES)

        # then
        assert greetings == expected

    async def test_should_serve_every_event_with_its_exact_scaled_value_and_type_when_polled(
        self, telemetry_stack: LiveSomeIpStack
    ) -> None:
        # given
        expected = {sample.key: expected_reply(sample) for sample in SAMPLES}

        # when
        replies = await poll_events(telemetry_stack.base_url, expected, stack=telemetry_stack)

        # then
        assert {key: typed_reply(payload) for key, payload in replies.items()} == expected

    async def test_should_answer_only_the_client_that_polled_when_two_clients_share_a_namespace(
        self, telemetry_stack: LiveSomeIpStack
    ) -> None:
        # given
        sample = SAMPLES[0]
        await poll_events(telemetry_stack.base_url, [sample.key], stack=telemetry_stack)
        reply = (sample.event.slug, expected_reply(sample))
        expected = [("A", greeting(sample.service.slug)), ("B", greeting(sample.service.slug)), ("A", reply), ("B", reply)]

        # when
        received = await _replies_of_two_clients(telemetry_stack.base_url, sample)

        # then
        assert received == expected

    async def test_should_send_nothing_back_when_an_event_is_not_in_the_manifest(self, telemetry_stack: LiveSomeIpStack) -> None:
        # given
        expected = ["connected"]

        # when
        received = await _messages_after_emitting(telemetry_stack.base_url, ALL_NAMESPACES[0], UNKNOWN_EVENT)

        # then
        assert received == expected

    async def test_should_serve_the_same_value_again_when_a_client_reconnects(self, telemetry_stack: LiveSomeIpStack) -> None:
        # given
        sample = first_sample(is_scaled, "event with a divisor")
        expected = ([expected_reply(sample)] * 2, True)

        # when
        first = await poll_events(telemetry_stack.base_url, [sample.key], stack=telemetry_stack)
        second = await poll_events(telemetry_stack.base_url, [sample.key], stack=telemetry_stack)

        # then
        assert ([typed_reply(first[sample.key]), typed_reply(second[sample.key])], telemetry_stack.backend.is_running) == expected


async def test_should_serve_each_new_scaled_value_and_none_for_a_silent_event_when_values_change_while_running(
    tmp_path: Path,
    srp_simulations_dir: Any,
) -> None:
    # given
    scaled = first_sample(is_scaled, "event with a divisor")
    # Any other event: it is never emitted, so it must be served as None.
    unemitted = next(sample for sample in SAMPLES if sample.key != scaled.key)
    scaled_a = telemetry_sample(scaled.service, scaled.event, raw_value(scaled.event.type, 1))
    scaled_b = telemetry_sample(scaled.service, scaled.event, raw_value(scaled.event.type, 2))
    dynamic_scenario = {
        scaled.service.name: [
            {**sample.scenario_entry, "seconds_after_start": start_s} for start_s, sample in ((0.2, scaled_a), (1.2, scaled_b))
        ]
    }
    # Both values must be seen; the scenario loops, so either may come first.
    wanted_values = [{scaled.key: typed(scaled_a.served)}, {scaled.key: typed(scaled_b.served)}]
    expected = (
        {"event_name": unemitted.event.slug, "response": None},
        [{key: {"event_name": key[1], "response": value} for key, value in wanted.items()} for wanted in wanted_values],
    )

    # when
    with start_live_someip_stack(
        scenario=dynamic_scenario,
        services=sorted({scaled.service.name, unemitted.service.name}),
        loop=True,
        work_dir=tmp_path / "dynamic_telemetry_stack",
    ) as stack:
        unpopulated = await poll_events(stack.base_url, [unemitted.key], accept=lambda _key, _payload: True, stack=stack)
        seen = [
            await poll_events(
                stack.base_url,
                wanted,
                accept=lambda key, payload, wanted=wanted: isinstance(payload, dict) and typed(payload.get("response")) == wanted[key],
                timeout=DYNAMIC_TIMEOUT_S,
                stack=stack,
            )
            for wanted in wanted_values
        ]

    # then
    assert (unpopulated[unemitted.key], [{key: typed_reply(payload) for key, payload in replies.items()} for replies in seen]) == expected
