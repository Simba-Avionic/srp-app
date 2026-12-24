"""Full-stack Playwright E2E actuation tests verifying real UI clicks -> SOME/IP RPCs.

Every case comes from the manifest: one per option of a ``buttons`` method, one SEND for
``send``, ``text`` and ``form`` methods. A case the manifest marks ``confirm`` goes through the confirm dialog
(which commands those are is pinned once, in tests/unit/test_system_definition_contract.py).
"""

from __future__ import annotations

import re
import time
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
    login_as_admin,
    method_input,
    observed_text,
    service_action_button,
    service_card,
    type_into_text_box,
)
from tests.manifest_helpers import typed

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]

CONFIRM_DIALOG_TITLE = "Confirm command"
RPC_CALL_LINE = re.compile(r"^.*\bcalled from\b.*$", re.MULTILINE)
NO_REQUEST_WAIT_MS = 1_000
ECU_CALL_WAIT_S = 8.0
ECU_LOG_POLL_S = 0.05
# The UI shows this many leading values of an array (desktop/lib/utils/format_utils.dart shownArrayValues).
SHOWN_ARRAY_VALUES = 8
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
    in_type: str
    form_body: dict[str, Any] | None = None
    form_texts: tuple[tuple[str, str], ...] = ()

    @property
    def ecu_arg(self) -> str:
        if self.form_body is not None:
            return self.sim_arg
        return manifest_helpers.ecu_argument(self.in_type, self.sim_arg or None)

    @property
    def expected_http_path(self) -> str:
        return f"/{self.service_slug}/{self.method_slug}"

    @property
    def expected_request_body(self) -> dict[str, Any]:
        if self.form_body is not None:
            return {self.method_slug: self.form_body}
        if self.control == "send":
            return {}
        return {self.method_slug: self.sim_arg}

    @property
    def test_id(self) -> str:
        return f"{self.service_name}.{self.method_name}-{self.button_semantic_suffix}"

    @property
    def expected_confirm_body(self) -> str:
        if self.control == "send":
            return f"Send {self.service_name} {self.method_name}?"
        if self.form_body is not None:
            shown = _shown_value(list(self.form_body.values()), list(self.form_body))
            return f"Send {{{shown}}} to {self.service_name} {self.method_name}?"
        if self.control == "buttons":
            return f"Send {self.button_semantic_suffix} ({self.sim_arg}) to {self.service_name} {self.method_name}?"
        return f"Send {self.sim_arg} to {self.service_name} {self.method_name}?"


def _form_texts(struct_name: str) -> tuple[tuple[str, str], ...]:
    """What is typed into each member: 1, or for an array other than a uint8 byte buffer, 1 for every value."""
    texts = []
    for name, field_type in manifest_helpers.manifest().structs[struct_name]:
        element, length = split_field_type(field_type)
        typed_once = length is None or element == manifest_helpers.BYTE_ARRAY_ELEMENT
        sample = manifest_helpers.FORM_MEMBER_SAMPLE
        texts.append((name, sample if typed_once else ", ".join([sample] * length)))
    return tuple(texts)


def _build_actuation_cases() -> list[ActuationActionCase]:
    cases: list[ActuationActionCase] = []
    for service in UI_SERVICES:
        for method in service.methods:
            form_body: dict[str, Any] | None = None
            form_texts: tuple[tuple[str, str], ...] = ()
            if method.control == "buttons":
                choices = [(option.label, str(option.value), option.confirm) for option in method.options]
            elif method.control == "text":
                choices = [(SEND_SUFFIX, str(manifest_helpers.TEXT_CONTROL_SAMPLE), method.confirm)]
            elif method.control == "form":
                form_body, form_log = manifest_helpers.form_sample(method.in_type)
                form_texts = _form_texts(method.in_type)
                choices = [(SEND_SUFFIX, form_log, method.confirm)]
            else:
                choices = [(SEND_SUFFIX, "", method.confirm)]
            for suffix, sim_arg, confirm in choices:
                cases.append(
                    ActuationActionCase(
                        service_name=service.name,
                        service_slug=service.slug,
                        method_name=method.name,
                        method_slug=method.slug,
                        control=method.control,
                        button_semantic_suffix=suffix,
                        sim_arg=sim_arg,
                        confirm=confirm,
                        in_type=method.in_type,
                        form_body=form_body,
                        form_texts=form_texts,
                    )
                )
    return cases


ALL_ACTUATION_CASES: list[ActuationActionCase] = _build_actuation_cases()
SERVICES_WITH_METHODS: list[str] = list(dict.fromkeys(case.service_name for case in ALL_ACTUATION_CASES))


# MethodWidget shows Done for a method without a reply value, else the simulator's reply (see manifest_helpers.simulator_reply).
DONE_LABEL = "Done"


def _shown_result(reply_type: str) -> str:
    reply = manifest_helpers.simulator_reply(reply_type)
    if reply is None:
        return DONE_LABEL
    fields = manifest_helpers.manifest().structs.get(reply_type)
    return _shown_value(reply, None if fields is None else [name for name, _ in fields])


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


def _expected_click(case: ActuationActionCase) -> dict[str, Any]:
    reply_type = manifest_helpers.method(case.service_name, case.method_name).out_type
    expected: dict[str, Any] = {
        "confirm dialog": [case.expected_confirm_body] if case.confirm else [],
        "posts before send": [],
        "ecu calls before send": [],
        "status": 200,
        "request body": case.expected_request_body,
        "response": typed({"result": manifest_helpers.simulator_reply(reply_type)}),
        "ecu calls": [f"{case.service_name}.{case.method_name}({case.ecu_arg})"],
        "result shown": f"{case.service_name} {case.method_name} result: {_shown_result(reply_type)}",
    }
    return expected


def _click(e2e_stack: FullE2EStack, page: Page, case: ActuationActionCase) -> dict[str, Any]:
    """Click the control (and SEND in the confirm dialog when one opens); what reached the backend, the ECU and the page."""
    button = _prepare_click(page, case)
    offset = e2e_stack.sim_log_offset()
    expected_path = case.expected_http_path
    posts: list[str] = []

    def _record_post(request: Request) -> None:
        if request.method == "POST":
            posts.append(request.url)

    observed: dict[str, Any] = {}
    page.on("request", _record_post)
    try:
        with page.expect_response(lambda r: r.url.endswith(expected_path) and r.request.method == "POST", timeout=15_000) as response_info:
            button.click()
            dialog_title = page.get_by_text(CONFIRM_DIALOG_TITLE, exact=True)
            if case.confirm:
                dialog_title.wait_for(timeout=10_000)
                observed["confirm dialog"] = [body for body in [case.expected_confirm_body] if page.get_by_text(body, exact=True).count()]
                observed["posts before send"] = list(posts)
                observed["ecu calls before send"] = manifest_helpers.ecu_calls(e2e_stack.read_sim_logs(start_offset=offset))
                confirm_dialog_button(page, CONFIRM_SEND_LABEL).click()
            else:
                observed["confirm dialog"] = [CONFIRM_DIALOG_TITLE] * dialog_title.count()
                observed["posts before send"] = []
                observed["ecu calls before send"] = []
    finally:
        page.remove_listener("request", _record_post)
    response = response_info.value
    wanted_call = f"{case.service_name}.{case.method_name}({case.ecu_arg})"
    observed["status"] = response.status
    observed["request body"] = response.request.post_data_json
    observed["response"] = typed(response.json())
    observed["ecu calls"] = _ecu_calls_once_logged(e2e_stack, offset, wanted_call)
    reply_type = manifest_helpers.method(case.service_name, case.method_name).out_type
    wanted_result = f"{case.service_name} {case.method_name} result: {_shown_result(reply_type)}"
    result_label = service_card(page, case.service_name).get_by_text(
        re.compile(rf"^{re.escape(case.service_name)} {re.escape(case.method_name)} result: ")
    )
    observed["result shown"] = observed_text(result_label, lambda text: text == wanted_result, timeout=15_000)
    return observed


def _ecu_calls_once_logged(e2e_stack: FullE2EStack, offset: int, wanted_call: str) -> list[str]:
    deadline = time.monotonic() + ECU_CALL_WAIT_S
    while True:
        calls = manifest_helpers.ecu_calls(e2e_stack.read_sim_logs(start_offset=offset))
        if wanted_call in calls or time.monotonic() > deadline:
            return calls
        time.sleep(ECU_LOG_POLL_S)


@pytest.mark.parametrize("service_name", SERVICES_WITH_METHODS)
def test_should_send_exactly_the_clicked_command_and_show_its_reply_when_every_control_of_a_service_is_clicked_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
    service_name: str,
) -> None:
    # given
    cases = [case for case in ALL_ACTUATION_CASES if case.service_name == service_name]
    login_as_admin(page, e2e_stack.base_url)
    expected = {case.test_id: _expected_click(case) for case in cases}

    # when
    observed = {case.test_id: _click(e2e_stack, page, case) for case in cases}

    # then
    assert observed == expected


@pytest.mark.parametrize(
    "service_name, method_name, suffix, expected_message",
    [
        pytest.param("EngineService", "SetMode", "ARM", "Send ARM (2) to EngineService SetMode?", id="buttons"),
        pytest.param(
            "MainService", "setMode", SEND_SUFFIX, f"Send {manifest_helpers.TEXT_CONTROL_SAMPLE} to MainService setMode?", id="text"
        ),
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
    case = manifest_helpers.required(
        [case for case in ALL_ACTUATION_CASES if case.control == "text" and case.confirm], "text command with confirm"
    )[0]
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
