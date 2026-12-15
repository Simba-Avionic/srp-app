"""Safety-critical latency, valve actuation, concurrency, fuzzing, fault-injection, CORS, and auth tests.

Every SOME/IP test runs against the real ``srp-simulations`` (127.0.0.2) <->
``srp-app`` (127.0.0.1) UDP SOME/IP stack. Class-scoped fixtures ensure that
only ONE simulator/backend pair owns ``SD_PORT=30490`` at any given time.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from typing import Any, Iterator

import httpx
import pytest
import socketio

from tests.conftest import LiveSomeIpStack, start_live_someip_stack
from tests.harness import SrpBackendProcess, SrpSimulatorProcess

pytestmark = [pytest.mark.integration, pytest.mark.safety, pytest.mark.someip]

SAFETY_SCENARIO: dict[str, list[dict[str, Any]]] = {
    "EngineService": [
        {"event": "CurrentMode", "value": 2, "seconds_after_start": 0.2},
    ],
    "EnvApp": [
        {"event": "newTempEvent_1", "value": 210, "seconds_after_start": 0.2},
        {"event": "newOxidizerPressEvent", "value": 4200, "seconds_after_start": 0.2},
    ],
    "ServoService": [
        {"event": "newOxidizerMainValveEvent", "value": 0, "seconds_after_start": 0.2},
    ],
}

ALL_7_VALVES: list[tuple[str, str, str, str]] = [
    (
        "/servoservice/setoxidizermainvalve",
        "setoxidizermainvalve",
        "ServoService",
        "SetOxidizerMainValve",
    ),
    (
        "/servoservice/setoxidizerventvalve",
        "setoxidizerventvalve",
        "ServoService",
        "SetOxidizerVentValve",
    ),
    (
        "/servoservice/setoxidizerdumpvalve",
        "setoxidizerdumpvalve",
        "ServoService",
        "SetOxidizerDumpValve",
    ),
    (
        "/servoservice/setpressurefeedmainvalve",
        "setpressurefeedmainvalve",
        "ServoService",
        "SetPressureFeedMainValve",
    ),
    (
        "/servoservice/setpressurefeedventvalve",
        "setpressurefeedventvalve",
        "ServoService",
        "SetPressureFeedVentValve",
    ),
    (
        "/secservoservice/setetanolmainvalve",
        "setetanolmainvalve",
        "SecServoService",
        "SetEtanolMainValve",
    ),
    (
        "/secservoservice/setethanolventvalve",
        "setethanolventvalve",
        "SecServoService",
        "SetEthanolVentValve",
    ),
]


def _p95(samples_ms: list[float]) -> float:
    """Compute true p95 using ``sorted(samples)[int(0.95 * (n - 1))]`` (distinct from max for n >= 21)."""
    if not samples_ms:
        raise ValueError("Cannot compute p95 of empty samples")
    ordered = sorted(samples_ms)
    idx = int(0.95 * (len(ordered) - 1))
    return ordered[idx]


def _optional_auth_headers() -> dict[str, str]:
    """Optional auth headers for future rewrite decoupling (non-auth xfails must not deadlock on 401/403)."""
    token = os.environ.get("SRP_TEST_AUTH_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def _fail_if_auth_blocked(resp: httpx.Response, endpoint: str) -> None:
    """Raise RuntimeError (outside raises=AssertionError) if future auth blocks a non-auth xfail."""
    if resp.status_code in (401, 403):
        raise RuntimeError(
            f"Non-auth rewrite test for {endpoint} received HTTP {resp.status_code}; "
            "provide SRP_TEST_AUTH_TOKEN so validation/timeout xfails remain decoupled from auth."
        )


def _assert_strict_true_rpc(resp: httpx.Response, context: str) -> None:
    assert resp.status_code == 200, f"{context} returned {resp.status_code}: {resp.text}"
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == {"result"}, (
        f"{context} unexpected response shape: {body!r}"
    )
    assert type(body["result"]) is bool and body["result"] is True, (
        f"{context} expected strict bool True, got {body['result']!r}"
    )


async def _poll_once(
    base_url: str,
    namespace: str,
    event_name: str,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Connect to ``namespace``, emit one poll request, and return the server reply."""
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    done = asyncio.Event()
    result: dict[str, Any] = {}
    errors: list[Any] = []

    @client.on("event_error", namespace=namespace)
    async def _on_err(payload: Any) -> None:
        errors.append(payload)
        done.set()

    @client.on(event_name, namespace=namespace)
    async def _on_event(payload: Any) -> None:
        result["payload"] = payload
        done.set()

    try:
        await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        await client.emit(event_name, "Requesting event data", namespace=namespace)
        await asyncio.wait_for(done.wait(), timeout=timeout)
        if errors:
            raise RuntimeError(f"Server emitted event_error on {namespace}: {errors!r}")
        return result["payload"]
    finally:
        if client.connected:
            await client.disconnect()


async def _wait_for_engine_mode(
    base_url: str, expected_mode: int, timeout: float = 12.0
) -> dict[str, Any]:
    """Poll /engineservice:currentmode until it equals ``expected_mode``."""
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    latest: dict[str, Any] = {"payload": None}
    updated = asyncio.Event()
    errors: list[Any] = []

    @client.on("event_error", namespace="/engineservice")
    async def _on_err(payload: Any) -> None:
        errors.append(payload)
        updated.set()

    @client.on("currentmode", namespace="/engineservice")
    async def _on_mode(payload: Any) -> None:
        latest["payload"] = payload
        updated.set()

    try:
        await client.connect(base_url, namespaces=["/engineservice"], transports=["websocket"])
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if errors:
                raise RuntimeError(f"Server emitted event_error: {errors!r}")
            updated.clear()
            await client.emit("currentmode", "Requesting event data", namespace="/engineservice")
            try:
                await asyncio.wait_for(updated.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            payload = latest["payload"]
            if isinstance(payload, dict) and payload.get("response") == expected_mode:
                return payload
            await asyncio.sleep(0.15)
        raise TimeoutError(
            f"Timed out waiting for EngineService.currentmode == {expected_mode} "
            f"(last payload: {latest['payload']!r})"
        )
    finally:
        if client.connected:
            await client.disconnect()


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


class TestSafetyUnderLoadAndValidation:
    """ABORT latency under load, concurrent conflict arbitration, pyro safety, CORS, fuzzing, and auth."""

    async def test_abort_and_valve_close_latency_under_load(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """With 10 Hz CSV + 3x Socket.IO pollers + concurrent valve actuation traffic, ABORT p95 < 250ms."""
        base_url = safety_live_stack.base_url
        stop_load = asyncio.Event()
        poller_ready_events = [asyncio.Event() for _ in range(3)]
        poller_reply_counts = [0, 0, 0]
        valve_storm_count = 0
        sample_count = 25  # int(0.95 * 24) == 22, strictly distinct from max (index 24)

        async def _sio_poller(idx: int) -> None:
            client = socketio.AsyncClient(
                reconnection=False, logger=False, engineio_logger=False
            )
            errors: list[Any] = []

            for ns in ("/engineservice", "/envapp", "/servoservice"):
                def _make_err(ns_name: str):
                    async def _on_err(payload: Any) -> None:
                        errors.append((ns_name, payload))
                    return _on_err

                client.on("event_error", _make_err(ns), namespace=ns)

            @client.on("currentmode", namespace="/engineservice")
            async def _on_mode(_payload: Any) -> None:
                poller_reply_counts[idx] += 1

            @client.on("newoxidizerpressevent", namespace="/envapp")
            async def _on_press(_payload: Any) -> None:
                poller_reply_counts[idx] += 1

            @client.on("newoxidizermainvalveevent", namespace="/servoservice")
            async def _on_valve(_payload: Any) -> None:
                poller_reply_counts[idx] += 1

            try:
                await client.connect(
                    base_url,
                    namespaces=["/engineservice", "/envapp", "/servoservice"],
                    transports=["websocket"],
                )
                poller_ready_events[idx].set()
                while not stop_load.is_set():
                    if errors:
                        raise RuntimeError(f"Poller {idx} received event_error: {errors!r}")
                    await client.emit(
                        "currentmode", "Requesting event data", namespace="/engineservice"
                    )
                    await client.emit(
                        "newoxidizerpressevent", "Requesting event data", namespace="/envapp"
                    )
                    await client.emit(
                        "newoxidizermainvalveevent",
                        "Requesting event data",
                        namespace="/servoservice",
                    )
                    await asyncio.sleep(0.1)
                if errors:
                    raise RuntimeError(f"Poller {idx} received event_error: {errors!r}")
            finally:
                if client.connected:
                    await client.disconnect()

        async def _concurrent_valve_storm() -> int:
            nonlocal valve_storm_count
            async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as storm_client:
                step = 0
                while not stop_load.is_set():
                    path, field, _, _ = ALL_7_VALVES[step % len(ALL_7_VALVES)]
                    state = step % 2
                    resp = await storm_client.post(path, json={field: state})
                    _assert_strict_true_rpc(resp, f"Concurrent valve storm {path}={state}")
                    valve_storm_count += 1
                    step += 1
                    await asyncio.sleep(0.02)
            return valve_storm_count

        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            # Ensure clean CSV state before load test
            await client.post("/save/stop")
            await client.post("/save/reset")

            # Warm up SOME/IP SD discovery for EngineService, ServoService, and SecServoService
            warm_abort = await client.post("/engineservice/setmode", json={"setmode": 64})
            _assert_strict_true_rpc(warm_abort, "Warmup ABORT")
            warm_servo = await client.post(
                "/servoservice/setoxidizermainvalve",
                json={"setoxidizermainvalve": 0},
            )
            _assert_strict_true_rpc(warm_servo, "Warmup ServoService")
            warm_secservo = await client.post(
                "/secservoservice/setetanolmainvalve",
                json={"setetanolmainvalve": 0},
            )
            _assert_strict_true_rpc(warm_secservo, "Warmup SecServoService")

            # Start 10 Hz CSV recording + 3x Socket.IO pollers + concurrent valve actuation traffic
            assert (await client.post("/save/start")).status_code == 200
            poll_tasks: list[asyncio.Task[None]] = []
            valve_storm_task: asyncio.Task[int] | None = None
            bg_results: list[Any] = []
            abort_latencies_ms: list[float] = []
            valve_latencies_ms: list[float] = []

            try:
                for i in range(3):
                    poll_tasks.append(asyncio.create_task(_sio_poller(i)))
                await asyncio.wait_for(
                    asyncio.gather(*(ev.wait() for ev in poller_ready_events)),
                    timeout=10.0,
                )

                valve_storm_task = asyncio.create_task(_concurrent_valve_storm())
                await asyncio.sleep(0.25)  # Allow CSV, SIO pollers, and valve storm to engage

                sim_offset = safety_live_stack.sim.log_offset()

                for _ in range(sample_count):
                    t0 = time.perf_counter()
                    r_abort = await client.post("/engineservice/setmode", json={"setmode": 64})
                    abort_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                    _assert_strict_true_rpc(r_abort, "ABORT under load")

                    t1 = time.perf_counter()
                    r_valve = await client.post(
                        "/servoservice/setoxidizermainvalve",
                        json={"setoxidizermainvalve": 0},
                    )
                    valve_latencies_ms.append((time.perf_counter() - t1) * 1000.0)
                    _assert_strict_true_rpc(r_valve, "Valve close under load")
            finally:
                stop_load.set()
                tasks_to_await: list[asyncio.Task[Any]] = list(poll_tasks)
                if valve_storm_task is not None:
                    tasks_to_await.append(valve_storm_task)
                bg_results = list(await asyncio.gather(*tasks_to_await, return_exceptions=True))
                await client.post("/save/stop")

            # Verify zero background task failures (no swallowed exceptions!)
            bg_errors = [res for res in bg_results if isinstance(res, BaseException)]
            assert not bg_errors, f"Background load tasks failed: {bg_errors!r}"

            # Verify all three background load generators actually ran
            csv_status = (await client.get("/save/status")).json()
            assert csv_status["row_count"] > 0, f"CSV recorded 0 rows during load test: {csv_status}"
            assert all(count > 0 for count in poller_reply_counts), (
                f"Expected replies on all 3 Socket.IO pollers, got {poller_reply_counts}"
            )
            assert valve_storm_count > 0, "Concurrent valve actuation traffic sent 0 commands"

        # Verify EVERY SINGLE ABORT(64) RPC was logged in srp-simulations
        abort_re = re.compile(r"\bEngineService\.SetMode\(64\) called from 127\.0\.0\.1")
        deadline = time.monotonic() + 5.0
        logged_aborts = 0
        while time.monotonic() < deadline:
            new_logs = safety_live_stack.sim.read_logs(start_offset=sim_offset)
            logged_aborts = len(abort_re.findall(new_logs))
            if logged_aborts >= sample_count:
                break
            assert safety_live_stack.sim.is_running, "Simulator exited during ABORT verification"
            await asyncio.sleep(0.05)

        assert logged_aborts == sample_count, (
            f"Expected {sample_count} ABORT(64) calls in simulator logs, found {logged_aborts}"
        )

        # True p95 (index 22 of 25, distinct from max index 24)
        abort_p95 = _p95(abort_latencies_ms)
        valve_p95 = _p95(valve_latencies_ms)
        assert abort_p95 < 250.0, (
            f"ABORT p95 latency {abort_p95:.1f}ms exceeded 250ms budget: {abort_latencies_ms}"
        )
        assert valve_p95 < 250.0, (
            f"Valve-close p95 latency {valve_p95:.1f}ms exceeded 250ms budget: {valve_latencies_ms}"
        )

    async def test_concurrent_conflicting_commands_do_not_500_or_hang(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Simultaneous conflicting commands (OPEN+CLOSE on valves, ARM+ABORT on Engine) stay healthy."""
        sim_offset = safety_live_stack.sim.log_offset()

        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=15.0
        ) as client:
            # 1. Simultaneous OPEN (1) + CLOSE (0) on oxidizer & ethanol main valves (3 rounds)
            for _ in range(3):
                valve_resps = await asyncio.gather(
                    client.post(
                        "/servoservice/setoxidizermainvalve",
                        json={"setoxidizermainvalve": 1},
                    ),
                    client.post(
                        "/servoservice/setoxidizermainvalve",
                        json={"setoxidizermainvalve": 0},
                    ),
                    client.post(
                        "/secservoservice/setetanolmainvalve",
                        json={"setetanolmainvalve": 1},
                    ),
                    client.post(
                        "/secservoservice/setetanolmainvalve",
                        json={"setetanolmainvalve": 0},
                    ),
                )
                for resp in valve_resps:
                    assert resp.status_code != 500, f"Server 500 under conflicting valve race: {resp.text}"
                    _assert_strict_true_rpc(resp, "Conflicting valve command")

            # 2. Simultaneous ARM (2) + ABORT (64) and LAUNCH (3) + ABORT (64) on EngineService
            engine_resps = await asyncio.gather(
                client.post("/engineservice/setmode", json={"setmode": 2}),
                client.post("/engineservice/setmode", json={"setmode": 64}),
                client.post("/engineservice/setmode", json={"setmode": 3}),
                client.post("/engineservice/setmode", json={"setmode": 64}),
            )
            for resp in engine_resps:
                assert resp.status_code != 500, f"Server 500 under conflicting engine race: {resp.text}"
                _assert_strict_true_rpc(resp, "Conflicting engine command")

            # 3. Verify backend stays healthy right afterwards
            status_resp = await client.get("/save/status")
            assert status_resp.status_code == 200
            disarm_resp = await client.post("/engineservice/setmode", json={"setmode": 1})
            _assert_strict_true_rpc(disarm_resp, "Post-conflict DISARM health check")

        # Verify simulator logged conflicting commands cleanly and is still running
        await safety_live_stack.sim.await_log(
            re.compile(r"\bEngineService\.SetMode\(1\) called from 127\.0\.0\.1"),
            timeout=5.0,
            start_offset=sim_offset,
        )
        new_logs = safety_live_stack.sim.read_logs(start_offset=sim_offset)
        assert len(re.findall(r"\bEngineService\.SetMode\(64\) called from 127\.0\.0\.1", new_logs)) == 2
        assert len(re.findall(r"\bEngineService\.SetMode\(2\) called from 127\.0\.0\.1", new_logs)) == 1
        assert len(re.findall(r"\bEngineService\.SetMode\(3\) called from 127\.0\.0\.1", new_logs)) == 1
        assert safety_live_stack.sim.is_running
        assert safety_live_stack.backend.is_running

    async def test_rapid_valve_actuation_sequence_all_7_valves(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Cycle OPEN (1) / CLOSE (0) rapidly across all 7 valves with zero drops/errors."""
        sim_offset = safety_live_stack.sim.log_offset()
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=15.0
        ) as client:
            for _cycle in range(2):
                for state in (1, 0):
                    for path, field, _svc, _meth in ALL_7_VALVES:
                        resp = await client.post(path, json={field: state})
                        _assert_strict_true_rpc(resp, f"Rapid actuation {path} state={state}")

        # Verify every valve received 2x OPEN(1) and 2x CLOSE(0) in simulator logs
        new_logs = safety_live_stack.sim.read_logs(start_offset=sim_offset)
        for _path, _field, sim_svc, sim_meth in ALL_7_VALVES:
            for state in (1, 0):
                pat = re.compile(
                    rf"\b{re.escape(sim_svc)}\.{re.escape(sim_meth)}\({state}\) called from 127\.0\.0\.1"
                )
                assert len(pat.findall(new_logs)) == 2, (
                    f"Expected 2 simulator logs for {sim_svc}.{sim_meth}({state}), "
                    f"found {len(pat.findall(new_logs))}"
                )

    @pytest.mark.parametrize(
        "endpoint, field",
        [
            ("/engineservice/setmode", "setmode"),
            ("/servoservice/setoxidizermainvalve", "setoxidizermainvalve"),
        ],
    )
    async def test_bad_input_fuzz_does_not_crash_server(
        self,
        safety_live_stack: LiveSomeIpStack,
        endpoint: str,
        field: str,
    ) -> None:
        """Fuzzing invalid values/shapes returns non-200 errors with zero SOME/IP packets sent."""
        bad_json_payloads: list[Any] = [
            {field: -1},
            {field: 256},
            {field: 999999},
            {field: "not_a_number"},
            {},
            {"wrong_key": 1},
            {field: None},
        ]
        sim_offset = safety_live_stack.sim.log_offset()

        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=15.0
        ) as client:
            for payload in bad_json_payloads:
                resp = await client.post(endpoint, json=payload)
                assert resp.status_code != 200, (
                    f"Bad payload {payload!r} to {endpoint} unexpectedly succeeded: {resp.text}"
                )

            # Explicitly test literal JSON `null` AND empty body (avoiding httpx json=None quirk)
            null_resp = await client.post(
                endpoint,
                content=b"null",
                headers={"Content-Type": "application/json"},
            )
            assert null_resp.status_code != 200, (
                f"JSON null to {endpoint} unexpectedly succeeded: {null_resp.text}"
            )
            empty_resp = await client.post(endpoint, content=b"")
            assert empty_resp.status_code != 200, (
                f"Empty body to {endpoint} unexpectedly succeeded: {empty_resp.text}"
            )

            # Confirm ZERO SOME/IP RPCs were transmitted for any malformed input
            fuzz_logs = safety_live_stack.sim.read_logs(start_offset=sim_offset)
            assert "called from 127.0.0.1" not in fuzz_logs, (
                f"Bad fuzz payload unexpectedly transmitted SOME/IP RPC!\n{fuzz_logs}"
            )

            # Verify server is still healthy and handles a valid RPC cleanly right afterwards
            recovery = await client.post(endpoint, json={field: 1})
            _assert_strict_true_rpc(recovery, f"Post-fuzz recovery {endpoint}")

    @pytest.mark.parametrize(
        "endpoint, payload",
        [
            ("/engineservice/setmode", {"setmode": 99}),
            ("/engineservice/setmode", {"setmode": 1.5}),
            ("/engineservice/setmode", {"setmode": True}),
            ("/engineservice/setmode", {"setmode": False}),
            ("/servoservice/setoxidizermainvalve", {"setoxidizermainvalve": 2}),
            ("/servoservice/setoxidizermainvalve", {"setoxidizermainvalve": 1.5}),
            ("/servoservice/setoxidizermainvalve", {"setoxidizermainvalve": True}),
            ("/servoservice/setoxidizermainvalve", {"setoxidizermainvalve": False}),
            ("/fcradioservice/setgseoxidizerfillvalve", {"setgseoxidizerfillvalve": 3}),
            ("/fcradioservice/setgsepfsfillvalve", {"setgsepfsfillvalve": 3}),
        ],
        ids=[
            "engine-domain-invalid-99",
            "engine-float-1.5",
            "engine-bool-True",
            "engine-bool-False",
            "valve-domain-invalid-2",
            "valve-float-1.5",
            "valve-bool-True",
            "valve-bool-False",
            "gse-ox-valve-domain-invalid-3",
            "gse-pfs-valve-domain-invalid-3",
        ],
    )
    async def test_domain_invalid_float_and_bool_inputs_should_return_422(
        self,
        safety_live_stack: LiveSomeIpStack,
        endpoint: str,
        payload: dict[str, Any],
    ) -> None:
        """Values that are not an option, floats and bools are rejected with 422 before anything is sent."""
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            offset = safety_live_stack.sim.log_offset()
            resp = await client.post(endpoint, json=payload, headers=_optional_auth_headers())
        _fail_if_auth_blocked(resp, endpoint)
        assert (resp.status_code, set(resp.json())) == (422, {"error"})
        assert "called from 127.0.0.1" not in safety_live_stack.sim.read_logs(start_offset=offset)

    @pytest.mark.parametrize(
        "endpoint, payload",
        [
            ("/engineservice/setmode", {"setmode": -1}),
            ("/engineservice/setmode", {"setmode": 256}),
            ("/engineservice/setmode", {"setmode": "not_a_number"}),
            ("/engineservice/setmode", {}),
            ("/engineservice/setmode", {"wrong_key": 1}),
            ("/engineservice/setmode", {"setmode": None}),
            ("/servoservice/setoxidizermainvalve", {"setoxidizermainvalve": 999999}),
        ],
    )
    async def test_bad_input_should_return_http_422(
        self,
        safety_live_stack: LiveSomeIpStack,
        endpoint: str,
        payload: dict[str, Any],
    ) -> None:
        """Out-of-range, non-numeric, missing, extra and null values are rejected with 422 {"error"}."""
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            offset = safety_live_stack.sim.log_offset()
            resp = await client.post(endpoint, json=payload, headers=_optional_auth_headers())
        _fail_if_auth_blocked(resp, endpoint)
        assert (resp.status_code, set(resp.json())) == (422, {"error"})
        assert "called from 127.0.0.1" not in safety_live_stack.sim.read_logs(start_offset=offset)

    async def test_pyrotechnic_void_post_currently_actuates_without_auth_or_interlock(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Characterizes current behavior: single unauthenticated void {} fires Recovery & Primer."""
        pyro_endpoints = [
            ("/recoveryservice/openreefedparachute", "RecoveryService", "OpenReefedParachute"),
            ("/recoveryservice/unreefeparachute", "RecoveryService", "UnreefeParachute"),
            ("/primerservice/startprime", "PrimerService", "StartPrime"),
        ]
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=15.0
        ) as client:
            for endpoint, sim_svc, sim_meth in pyro_endpoints:
                offset = safety_live_stack.sim.log_offset()
                resp = await client.post(endpoint, json={})
                _assert_strict_true_rpc(resp, f"Pyro characterization {endpoint}")
                pat = re.compile(
                    rf"\b{re.escape(sim_svc)}\.{re.escape(sim_meth)}\(\) called from 127\.0\.0\.1"
                )
                await safety_live_stack.sim.await_log(pat, timeout=5.0, start_offset=offset)
                new_logs = safety_live_stack.sim.read_logs(start_offset=offset)
                assert len(pat.findall(new_logs)) == 1

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SAFETY BUG: pyrotechnic RecoveryService and PrimerService fire on a single unauthenticated void {} POST with no auth or interlock",
    )
    @pytest.mark.parametrize(
        "endpoint, sim_service, sim_method",
        [
            ("/recoveryservice/openreefedparachute", "RecoveryService", "OpenReefedParachute"),
            ("/recoveryservice/unreefeparachute", "RecoveryService", "UnreefeParachute"),
            ("/primerservice/startprime", "PrimerService", "StartPrime"),
        ],
    )
    async def test_pyrotechnic_endpoints_should_require_auth_or_interlock(
        self,
        safety_live_stack: LiveSomeIpStack,
        endpoint: str,
        sim_service: str,
        sim_method: str,
    ) -> None:
        """Target rewrite contract: bare unauthenticated {} POST to pyro endpoints must be rejected."""
        offset = safety_live_stack.sim.log_offset()
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            resp = await client.post(endpoint, json={})
        assert resp.status_code in (400, 401, 403, 422), (
            f"Bare unauthenticated void POST to pyrotechnic endpoint {endpoint} was not rejected: "
            f"{resp.status_code} {resp.text}"
        )
        new_logs = safety_live_stack.sim.read_logs(start_offset=offset)
        pat = re.compile(
            rf"\b{re.escape(sim_service)}\.{re.escape(sim_method)}\(\) called from 127\.0\.0\.1"
        )
        assert len(pat.findall(new_logs)) == 0, (
            f"Rejected pyrotechnic request {endpoint} still transmitted SOME/IP packet!"
        )

    async def test_cors_currently_reflects_arbitrary_origin_with_credentials(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Characterizes current CORS misconfiguration: allow_origins=['*'] + allow_credentials=True."""
        evil_origin = "https://evil.example"
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            preflight = await client.options(
                "/engineservice/setmode",
                headers={
                    "Origin": evil_origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            post_resp = await client.post(
                "/engineservice/setmode",
                json={"setmode": 1},
                headers={"Origin": evil_origin},
            )

        assert preflight.headers.get("access-control-allow-origin") == evil_origin
        assert preflight.headers.get("access-control-allow-credentials") == "true"
        assert post_resp.status_code == 200
        assert post_resp.headers.get("access-control-allow-origin") == evil_origin
        assert post_resp.headers.get("access-control-allow-credentials") == "true"

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SECURITY BUG: CORSMiddleware combines allow_origins=['*'] with allow_credentials=True, reflecting arbitrary Origins",
    )
    async def test_cors_should_reject_evil_origin_for_cross_origin_actuation(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Target rewrite contract: untrusted cross-origin OPTIONS/POST must not receive ACAO reflection."""
        evil_origin = "https://evil.example"
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            preflight = await client.options(
                "/engineservice/setmode",
                headers={
                    "Origin": evil_origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            post_resp = await client.post(
                "/engineservice/setmode",
                json={"setmode": 1},
                headers={"Origin": evil_origin},
            )

        for label, resp in (("OPTIONS", preflight), ("POST", post_resp)):
            acao = resp.headers.get("access-control-allow-origin")
            acac = resp.headers.get("access-control-allow-credentials")
            assert acao != evil_origin, (
                f"{label} reflected untrusted Origin {evil_origin!r} in Access-Control-Allow-Origin"
            )
            assert not (acao == "*" and acac == "true"), (
                f"{label} paired wildcard Access-Control-Allow-Origin with allow_credentials=true"
            )

    async def test_unauthenticated_actuation_currently_succeeds(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Characterizes current behavior: actuation endpoints accept unauthenticated requests."""
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=15.0
        ) as client:
            r_engine = await client.post("/engineservice/setmode", json={"setmode": 1})
            r_primer = await client.post("/primerservice/startprime", json={})
        _assert_strict_true_rpc(r_engine, "Unauth EngineService.SetMode")
        _assert_strict_true_rpc(r_primer, "Unauth PrimerService.StartPrime")

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SECURITY BUG: safety-critical actuation and mutating endpoints lack server-side authentication",
    )
    @pytest.mark.parametrize(
        "endpoint, payload",
        [
            ("/engineservice/setmode", {"setmode": 3}),
            ("/primerservice/startprime", {}),
            ("/recoveryservice/openreefedparachute", {}),
            ("/recoveryservice/unreefeparachute", {}),
            ("/servoservice/setoxidizermainvalve", {"setoxidizermainvalve": 1}),
            ("/secservoservice/setetanolmainvalve", {"setetanolmainvalve": 1}),
            ("/fcradioservice/setgseoxidizerfillvalve", {"setgseoxidizerfillvalve": 1}),
            ("/fcradioservice/setgsepfsfillvalve", {"setgsepfsfillvalve": 1}),
            ("/mainservice/setmode", {"setmode": 2}),
        ],
    )
    async def test_actuation_endpoints_should_require_auth(
        self,
        safety_live_stack: LiveSomeIpStack,
        endpoint: str,
        payload: dict[str, Any],
    ) -> None:
        """Target rewrite contract: unauthenticated actuation requests must return 401/403."""
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            resp = await client.post(endpoint, json=payload)
        assert resp.status_code in (401, 403)

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SECURITY BUG: destructive POST /save/reset permanently deletes data.csv without authentication",
    )
    async def test_unauthenticated_destructive_save_reset_should_require_auth(
        self, safety_live_stack: LiveSomeIpStack
    ) -> None:
        """Target rewrite contract: unauthenticated POST /save/reset must return 401/403 and preserve CSV."""
        async with httpx.AsyncClient(
            base_url=safety_live_stack.base_url, timeout=10.0
        ) as client:
            # Create a real CSV file first (using optional auth headers once rewrite adds auth)
            start_resp = await client.post("/save/start", headers=_optional_auth_headers())
            if start_resp.status_code != 200:
                raise RuntimeError(f"Setup /save/start failed: {start_resp.status_code}")

            deadline = time.monotonic() + 5.0
            csv_created = False
            while time.monotonic() < deadline:
                status_resp = await client.get("/save/status", headers=_optional_auth_headers())
                if status_resp.status_code == 200 and status_resp.json().get("exists") is True:
                    csv_created = True
                    break
                await asyncio.sleep(0.05)
            if not csv_created:
                raise RuntimeError(
                    "Timed out waiting for GET /save/status exists=True before /save/reset auth test"
                )

            stop_resp = await client.post("/save/stop", headers=_optional_auth_headers())
            if stop_resp.status_code != 200:
                raise RuntimeError(f"Setup /save/stop failed: {stop_resp.status_code}")
            if not safety_live_stack.csv_path.is_file():
                raise RuntimeError("Setup did not create data.csv before /save/reset auth test")

            # Now issue an UNAUTHENTICATED destructive POST /save/reset
            reset_resp = await client.post("/save/reset")

        assert reset_resp.status_code in (401, 403), (
            f"Unauthenticated POST /save/reset succeeded with {reset_resp.status_code}: {reset_resp.text}"
        )
        assert safety_live_stack.csv_path.is_file(), (
            "Unauthenticated POST /save/reset deleted data.csv!"
        )


@pytest.fixture(scope="class")
def offline_engine_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[LiveSomeIpStack]:
    """Class-scoped stack offering ONLY EnvApp so EngineService is OFFLINE."""
    work_dir = tmp_path_factory.mktemp("offline_engine_stack")
    with start_live_someip_stack(
        scenario={"EnvApp": [{"event": "newTempEvent_1", "value": 200, "seconds_after_start": 0.2}]},
        services=["EnvApp"],
        loop=True,
        work_dir=work_dir,
    ) as stack:
        yield stack


class TestOfflineEcuFaultInjection:
    """Fault injection when EngineService ECU is completely offline (--services EnvApp)."""

    async def test_offline_ecu_should_fail_fast_with_503_not_sent(
        self, offline_engine_stack: LiveSomeIpStack
    ) -> None:
        """Offline ECU RPC fails fast with HTTP 503 and reports that the command was not sent."""
        async with httpx.AsyncClient(
            base_url=offline_engine_stack.base_url, timeout=5.5
        ) as client:
            try:
                resp = await client.post(
                    "/engineservice/setmode",
                    json={"setmode": 64},
                    headers=_optional_auth_headers(),
                )
            except httpx.ReadTimeout:
                assert False, "Offline ECU RPC hung past 5.5s instead of failing fast with 503/504"
        _fail_if_auth_blocked(resp, "/engineservice/setmode")
        assert resp.status_code == 503, resp.text
        assert resp.json()["sent"] is False


async def test_command_for_offline_ecu_is_never_sent_when_ecu_returns(
    sim_factory: Any,
    backend_factory: Any,
) -> None:
    """An ABORT rejected while the ECU was offline must not fire later when the ECU comes back."""
    env_only = sim_factory(
        scenario={"EnvApp": [{"event": "newTempEvent_1", "value": 200, "seconds_after_start": 0.2}]},
        services=["EnvApp"],
    )
    backend = backend_factory()

    async with httpx.AsyncClient(base_url=backend.base_url, timeout=10.0) as client:
        resp = await client.post("/engineservice/setmode", json={"setmode": 64})
    assert resp.status_code == 503, resp.text
    assert resp.json()["sent"] is False

    env_only.stop()
    engine = sim_factory(
        scenario={"EngineService": [{"event": "CurrentMode", "value": 1, "seconds_after_start": 0.2}]},
        services=["EngineService"],
    )
    # Long enough for SD to find the ECU (offers every 1s) and for any queued command to be flushed.
    await _wait_for_engine_mode(backend.base_url, expected_mode=1)
    await asyncio.sleep(2.0)

    calls = [line for line in engine.read_logs().splitlines() if "EngineService.SetMode(" in line]
    assert calls == [], f"Rejected command reached the ECU after it came back: {calls}"


@pytest.fixture(scope="class")
def disconnected_ecu_backend(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[tuple[SrpBackendProcess, dict[str, Any]]]:
    """Start live EngineService=2, verify receipt, stop simulator, wait > TTL (6s), yield state."""
    work_dir = tmp_path_factory.mktemp("disconnected_ecu")
    sim = SrpSimulatorProcess(
        scenario={
            "EngineService": [
                {"event": "CurrentMode", "value": 2, "seconds_after_start": 0.2},
            ]
        },
        services=["EngineService"],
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
        # Wait until EngineService.CurrentMode == 2 is received over UDP SOME/IP
        live_payload = asyncio.run(_wait_for_engine_mode(backend.base_url, expected_mode=2))
        assert live_payload["response"] == 2

        # Kill the ECU simulator mid-run and wait past backend's SOME/IP SD TTL (5s -> wait 6s)
        sim.stop()
        time.sleep(6.0)

        post_disconnect_payload = asyncio.run(
            _poll_once(backend.base_url, "/engineservice", "currentmode")
        )
        yield backend, post_disconnect_payload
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

    async def test_disconnected_ecu_should_detect_stale_telemetry(
        self, disconnected_ecu_backend: tuple[SrpBackendProcess, dict[str, Any]]
    ) -> None:
        """Target rewrite contract: past SD TTL, telemetry must clear or explicitly flag staleness."""
        _backend, payload = disconnected_ecu_backend
        has_staleness_flag = payload.get("stale") is True or payload.get("connected") is False
        age_ms = payload.get("age_ms")
        has_valid_stale_age = (
            isinstance(age_ms, (int, float))
            and not isinstance(age_ms, bool)
            and age_ms >= 5000
        )
        cleared_value = payload.get("response") is None
        assert has_staleness_flag or has_valid_stale_age or cleared_value, (
            f"Backend served stale value {payload!r} 6s after ECU disconnect without "
            "stale=True, connected=False, age_ms>=5000, or response=None"
        )


@pytest.fixture(scope="class")
def silent_ecu_backend(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[dict[str, Any]]:
    """EnvApp sends one oxidizer tank pressure, then keeps offering over SD but publishes nothing for 6 s.

    The backend starts first and the event is sent 3 s after the simulator, so the backend has subscribed by then.
    """
    work_dir = tmp_path_factory.mktemp("silent_ecu")
    sim = SrpSimulatorProcess(
        scenario={
            "EnvApp": [
                {"event": "newOxidizerPressEvent", "value": 4200, "seconds_after_start": 3.0},
            ]
        },
        services=["EnvApp"],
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
        deadline = time.monotonic() + 12.0
        live_payload = asyncio.run(_poll_once(backend.base_url, "/envapp", "newoxidizerpressevent"))
        while live_payload.get("response") is None and time.monotonic() < deadline:
            time.sleep(0.2)
            live_payload = asyncio.run(_poll_once(backend.base_url, "/envapp", "newoxidizerpressevent"))
        if live_payload.get("response") != 42.0:
            raise RuntimeError(f"Setup never received the tank pressure: {live_payload!r}")

        time.sleep(6.0)
        if not sim.is_running:
            raise RuntimeError("Simulator exited, so this would test a lost offer instead of a silent ECU")

        yield asyncio.run(_poll_once(backend.base_url, "/envapp", "newoxidizerpressevent"))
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

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN SAFETY GAP: an ECU that keeps offering over SD but stops publishing an event still shows that "
        "event's last value as live; definitions carry no cycle time, so the backend cannot tell silence from no change",
    )
    def test_silent_ecu_should_not_serve_its_last_value_as_live(self, silent_ecu_backend: dict[str, Any]) -> None:
        """Target contract: a cyclic value not refreshed for 6 s is cleared or flagged stale."""
        payload = silent_ecu_backend
        has_staleness_flag = payload.get("stale") is True or payload.get("connected") is False
        age_ms = payload.get("age_ms")
        has_valid_stale_age = isinstance(age_ms, (int, float)) and not isinstance(age_ms, bool) and age_ms >= 5000
        cleared_value = payload.get("response") is None
        assert has_staleness_flag or has_valid_stale_age or cleared_value, (
            f"Backend served {payload!r} as live 6s after the ECU stopped publishing while still offering"
        )
