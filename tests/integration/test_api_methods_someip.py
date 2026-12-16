"""Integration tests for every HTTP POST RPC endpoint of every manifest service with methods.

Exercises the REAL ``srp-simulations`` (127.0.0.2) <-> REAL ``srp-app`` (127.0.0.1)
stack over UDP SOME/IP and asserts both the HTTP response contract and that
``srp-simulations`` logged the exact ``<Service>.<Method>(<arg>)`` call exactly once.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
import pytest

from tests import manifest_helpers
from tests.conftest import LiveSomeIpStack

pytestmark = [pytest.mark.integration, pytest.mark.someip]

TEXT_CONTROL_SAMPLE = 1


def _manifest_method_calls() -> list[Any]:
    """One accepted call per option (buttons), one {} (send), one sample value (text, form), for every manifest method."""
    calls = []
    for service in manifest_helpers.services_with_methods():
        for method in service.methods:
            path = f"/{service.slug}/{method.slug}"
            if method.control == "send":
                values: list[tuple[str, Any, str]] = [("send", None, "")]
            elif method.control == "buttons":
                values = [(option.label, option.value, str(option.value)) for option in method.options]
            elif method.control == "form":
                values = [("form", *manifest_helpers.form_sample(method.in_type))]
            else:
                values = [("text", TEXT_CONTROL_SAMPLE, str(TEXT_CONTROL_SAMPLE))]
            expected_result = manifest_helpers.simulator_reply(method.out_type)
            for label, value, arg in values:
                payload = {} if value is None else {method.slug: value}
                calls.append(
                    pytest.param(
                        path, payload, service.name, method.name, arg, expected_result, id=f"{service.name}.{method.name}-{label}"
                    )
                )
    return calls


def _rpc_log_pattern(sim_service: str, sim_method: str, sim_arg: str = "") -> re.Pattern[str]:
    """Build a word-boundary anchored regex matching a single simulator RPC log entry."""
    return re.compile(
        rf"\b{re.escape(sim_service)}\.{re.escape(sim_method)}"
        rf"\({re.escape(sim_arg)}\) called from 127\.0\.0\.1"
    )


def _assert_result(resp: httpx.Response, path: str, payload: dict[str, Any], expected_result: Any = True) -> None:
    assert resp.status_code == 200, (
        f"POST {path} with {payload!r} returned {resp.status_code}: {resp.text}"
    )
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == {"result"}, (
        f"Unexpected response shape for POST {path}: {body!r}"
    )
    if expected_result is not True:
        assert body["result"] == expected_result, f"Expected {expected_result!r} for POST {path}, got {body['result']!r}"
        return
    assert type(body["result"]) is bool and body["result"] is True, (
        f"Expected strict JSON boolean true for POST {path}, got {body['result']!r} "
        f"(type={type(body['result']).__name__})"
    )


async def _post_and_verify_rpc(
    stack: LiveSomeIpStack,
    path: str,
    payload: dict[str, Any],
    sim_service: str,
    sim_method: str,
    sim_arg: str = "",
    expected_result: Any = True,
) -> None:
    """POST to an RPC endpoint, verify the result (strict ``{"result": true}`` by default) and exact single sim log."""
    assert stack.sim.is_running, "Simulator process is not running before RPC"
    assert stack.backend.is_running, "Backend process is not running before RPC"

    offset = stack.sim.log_offset()
    pattern = _rpc_log_pattern(sim_service, sim_method, sim_arg)

    async with httpx.AsyncClient(base_url=stack.base_url, timeout=15.0) as client:
        resp = await client.post(path, json=payload)

    _assert_result(resp, path, payload, expected_result)

    # await_log fails fast if simulator exited while waiting
    await stack.sim.await_log(pattern, timeout=5.0, start_offset=offset)
    assert stack.sim.is_running, "Simulator process exited during/after RPC"

    new_logs = stack.sim.read_logs(start_offset=offset)
    matches = pattern.findall(new_logs)
    assert len(matches) == 1, (
        f"Expected exactly 1 simulator log match for {pattern.pattern!r}, found {len(matches)}.\n"
        f"New simulator logs:\n{new_logs[-2000:]}"
    )

    # Also verify no unintended extra RPC was fired in the same window
    all_rpc_lines = re.findall(r"called from 127\.0\.0\.1", new_logs)
    assert len(all_rpc_lines) == 1, (
        f"Expected exactly 1 total RPC call in simulator log slice for {path}, "
        f"found {len(all_rpc_lines)}.\nNew simulator logs:\n{new_logs[-2000:]}"
    )


@pytest.mark.parametrize(
    "mode_value, expected_arg",
    [
        # Integer payloads
        (1, "1"),    # DISARM
        (2, "2"),    # ARM
        (3, "3"),    # LAUNCH
        (64, "64"),  # ABORT
        # String payloads matching Flutter's MethodService
        ("1", "1"),
        ("2", "2"),
        ("3", "3"),
        ("64", "64"),
    ],
    ids=[
        "int-DISARM-1",
        "int-ARM-2",
        "int-LAUNCH-3",
        "int-ABORT-64",
        "str-DISARM-1",
        "str-ARM-2",
        "str-LAUNCH-3",
        "str-ABORT-64",
    ],
)
async def test_engineservice_setmode_int_and_str_payloads(
    live_someip_stack: LiveSomeIpStack,
    mode_value: int | str,
    expected_arg: str,
) -> None:
    await _post_and_verify_rpc(
        live_someip_stack,
        path="/engineservice/setmode",
        payload={"setmode": mode_value},
        sim_service="EngineService",
        sim_method="SetMode",
        sim_arg=expected_arg,
    )


@pytest.mark.parametrize(
    "path, field, sim_method",
    [
        ("/servoservice/setoxidizermainvalve", "setoxidizermainvalve", "SetOxidizerMainValve"),
        ("/servoservice/setoxidizerventvalve", "setoxidizerventvalve", "SetOxidizerVentValve"),
        ("/servoservice/setoxidizerdumpvalve", "setoxidizerdumpvalve", "SetOxidizerDumpValve"),
        (
            "/servoservice/setpressurefeedmainvalve",
            "setpressurefeedmainvalve",
            "SetPressureFeedMainValve",
        ),
        (
            "/servoservice/setpressurefeedventvalve",
            "setpressurefeedventvalve",
            "SetPressureFeedVentValve",
        ),
    ],
)
@pytest.mark.parametrize(
    "state",
    [1, 0, "1", "0"],
    ids=["int-OPEN-1", "int-CLOSE-0", "str-OPEN-1", "str-CLOSE-0"],
)
async def test_servoservice_all_five_valves(
    live_someip_stack: LiveSomeIpStack,
    path: str,
    field: str,
    sim_method: str,
    state: int | str,
) -> None:
    await _post_and_verify_rpc(
        live_someip_stack,
        path=path,
        payload={field: state},
        sim_service="ServoService",
        sim_method=sim_method,
        sim_arg=str(state),
    )


@pytest.mark.parametrize(
    "state",
    [1, 0, "1", "0"],
    ids=["int-OPEN-1", "int-CLOSE-0", "str-OPEN-1", "str-CLOSE-0"],
)
async def test_secservoservice_setetanolmainvalve_wire_contract(
    live_someip_stack: LiveSomeIpStack,
    state: int | str,
) -> None:
    """Explicitly verifies the intentional 'Etanol' (missing 'h') wire contract."""
    await _post_and_verify_rpc(
        live_someip_stack,
        path="/secservoservice/setetanolmainvalve",
        payload={"setetanolmainvalve": state},
        sim_service="SecServoService",
        sim_method="SetEtanolMainValve",
        sim_arg=str(state),
    )


async def test_secservoservice_misspelled_ethanol_main_route_is_404(
    live_someip_stack: LiveSomeIpStack,
) -> None:
    """Confirm /setethanolmainvalve is NOT routed (wire contract uses 'setetanolmainvalve')."""
    offset = live_someip_stack.sim.log_offset()
    async with httpx.AsyncClient(base_url=live_someip_stack.base_url, timeout=10.0) as client:
        resp = await client.post(
            "/secservoservice/setethanolmainvalve",
            json={"setethanolmainvalve": 1},
        )
    assert resp.status_code == 404
    new_logs = live_someip_stack.sim.read_logs(start_offset=offset)
    assert "called from 127.0.0.1" not in new_logs


@pytest.mark.parametrize(
    "state",
    [1, 0, "1", "0"],
    ids=["int-OPEN-1", "int-CLOSE-0", "str-OPEN-1", "str-CLOSE-0"],
)
async def test_secservoservice_setethanolventvalve(
    live_someip_stack: LiveSomeIpStack,
    state: int | str,
) -> None:
    await _post_and_verify_rpc(
        live_someip_stack,
        path="/secservoservice/setethanolventvalve",
        payload={"setethanolventvalve": state},
        sim_service="SecServoService",
        sim_method="SetEthanolVentValve",
        sim_arg=str(state),
    )


async def test_primerservice_startprime(live_someip_stack: LiveSomeIpStack) -> None:
    await _post_and_verify_rpc(
        live_someip_stack,
        path="/primerservice/startprime",
        payload={},
        sim_service="PrimerService",
        sim_method="StartPrime",
        sim_arg="",
    )


@pytest.mark.parametrize(
    "path, sim_service, sim_method",
    [
        ("/fileloggerapp/start", "FileLoggerApp", "Start"),
        ("/fileloggerapp/stop", "FileLoggerApp", "Stop"),
        ("/fcfileloggerapp/start", "FcFileLoggerApp", "Start"),
        ("/fcfileloggerapp/stop", "FcFileLoggerApp", "Stop"),
        ("/recoveryservice/openreefedparachute", "RecoveryService", "OpenReefedParachute"),
        ("/recoveryservice/unreefeparachute", "RecoveryService", "UnreefeParachute"),
    ],
)
async def test_void_argument_rpc_endpoints(
    live_someip_stack: LiveSomeIpStack,
    path: str,
    sim_service: str,
    sim_method: str,
) -> None:
    await _post_and_verify_rpc(
        live_someip_stack,
        path=path,
        payload={},
        sim_service=sim_service,
        sim_method=sim_method,
        sim_arg="",
    )


@pytest.mark.parametrize(
    "mode",
    [1, 2, 3, "0", "1", "2", "3"],
    ids=["int-1", "int-2", "int-3", "str-0", "str-1", "str-2", "str-3"],
)
async def test_mainservice_setmode(
    live_someip_stack: LiveSomeIpStack,
    mode: int | str,
) -> None:
    # system_definition defines MainService method name as lowercase 'setMode'
    await _post_and_verify_rpc(
        live_someip_stack,
        path="/mainservice/setmode",
        payload={"setmode": mode},
        sim_service="MainService",
        sim_method="setMode",
        sim_arg=str(mode),
    )


async def test_concurrent_rpc_calls_across_all_8_services_simultaneously(
    live_someip_stack: LiveSomeIpStack,
) -> None:
    """Standalone concurrency test firing RPCs across all 8 RPC services simultaneously."""
    assert live_someip_stack.sim.is_running
    assert live_someip_stack.backend.is_running

    calls: list[tuple[str, dict[str, Any], str, str, str]] = [
        ("/engineservice/setmode", {"setmode": 2}, "EngineService", "SetMode", "2"),
        (
            "/servoservice/setoxidizermainvalve",
            {"setoxidizermainvalve": 1},
            "ServoService",
            "SetOxidizerMainValve",
            "1",
        ),
        (
            "/secservoservice/setetanolmainvalve",
            {"setetanolmainvalve": "1"},
            "SecServoService",
            "SetEtanolMainValve",
            "1",
        ),
        ("/primerservice/startprime", {}, "PrimerService", "StartPrime", ""),
        ("/fileloggerapp/start", {}, "FileLoggerApp", "Start", ""),
        ("/fcfileloggerapp/start", {}, "FcFileLoggerApp", "Start", ""),
        (
            "/recoveryservice/openreefedparachute",
            {},
            "RecoveryService",
            "OpenReefedParachute",
            "",
        ),
        ("/mainservice/setmode", {"setmode": "1"}, "MainService", "setMode", "1"),
    ]

    offset = live_someip_stack.sim.log_offset()

    async with httpx.AsyncClient(base_url=live_someip_stack.base_url, timeout=15.0) as client:
        responses = await asyncio.gather(
            *(client.post(path, json=payload) for path, payload, *_ in calls)
        )

    for resp, (path, payload, *_) in zip(responses, calls):
        _assert_result(resp, path, payload)

    patterns = [_rpc_log_pattern(svc, meth, arg) for _, _, svc, meth, arg in calls]
    for pattern in patterns:
        await live_someip_stack.sim.await_log(pattern, timeout=5.0, start_offset=offset)

    assert live_someip_stack.sim.is_running
    new_logs = live_someip_stack.sim.read_logs(start_offset=offset)
    for pattern in patterns:
        matches = pattern.findall(new_logs)
        assert len(matches) == 1, (
            f"Expected exactly 1 concurrent log match for {pattern.pattern!r}, "
            f"got {len(matches)}.\nNew logs:\n{new_logs[-2000:]}"
        )


async def test_concurrent_rpc_calls_multiplexed_on_same_service(
    live_someip_stack: LiveSomeIpStack,
) -> None:
    """Exercise someipy session multiplexing with concurrent RPCs on the same ServoService."""
    assert live_someip_stack.sim.is_running

    calls: list[tuple[str, dict[str, Any], str, str, str]] = [
        (
            "/servoservice/setoxidizermainvalve",
            {"setoxidizermainvalve": "1"},
            "ServoService",
            "SetOxidizerMainValve",
            "1",
        ),
        (
            "/servoservice/setoxidizerventvalve",
            {"setoxidizerventvalve": "0"},
            "ServoService",
            "SetOxidizerVentValve",
            "0",
        ),
        (
            "/servoservice/setoxidizerdumpvalve",
            {"setoxidizerdumpvalve": 1},
            "ServoService",
            "SetOxidizerDumpValve",
            "1",
        ),
        (
            "/servoservice/setpressurefeedmainvalve",
            {"setpressurefeedmainvalve": 0},
            "ServoService",
            "SetPressureFeedMainValve",
            "0",
        ),
        (
            "/servoservice/setpressurefeedventvalve",
            {"setpressurefeedventvalve": "1"},
            "ServoService",
            "SetPressureFeedVentValve",
            "1",
        ),
    ]

    offset = live_someip_stack.sim.log_offset()

    async with httpx.AsyncClient(base_url=live_someip_stack.base_url, timeout=15.0) as client:
        responses = await asyncio.gather(
            *(client.post(path, json=payload) for path, payload, *_ in calls)
        )

    for resp, (path, payload, *_) in zip(responses, calls):
        _assert_result(resp, path, payload)

    patterns = [_rpc_log_pattern(svc, meth, arg) for _, _, svc, meth, arg in calls]
    for pattern in patterns:
        await live_someip_stack.sim.await_log(pattern, timeout=5.0, start_offset=offset)

    new_logs = live_someip_stack.sim.read_logs(start_offset=offset)
    for pattern in patterns:
        matches = pattern.findall(new_logs)
        assert len(matches) == 1, (
            f"Expected exactly 1 match for {pattern.pattern!r}, got {len(matches)}.\n"
            f"New logs:\n{new_logs[-2000:]}"
        )


@pytest.mark.parametrize("path, payload, sim_service, sim_method, sim_arg, expected_result", _manifest_method_calls())
async def test_every_manifest_method_and_option_reaches_the_ecu(
    live_someip_stack: LiveSomeIpStack,
    path: str,
    payload: dict[str, Any],
    sim_service: str,
    sim_method: str,
    sim_arg: str,
    expected_result: Any,
) -> None:
    """Routes come from the definition: a method added upstream (e.g. FcRadioService GSE valves) is callable."""
    await _post_and_verify_rpc(
        live_someip_stack,
        path=path,
        payload=payload,
        sim_service=sim_service,
        sim_method=sim_method,
        sim_arg=sim_arg,
        expected_result=expected_result,
    )
