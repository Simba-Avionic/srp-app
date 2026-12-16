"""Full-stack Playwright E2E actuation tests verifying real UI clicks -> SOME/IP RPCs.

Every case comes from the manifest: one per option of a ``buttons`` method, one SEND for
``send``, ``text`` and ``form`` methods. The commands in ``CONFIRMED_COMMANDS`` go through the confirm dialog.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, Request, expect

from codegen.definitions import split_field_type
from tests import manifest_helpers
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
    type_into_text_box,
)

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]

TEXT_CONTROL_SAMPLE = "1"
# The UI shows this many leading values of an array (desktop/lib/utils/format_utils.dart shownArrayValues).
SHOWN_ARRAY_VALUES = 8
CONFIRM_DIALOG_TITLE = "Confirm command"
RPC_CALL_LINE = re.compile(r"^.*\bcalled from\b.*$", re.MULTILINE)
NO_REQUEST_WAIT_MS = 1_000
# Starts every frame main.dart.js asks for this late, as on a loaded CI runner, so Flutter takes a focused text box
# over late. Playwright's own waits are not slowed down.
LATE_FLUTTER_FRAME_MS = 100
LATE_FLUTTER_FRAMES_JS = f"""
(() => {{
  const requestFrame = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (callback) => {{
    if (!new Error().stack.includes('main.dart.js')) return requestFrame(callback);
    setTimeout(() => requestFrame(callback), {LATE_FLUTTER_FRAME_MS});
    return 0;
  }};
}})();
"""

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
    form_body: dict[str, Any] | None = None
    form_texts: tuple[tuple[str, str], ...] = ()
    expected_result: Any = True

    @property
    def expected_http_path(self) -> str:
        return f"/{self.service_slug}/{self.method_slug}"

    @property
    def expected_request_body(self) -> dict[str, Any]:
        if self.control == "send":
            return {}
        if self.form_body is not None:
            return {self.method_slug: self.form_body}
        return {self.method_slug: self.sim_arg}

    @property
    def expected_result_text(self) -> str:
        return _shown_value(self.expected_result, self.result_fields)

    @property
    def result_fields(self) -> list[str] | None:
        method = next(method for method in manifest_helpers.service(self.service_name).methods if method.name == self.method_name)
        fields = manifest_helpers.manifest().structs.get(method.out_type)
        return None if fields is None else [name for name, _ in fields]

    @property
    def test_id(self) -> str:
        return f"{self.service_name}.{self.method_name}-{self.button_semantic_suffix}"

    @property
    def expected_confirm_body(self) -> str:
        if self.control == "send":
            return f"Send {self.service_name} {self.method_name}?"
        if self.control == "buttons":
            return f"Send {self.button_semantic_suffix} ({self.sim_arg}) to {self.service_name} {self.method_name}?"
        if self.form_body is not None:
            shown = _shown_value(list(self.form_body.values()), list(self.form_body))
            return f"Send {{{shown}}} to {self.service_name} {self.method_name}?"
        return f"Send {self.sim_arg} to {self.service_name} {self.method_name}?"


def _shown_value(value: Any, fields: list[str] | None) -> str:
    """How the UI shows a value: a struct as ``name: value`` pairs with long arrays shortened."""
    if fields is None:
        return _shown_member(value)
    return ", ".join(f"{name}: {_shown_member(member)}" for name, member in zip(fields, value, strict=True))


def _shown_member(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if not isinstance(value, list):
        return str(value)
    shown = ", ".join(_shown_member(item) for item in value[:SHOWN_ARRAY_VALUES])
    return f"[{shown}, … ({len(value)} values)]" if len(value) > SHOWN_ARRAY_VALUES else f"[{shown}]"


def _form_texts(struct_name: str) -> tuple[tuple[str, str], ...]:
    """What is typed into each member: 1, or for an array other than a uint8 byte buffer, 1 for every value."""
    texts = []
    for name, field_type in manifest_helpers.manifest().structs[struct_name]:
        element, length = split_field_type(field_type)
        typed_once = length is None or element == manifest_helpers.BYTE_ARRAY_ELEMENT
        texts.append((name, TEXT_CONTROL_SAMPLE if typed_once else ", ".join([TEXT_CONTROL_SAMPLE] * length)))
    return tuple(texts)


def _build_actuation_cases() -> list[ActuationActionCase]:
    cases: list[ActuationActionCase] = []
    for service in UI_SERVICES:
        for method in service.methods:
            form_body: dict[str, Any] | None = None
            form_texts: tuple[tuple[str, str], ...] = ()
            if method.control == "buttons":
                choices = [(option.label, str(option.value)) for option in method.options]
            elif method.control == "text":
                choices = [(SEND_SUFFIX, TEXT_CONTROL_SAMPLE)]
            elif method.control == "form":
                form_body, form_log = manifest_helpers.form_sample(method.in_type)
                form_texts = _form_texts(method.in_type)
                choices = [(SEND_SUFFIX, form_log)]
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
                        form_body=form_body,
                        form_texts=form_texts,
                        expected_result=manifest_helpers.simulator_reply(method.out_type),
                    )
                )
    return cases


ALL_ACTUATION_CASES: list[ActuationActionCase] = _build_actuation_cases()
SERVICES_WITH_METHODS: list[str] = list(dict.fromkeys(case.service_name for case in ALL_ACTUATION_CASES))


def _type_into(page: Page, text_box: Locator, text: str) -> None:
    text_box.scroll_into_view_if_needed(timeout=10_000)
    type_into_text_box(page, text_box, text)


def _prepare_click(page: Page, case: ActuationActionCase) -> Locator:
    if case.control == "text":
        _type_into(page, method_input(page, case.service_name, case.method_name), case.sim_arg)
    for member, text in case.form_texts:
        _type_into(page, method_input(page, case.service_name, case.method_name, member), text)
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
    if case.confirm:
        premature_posts: list[Request] = []

        def _record_post(request: Request) -> None:
            if request.method == "POST":
                premature_posts.append(request)

        page.on("request", _record_post)
        try:
            button.click()
            expect(page.get_by_text(CONFIRM_DIALOG_TITLE, exact=True)).to_be_visible(timeout=10_000)
            expect(page.get_by_text(case.expected_confirm_body, exact=True)).to_be_visible(timeout=10_000)
            assert [req.url for req in premature_posts] == [], (
                f"{case.test_id}: confirmed command sent premature POST(s) before SEND: {[req.url for req in premature_posts]}"
            )
            e2e_stack.assert_no_sim_rpcs(start_offset=offset)
        finally:
            page.remove_listener("request", _record_post)

        with page.expect_response(
            lambda r: r.url.endswith(expected_path) and r.request.method == "POST",
            timeout=15_000,
        ) as resp_info:
            confirm_dialog_button(page, CONFIRM_SEND_LABEL).click()
    else:
        with page.expect_response(
            lambda r: r.url.endswith(expected_path) and r.request.method == "POST",
            timeout=15_000,
        ) as resp_info:
            button.click()
        expect(page.get_by_text(CONFIRM_DIALOG_TITLE, exact=True)).to_have_count(0)

    resp = resp_info.value
    assert resp.status == 200, f"{case.test_id}: expected HTTP 200 for POST {expected_path}, got {resp.status}"
    assert resp.request.post_data_json == case.expected_request_body, (
        f"{case.test_id}: expected POST JSON {case.expected_request_body!r}, got {resp.request.post_data_json!r}"
    )
    assert resp.json() == {"result": case.expected_result}, (
        f"{case.test_id}: expected JSON response {{'result': {case.expected_result!r}}}, got {resp.json()!r}"
    )

    e2e_stack.assert_exact_sim_rpc(
        sim_service=case.service_name,
        sim_method=case.method_name,
        sim_arg=case.sim_arg,
        start_offset=offset,
        timeout=8.0,
    )

    expect_method_result(page, case.service_name, case.method_name, case.expected_result_text, timeout=15_000)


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


@pytest.mark.parametrize(
    "service_name, method_name, suffix, expected_message",
    [
        pytest.param("EngineService", "SetMode", "ARM", "Send ARM (2) to EngineService SetMode?", id="buttons"),
        pytest.param("MainService", "setMode", SEND_SUFFIX, f"Send {TEXT_CONTROL_SAMPLE} to MainService setMode?", id="text"),
        pytest.param("PrimerService", "StartPrime", SEND_SUFFIX, "Send PrimerService StartPrime?", id="send"),
    ],
)
def test_should_name_the_command_and_send_nothing_when_the_confirm_dialog_is_cancelled_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
    service_name: str,
    method_name: str,
    suffix: str,
    expected_message: str,
) -> None:
    # given
    case = next(
        case
        for case in ALL_ACTUATION_CASES
        if (case.service_name, case.method_name, case.button_semantic_suffix) == (service_name, method_name, suffix)
    )
    login_as_admin(page, e2e_stack.base_url)
    button = _prepare_click(page, case)
    posts: list[Request] = []
    page.on("request", lambda request: posts.append(request) if request.method == "POST" else None)
    offset = e2e_stack.sim_log_offset()
    dialog_title = page.get_by_text(CONFIRM_DIALOG_TITLE, exact=True)
    expected = {"dialog message": 1, "dialog closed": 0, "posts": [], "ecu calls": []}

    # when
    button.click()
    dialog_title.wait_for(state="visible", timeout=10_000)
    dialog_message = page.get_by_text(expected_message, exact=True).count()
    confirm_dialog_button(page, CONFIRM_CANCEL_LABEL).click()
    dialog_title.wait_for(state="detached", timeout=10_000)
    page.wait_for_timeout(NO_REQUEST_WAIT_MS)
    observed = {
        "dialog message": dialog_message,
        "dialog closed": dialog_title.count(),
        "posts": [request.url for request in posts],
        "ecu calls": RPC_CALL_LINE.findall(e2e_stack.read_sim_logs(start_offset=offset)),
    }

    # then
    assert observed == expected


def test_should_name_the_typed_text_in_the_confirm_dialog_when_flutter_takes_over_the_text_box_late_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    # given
    case = next(case for case in ALL_ACTUATION_CASES if case.control == "text" and case.confirm)
    page.add_init_script(LATE_FLUTTER_FRAMES_JS)
    login_as_admin(page, e2e_stack.base_url)
    dialog_messages = page.get_by_text(re.compile(rf"^Send .* {case.service_name} {case.method_name}\?$"))
    expected = [case.expected_confirm_body]

    # when
    _prepare_click(page, case).click()
    page.get_by_text(CONFIRM_DIALOG_TITLE, exact=True).wait_for(state="visible", timeout=10_000)
    shown = dialog_messages.all_inner_texts()
    confirm_dialog_button(page, CONFIRM_CANCEL_LABEL).click()

    # then
    assert shown == expected


def test_should_find_every_confirmed_command_when_building_the_cases() -> None:
    # given
    expected = CONFIRMED_COMMANDS

    # when
    confirmed = {(case.service_name, case.method_name, case.button_semantic_suffix) for case in ALL_ACTUATION_CASES if case.confirm}

    # then
    assert confirmed == expected
