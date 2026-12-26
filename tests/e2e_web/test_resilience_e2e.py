"""Full-stack Playwright E2E resilience tests: zero errors, strict WS cleanup, API error UX."""

from __future__ import annotations

import re
import time

import pytest
from playwright.sync_api import Page, Route, WebSocket, expect

from tests.e2e_web.conftest import (
    E2E_SAMPLES,
    UI_SERVICES,
    FullE2EStack,
    PageErrorTracker,
    enter_password_and_submit,
    expect_event_shows_a_value,
    expect_event_value,
    expect_method_result,
    login_as_admin,
    observed_text,
    pinned_display,
    semantic_button,
    service_action_button,
    wait_for_flutter_ready,
)
from tests.manifest_helpers import first_of_each

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]

TOTAL_UI_EVENTS = sum(len(svc.events) for svc in UI_SERVICES)


# The first event of each of the first two services: live telemetry is flowing on more than one namespace.
TELEMETRY_PROBES = first_of_each(E2E_SAMPLES, key=lambda sample: sample.service.name)[:2]


def _expect_telemetry(page: Page, *, timeout: int = 15_000) -> None:
    """The probe events show their exact pinned text, or any value when the definition no longer has the pin."""
    for sample in TELEMETRY_PROBES:
        display_value = pinned_display(sample.service.name, sample.event.name)
        if display_value is None:
            expect_event_shows_a_value(page, sample.service.name, sample.event.name, timeout=timeout)
        else:
            expect_event_value(page, sample.service.name, sample.event.name, display_value, timeout=timeout)


def test_should_open_without_asking_another_host_when_there_is_no_internet(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    # given
    other_hosts: list[str] = []

    def _block_other_hosts(route: Route) -> None:
        if route.request.url.startswith(e2e_stack.base_url):
            route.continue_()
        else:
            other_hosts.append(route.request.url)
            route.abort("internetdisconnected")

    page.route(re.compile(r"^https?://"), _block_other_hosts)
    heading = page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)
    expected = {"opened": True, "requests to other hosts": []}

    # when
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    shown = observed_text(heading, bool)
    observed = {"opened": shown is not None, "requests to other hosts": other_hosts}

    # then
    assert observed == expected


def test_zero_console_or_page_errors_across_full_navigation_lifecycle(
    e2e_stack: FullE2EStack,
    page: Page,
    page_errors: PageErrorTracker,
) -> None:
    """Walk '/' -> '/admin' -> login -> reload -> logout -> '/' with zero console/page errors."""
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(timeout=15_000)

    # Navigate to /admin via AppBar icon
    semantic_button(page, "Zaloguj jako Admin").click()
    expect(page.get_by_role("heading", name="SRP-APP — logowanie admina", exact=True)).to_be_visible(timeout=15_000)

    # Authenticate
    enter_password_and_submit(page, e2e_stack.admin_password)
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_be_visible(timeout=15_000)

    # Reload while authenticated
    page.reload(wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_be_visible(timeout=15_000)

    # Logout back to Spectator '/'
    semantic_button(page, "Wyloguj z trybu Admin").click()
    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(timeout=15_000)

    # Navigate explicitly to '/'
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(timeout=15_000)

    page_errors.assert_clean()


def _wait_for_sockets_to_settle(
    page: Page,
    open_sockets: set[WebSocket],
    *,
    expected_count: int | None = None,
    stable_ms: int = 450,
    timeout_s: float = 10.0,
    context_label: str = "",
) -> None:
    """Wait until ``open_sockets`` stabilizes (and optionally matches ``expected_count``).

    Raises ``AssertionError`` on timeout rather than silently returning an unstable state.
    """
    deadline = time.monotonic() + timeout_s
    last_snapshot = frozenset(open_sockets)
    stable_since = time.monotonic()
    while time.monotonic() < deadline:
        page.wait_for_timeout(100)
        current = frozenset(open_sockets)
        count_ok = expected_count is None or len(current) == expected_count
        if current == last_snapshot and count_ok:
            if (time.monotonic() - stable_since) * 1000 >= stable_ms:
                return
        else:
            last_snapshot = current
            stable_since = time.monotonic()

    raise AssertionError(
        f"Timed out after {timeout_s:.1f}s waiting for WebSockets to settle"
        f"{f' ({context_label})' if context_label else ''}: "
        f"open={len(open_sockets)}, expected={expected_count}"
    )


def test_websocket_connections_close_cleanly_across_login_logout_cycles(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Strictly verify ZERO WebSocket leaks across canceled login and 3 full login/logout cycles.

    Because ``AppShell`` and ``AdminLoginPage`` use ``pushNamedAndRemoveUntil(..., (_) => false)``,
    every transition MUST close all ``TOTAL_UI_EVENTS`` WebSockets of the previous ``AppShell`` cleanly:
    - On ``AdminLoginPage``: 0 open WebSockets (all Spectator sockets closed).
    - On ``AppShell`` (Spectator or Admin): exactly ``TOTAL_UI_EVENTS`` open WebSockets (bounded to a single
      active ``AppShell``, <= ``TOTAL_UI_EVENTS``, zero unbounded growth across repeated cycles).
    """
    open_sockets: set[WebSocket] = set()
    total_opened = 0
    total_closed = 0

    def _on_websocket(ws: WebSocket) -> None:
        nonlocal total_opened
        if "/socket.io/" not in ws.url:
            return
        total_opened += 1
        open_sockets.add(ws)

        def _on_close(_closed_ws: WebSocket) -> None:
            nonlocal total_closed
            open_sockets.discard(ws)
            total_closed += 1

        ws.on("close", _on_close)

    page.on("websocket", _on_websocket)

    # 1. Initial load in Spectator mode -> exactly TOTAL_UI_EVENTS open WebSockets
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    _expect_telemetry(page, timeout=20_000)
    _wait_for_sockets_to_settle(
        page,
        open_sockets,
        expected_count=TOTAL_UI_EVENTS,
        context_label="initial Spectator load",
    )
    assert len(open_sockets) == TOTAL_UI_EVENTS

    # 2. Canceled login path: Spectator -> /admin (0 sockets) -> Wróć do podglądu (TOTAL_UI_EVENTS sockets)
    closed_before_cancel_nav = total_closed
    semantic_button(page, "Zaloguj jako Admin").click()
    expect(page.get_by_role("heading", name="SRP-APP — logowanie admina", exact=True)).to_be_visible(timeout=15_000)
    _wait_for_sockets_to_settle(
        page,
        open_sockets,
        expected_count=0,
        context_label="AdminLoginPage before cancel",
    )
    assert len(open_sockets) == 0
    assert (total_closed - closed_before_cancel_nav) >= TOTAL_UI_EVENTS

    # Return to Spectator via card cancel button (AdminLoginPage renders AppBar back + card cancel)
    back_buttons = page.get_by_role("button", name="Wróć do podglądu", exact=True)
    expect(back_buttons).to_have_count(2, timeout=10_000)
    back_buttons.nth(1).click()
    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(timeout=15_000)
    _expect_telemetry(page)
    _wait_for_sockets_to_settle(
        page,
        open_sockets,
        expected_count=TOTAL_UI_EVENTS,
        context_label="Spectator after canceled login",
    )
    assert len(open_sockets) == TOTAL_UI_EVENTS

    # 3. Perform 3 full Spectator -> /admin -> Login -> Admin -> Logout -> Spectator cycles
    for cycle in range(1, 4):
        # 3a. Spectator -> /admin login page: ALL Spectator sockets MUST close -> 0 open
        closed_before_to_login = total_closed
        semantic_button(page, "Zaloguj jako Admin").click()
        expect(page.get_by_role("heading", name="SRP-APP — logowanie admina", exact=True)).to_be_visible(timeout=15_000)
        _wait_for_sockets_to_settle(
            page,
            open_sockets,
            expected_count=0,
            context_label=f"cycle {cycle} AdminLoginPage",
        )
        closed_on_to_login = total_closed - closed_before_to_login
        assert len(open_sockets) == 0, f"Cycle {cycle}: leaked {len(open_sockets)} open WebSocket(s) on AdminLoginPage"
        assert closed_on_to_login >= TOTAL_UI_EVENTS, (
            f"Cycle {cycle}: expected all {TOTAL_UI_EVENTS} Spectator WebSockets to close on navigating to /admin, got {closed_on_to_login}"
        )

        # 3b. Login -> Admin AppShell: bounded to single active AppShell (== TOTAL_UI_EVENTS)
        enter_password_and_submit(page, e2e_stack.admin_password)
        expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_be_visible(timeout=15_000)
        _expect_telemetry(page)
        _wait_for_sockets_to_settle(
            page,
            open_sockets,
            expected_count=TOTAL_UI_EVENTS,
            context_label=f"cycle {cycle} Admin AppShell",
        )
        assert len(open_sockets) == TOTAL_UI_EVENTS, (
            f"Cycle {cycle}: expected {TOTAL_UI_EVENTS} open WebSockets in Admin mode, got {len(open_sockets)}"
        )

        # 3c. Admin -> Logout -> Spectator: ALL Admin sockets close, new Spectator has TOTAL_UI_EVENTS
        closed_before_logout = total_closed
        semantic_button(page, "Wyloguj z trybu Admin").click()
        expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(timeout=15_000)
        _expect_telemetry(page)

        deadline = time.monotonic() + 10.0
        while (total_closed - closed_before_logout) < TOTAL_UI_EVENTS and time.monotonic() < deadline:
            page.wait_for_timeout(100)

        _wait_for_sockets_to_settle(
            page,
            open_sockets,
            expected_count=TOTAL_UI_EVENTS,
            context_label=f"cycle {cycle} Spectator after Logout",
        )
        closed_on_logout = total_closed - closed_before_logout
        assert closed_on_logout >= TOTAL_UI_EVENTS, (
            f"Cycle {cycle}: expected all {TOTAL_UI_EVENTS} Admin WebSockets to close on Logout, "
            f"but only {closed_on_logout} closed "
            f"(total_opened={total_opened}, total_closed={total_closed}, open={len(open_sockets)})"
        )
        assert len(open_sockets) <= TOTAL_UI_EVENTS, (
            f"Cycle {cycle}: WebSocket leak detected after Logout: open={len(open_sockets)} > {TOTAL_UI_EVENTS}"
        )

    # Final accounting: 1 canceled login + 3 (Spectator->Login) + 3 (Admin->Logout) = 7 full closes
    assert len(open_sockets) == TOTAL_UI_EVENTS
    assert total_opened - total_closed == TOTAL_UI_EVENTS
    assert total_closed >= 7 * TOTAL_UI_EVENTS, (
        f"Expected at least {7 * TOTAL_UI_EVENTS} closed WebSockets across cancel + 3 cycles, "
        f"got {total_closed} (total_opened={total_opened})"
    )


def test_api_500_failure_shows_error_and_recovers_without_crash(
    e2e_stack: FullE2EStack,
    page: Page,
    page_errors: PageErrorTracker,
) -> None:
    """Inject HTTP 500 on /engineservice/setmode, verify 'Error' + zero sim RPCs, then recover."""
    # Chromium logs "Failed to load resource: the server responded with a status of 500 (...)"
    # for the intentionally injected 500 response; permit ONLY that exact network message.
    page_errors.allow_console_pattern(r"status of 500")

    login_as_admin(page, e2e_stack.base_url)

    def _fail_with_500(route: Route) -> None:
        route.fulfill(
            status=500,
            content_type="application/json",
            body='{"detail":"Simulated backend 500 failure"}',
        )

    page.route("**/engineservice/setmode", _fail_with_500)

    abort_btn = service_action_button(page, "EngineService", "SetMode", "ABORT")
    abort_btn.scroll_into_view_if_needed(timeout=10_000)
    expect(abort_btn).to_be_visible(timeout=10_000)

    offset_before_500 = e2e_stack.sim_log_offset()
    with page.expect_response(
        lambda r: r.url.endswith("/engineservice/setmode") and r.request.method == "POST",
        timeout=15_000,
    ) as failed_resp_info:
        abort_btn.click()
    assert failed_resp_info.value.status == 500

    # UI must show 'Error' gracefully without crashing, and ZERO simulator RPCs may occur
    expect_method_result(page, "EngineService", "SetMode", "Error", timeout=15_000)
    assert not page_errors.page_errors, f"Uncaught pageerror during 500 failure handling: {page_errors.page_errors}"
    e2e_stack.assert_no_sim_rpcs(start_offset=offset_before_500)

    # Remove the injected fault and verify clean recovery to HTTP 200, exact RPC, and UI 'true'
    page.unroute("**/engineservice/setmode", _fail_with_500)

    offset_before_recovery = e2e_stack.sim_log_offset()
    with page.expect_response(
        lambda r: r.url.endswith("/engineservice/setmode") and r.request.method == "POST",
        timeout=15_000,
    ) as ok_resp_info:
        abort_btn.click()
    ok_resp = ok_resp_info.value
    assert ok_resp.status == 200
    assert ok_resp.request.post_data_json == {"setmode": "64"}
    assert ok_resp.json() == {"result": True}

    e2e_stack.assert_exact_sim_rpc(
        sim_service="EngineService",
        sim_method="SetMode",
        sim_arg="64",
        start_offset=offset_before_recovery,
        timeout=8.0,
    )
    expect_method_result(page, "EngineService", "SetMode", "true", timeout=15_000)


@pytest.mark.parametrize(
    "status, body, expected",
    [
        pytest.param(
            503,
            '{"error": "EngineService (0x0206): ECU not found within 2.5s, command not sent", "sent": false}',
            "Not sent (ECU offline)",
            id="ecu-offline-503",
        ),
        pytest.param(
            503,
            (
                '{"error": "EngineService (0x0206): SOME/IP client did not start '
                'on 127.0.0.1:10323: Address already in use", "sent": false, '
                '"reason": "client_not_started"}'
            ),
            "Not sent (SOME/IP client failed to start)",
            id="client-not-started-503",
        ),
        pytest.param(
            504,
            '{"error": "Command sent, but the ECU did not confirm it", "sent": true}',
            "Sent, not confirmed",
            id="not-confirmed-504",
        ),
        pytest.param(
            502,
            '{"error": "ECU confirmed, but its reply does not match bool", "sent": true, "payload": "02"}',
            "Sent, reply unreadable",
            id="unreadable-reply-502",
        ),
        pytest.param(200, '{"result": false}', "Rejected (false)", id="false-result-200"),
    ],
)
def test_should_show_the_outcome_when_the_backend_answers(
    e2e_stack: FullE2EStack,
    page: Page,
    page_errors: PageErrorTracker,
    status: int,
    body: str,
    expected: str,
) -> None:
    # given
    page_errors.allow_console_pattern(rf"status of {status}")
    login_as_admin(page, e2e_stack.base_url)
    page.route(
        "**/engineservice/setmode",
        lambda route: route.fulfill(status=status, content_type="application/json", body=body),
    )
    abort_button = service_action_button(page, "EngineService", "SetMode", "ABORT")
    abort_button.scroll_into_view_if_needed(timeout=10_000)

    # when
    abort_button.click()

    # then
    expect_method_result(page, "EngineService", "SetMode", expected)
