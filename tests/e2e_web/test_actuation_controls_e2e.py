"""Full-stack Playwright E2E actuation tests verifying real UI clicks -> SOME/IP RPCs."""

from __future__ import annotations

from dataclasses import dataclass

from playwright.sync_api import Page, expect
import pytest

from tests.e2e_web.conftest import (
    FullE2EStack,
    UI_SERVICES,
    expect_method_result,
    login_as_admin,
    service_action_button,
)

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]


@dataclass(frozen=True)
class ActuationActionCase:
    """Single data-driven UI button click -> HTTP POST + exact SOME/IP RPC log assertion."""

    service_name: str
    method_name: str
    in_type: str
    sim_method: str
    button_semantic_suffix: str
    sim_arg: str

    @property
    def namespace(self) -> str:
        return self.service_name.lower().strip()

    @property
    def expected_http_path(self) -> str:
        return f"/{self.namespace}/{self.method_name.lower()}"

    @property
    def expected_request_body(self) -> dict[str, str]:
        if self.in_type == "void":
            return {}
        return {self.method_name.lower(): self.sim_arg}

    @property
    def test_id(self) -> str:
        return f"{self.service_name}.{self.method_name}-{self.button_semantic_suffix}"


def _build_actuation_cases() -> list[ActuationActionCase]:
    """Derive every actuation click case directly from the data-driven UI_SERVICES catalog."""
    cases: list[ActuationActionCase] = []
    for svc in UI_SERVICES:
        for method in svc.methods:
            if method.is_set_mode:
                for label, arg in (
                    ("DISARM", "1"),
                    ("ARM", "2"),
                    ("LAUNCH", "3"),
                    ("ABORT", "64"),
                ):
                    cases.append(
                        ActuationActionCase(
                            service_name=svc.service_name,
                            method_name=method.name,
                            in_type=method.in_type,
                            sim_method=method.effective_sim_method,
                            button_semantic_suffix=label,
                            sim_arg=arg,
                        )
                    )
            elif method.is_valve:
                for label, arg in (("OPEN", "1"), ("CLOSE", "0")):
                    cases.append(
                        ActuationActionCase(
                            service_name=svc.service_name,
                            method_name=method.name,
                            in_type=method.in_type,
                            sim_method=method.effective_sim_method,
                            button_semantic_suffix=label,
                            sim_arg=arg,
                        )
                    )
            else:
                cases.append(
                    ActuationActionCase(
                        service_name=svc.service_name,
                        method_name=method.name,
                        in_type=method.in_type,
                        sim_method=method.effective_sim_method,
                        button_semantic_suffix="SEND",
                        sim_arg="",
                    )
                )
    return cases


ALL_ACTUATION_CASES: list[ActuationActionCase] = _build_actuation_cases()


def _click_and_verify_actuation(
    e2e_stack: FullE2EStack,
    page: Page,
    case: ActuationActionCase,
) -> None:
    button = service_action_button(
        page,
        case.service_name,
        case.method_name,
        case.button_semantic_suffix,
    )
    button.scroll_into_view_if_needed(timeout=10_000)
    expect(button).to_be_visible(timeout=10_000)

    # 1. Capture exact simulator log byte offset BEFORE clicking
    offset = e2e_stack.sim_log_offset()

    # 2. Click and capture the exact HTTP POST request/response (eliminating stale UI races)
    expected_path = case.expected_http_path
    with page.expect_response(
        lambda r: r.url.endswith(expected_path) and r.request.method == "POST",
        timeout=15_000,
    ) as resp_info:
        button.click()

    resp = resp_info.value
    assert resp.status == 200, (
        f"{case.test_id}: expected HTTP 200 for POST {expected_path}, got {resp.status}"
    )
    assert resp.request.post_data_json == case.expected_request_body, (
        f"{case.test_id}: expected POST JSON {case.expected_request_body!r}, "
        f"got {resp.request.post_data_json!r}"
    )
    assert resp.json() == {"result": True}, (
        f"{case.test_id}: expected JSON response {{'result': True}}, got {resp.json()!r}"
    )

    # 3. Verify simulator log slice contains EXACTLY 1 matching RPC (no double-fires/collaterals)
    e2e_stack.assert_exact_sim_rpc(
        sim_service=case.service_name,
        sim_method=case.sim_method,
        sim_arg=case.sim_arg,
        start_offset=offset,
        timeout=8.0,
    )

    # 4. Verify UI result renders 'true'
    expect_method_result(page, case.service_name, case.method_name, "true", timeout=15_000)


def test_engineservice_setmode_all_modes_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Click DISARM (1), ARM (2), LAUNCH (3), ABORT (64) and verify HTTP + simulator + UI."""
    assert len(ALL_ACTUATION_CASES) == 21
    login_as_admin(page, e2e_stack.base_url)

    engine_cases = [c for c in ALL_ACTUATION_CASES if c.service_name == "EngineService"]
    assert [(c.button_semantic_suffix, c.sim_arg) for c in engine_cases] == [
        ("DISARM", "1"),
        ("ARM", "2"),
        ("LAUNCH", "3"),
        ("ABORT", "64"),
    ]
    for case in engine_cases:
        _click_and_verify_actuation(e2e_stack, page, case)


def test_servoservice_all_five_valves_open_and_close_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Click OPEN (1) and CLOSE (0) for all 5 ServoService valves and verify HTTP + sim + UI."""
    login_as_admin(page, e2e_stack.base_url)

    servo_cases = [c for c in ALL_ACTUATION_CASES if c.service_name == "ServoService"]
    assert len(servo_cases) == 10  # 5 valves x (OPEN, CLOSE)
    for case in servo_cases:
        _click_and_verify_actuation(e2e_stack, page, case)


def test_secservoservice_both_ethanol_valves_open_and_close_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Click OPEN (1) and CLOSE (0) for SetEtanolMainValve and SetEthanolVentValve."""
    login_as_admin(page, e2e_stack.base_url)

    secservo_cases = [c for c in ALL_ACTUATION_CASES if c.service_name == "SecServoService"]
    assert len(secservo_cases) == 4  # 2 valves x (OPEN, CLOSE)
    for case in secservo_cases:
        _click_and_verify_actuation(e2e_stack, page, case)


def test_primerservice_and_fileloggerapp_void_methods_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Click SEND for PrimerService.StartPrime and FileLoggerApp.Start/Stop."""
    login_as_admin(page, e2e_stack.base_url)

    void_cases = [
        c
        for c in ALL_ACTUATION_CASES
        if c.service_name in ("PrimerService", "FileLoggerApp")
    ]
    assert {(c.service_name, c.method_name) for c in void_cases} == {
        ("PrimerService", "StartPrime"),
        ("FileLoggerApp", "Start"),
        ("FileLoggerApp", "Stop"),
    }
    for case in void_cases:
        _click_and_verify_actuation(e2e_stack, page, case)
