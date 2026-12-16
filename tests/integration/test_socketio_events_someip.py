"""SOME/IP -> Proxy -> Socket.IO telemetry integration tests for every manifest service.

Launches a real ``srp-simulations`` (127.0.0.2) + ``srp-app`` (127.0.0.1)
stack covering every SOME/IP service in the manifest, connects real
``socketio.AsyncClient`` instances to every namespace, and verifies:
- ``connected`` greeting emitted on connect for every namespace
- Request/response polling contract (``emit(event, 'Requesting event data')``)
- Exact raw-to-SI scaling (temperatures ``/10.0``, including negative values; pressures ``/100.0``)
- SecEnvApp EventGroup ``32772`` subscription & scaling
- Exact struct deserialization (GPS, BME280, IMU, FcSysStat, Radio with Uint16 > 255)
- Scalar & strict boolean events (both ``True`` and ``False``)
- Multi-client ``room=sid`` isolation, client disconnect/reconnect, and dynamic telemetry transitions
- Definition-driven behaviour: EnvAppFc board temps / 10, SysStatType as float32, FcRadioService GSE events
- Every manifest event, including one the hand-written scenario does not know yet, served its own scaled value
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import socketio

from codegen.definitions import BOOL, FLOAT_TYPES, split_field_type
from codegen.model import EventSpec, ServiceSpec
from tests import manifest_helpers
from tests.conftest import LiveSomeIpStack, start_live_someip_stack

pytestmark = [pytest.mark.integration, pytest.mark.someip]

ALL_NAMESPACES: tuple[str, ...] = manifest_helpers.namespaces()
SCENARIO_START_S = 0.2
# Small enough for every integer type; the offset keeps the events of one service apart.
SAMPLE_INTEGER_BASE = 11
SAMPLE_FLOAT_BASE = 1.5

# Deterministic scenario repeating every ~1.2s (loop=True); TELEMETRY_SCENARIO adds the events it lacks.
HAND_WRITTEN_TELEMETRY_SCENARIO: dict[str, list[dict[str, Any]]] = {
    "EngineService": [
        {"event": "CurrentMode", "value": 2, "seconds_after_start": 0.2},
    ],
    "EnvApp": [
        {"event": "newTempEvent_1", "value": -155, "seconds_after_start": 0.2},
        {"event": "newTempEvent_2", "value": 234, "seconds_after_start": 0.2},
        {"event": "newTempEvent_3", "value": 0, "seconds_after_start": 0.2},
        {"event": "newOxidizerPressEvent", "value": 4525, "seconds_after_start": 0.2},
        {"event": "newPressureFeedPressEvent", "value": 3050, "seconds_after_start": 0.2},
        {"event": "newChamberPressEvent1", "value": 1875, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent1", "value": 315, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent2", "value": 328, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent3", "value": -45, "seconds_after_start": 0.2},
    ],
    "SecEnvApp": [
        {"event": "newEthanolPressEvent", "value": 3210, "seconds_after_start": 0.2},
        {"event": "newChamberPressEvent2", "value": 1920, "seconds_after_start": 0.2},
        {"event": "newChamberPressEvent3", "value": 1945, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent1", "value": 285, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent2", "value": 290, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent3", "value": -35, "seconds_after_start": 0.2},
    ],
    "SysStatService": [
        {
            "event": "NewSystemUsage",
            "value": {"mem_usage": 42.5, "cpu_usage": 31.25, "disk_utilization": 67.5},
            "seconds_after_start": 0.2,
        },
    ],
    "FileLoggerApp": [
        {"event": "LoggingState", "value": 1, "seconds_after_start": 0.2},
    ],
    "PrimerService": [
        {"event": "primeStatusEvent", "value": 1, "seconds_after_start": 0.2},
    ],
    "ServoService": [
        {"event": "newOxidizerMainValveEvent", "value": 1, "seconds_after_start": 0.2},
        {"event": "newOxidizerVentValveEvent", "value": 0, "seconds_after_start": 0.2},
        {"event": "newOxidizerDumpValveEvent", "value": 1, "seconds_after_start": 0.2},
        {"event": "newPressureFeedMainValveEvent", "value": 1, "seconds_after_start": 0.2},
        {"event": "newPressureFeedVentValveEvent", "value": 0, "seconds_after_start": 0.2},
    ],
    "SecServoService": [
        {"event": "newEthanolMainValveEvent", "value": 1, "seconds_after_start": 0.2},
        {"event": "newEthanolVentValveEvent", "value": 0, "seconds_after_start": 0.2},
    ],
    "FcRadioService": [
        {
            "event": "RadioStatusEvent",
            "value": {
                # Exercise multi-byte Uint16 (> 255) little-endian deserialization
                "rxerrors": 4660,  # 0x1234
                "fixed": 1281,  # 0x0501
                "rssi": 180,
                "remrssi": 175,
                "txbuf": 90,
                "noise": 40,
                "remnoise": 42,
            },
            "seconds_after_start": 0.2,
        },
        {"event": "GSEOxidizerTankPressEvent", "value": 1234, "seconds_after_start": 0.2},
        {"event": "GSERocketMassEvent", "value": -321, "seconds_after_start": 0.2},
        {"event": "GSEPressureFeedSystemTankPressEvent", "value": 2345, "seconds_after_start": 0.2},
    ],
    "RadioService": [
        {
            "event": "RadioStatusEvent",
            "value": {
                # Exercise multi-byte Uint16 (> 255) on RadioService as well
                "rxerrors": 300,  # 0x012C
                "fixed": 512,  # 0x0200
                "rssi": 195,
                "remrssi": 190,
                "txbuf": 85,
                "noise": 30,
                "remnoise": 32,
            },
            "seconds_after_start": 0.2,
        },
    ],
    "EnvAppFc": [
        {"event": "newBoardTempEvent_1", "value": 265, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent_2", "value": 272, "seconds_after_start": 0.2},
        {"event": "newBoardTempEvent_3", "value": -50, "seconds_after_start": 0.2},
        {
            "event": "newBME280Event",
            "value": {"temperature": 24.5, "humidity": 55.25, "altitude": 1234.5},
            "seconds_after_start": 0.2,
        },
        {
            "event": "newIMUEvent",
            "value": {
                "gyroscope_x": 0.1,
                "gyroscope_y": -0.2,
                "gyroscope_z": 0.3,
                "accel_x": 0.05,
                "accel_y": -0.05,
                "accel_z": 9.81,
            },
            "seconds_after_start": 0.2,
        },
    ],
    "FcSysStatService": [
        {
            "event": "NewSystemUsage",
            "value": {"mem_usage": 51.2, "cpu_usage": 23.4, "disk_utilization": 78.9},
            "seconds_after_start": 0.2,
        },
    ],
    "FcFileLoggerApp": [
        {"event": "LoggingState", "value": 1, "seconds_after_start": 0.2},
    ],
    "GPSService": [
        {
            "event": "GPSStatusEvent",
            "value": {"latitude": 52.2297, "longitude": 21.0122, "altitude": 125.5},
            "seconds_after_start": 0.2,
        },
        {
            "event": "GPSRMCStatusEvent",
            "value": {"latitude": 52.2301, "longitude": 21.0130, "speed": 15.75, "angle": 182.5},
            "seconds_after_start": 0.2,
        },
        {
            "event": "GPSVTGStatusEvent",
            "value": {"trueCourse": 185.25, "relativeSpeed": 16.5},
            "seconds_after_start": 0.2,
        },
    ],
    "MainService": [
        {"event": "CurrentModeStatusEvent", "value": 3, "seconds_after_start": 0.2},
    ],
    "RecoveryService": [
        {"event": "NewParachuteStatusEvent", "value": 2, "seconds_after_start": 0.2},
    ],
    "ApogeeDetectService": [
        {"event": "newApogeeDetected", "value": True, "seconds_after_start": 0.2},
        # Explicitly emit Bool(False) to verify strict False deserialization (not truthy/None)
        {"event": "newMainParachuteDetected", "value": False, "seconds_after_start": 0.2},
    ],
}


def _with_every_manifest_event(scenario: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    # A definition change can add an event before anyone writes a value for it; send it a generated one so it is still checked.
    filled = {service_name: list(entries) for service_name, entries in scenario.items()}
    for spec in manifest_helpers.services():
        written = {entry["event"] for entry in filled.get(spec.name, [])}
        for index, event in enumerate(spec.events):
            if event.name not in written:
                value = _sample_value(event.type, index)
                filled.setdefault(spec.name, []).append({"event": event.name, "value": value, "seconds_after_start": SCENARIO_START_S})
    return filled


def _sample_value(type_name: str, index: int) -> Any:
    fields = manifest_helpers.manifest().structs.get(type_name)
    if fields is not None:
        return {field: _sample_value(field_type, index + offset) for offset, (field, field_type) in enumerate(fields)}
    element, length = split_field_type(type_name)
    if length is not None:
        return [_sample_value(element, index)] * length
    if type_name == BOOL:
        return index % 2 == 0
    if type_name in FLOAT_TYPES:
        return SAMPLE_FLOAT_BASE + index
    return SAMPLE_INTEGER_BASE + index


TELEMETRY_SCENARIO = _with_every_manifest_event(HAND_WRITTEN_TELEMETRY_SCENARIO)


def _expected_response(spec: ServiceSpec, event: EventSpec) -> Any:
    value = next(entry["value"] for entry in reversed(TELEMETRY_SCENARIO[spec.name]) if entry["event"] == event.name)
    if isinstance(value, dict):
        return [value[field] for field, _ in manifest_helpers.manifest().structs[event.type]]
    if event.divisor is not None:
        return value / event.divisor
    return value


def _check_stack_alive(stack: LiveSomeIpStack | None) -> None:
    if stack is None:
        return
    if not stack.sim.is_running:
        raise RuntimeError(f"srp-simulations exited unexpectedly during Socket.IO test.\nRecent sim logs:\n{stack.sim.read_logs()[-2000:]}")
    if not stack.backend.is_running:
        raise RuntimeError(
            f"srp-app backend exited unexpectedly during Socket.IO test.\nRecent backend logs:\n{stack.backend.read_logs()[-2000:]}"
        )


async def _poll_event_until_populated(
    base_url: str,
    namespace: str,
    event_name: str,
    timeout: float = 12.0,
    stack: LiveSomeIpStack | None = None,
) -> dict[str, Any]:
    """Connect to ``namespace`` and poll ``event_name`` until ``response`` is non-None.

    Raises ``RuntimeError`` on server ``event_error`` or subprocess crash, and
    ``TimeoutError`` on deadline expiry (distinct from ``AssertionError`` so strict
    ``xfail(raises=AssertionError)`` tests never mask connectivity/timeout regressions).
    """
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    latest: dict[str, Any] = {"payload": None}
    updated = asyncio.Event()
    server_errors: list[Any] = []

    @client.on("event_error", namespace=namespace)
    async def _on_error(payload: Any) -> None:
        server_errors.append(payload)
        updated.set()

    @client.on(event_name, namespace=namespace)
    async def _on_event(payload: Any) -> None:
        latest["payload"] = payload
        updated.set()

    try:
        await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            _check_stack_alive(stack)
            if server_errors:
                raise RuntimeError(f"Server emitted event_error on {namespace}: {server_errors!r}")
            updated.clear()
            await client.emit(event_name, "Requesting event data", namespace=namespace)
            try:
                await asyncio.wait_for(updated.wait(), timeout=0.8)
            except TimeoutError:
                continue
            if server_errors:
                raise RuntimeError(f"Server emitted event_error on {namespace}: {server_errors!r}")
            payload = latest["payload"]
            if isinstance(payload, dict) and payload.get("response") is not None:
                return payload
            await asyncio.sleep(0.15)
        raise TimeoutError(
            f"Timed out after {timeout:.1f}s waiting for non-None response on "
            f"{namespace}:{event_name} (last payload: {latest['payload']!r})"
        )
    finally:
        if client.connected:
            await client.disconnect()


async def _poll_multiple_events_in_namespace(
    base_url: str,
    namespace: str,
    event_names: list[str],
    timeout: float = 12.0,
    stack: LiveSomeIpStack | None = None,
) -> dict[str, dict[str, Any]]:
    """Connect once to ``namespace`` and poll every event in ``event_names`` until populated."""
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    received: dict[str, dict[str, Any]] = {}
    any_update = asyncio.Event()
    server_errors: list[Any] = []

    @client.on("event_error", namespace=namespace)
    async def _on_error(payload: Any) -> None:
        server_errors.append(payload)
        any_update.set()

    for name in event_names:

        def _make_handler(ev_name: str):
            async def _handler(payload: Any) -> None:
                if isinstance(payload, dict) and payload.get("response") is not None:
                    received[ev_name] = payload
                any_update.set()

            return _handler

        client.on(name, _make_handler(name), namespace=namespace)

    try:
        await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        deadline = time.monotonic() + timeout
        while len(received) < len(event_names) and time.monotonic() < deadline:
            _check_stack_alive(stack)
            if server_errors:
                raise RuntimeError(f"Server emitted event_error on {namespace}: {server_errors!r}")
            any_update.clear()
            pending = [n for n in event_names if n not in received]
            for name in pending:
                await client.emit(name, "Requesting event data", namespace=namespace)
            try:
                await asyncio.wait_for(any_update.wait(), timeout=0.5)
            except TimeoutError:
                pass
            if server_errors:
                raise RuntimeError(f"Server emitted event_error on {namespace}: {server_errors!r}")
            if len(received) < len(event_names):
                await asyncio.sleep(0.15)

        missing = [n for n in event_names if n not in received]
        if missing:
            raise TimeoutError(f"Timed out after {timeout:.1f}s waiting for non-None responses in {namespace} for events: {missing}")
        return received
    finally:
        if client.connected:
            await client.disconnect()


@pytest.fixture(scope="class")
def telemetry_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[LiveSomeIpStack]:
    """Class-scoped live SOME/IP stack playing the telemetry scenario."""
    work_dir = tmp_path_factory.mktemp("telemetry_stack")
    with start_live_someip_stack(
        scenario=TELEMETRY_SCENARIO,
        loop=True,
        work_dir=work_dir,
    ) as stack:
        yield stack


class TestTelemetry:
    """Telemetry, scaling, struct, multi-client, and disconnect tests."""

    async def test_connect_to_every_namespace_emits_connected_greeting(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Connecting a single AsyncClient to every namespace emits 'connected' on every one."""
        client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
        greetings: dict[str, Any] = {}
        server_errors: list[tuple[str, Any]] = []
        all_connected = asyncio.Event()

        for ns in ALL_NAMESPACES:

            def _make_connected_handler(namespace_name: str):
                async def _on_connected(data: Any) -> None:
                    greetings[namespace_name] = data
                    if len(greetings) == len(ALL_NAMESPACES):
                        all_connected.set()

                return _on_connected

            def _make_error_handler(namespace_name: str):
                async def _on_error(data: Any) -> None:
                    server_errors.append((namespace_name, data))
                    all_connected.set()

                return _on_error

            client.on("connected", _make_connected_handler(ns), namespace=ns)
            client.on("event_error", _make_error_handler(ns), namespace=ns)

        try:
            await client.connect(
                telemetry_stack.base_url,
                namespaces=list(ALL_NAMESPACES),
                transports=["websocket"],
            )
            await asyncio.wait_for(all_connected.wait(), timeout=10.0)
        finally:
            if client.connected:
                await client.disconnect()

        assert not server_errors, f"Unexpected event_error during connect: {server_errors!r}"
        assert set(greetings.keys()) == set(ALL_NAMESPACES)
        for ns, payload in greetings.items():
            assert isinstance(payload, dict), f"Unexpected greeting on {ns}: {payload!r}"
            assert "message" in payload
            assert ns.lstrip("/") in payload["message"].lower()

    async def test_should_serve_every_manifest_event_its_own_scaled_value_when_the_ecu_sends_it(
        self, telemetry_stack: LiveSomeIpStack
    ) -> None:
        # given
        with_events = [spec for spec in manifest_helpers.services() if spec.events]
        expected = {(spec.slug, event.slug): _expected_response(spec, event) for spec in with_events for event in spec.events}

        # when
        served: dict[tuple[str, str], Any] = {}
        for spec in with_events:
            event_slugs = [event.slug for event in spec.events]
            results = await _poll_multiple_events_in_namespace(
                telemetry_stack.base_url, f"/{spec.slug}", event_slugs, stack=telemetry_stack
            )
            served.update({(spec.slug, slug): payload["response"] for slug, payload in results.items()})

        # then
        assert served == expected

    async def test_envapp_exact_raw_to_si_scaling(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify EnvApp temperatures (/10.0 including negative) and pressures (/100.0)."""
        expected = {
            "newtempevent_1": -15.5,
            "newtempevent_2": 23.4,
            "newtempevent_3": 0.0,
            "newoxidizerpressevent": 45.25,
            "newpressurefeedpressevent": 30.5,
            "newchamberpressevent1": 18.75,
            "newboardtempevent1": 31.5,
            "newboardtempevent2": 32.8,
            "newboardtempevent3": -4.5,
        }
        results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url, "/envapp", list(expected.keys()), stack=telemetry_stack
        )
        for event_name, expected_value in expected.items():
            payload = results[event_name]
            assert set(payload.keys()) == {"event_name", "response"}
            assert payload["event_name"] == event_name
            assert payload["response"] == pytest.approx(expected_value, abs=1e-6)

    async def test_secenvapp_eventgroup_32772_exact_scaling(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify SecEnvApp (EventGroup 32772!) pressure (/100.0) and board temp (/10.0) scaling."""
        expected = {
            "newethanolpressevent": 32.1,
            "newchamberpressevent2": 19.2,
            "newchamberpressevent3": 19.45,
            "newboardtempevent1": 28.5,
            "newboardtempevent2": 29.0,
            "newboardtempevent3": -3.5,
        }
        results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url, "/secenvapp", list(expected.keys()), stack=telemetry_stack
        )
        for event_name, expected_value in expected.items():
            payload = results[event_name]
            assert set(payload.keys()) == {"event_name", "response"}
            assert payload["event_name"] == event_name
            assert payload["response"] == pytest.approx(expected_value, abs=1e-6)

    async def test_gpsservice_struct_deserialization(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify GPSService float32 structs over full UDP SOME/IP -> Socket.IO."""
        results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url,
            "/gpsservice",
            ["gpsstatusevent", "gpsrmcstatusevent", "gpsvtgstatusevent"],
            stack=telemetry_stack,
        )
        assert results["gpsstatusevent"]["event_name"] == "gpsstatusevent"
        assert results["gpsstatusevent"]["response"] == pytest.approx([52.2297, 21.0122, 125.5], rel=1e-5)

        assert results["gpsrmcstatusevent"]["event_name"] == "gpsrmcstatusevent"
        assert results["gpsrmcstatusevent"]["response"] == pytest.approx([52.2301, 21.0130, 15.75, 182.5], rel=1e-5)

        assert results["gpsvtgstatusevent"]["event_name"] == "gpsvtgstatusevent"
        assert results["gpsvtgstatusevent"]["response"] == pytest.approx([185.25, 16.5], rel=1e-5)

    async def test_envappfc_bme280_imu_and_scaled_board_temps(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify EnvAppFc BME280 (3 floats), IMU (6 floats), and board temps scaled by the overlay divisor (/10)."""
        results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url,
            "/envappfc",
            [
                "newbme280event",
                "newimuevent",
                "newboardtempevent_1",
                "newboardtempevent_2",
                "newboardtempevent_3",
            ],
            stack=telemetry_stack,
        )
        assert results["newbme280event"]["event_name"] == "newbme280event"
        assert results["newbme280event"]["response"] == pytest.approx([24.5, 55.25, 1234.5], rel=1e-5)

        assert results["newimuevent"]["event_name"] == "newimuevent"
        assert results["newimuevent"]["response"] == pytest.approx([0.1, -0.2, 0.3, 0.05, -0.05, 9.81], rel=1e-5)

        for slug, celsius in (
            ("newboardtempevent_1", 26.5),
            ("newboardtempevent_2", 27.2),
            ("newboardtempevent_3", -5.0),
        ):
            assert results[slug]["event_name"] == slug
            assert results[slug]["response"] == pytest.approx(celsius, abs=1e-6)

    async def test_fcradioservice_gse_events(self, telemetry_stack: LiveSomeIpStack) -> None:
        """FcRadioService GSE events come from the definition and are served like any other event."""
        expected = {
            "gseoxidizertankpressevent": 1234,
            "gserocketmassevent": -321,
            "gsepressurefeedsystemtankpressevent": 2345,
        }
        results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url, "/fcradioservice", list(expected), stack=telemetry_stack
        )
        assert {name: payload["response"] for name, payload in results.items()} == expected

    async def test_fcsysstatservice_struct_deserialization(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify FcSysStatService.NewSystemUsage deserializes 3 float32 values accurately."""
        payload = await _poll_event_until_populated(telemetry_stack.base_url, "/fcsysstatservice", "newsystemusage", stack=telemetry_stack)
        assert payload["event_name"] == "newsystemusage"
        assert payload["response"] == pytest.approx([51.2, 23.4, 78.9], rel=1e-5)

    async def test_radioservice_and_fcradioservice_structs_with_uint16_over_255(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify RadioService & FcRadioService deserialize 7-int structs including Uint16 > 255."""
        fc_radio = await _poll_event_until_populated(telemetry_stack.base_url, "/fcradioservice", "radiostatusevent", stack=telemetry_stack)
        assert fc_radio["event_name"] == "radiostatusevent"
        assert fc_radio["response"] == [4660, 1281, 180, 175, 90, 40, 42]
        assert all(type(v) is int for v in fc_radio["response"])
        assert fc_radio["response"][0] > 255  # rxerrors Uint16 > 255

        radio = await _poll_event_until_populated(telemetry_stack.base_url, "/radioservice", "radiostatusevent", stack=telemetry_stack)
        assert radio["event_name"] == "radiostatusevent"
        assert radio["response"] == [300, 512, 195, 190, 85, 30, 32]
        assert all(type(v) is int for v in radio["response"])
        assert radio["response"][0] > 255  # rxerrors Uint16 > 255

    async def test_apogeedetectservice_strict_boolean_true_and_false_events(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify ApogeeDetectService boolean events deserialize as strict bool True and False."""
        results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url,
            "/apogeedetectservice",
            ["newapogeedetected", "newmainparachutedetected"],
            stack=telemetry_stack,
        )
        apogee_val = results["newapogeedetected"]["response"]
        assert results["newapogeedetected"]["event_name"] == "newapogeedetected"
        assert type(apogee_val) is bool and apogee_val is True, (
            f"Expected strict bool True, got {apogee_val!r} ({type(apogee_val).__name__})"
        )

        chute_val = results["newmainparachutedetected"]["response"]
        assert results["newmainparachutedetected"]["event_name"] == "newmainparachutedetected"
        assert type(chute_val) is bool and chute_val is False, f"Expected strict bool False, got {chute_val!r} ({type(chute_val).__name__})"

    async def test_servo_and_secservo_valve_state_events(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Verify all 5 ServoService and 2 SecServoService valve state telemetry events (strict int)."""
        servo_expected = {
            "newoxidizermainvalveevent": 1,
            "newoxidizerventvalveevent": 0,
            "newoxidizerdumpvalveevent": 1,
            "newpressurefeedmainvalveevent": 1,
            "newpressurefeedventvalveevent": 0,
        }
        servo_results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url,
            "/servoservice",
            list(servo_expected.keys()),
            stack=telemetry_stack,
        )
        for event_name, expected_val in servo_expected.items():
            assert servo_results[event_name]["event_name"] == event_name
            val = servo_results[event_name]["response"]
            assert type(val) is int and val == expected_val, (
                f"Expected strict int {expected_val} for {event_name}, got {val!r} ({type(val).__name__})"
            )

        secservo_expected = {
            "newethanolmainvalveevent": 1,
            "newethanolventvalveevent": 0,
        }
        secservo_results = await _poll_multiple_events_in_namespace(
            telemetry_stack.base_url,
            "/secservoservice",
            list(secservo_expected.keys()),
            stack=telemetry_stack,
        )
        for event_name, expected_val in secservo_expected.items():
            assert secservo_results[event_name]["event_name"] == event_name
            val = secservo_results[event_name]["response"]
            assert type(val) is int and val == expected_val, (
                f"Expected strict int {expected_val} for {event_name}, got {val!r} ({type(val).__name__})"
            )

    @pytest.mark.parametrize(
        "namespace, event_name, expected_value",
        [
            ("/engineservice", "currentmode", 2),
            ("/primerservice", "primestatusevent", 1),
            ("/fileloggerapp", "loggingstate", 1),
            ("/fcfileloggerapp", "loggingstate", 1),
            ("/recoveryservice", "newparachutestatusevent", 2),
            ("/mainservice", "currentmodestatusevent", 3),
        ],
    )
    async def test_remaining_scalar_service_events(
        self,
        telemetry_stack: LiveSomeIpStack,
        namespace: str,
        event_name: str,
        expected_value: int,
    ) -> None:
        """Verify scalar uint8 events (strict int) for Engine, Primer, FileLoggers, Recovery, Main."""
        payload = await _poll_event_until_populated(telemetry_stack.base_url, namespace, event_name, stack=telemetry_stack)
        assert set(payload.keys()) == {"event_name", "response"}
        assert payload["event_name"] == event_name
        val = payload["response"]
        assert type(val) is int and val == expected_value, (
            f"Expected strict int {expected_value} on {namespace}:{event_name}, got {val!r} ({type(val).__name__})"
        )

    async def test_sysstatservice_decodes_float32_struct(self, telemetry_stack: LiveSomeIpStack) -> None:
        """SysStatType is 3 x float32 as the definition says."""
        payload = await _poll_event_until_populated(telemetry_stack.base_url, "/sysstatservice", "newsystemusage", stack=telemetry_stack)
        assert payload["event_name"] == "newsystemusage"
        assert payload["response"] == pytest.approx([42.5, 31.25, 67.5], rel=1e-4)

    async def test_multi_client_room_isolation(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Two clients on the same namespace both get responses with strict room=sid unicast isolation."""
        namespace = "/engineservice"
        event_name = "currentmode"

        # Ensure telemetry has arrived before running isolation check
        await _poll_event_until_populated(telemetry_stack.base_url, namespace, event_name, stack=telemetry_stack)

        client_a = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
        client_b = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
        queue_a: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        queue_b: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        errors: list[tuple[str, Any]] = []

        @client_a.on(event_name, namespace=namespace)
        async def _on_a(payload: Any) -> None:
            await queue_a.put(payload)

        @client_b.on(event_name, namespace=namespace)
        async def _on_b(payload: Any) -> None:
            await queue_b.put(payload)

        @client_a.on("event_error", namespace=namespace)
        async def _on_err_a(payload: Any) -> None:
            errors.append(("A", payload))

        @client_b.on("event_error", namespace=namespace)
        async def _on_err_b(payload: Any) -> None:
            errors.append(("B", payload))

        try:
            await client_a.connect(telemetry_stack.base_url, namespaces=[namespace], transports=["websocket"])
            await client_b.connect(telemetry_stack.base_url, namespaces=[namespace], transports=["websocket"])

            # Client A polls -> ONLY Client A receives response; Client B must NOT receive it
            await client_a.emit(event_name, "Requesting event data", namespace=namespace)
            reply_a = await asyncio.wait_for(queue_a.get(), timeout=5.0)
            assert reply_a["event_name"] == event_name
            assert type(reply_a["response"]) is int and reply_a["response"] == 2

            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(queue_b.get(), timeout=0.35)

            # Client B polls -> ONLY Client B receives response; Client A must NOT receive an extra one
            await client_b.emit(event_name, "Requesting event data", namespace=namespace)
            reply_b = await asyncio.wait_for(queue_b.get(), timeout=5.0)
            assert reply_b["event_name"] == event_name
            assert type(reply_b["response"]) is int and reply_b["response"] == 2

            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(queue_a.get(), timeout=0.35)

            assert not errors, f"Server emitted event_error during multi-client test: {errors!r}"
        finally:
            if client_b.connected:
                await client_b.disconnect()
            if client_a.connected:
                await client_a.disconnect()

    async def test_client_disconnect_and_clean_reconnect(self, telemetry_stack: LiveSomeIpStack) -> None:
        """Disconnecting a Socket.IO client cleans up cleanly and subsequent connections work."""
        namespace = "/envapp"
        event_name = "newoxidizerpressevent"

        # 1. Connect, poll, and explicitly disconnect
        first = await _poll_event_until_populated(telemetry_stack.base_url, namespace, event_name, stack=telemetry_stack)
        assert first["response"] == pytest.approx(45.25, abs=1e-6)

        # 2. Connect a fresh client to the same namespace and verify telemetry still flows cleanly
        second = await _poll_event_until_populated(telemetry_stack.base_url, namespace, event_name, stack=telemetry_stack)
        assert second["event_name"] == event_name
        assert second["response"] == pytest.approx(45.25, abs=1e-6)
        assert telemetry_stack.backend.is_running


async def test_dynamic_telemetry_value_change_and_unpopulated_none(
    tmp_path: Path,
    srp_simulations_dir: Any,
) -> None:
    """Verify dynamic SOME/IP telemetry updates (Value A -> Value B) and unemitted None state."""
    dynamic_scenario: dict[str, list[dict[str, Any]]] = {
        "EnvApp": [
            {"event": "newTempEvent_1", "value": -100, "seconds_after_start": 0.2},  # -10.0 C
            {"event": "newTempEvent_1", "value": 250, "seconds_after_start": 1.2},  # +25.0 C
        ],
        "ApogeeDetectService": [
            {"event": "newApogeeDetected", "value": False, "seconds_after_start": 0.2},
            {"event": "newApogeeDetected", "value": True, "seconds_after_start": 1.2},
        ],
    }

    with start_live_someip_stack(
        scenario=dynamic_scenario,
        services=["EnvApp", "ApogeeDetectService"],
        loop=True,
        work_dir=tmp_path / "dynamic_telemetry_stack",
    ) as stack:
        client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
        latest: dict[str, Any] = {}
        updated = asyncio.Event()
        errors: list[tuple[str, Any]] = []

        @client.on("newtempevent_1", namespace="/envapp")
        async def _on_temp1(payload: Any) -> None:
            latest["temp1"] = payload
            updated.set()

        @client.on("newtempevent_2", namespace="/envapp")
        async def _on_temp2(payload: Any) -> None:
            latest["temp2"] = payload
            updated.set()

        @client.on("newapogeedetected", namespace="/apogeedetectservice")
        async def _on_apogee(payload: Any) -> None:
            latest["apogee"] = payload
            updated.set()

        for ns in ("/envapp", "/apogeedetectservice"):

            def _make_err(ns_name: str):
                async def _on_err(payload: Any) -> None:
                    errors.append((ns_name, payload))
                    updated.set()

                return _on_err

            client.on("event_error", _make_err(ns), namespace=ns)

        try:
            await client.connect(
                stack.base_url,
                namespaces=["/envapp", "/apogeedetectservice"],
                transports=["websocket"],
            )

            # Unemitted event (newTempEvent_2 is never sent by scenario) must return response=None
            updated.clear()
            await client.emit("newtempevent_2", "Requesting event data", namespace="/envapp")
            await asyncio.wait_for(updated.wait(), timeout=5.0)
            assert latest["temp2"] == {"event_name": "newtempevent_2", "response": None}

            # Observe a real dynamic transition: -10.0 -> +25.0 AND bool False -> True
            observed_temps: list[float] = []
            observed_apogees: list[bool] = []
            deadline = time.monotonic() + 15.0

            while time.monotonic() < deadline:
                _check_stack_alive(stack)
                assert not errors, f"Server emitted event_error: {errors!r}"
                await client.emit("newtempevent_1", "Requesting event data", namespace="/envapp")
                await client.emit(
                    "newapogeedetected",
                    "Requesting event data",
                    namespace="/apogeedetectservice",
                )
                await asyncio.sleep(0.15)

                t_payload = latest.get("temp1")
                if isinstance(t_payload, dict) and t_payload.get("response") is not None:
                    val = float(t_payload["response"])
                    if not observed_temps or observed_temps[-1] != val:
                        observed_temps.append(val)

                a_payload = latest.get("apogee")
                if isinstance(a_payload, dict) and a_payload.get("response") is not None:
                    bval = a_payload["response"]
                    assert type(bval) is bool, f"Expected strict bool, got {bval!r}"
                    if not observed_apogees or observed_apogees[-1] is not bval:
                        observed_apogees.append(bval)

                # Confirm we observed BOTH distinct values and an actual transition A -> B
                has_temp_transition = (
                    any(v == pytest.approx(-10.0) for v in observed_temps)
                    and any(v == pytest.approx(25.0) for v in observed_temps)
                    and len(observed_temps) >= 2
                )
                has_apogee_transition = (False in observed_apogees) and (True in observed_apogees) and len(observed_apogees) >= 2
                if has_temp_transition and has_apogee_transition:
                    break

            assert (
                len(observed_temps) >= 2
                and any(v == pytest.approx(-10.0) for v in observed_temps)
                and any(v == pytest.approx(25.0) for v in observed_temps)
            ), f"Did not observe dynamic EnvApp temperature transition (-10.0 <-> 25.0); observed={observed_temps!r}"
            assert len(observed_apogees) >= 2 and (False in observed_apogees) and (True in observed_apogees), (
                f"Did not observe dynamic ApogeeDetectService bool transition (False <-> True); observed={observed_apogees!r}"
            )
        finally:
            if client.connected:
                await client.disconnect()
