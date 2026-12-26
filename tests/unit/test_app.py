from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from ipaddress import IPv4Address
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from loguru import logger
from someipy import TransportLayerProtocol
from someipy._internal.someip_sd_header import SdService
from someipy._internal.store_with_timeout import StoreWithTimeout

from api.save_to_file import router
from proxy.app import service_client
from tests import manifest_helpers
from tests.manifest_helpers import TelemetrySample, typed

pytestmark = pytest.mark.unit

DEEP_NESTING = 40_000
POLL_REQUEST = "Requesting event data"
SOCKET_ID = "test-sid"
SHORT_FIND_TIMEOUT_S = 0.2
WIRING_TIMEOUT_S = 2.0
TEST_BASE_URL = "http://app.test"
NO_REPLY_TIMEOUT_S = 0.2
SYNTHETIC_EVENTGROUP_BASE = 0x7100
OFFER_TTL_S = 30
ECU_ADDRESS = "127.0.0.2"
# Nothing listens here; an offer only needs an endpoint.
ECU_PORT = 9
JSON_HEADERS = {"Content-Type": "application/json"}
# Any command route: the request checks run before a method is chosen.
COMMAND_ROUTE = manifest_helpers.method_calls()[0].path
FOREIGN_ORIGIN = "https://evil.example"
REBOUND_HOST = "evil.example:5000"
UI_HOST = "192.168.10.100:8080"
ALLOWED_ORIGIN = "http://localhost"


@pytest.fixture(scope="module")
def app_module(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    root_logger = logging.getLogger()
    handlers, level = root_logger.handlers[:], root_logger.level
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("SRP_LOGS_DIR", str(tmp_path_factory.mktemp("logs")))
        yield importlib.import_module("api.app")
    root_logger.handlers, root_logger.level = handlers, level


class FakeInstance:
    """An ECU that offers its service and sends events, but never answers a command."""

    def __init__(self, service_id: int, major_version: int) -> None:
        self.on_event: Callable[[Any], None] | None = None
        self.eventgroups: list[int] = []
        offer = SdService(service_id, 1, major_version, 0, OFFER_TTL_S, (IPv4Address(ECU_ADDRESS), ECU_PORT), TransportLayerProtocol.UDP)
        self._offered_services = StoreWithTimeout()
        self._offered_services.values = {StoreWithTimeout.ObjectWithTtlWrapper(offer)}
        self._someip_endpoint = SimpleNamespace(set_someip_callback=lambda callback: None)

    def service_found(self) -> bool:
        return True

    async def call_method(self, method_id: int, payload: bytes) -> Any:
        # someipy raises TimeoutError when the ECU does not answer in time; this ECU never answers.
        async with asyncio.timeout(NO_REPLY_TIMEOUT_S):
            await asyncio.Future()

    def register_callback(self, callback: Callable[[Any], None]) -> None:
        self.on_event = callback

    def subscribe_eventgroup(self, eventgroup_id: int) -> None:
        self.eventgroups.append(eventgroup_id)

    async def close(self) -> None:
        pass


class FakeServiceDiscovery:
    def attach(self, instance: Any) -> None:
        pass


def make_event_message(sample: TelemetrySample) -> SimpleNamespace:
    payload = manifest_helpers.wire_payload(sample.event.type, sample.raw)
    return SimpleNamespace(header=SimpleNamespace(method_id=sample.event.id), payload=payload)


@pytest.fixture
def fresh_app(app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The app imported again, so no event value or recording state leaks in from another test."""
    root_logger = logging.getLogger()
    handlers, level = root_logger.handlers[:], root_logger.level
    monkeypatch.setenv("SRP_LOGS_DIR", str(tmp_path_factory.mktemp("logs")))
    importlib.reload(app_module)
    root_logger.handlers, root_logger.level = handlers, level
    return app_module


@pytest.fixture
async def running_clients(fresh_app: ModuleType, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[int, FakeInstance]]:
    """Every ServiceClient of the app running against a fake SOME/IP instance, keyed by service id."""
    async with _running(fresh_app, monkeypatch) as instances:
        yield instances


@pytest.fixture
async def clients_with_distinct_eventgroups(
    fresh_app: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[int, FakeInstance]]:
    """Every client running with its own eventgroup id, so a wrong subscription shows up even where the definition shares one id."""
    for index, client in enumerate(fresh_app.clients):
        if client.spec.eventgroup_id is not None:
            client.spec = replace(client.spec, eventgroup_id=SYNTHETIC_EVENTGROUP_BASE + index)
    async with _running(fresh_app, monkeypatch) as instances:
        yield instances


@asynccontextmanager
async def _running(fresh_app: ModuleType, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[int, FakeInstance]]:
    instances: dict[int, FakeInstance] = {}

    async def construct(*, service: Any, **_: Any) -> FakeInstance:
        instances[service.id] = FakeInstance(service.id, service.major_version)
        return instances[service.id]

    monkeypatch.setattr(service_client, "construct_client_service_instance", construct)
    tasks = [asyncio.create_task(client.run(FakeServiceDiscovery())) for client in fresh_app.clients]
    async with asyncio.timeout(WIRING_TIMEOUT_S):
        while not _all_subscribed(fresh_app, instances):
            await asyncio.sleep(0)
    yield instances
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks)


def _all_subscribed(app_module: ModuleType, instances: dict[int, FakeInstance]) -> bool:
    return all(
        client.spec.id in instances and (not client.spec.events or instances[client.spec.id].on_event is not None)
        for client in app_module.clients
    )


def emit_samples(instances: dict[int, FakeInstance], samples: list[TelemetrySample] | tuple[TelemetrySample, ...]) -> None:
    for sample in samples:
        on_event = instances[sample.service.id].on_event
        if on_event is None:
            raise RuntimeError(f"{sample.service.name} did not subscribe to its events")
        on_event(make_event_message(sample))


@pytest.fixture
def sent_events(fresh_app: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str | None, Any]]:
    """What the Socket.IO server emits, as (namespace, event, recipient sid or None for everyone, data), without a socket."""
    emitted: list[tuple[str, str, str | None, Any]] = []

    async def emit(event: str, data: Any = None, to: str | None = None, namespace: str | None = None, **_: Any) -> None:
        emitted.append((namespace or "/", event, to, data))

    monkeypatch.setattr(fresh_app.sio, "emit", emit)
    return emitted


@pytest.fixture
def logged() -> Iterator[list[tuple[str, type[BaseException] | None]]]:
    records: list[tuple[str, type[BaseException] | None]] = []
    sink_id = logger.add(
        lambda message: records.append((message.record["message"], message.record["exception"] and message.record["exception"].type))
    )
    yield records
    logger.remove(sink_id)


def test_should_answer_422_when_the_json_body_nests_far_too_deeply(app_module: ModuleType):
    # given
    client, method = next((client, method) for client in app_module.clients for method in client.spec.methods if method.in_type != "void")
    body = f'{{"{method.slug}": ' + '{"a": ' * DEEP_NESTING + "1" + "}" * DEEP_NESTING + "}"
    expected = (422, {"error": "the body is not valid JSON: the JSON nests too deeply"})

    # when
    response = TestClient(app_module.asgi_app).post(f"/{client.spec.slug}/{method.slug}", content=body, headers=JSON_HEADERS)

    # then
    assert (response.status_code, response.json()) == expected


def test_should_answer_415_when_a_command_body_is_not_declared_as_json(app_module: ModuleType):
    # given
    expected = (415, {"error": "the body must be sent as application/json"})

    # when
    response = TestClient(app_module.asgi_app).post(COMMAND_ROUTE, content="{}", headers={"Content-Type": "text/plain"})

    # then
    assert (response.status_code, response.json()) == expected


def test_should_refuse_the_cors_preflight_when_a_command_comes_from_a_foreign_origin(app_module: ModuleType):
    # given
    preflight_headers = {
        "Origin": FOREIGN_ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    expected = (400, None)

    # when
    response = TestClient(app_module.asgi_app).options(COMMAND_ROUTE, headers=preflight_headers)

    # then
    assert (response.status_code, response.headers.get("access-control-allow-origin")) == expected


def test_should_allow_the_cors_preflight_when_a_command_comes_from_an_allowed_origin(app_module: ModuleType):
    # given
    preflight_headers = {
        "Origin": ALLOWED_ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    expected = (200, ALLOWED_ORIGIN)

    # when
    response = TestClient(app_module.asgi_app).options(COMMAND_ROUTE, headers=preflight_headers)

    # then
    assert (response.status_code, response.headers.get("access-control-allow-origin")) == expected


def test_should_keep_the_recording_when_a_page_on_a_foreign_origin_posts_save_reset(
    app_module: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    recording = tmp_path / "data.csv"
    recording.write_text("time\n", encoding="utf-8")
    monkeypatch.setattr(importlib.import_module("api.save_to_file.router"), "csv_path", recording)
    expected = (403, True)

    # when
    response = TestClient(app_module.asgi_app).post(
        "/save/reset", content="", headers={"Content-Type": "text/plain", "Origin": FOREIGN_ORIGIN}
    )

    # then
    assert (response.status_code, recording.exists()) == expected


def test_should_refuse_a_command_when_dns_rebinding_makes_a_foreign_page_same_origin(app_module: ModuleType):
    # given
    headers = {**JSON_HEADERS, "Origin": f"http://{REBOUND_HOST}", "Host": REBOUND_HOST}
    expected = (403, {"error": f"requests from http://{REBOUND_HOST} are not allowed"})

    # when
    response = TestClient(app_module.asgi_app).post(COMMAND_ROUTE, content="{}", headers=headers)

    # then
    assert (response.status_code, response.json()) == expected


def test_should_accept_a_request_when_the_ui_comes_from_the_same_address_and_port(app_module: ModuleType):
    # given
    headers = {"Origin": f"http://{UI_HOST}", "Host": UI_HOST}
    expected = (200, {"status": "Stopped collecting data"})

    # when
    response = TestClient(app_module.asgi_app).post("/save/stop", headers=headers)

    # then
    assert (response.status_code, response.json()) == expected


def test_should_keep_the_traceback_when_a_stdlib_logger_logs_an_exception(
    app_module: ModuleType, logged: list[tuple[str, type[BaseException] | None]]
):
    # given
    expected = [("send failed", OSError)]

    # when
    try:
        raise OSError("socket closed")
    except OSError:
        logging.getLogger("someipy").exception("send failed")

    # then
    assert logged == expected


async def test_should_answer_only_the_polling_client_with_the_value_of_its_own_service_when_every_event_carries_a_distinct_value(
    fresh_app: ModuleType, running_clients: dict[int, FakeInstance], sent_events: list[tuple[str, str, str | None, Any]]
):
    # given
    samples = manifest_helpers.telemetry_samples()
    silent = samples[-1]
    emit_samples(running_clients, samples[:-1])
    expected = [
        (sample.namespace, sample.event.slug, SOCKET_ID, {"event_name": sample.event.slug, "response": typed(sample.served)})
        for sample in samples[:-1]
    ] + [(silent.namespace, silent.event.slug, SOCKET_ID, {"event_name": silent.event.slug, "response": typed(None)})]

    # when
    for sample in samples:
        await fresh_app.sio.handlers[sample.namespace][sample.event.slug](SOCKET_ID, POLL_REQUEST)

    # then
    assert [(namespace, event, to, {**data, "response": typed(data["response"])}) for namespace, event, to, data in sent_events] == expected


async def test_should_write_every_value_under_its_own_column_when_a_row_is_recorded(
    running_clients: dict[int, FakeInstance], monkeypatch: pytest.MonkeyPatch
):
    # given
    emitted, expected_cells = manifest_helpers.csv_recording_case()
    emit_samples(running_clients, emitted)
    monkeypatch.setattr(router, "collect_data_flag", True)
    expected = (manifest_helpers.csv_columns(), expected_cells)

    # when
    rows = router.sample_rows()
    row = await anext(rows)
    await rows.aclose()

    # then
    assert (router.header, dict(zip(router.header[1:], row[1:], strict=True))) == expected


async def test_should_answer_503_with_not_sent_when_the_ecu_is_not_found(fresh_app: ModuleType, monkeypatch: pytest.MonkeyPatch):
    # given
    call = manifest_helpers.method_calls()[0]
    monkeypatch.setattr(service_client, "SERVICE_FIND_TIMEOUT_S", SHORT_FIND_TIMEOUT_S)
    error = f"{call.service.name} (0x{call.service.id:04x}): ECU not found within {SHORT_FIND_TIMEOUT_S}s, command not sent"
    expected = (503, {"error": error, "sent": False})

    # when
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fresh_app.asgi_app), base_url=TEST_BASE_URL) as client:
        response = await client.post(call.path, json=call.payload)

    # then
    assert (response.status_code, response.json()) == expected


async def test_should_answer_504_with_sent_when_the_ecu_never_confirms_the_command(
    fresh_app: ModuleType, running_clients: dict[int, FakeInstance]
):
    # given
    call = manifest_helpers.method_calls()[0]
    expected = (504, {"error": "Command sent, but the ECU did not confirm it", "sent": True})

    # when
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fresh_app.asgi_app), base_url=TEST_BASE_URL) as client:
        response = await client.post(call.path, json=call.payload)

    # then
    assert (response.status_code, response.json()) == expected


async def test_should_subscribe_each_service_to_its_own_eventgroup_when_the_clients_start(
    fresh_app: ModuleType, clients_with_distinct_eventgroups: dict[int, FakeInstance]
):
    # given
    expected = {
        client.spec.id: [client.spec.eventgroup_id] if client.spec.eventgroup_id is not None else [] for client in fresh_app.clients
    }

    # when
    subscribed = {service_id: instance.eventgroups for service_id, instance in clients_with_distinct_eventgroups.items()}

    # then
    assert subscribed == expected
