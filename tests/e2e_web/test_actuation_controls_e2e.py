"""Full-stack Playwright E2E actuation tests verifying real UI clicks -> SOME/IP RPCs.

Every case comes from the manifest: one per option of a ``buttons`` method, one SEND for
``send`` and ``text`` methods. The commands in ``CONFIRMED_COMMANDS`` go through the confirm dialog.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from playwright.sync_api import Locator, Page, Request, expect

from tests.e2e_web.conftest import (
    CONFIRM_CANCEL_LABEL,
    CONFIRM_SEND_LABEL,
    SEND_SUFFIX,
    UI_SERVICES,
    FullE2EStack,
    confirm_dialog_button,
    expect_method_result,
    login_as_admin,
    method_input,
    service_action_button,
)

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]

TEXT_CONTROL_SAMPLE = "1"
NO_REQUEST_WAIT_MS = 1_000

# Written out, not read from the manifest, so dropping a confirm from srp_app.json fails this suite.
CONFIRMED_COMMANDS: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("EngineService", "SetMode", "ARM"),
        ("EngineService", "SetMode", "LAUNCH"),
        ("MainService", "setMode", SEND_SUFFIX),
        ("PrimerService", "StartPrime", SEND_SUFFIX),
        ("RecoveryService", "OpenReefedParachute", SEND_SUFFIX),
        ("RecoveryService", "UnreefeParachute", SEND_SUFFIX),
    }
)


@dataclass(frozen=True)
class ActuationActionCase:
    """Single UI button click -> HTTP POST + exact SOME/IP RPC log assertion."""

    service_name: str
    service_slug: str
    method_name: str
    method_slug: str
    control: str
    button_semantic_suffix: str
    sim_arg: str
    confirm: bool

    @property
    def expected_http_path(self) -> str:
        return f"/{self.service_slug}/{self.method_slug}"

    @property
    def expected_request_body(self) -> dict[str, str]:
        if self.control == "send":
            return {}
        return {self.method_slug: self.sim_arg}

    @property
    def test_id(self) -> str:
        return f"{self.service_name}.{self.method_name}-{self.button_semantic_suffix}"


def _build_actuation_cases() -> list[ActuationActionCase]:
    cases: list[ActuationActionCase] = []
    for service in UI_SERVICES:
        for method in service.methods:
            if method.control == "buttons":
                choices = [(option.label, str(option.value)) for option in method.options]
            elif method.control == "text":
                choices = [(SEND_SUFFIX, TEXT_CONTROL_SAMPLE)]
            else:
                choices = [(SEND_SUFFIX, "")]
            for suffix, sim_arg in choices:
                cases.append(
                    ActuationActionCase(
                        service_name=service.name,
                        service_slug=service.slug,
                        method_name=method.name,
                        method_slug=method.slug,
                        control=method.control,
                        button_semantic_suffix=suffix,
                        sim_arg=sim_arg,
                        confirm=(service.name, method.name, suffix) in CONFIRMED_COMMANDS,
                    )
                )
    return cases


ALL_ACTUATION_CASES: list[ActuationActionCase] = _build_actuation_cases()
SERVICES_WITH_METHODS: list[str] = list(dict.fromkeys(case.service_name for case in ALL_ACTUATION_CASES))


FLUTTER_EDITOR_FOCUSED_JS = "() => ['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)"
FLUTTER_EDITOR_VALUE_JS = "(expected) => document.activeElement?.value === expected"


def _prepare_click(page: Page, case: ActuationActionCase) -> Locator:
    if case.control == "text":
        text_box = method_input(page, case.service_name, case.method_name)
        text_box.scroll_into_view_if_needed(timeout=10_000)
        # Flutter web ignores a DOM value set by fill(); it only sees real key events.
        # Keys typed before Flutter has created its editing <input> are lost, so wait for it first.
        text_box.click()
        page.wait_for_function(FLUTTER_EDITOR_FOCUSED_JS, timeout=10_000)
        page.keyboard.type(case.sim_arg)
        page.wait_for_function(FLUTTER_EDITOR_VALUE_JS, arg=case.sim_arg, timeout=10_000)
    button = service_action_button(page, case.service_name, case.method_name, case.button_semantic_suffix)
    button.scroll_into_view_if_needed(timeout=10_000)
    expect(button).to_be_visible(timeout=10_000)
    return button


def _click_and_verify_actuation(
    e2e_stack: FullE2EStack,
    page: Page,
    case: ActuationActionCase,
) -> None:
    button = _prepare_click(page, case)
    offset = e2e_stack.sim_log_offset()

    expected_path = case.expected_http_path
    with page.expect_response(
        lambda r: r.url.endswith(expected_path) and r.request.method == "POST",
        timeout=15_000,
    ) as resp_info:
        button.click()
        if case.confirm:
            confirm_dialog_button(page, CONFIRM_SEND_LABEL).click()

    resp = resp_info.value
    assert resp.status == 200, f"{case.test_id}: expected HTTP 200 for POST {expected_path}, got {resp.status}"
    assert resp.request.post_data_json == case.expected_request_body, (
        f"{case.test_id}: expected POST JSON {case.expected_request_body!r}, got {resp.request.post_data_json!r}"
    )
    assert resp.json() == {"result": True}, f"{case.test_id}: expected JSON response {{'result': True}}, got {resp.json()!r}"

    e2e_stack.assert_exact_sim_rpc(
        sim_service=case.service_name,
        sim_method=case.method_name,
        sim_arg=case.sim_arg,
        start_offset=offset,
        timeout=8.0,
    )

    expect_method_result(page, case.service_name, case.method_name, "true", timeout=15_000)


@pytest.mark.parametrize("service_name", SERVICES_WITH_METHODS)
def test_every_control_of_a_service_reaches_the_ecu_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
    service_name: str,
) -> None:
    """Click every button the manifest gives this service (confirming where required); verify HTTP + simulator + UI."""
    login_as_admin(page, e2e_stack.base_url)
    for case in ALL_ACTUATION_CASES:
        if case.service_name == service_name:
            _click_and_verify_actuation(e2e_stack, page, case)


def test_cancelling_the_confirm_dialog_sends_nothing_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Cancel on a confirm dialog sends no HTTP request and no SOME/IP call."""
    case = next(case for case in ALL_ACTUATION_CASES if case.confirm)
    login_as_admin(page, e2e_stack.base_url)
    button = _prepare_click(page, case)
    posts: list[Request] = []
    page.on("request", lambda request: posts.append(request) if request.method == "POST" else None)
    offset = e2e_stack.sim_log_offset()

    button.click()
    confirm_dialog_button(page, CONFIRM_CANCEL_LABEL).click()
    page.wait_for_timeout(NO_REQUEST_WAIT_MS)

    assert [request.url for request in posts] == []
    e2e_stack.assert_no_sim_rpcs(start_offset=offset)


def test_should_find_every_confirmed_command_when_building_the_cases() -> None:
    # given
    expected = CONFIRMED_COMMANDS

    # when
    confirmed = {(case.service_name, case.method_name, case.button_semantic_suffix) for case in ALL_ACTUATION_CASES if case.confirm}

    # then
    assert confirmed == expected
