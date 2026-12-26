"""Safety-critical latency, valve actuation, concurrency, fuzzing, fault-injection, CORS, and auth tests.

Every SOME/IP test runs against the simulator (127.0.0.2) <-> ``srp-app`` (127.0.0.1) UDP SOME/IP
stack. Class-scoped fixtures ensure that only ONE simulator/backend pair owns ``SD_PORT=30490`` at
any given time. Subjects come from the manifest; only the ABORT command is named, because the
overlay (srp_app.json) names it and its latency is a safety requirement of its own.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from typing import Any, NamedTuple

import httpx
import pytest
import socketio

from codegen.definitions import INTEGER_RANGES, VOID
from codegen.model import MethodSpec, ServiceSpec
from proxy.app.service_client import SERVICE_FIND_TIMEOUT_S
from tests import manifest_helpers
from tests.conftest import POLL_REQUEST, LiveSomeIpStack, has_value, poll_events, post_commands, start_live_someip_stack
from tests.harness import SrpBackendProcess, SrpSimulatorProcess
from tests.manifest_helpers import TEXT_CONTROL_SAMPLE, TelemetrySample, ecu_call, method_path, method_payload, required, typed

pytestmark = [pytest.mark.integration, pytest.mark.safety, pytest.mark.someip]

SAMPLES: tuple[TelemetrySample, ...] = manifest_helpers.telemetry_samples()
SAFETY_SCENARIO: dict[str, list[dict[str, Any]]] = manifest_helpers.telemetry_scenario(SAMPLES)
POLLER_COUNT = 3
# The first event of each of the first services, so the pollers load several namespaces.
POLLED_SAMPLES: list[TelemetrySample] = manifest_helpers.first_of_each(SAMPLES, key=lambda sample: sample.service.name)[:POLLER_COUNT]

ABORT_SERVICE = "EngineService"
ABORT_METHOD = "SetMode"
ABORT_LABEL = "ABORT"
OPEN_LABEL = "OPEN"
CLOSE_LABEL = "CLOSE"
NOT_A_NUMBER = "not_a_number"
NON_INTEGER = 1.5
WRONG_KEY = "wrong_key"
STALE_WAIT_S = 6.0
STALE_AGE_MS = 5000
SILENT_EVENT_DELAY_S = 3.0
EVIL_ORIGIN = "https://evil.example"
LATENCY_SAMPLES = 25  # int(0.95 * 24) == 22, strictly distinct from max (index 24)
LATENCY_BUDGET_MS = 250.0
WITHIN_BUDGET = "within budget"
CONFLICT_ROUNDS = 3
RAPID_CYCLES = 2
AUTH_REJECTED = frozenset({401, 403})
INPUT_REJECTED = frozenset({400, 401, 403, 422})
OFFLINE_CLIENT_TIMEOUT_S = 5.5
ECU_RETURN_SETTLE_S = 2.0
ECU_RETURN_TIMEOUT_S = 15.0


def _option_value(method: MethodSpec, label: str) -> Any:
    return next(option.value for option in method.options if option.label == label)


def _methods() -> list[tuple[ServiceSpec, MethodSpec]]:
    return [(service, method) for service in manifest_helpers.services_with_methods() for method in service.methods]


def _valid_value(method: MethodSpec) -> Any:
    if method.in_type == VOID:
        return None
    return method.options[0].value if method.options else TEXT_CONTROL_SAMPLE


def _accepted(method: MethodSpec) -> tuple[int, Any]:
    return 200, typed({"result": manifest_helpers.simulator_reply(method.out_type)})


def _rejected(error: str) -> tuple[int, Any]:
    return 422, typed({"error": error})


class Command(NamedTuple):
    """The POST that sends a value, the call the simulator must log for it, and the answer the backend must give."""

    post: tuple[str, dict[str, Any]]
    call: str
    accepted: tuple[int, Any]


def _command(service: ServiceSpec, method: MethodSpec, value: Any) -> Command:
    return Command((method_path(service, method), method_payload(method, value)), ecu_call(service, method, value), _accepted(method))


async def _send(stack: LiveSomeIpStack, commands: list[Command], *, at_once: bool = True) -> tuple[list[tuple[int, Any]], list[str]]:
    return await post_commands(stack, [command.post for command in commands], [command.call for command in commands], at_once=at_once)


def _delivered(commands: list[Command]) -> tuple[list[tuple[int, Any]], list[str]]:
    return [command.accepted for command in commands], sorted(command.call for command in commands)


def _non_option_value(method: MethodSpec) -> int:
    low, high = INTEGER_RANGES[method.in_type]
    allowed = {option.value for option in method.options}
    return next(value for value in range(low, high + 1) if value not in allowed)


def _bad_inputs(method: MethodSpec) -> list[tuple[str, bytes, str]]:
    """Every malformed body for an integer input, and the exact 422 error it must get."""
    slug, type_name = method.slug, method.in_type
    low, high = INTEGER_RANGES[type_name]
    out_of_range = f"is not a {type_name} ({low} to {high})"
    cases: list[tuple[str, object, str]] = [
        ("below-range", {slug: low - 1}, f"{slug}: {low - 1} {out_of_range}"),
        ("above-range", {slug: high + 1}, f"{slug}: {high + 1} {out_of_range}"),
        ("not-a-number", {slug: NOT_A_NUMBER}, f"{slug}: {NOT_A_NUMBER!r} is not an integer"),
        ("missing", {}, f"{slug}: the body must have exactly the key {slug!r}, got keys []"),
        ("wrong-key", {WRONG_KEY: _valid_value(method)}, f"{slug}: the body must have exactly the key {slug!r}, got keys [{WRONG_KEY!r}]"),
        ("null-value", {slug: None}, f"{slug}: None is not an integer"),
        ("float", {slug: NON_INTEGER}, f"{slug}: {NON_INTEGER} is not an integer"),
        ("true", {slug: True}, f"{slug}: True is not an integer"),
        ("false", {slug: False}, f"{slug}: False is not an integer"),
        ("null-body", None, f"{slug}: the body must be a JSON object, got None"),
    ]
    encoded = [(label, json.dumps(body).encode(), error) for label, body, error in cases]
    return encoded + [("empty-body", b"", "the body is not valid JSON: Expecting value: line 1 column 1 (char 0)")]


ABORT_SERVICE_SPEC = manifest_helpers.service(ABORT_SERVICE)
ABORT_METHOD_SPEC = manifest_helpers.method(ABORT_SERVICE, ABORT_METHOD)
ABORT = _command(ABORT_SERVICE_SPEC, ABORT_METHOD_SPEC, _option_value(ABORT_METHOD_SPEC, ABORT_LABEL))
# Every two-way valve the overlay describes: a buttons method with an OPEN and a CLOSE option.
VALVES: list[tuple[ServiceSpec, MethodSpec]] = [
    (service, method) for service, method in _methods() if {OPEN_LABEL, CLOSE_LABEL} <= {option.label for option in method.options}
]
VALVES_WHAT = "two-way valve (a buttons method with OPEN and CLOSE options)"
BUTTONS_METHODS: list[tuple[ServiceSpec, MethodSpec]] = [(service, method) for service, method in _methods() if method.control == "buttons"]
INTEGER_INPUT_METHODS: list[tuple[ServiceSpec, MethodSpec]] = [
    (service, method) for service, method in _methods() if method.in_type in INTEGER_RANGES
]
# Pyrotechnics: commands without input that the overlay guards with a confirm dialog.
PYRO_METHODS: list[tuple[ServiceSpec, MethodSpec]] = [
    (service, method) for service, method in _methods() if method.confirm and method.in_type == VOID
]


def _method_params(methods: list[tuple[ServiceSpec, MethodSpec]]) -> list[Any]:
    return [pytest.param(service, method, id=f"{service.name}.{method.name}") for service, method in methods]


def _p95(samples_ms: list[float]) -> float:
    """Compute true p95 using ``sorted(samples)[int(0.95 * (n - 1))]`` (distinct from max for n >= 21)."""
    if not samples_ms:
        raise ValueError("Cannot compute p95 of empty samples")
    ordered = sorted(samples_ms)
    return ordered[int(0.95 * (len(ordered) - 1))]


def _within_budget(samples_ms: list[float]) -> str | list[float]:
    """WITHIN_BUDGET when the p95 meets the budget, else every sample, so a failure shows the numbers."""
    return WITHIN_BUDGET if _p95(samples_ms) < LATENCY_BUDGET_MS else samples_ms


async def _wait_for_sample(base_url: str, sample: TelemetrySample, timeout: float = 12.0) -> dict[str, Any]:
    """Poll until ``sample`` is served with its exact value."""
    replies = await poll_events(
        base_url,
        [sample.key],
        accept=lambda _key, payload: has_value(payload) and typed(payload["response"]) == typed(sample.served),
        timeout=timeout,
    )
    return replies[sample.key]


@pytest.fixture(scope="class")
def safety_live_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[LiveSomeIpStack]:
    """Class-scoped live stack cleanly torn down before fault-injection classes start."""
    work_dir = tmp_path_factory.mktemp("safety_live_stack")
    with start_live_someip_stack(
        scenario=SAFETY_SCENARIO,
        loop=True,
        work_dir=work_dir,
    ) as stack:
        yield stack


async def _abort_under_load(stack: LiveSomeIpStack, valves: list[tuple[ServiceSpec, MethodSpec]]) -> dict[str, Any]:
    """ABORT and a valve CLOSE, LATENCY_SAMPLES times each, under 10 Hz CSV, Socket.IO pollers and a valve storm."""
    base_url = stack.base_url
    stop_load = asyncio.Event()
    pollers_ready = [asyncio.Event() for _ in range(POLLER_COUNT)]
    poller_replies = [0] * POLLER_COUNT
    replies: list[tuple[int, Any]] = []
    polled_namespaces = sorted({sample.namespace for sample in POLLED_SAMPLES})
    close_service, close_valve = valves[0]
    close_post = _command(close_service, close_valve, _option_value(close_valve, CLOSE_LABEL)).post
    accepted = [_accepted(ABORT_METHOD_SPEC)] + [_accepted(valve) for _service, valve in valves]

    async def _poller(index: int) -> None:
        client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
        errors: list[Any] = []

        def _count_reply(_payload: Any) -> None:
            poller_replies[index] += 1

        for namespace in polled_namespaces:
            client.on("event_error", lambda payload, namespace=namespace: errors.append((namespace, payload)), namespace=namespace)
        for sample in POLLED_SAMPLES:
            client.on(sample.event.slug, _count_reply, namespace=sample.namespace)
        try:
            await client.connect(base_url, namespaces=polled_namespaces, transports=["websocket"])
            pollers_ready[index].set()
            while not stop_load.is_set() and not errors:
                for sample in POLLED_SAMPLES:
                    await client.emit(sample.event.slug, POLL_REQUEST, namespace=sample.namespace)
                await asyncio.sleep(0.1)
            if errors:
                raise RuntimeError(f"Poller {index} received event_error: {errors!r}")
        finally:
            if client.connected:
                await client.disconnect()

    async def _valve_storm() -> None:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as storm_client:
            step = 0
            while not stop_load.is_set():
                service, valve = valves[step % len(valves)]
                path, payload = _command(service, valve, _option_value(valve, (OPEN_LABEL, CLOSE_LABEL)[step % 2])).post
                response = await storm_client.post(path, json=payload)
                replies.append((response.status_code, typed(response.json())))
                step += 1
                await asyncio.sleep(0.02)

    async def _timed(client: httpx.AsyncClient, post: tuple[str, dict[str, Any]], latencies: list[float]) -> tuple[int, Any]:
        started = time.perf_counter()
        response = await client.post(post[0], json=post[1])
        latencies.append((time.perf_counter() - started) * 1000.0)
        return response.status_code, typed(response.json())

    abort_latencies: list[float] = []
    valve_latencies: list[float] = []
    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        await client.post("/save/stop")
        await client.post("/save/reset")
        # Warm up SOME/IP SD discovery for the ABORT service and every valve service.
        warmups = [ABORT.post] + [_command(service, valve, _option_value(valve, CLOSE_LABEL)).post for service, valve in valves]
        for path, payload in warmups:
            response = await client.post(path, json=payload)
            replies.append((response.status_code, typed(response.json())))
        csv_start = (await client.post("/save/start")).status_code
        background = [asyncio.create_task(_poller(index)) for index in range(POLLER_COUNT)]
        try:
            await asyncio.wait_for(asyncio.gather(*(ready.wait() for ready in pollers_ready)), timeout=10.0)
            background.append(asyncio.create_task(_valve_storm()))
            await asyncio.sleep(0.25)
            offset = stack.sim.log_offset()
            for _ in range(LATENCY_SAMPLES):
                replies.append(await _timed(client, ABORT.post, abort_latencies))
                replies.append(await _timed(client, close_post, valve_latencies))
        finally:
            stop_load.set()
            background_results = await asyncio.gather(*background, return_exceptions=True)
            await client.post("/save/stop")
        csv_rows = (await client.get("/save/status")).json()["row_count"]

    deadline = time.monotonic() + 5.0
    while (
        manifest_helpers.ecu_calls(stack.sim.read_logs(start_offset=offset)).count(ABORT.call) < LATENCY_SAMPLES
        and time.monotonic() < deadline
    ):
        await asyncio.sleep(0.05)
    return {
        "csv start status": csv_start,
        "background errors": [repr(result) for result in background_results if isinstance(result, BaseException)],
        "csv recorded rows": csv_rows > 0,
        "every poller got replies": all(count > 0 for count in poller_replies),
        "valve storm commands sent": len(replies) > len(warmups) + 2 * LATENCY_SAMPLES,
        "rejected or failed replies": [reply for reply in replies if reply not in accepted],
        "aborts the ECU logged": manifest_helpers.ecu_calls(stack.sim.read_logs(start_offset=offset)).count(ABORT.call),
        "abort p95": _within_budget(abort_latencies),
        "valve close p95": _within_budget(valve_latencies),
    }


class TestSafetyUnderLoadAndValidation:
    """ABORT latency under load, concurrent conflict arbitration, pyro safety, CORS, fuzzing, and auth."""

    async def test_should_deliver_every_abort_within_the_latency_budget_when_the_backend_is_under_load(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        # given
        valves = required(VALVES, VALVES_WHAT)
        expected = {
            "csv start status": 200,
            "background errors": [],
            "csv recorded rows": True,
            "every poller got replies": True,
            "valve storm commands sent": True,
            "rejected or failed replies": [],
            "aborts the ECU logged": LATENCY_SAMPLES,
            "abort p95": WITHIN_BUDGET,
            "valve close p95": WITHIN_BUDGET,
        }

        # when
        observed = await _abort_under_load(safety_live_stack, valves)

        # then
        assert observed == expected

    async def test_should_deliver_every_command_once_when_conflicting_commands_arrive_at_the_same_time(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        # given
        valves = required(VALVES, VALVES_WHAT)[:2]
        valve_race = [
            _command(service, valve, _option_value(valve, label)) for service, valve in valves for label in (OPEN_LABEL, CLOSE_LABEL)
        ]
        mode_service, mode_method = max(required(BUTTONS_METHODS, "buttons method"), key=lambda pair: len(pair[1].options))
        # Every option once, and the last one a second time.
        mode_values = [option.value for option in mode_method.options] + [mode_method.options[-1].value]
        mode_race = [_command(mode_service, mode_method, value) for value in mode_values]
        health_check = [_command(mode_service, mode_method, mode_method.options[0].value)]
        batches = [valve_race] * CONFLICT_ROUNDS + [mode_race, health_check]
        expected = [_delivered(batch) for batch in batches]

        # when
        observed = [await _send(safety_live_stack, batch) for batch in batches]

        # then
        assert observed == expected

    async def test_should_deliver_every_open_and_close_when_every_valve_is_cycled_rapidly(self, safety_live_stack: LiveSomeIpStack) -> None:
        # given
        valves = required(VALVES, VALVES_WHAT)
        commands = [
            _command(service, valve, _option_value(valve, label))
            for _cycle in range(RAPID_CYCLES)
            for label in (OPEN_LABEL, CLOSE_LABEL)
            for service, valve in valves
        ]
        expected = _delivered(commands)

        # when
        observed = await _send(safety_live_stack, commands, at_once=False)

        # then
        assert observed == expected

    @pytest.mark.parametrize(
        "service, method, body, error",
        [
            pytest.param(service, method, body, error, id=f"{service.name}.{method.name}-{label}")
            for service, method in INTEGER_INPUT_METHODS
            for label, body, error in _bad_inputs(method)
        ],
    )
    async def test_should_answer_422_with_the_reason_and_send_nothing_when_an_integer_input_is_malformed(
        self, safety_live_stack: LiveSomeIpStack, service: ServiceSpec, method: MethodSpec, body: bytes, error: str
    ) -> None:
        # given
        expected = (([_rejected(error)], []), True)

        # when
        observed = await post_commands(safety_live_stack, [(method_path(service, method), body)], [])

        # then
        assert (observed, safety_live_stack.backend.is_running) == expected

    @pytest.mark.parametrize("service, method", _method_params(BUTTONS_METHODS))
    async def test_should_answer_422_with_the_options_and_send_nothing_when_a_value_is_not_an_option(
        self, safety_live_stack: LiveSomeIpStack, service: ServiceSpec, method: MethodSpec
    ) -> None:
        # given
        value = _non_option_value(method)
        allowed = [option.value for option in method.options]
        expected = ([_rejected(f"{method.slug}: {value!r} is not one of the options {allowed}")], [])

        # when
        observed = await post_commands(safety_live_stack, [(method_path(service, method), method_payload(method, value))], [])

        # then
        assert observed == expected

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SAFETY BUG: pyrotechnic commands fire on a single unauthenticated void {} POST with no auth or interlock",
    )
    @pytest.mark.parametrize("service, method", _method_params(PYRO_METHODS))
    async def test_should_reject_and_send_nothing_when_a_pyrotechnic_command_arrives_without_auth_or_interlock(
        self, safety_live_stack: LiveSomeIpStack, service: ServiceSpec, method: MethodSpec
    ) -> None:
        # given
        expected = (True, [])

        # when
        responses, calls = await post_commands(safety_live_stack, [(method_path(service, method), {})], [])

        # then
        assert (responses[0][0] in INPUT_REJECTED, calls) == expected

    async def test_should_not_allow_an_untrusted_origin_when_it_sends_a_cross_origin_command(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        # given
        service, method = _methods()[0]
        path = method_path(service, method)
        expected = {"OPTIONS": True, "POST": True}

        # when
        async with httpx.AsyncClient(base_url=safety_live_stack.base_url, timeout=10.0) as client:
            preflight = await client.options(
                path,
                headers={"Origin": EVIL_ORIGIN, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"},
            )
            post = await client.post(path, json=method_payload(method, _valid_value(method)), headers={"Origin": EVIL_ORIGIN})

        # then
        assert {label: _refuses_origin(response) for label, response in (("OPTIONS", preflight), ("POST", post))} == expected

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SECURITY BUG: safety-critical actuation and mutating endpoints lack server-side authentication",
    )
    @pytest.mark.parametrize("service, method", _method_params(_methods()))
    async def test_should_answer_401_or_403_when_a_command_arrives_without_auth(
        self, safety_live_stack: LiveSomeIpStack, service: ServiceSpec, method: MethodSpec
    ) -> None:
        # given
        expected = True

        # when
        async with httpx.AsyncClient(base_url=safety_live_stack.base_url, timeout=10.0) as client:
            response = await client.post(method_path(service, method), json=method_payload(method, _valid_value(method)))

        # then
        assert (response.status_code in AUTH_REJECTED) == expected

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SECURITY BUG: destructive POST /save/reset permanently deletes data.csv without authentication",
    )
    async def test_should_refuse_and_keep_the_csv_when_a_reset_arrives_without_auth(self, safety_live_stack: LiveSomeIpStack) -> None:
        # given
        async with httpx.AsyncClient(base_url=safety_live_stack.base_url, timeout=10.0) as client:
            await _record_a_csv(client, safety_live_stack)
        expected = (True, True)

        # when
        async with httpx.AsyncClient(base_url=safety_live_stack.base_url, timeout=10.0) as client:
            reset = await client.post("/save/reset")

        # then
        assert (reset.status_code in AUTH_REJECTED, safety_live_stack.csv_path.is_file()) == expected


def _refuses_origin(response: httpx.Response) -> bool:
    allowed_origin = response.headers.get("access-control-allow-origin")
    with_credentials = response.headers.get("access-control-allow-credentials")
    return allowed_origin != EVIL_ORIGIN and not (allowed_origin == "*" and with_credentials == "true")


async def _record_a_csv(client: httpx.AsyncClient, stack: LiveSomeIpStack) -> None:
    if (await client.post("/save/start")).status_code != 200:
        raise RuntimeError("Setup /save/start failed")
    deadline = time.monotonic() + 5.0
    while not (await client.get("/save/status")).json().get("exists"):
        if time.monotonic() > deadline:
            raise RuntimeError("Timed out waiting for GET /save/status exists=True")
        await asyncio.sleep(0.05)
    if (await client.post("/save/stop")).status_code != 200 or not stack.csv_path.is_file():
        raise RuntimeError("Setup did not create data.csv")


def _offline_subject() -> tuple[Command, Command, ServiceSpec]:
    """ABORT for an ECU that is offline, another option of the same method, and a valve service that stays online.

    All three are named by the overlay, so these tests do not depend on which types the definition happens to use.
    """
    other_option = next(option for option in ABORT_METHOD_SPEC.options if option.label != ABORT_LABEL)
    probe = _command(ABORT_SERVICE_SPEC, ABORT_METHOD_SPEC, other_option.value)
    online = [service for service, _valve in required(VALVES, VALVES_WHAT) if service != ABORT_SERVICE_SPEC]
    return ABORT, probe, required(online, "valve on a service other than the ABORT service")[0]


def _not_found(service: ServiceSpec) -> tuple[int, Any]:
    error = f"{service.name} (0x{service.id:04x}): ECU not found within {SERVICE_FIND_TIMEOUT_S}s, command not sent"
    return 503, typed({"error": error, "sent": False})


async def _post_until_accepted(base_url: str, command: Command) -> tuple[int, Any]:
    """Repeat ``command`` (each refusal is a 503 that sent nothing) until the returning ECU accepts it."""
    deadline = time.monotonic() + ECU_RETURN_TIMEOUT_S
    async with httpx.AsyncClient(base_url=base_url, timeout=OFFLINE_CLIENT_TIMEOUT_S) as client:
        while True:
            response = await client.post(command.post[0], json=command.post[1])
            if response.status_code != 503 or time.monotonic() > deadline:
                return response.status_code, typed(response.json())


@pytest.fixture(scope="class")
def offline_ecu_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[LiveSomeIpStack]:
    """Class-scoped stack offering only another service, so the ECU under test is OFFLINE."""
    _abort, _probe, online_service = _offline_subject()
    work_dir = tmp_path_factory.mktemp("offline_ecu_stack")
    with start_live_someip_stack(
        scenario={},
        services=[online_service.name],
        loop=True,
        work_dir=work_dir,
    ) as stack:
        yield stack


class TestOfflineEcuFaultInjection:
    """Fault injection when the ECU under test is completely offline."""

    async def test_should_answer_503_not_sent_within_the_find_timeout_when_the_ecu_is_offline(
        self, offline_ecu_stack: LiveSomeIpStack
    ) -> None:
        # given
        abort, _probe, _online_service = _offline_subject()
        expected = _not_found(ABORT_SERVICE_SPEC)

        # when
        async with httpx.AsyncClient(base_url=offline_ecu_stack.base_url, timeout=OFFLINE_CLIENT_TIMEOUT_S) as client:
            response = await client.post(abort.post[0], json=abort.post[1])

        # then
        assert (response.status_code, typed(response.json())) == expected


async def test_should_never_send_a_rejected_abort_when_the_offline_ecu_comes_back(
    sim_factory: Any,
    backend_factory: Any,
) -> None:
    # given
    abort, probe, online_service = _offline_subject()
    online_only = sim_factory(scenario={}, services=[online_service.name])
    backend = backend_factory()
    expected = (_not_found(ABORT_SERVICE_SPEC), probe.accepted, [probe.call])

    # when
    async with httpx.AsyncClient(base_url=backend.base_url, timeout=10.0) as client:
        response = await client.post(abort.post[0], json=abort.post[1])
    online_only.stop()
    returning = sim_factory(scenario={}, services=[ABORT_SERVICE])
    probe_reply = await _post_until_accepted(backend.base_url, probe)
    # Long enough for any queued command to be flushed after the ECU was found.
    await asyncio.sleep(ECU_RETURN_SETTLE_S)

    # then
    assert ((response.status_code, typed(response.json())), probe_reply, manifest_helpers.ecu_calls(returning.read_logs())) == expected


@pytest.fixture(scope="class")
def disconnected_ecu_backend(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[tuple[SrpBackendProcess, dict[str, Any]]]:
    """Start one live event, verify receipt, stop the simulator, wait > TTL (6s), yield the reply."""
    sample = SAMPLES[0]
    work_dir = tmp_path_factory.mktemp("disconnected_ecu")
    sim = SrpSimulatorProcess(
        scenario=manifest_helpers.telemetry_scenario([sample]),
        services=[sample.service.name],
        loop=True,
        log_dir=work_dir / "sim",
        sim_dir=srp_simulations_dir,
    )
    backend = SrpBackendProcess(
        csv_dir=work_dir / "csv",
        log_dir=work_dir / "backend_logs",
    )

    sim.start()
    try:
        backend.start()
        asyncio.run(_wait_for_sample(backend.base_url, sample))

        # Kill the ECU simulator mid-run and wait past backend's SOME/IP SD TTL (5s -> wait 6s)
        sim.stop()
        time.sleep(STALE_WAIT_S)

        replies = asyncio.run(poll_events(backend.base_url, [sample.key], accept=lambda _key, _payload: True, timeout=5.0))
        yield backend, replies[sample.key]
    finally:
        stop_errors: list[Exception] = []
        for stopper in (backend.stop, sim.stop):
            try:
                stopper()
            except Exception as exc:
                stop_errors.append(exc)
        if stop_errors:
            raise stop_errors[0]


class TestEcuDisconnectStaleTelemetry:
    """Mid-run ECU disconnect and stale telemetry detection beyond SOME/IP SD TTL."""

    async def test_should_clear_or_flag_the_value_when_the_ecu_has_been_gone_past_the_sd_ttl(
        self, disconnected_ecu_backend: tuple[SrpBackendProcess, dict[str, Any]]
    ) -> None:
        # given
        _backend, payload = disconnected_ecu_backend
        expected = True

        # when
        flagged = payload.get("stale") is True or payload.get("connected") is False
        age_ms = payload.get("age_ms")
        aged = isinstance(age_ms, int | float) and not isinstance(age_ms, bool) and age_ms >= STALE_AGE_MS
        cleared = payload.get("response") is None

        # then
        assert (flagged or aged or cleared) == expected


@pytest.fixture(scope="class")
def silent_ecu_reply(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[dict[str, Any]]:
    """An ECU that sends one value of an event with a max age, then keeps offering over SD but publishes nothing.

    The backend starts first and the value is sent SILENT_EVENT_DELAY_S after the simulator, so the backend has subscribed by then.
    """
    sample = manifest_helpers.first_sample(lambda candidate: candidate.event.max_age_ms is not None, "event with max_age_ms")
    work_dir = tmp_path_factory.mktemp("silent_ecu")
    sim = SrpSimulatorProcess(
        scenario={sample.service.name: [{**sample.scenario_entry, "seconds_after_start": SILENT_EVENT_DELAY_S}]},
        services=[sample.service.name],
        loop=False,
        log_dir=work_dir / "sim",
        sim_dir=srp_simulations_dir,
    )
    backend = SrpBackendProcess(
        csv_dir=work_dir / "csv",
        log_dir=work_dir / "backend_logs",
    )

    backend.start()
    try:
        sim.start()
        asyncio.run(_wait_for_sample(backend.base_url, sample))
        time.sleep(STALE_WAIT_S)
        if not sim.is_running:
            raise RuntimeError("Simulator exited, so this would test a lost offer instead of a silent ECU")
        replies = asyncio.run(poll_events(backend.base_url, [sample.key], accept=lambda _key, _payload: True, timeout=5.0))
        yield replies[sample.key]
    finally:
        stop_errors: list[Exception] = []
        for stopper in (backend.stop, sim.stop):
            try:
                stopper()
            except Exception as exc:
                stop_errors.append(exc)
        if stop_errors:
            raise stop_errors[0]


class TestSilentEcuStaleTelemetry:
    """An ECU whose SD keeps offering while its application stops publishing (hung task, dead sensor)."""

    def test_should_clear_or_flag_the_value_when_an_event_is_silent_past_its_max_age(self, silent_ecu_reply: dict[str, Any]) -> None:
        # given
        payload = silent_ecu_reply
        expected = True

        # when
        flagged = payload.get("stale") is True or payload.get("connected") is False
        age_ms = payload.get("age_ms")
        aged = isinstance(age_ms, int | float) and not isinstance(age_ms, bool) and age_ms >= STALE_AGE_MS
        cleared = payload.get("response") is None

        # then
        assert (flagged or aged or cleared) == expected
