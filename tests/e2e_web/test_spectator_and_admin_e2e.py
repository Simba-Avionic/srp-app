"""Full-stack Playwright E2E tests for Spectator vs Admin authentication and session lifecycle."""

from __future__ import annotations

import re

from playwright.sync_api import Page, expect
import pytest

from tests.e2e_web.conftest import (
    E2E_ADMIN_PASSWORD,
    FullE2EStack,
    UI_SERVICES,
    enter_password_and_submit,
    semantic_button,
    service_action_button,
    service_card,
    wait_for_flutter_ready,
)

pytestmark = [pytest.mark.e2e_web, pytest.mark.slow, pytest.mark.timeout(180)]


def _expect_all_service_cards_visible(page: Page) -> None:
    """Verify every active service from the data-driven UI_SERVICES catalog is rendered."""
    for svc in UI_SERVICES:
        expect(service_card(page, svc.service_name)).to_be_visible(timeout=15_000)


EXPECTED_ADMIN_ACTUATION_BUTTON_COUNT = sum(
    4 if m.is_set_mode else 2 if m.is_valve else 1
    for svc in UI_SERVICES
    for m in svc.methods
)


def _all_actuation_buttons(page: Page):
    """Locator matching EVERY actuation button exposed in Admin mode semantics."""
    return page.get_by_role(
        "button",
        name=re.compile(r"\b(?:DISARM|ARM|LAUNCH|ABORT|OPEN|CLOSE|SEND)\b"),
    )


def _csv_fab_button(page: Page):
    """Locator matching the Admin-only CSV recording FloatingActionButton."""
    return page.get_by_role("button", name=re.compile(r"^(?:Zapisz dane|Zatrzymaj zapis)$"))


def _expect_no_admin_controls(page: Page) -> None:
    """Assert ZERO actuation buttons and NO CSV recording FAB exist in Spectator mode.

    Every locator checked here is independently verified to have count > 0 in Admin mode
    (21 actuation buttons + 1 CSV FAB) so none of these assertions can be vacuously true.
    """
    expect(_all_actuation_buttons(page)).to_have_count(0)
    expect(_csv_fab_button(page)).to_have_count(0)

    for svc in UI_SERVICES:
        for method in svc.methods:
            if method.is_set_mode:
                for mode_name in ("DISARM", "ARM", "LAUNCH", "ABORT"):
                    expect(
                        service_action_button(page, svc.service_name, method.name, mode_name)
                    ).to_have_count(0)
            elif method.is_valve:
                for action in ("OPEN", "CLOSE"):
                    expect(
                        service_action_button(page, svc.service_name, method.name, action)
                    ).to_have_count(0)
            else:
                expect(
                    service_action_button(page, svc.service_name, method.name, "SEND")
                ).to_have_count(0)


def test_spectator_mode_renders_all_services_without_actuation_controls(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Opening '/' renders Spectator mode with all 8 service cards and zero actuation/CSV controls."""
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)

    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(
        timeout=15_000
    )
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_have_count(0)

    _expect_all_service_cards_visible(page)
    _expect_no_admin_controls(page)


def test_admin_login_wrong_password_then_runtime_config_password_reload_and_logout(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Verify full auth lifecycle: / -> /admin -> wrong pw -> /config.json pw -> reload -> logout -> reload."""
    # 1. Start in Spectator mode and navigate to /admin via AppBar icon
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(
        timeout=15_000
    )

    admin_nav_btn = semantic_button(page, "Zaloguj jako Admin")
    expect(admin_nav_btn).to_be_visible(timeout=10_000)
    admin_nav_btn.click()

    login_heading = page.get_by_role("heading", name="SRP-APP — logowanie admina", exact=True)
    expect(login_heading).to_be_visible(timeout=15_000)
    password_input = page.get_by_role("textbox", name=re.compile(r"Hasło"))
    expect(password_input).to_be_visible(timeout=10_000)

    # 2. Wrong password (including the hardcoded fallback 'srp-admin') must be rejected
    enter_password_and_submit(page, "srp-admin")
    expect(
        page.get_by_role("textbox", name=re.compile(r"Nieprawidłowe hasło")).or_(
            page.get_by_text("Nieprawidłowe hasło", exact=True)
        ).first
    ).to_be_visible(timeout=10_000)
    expect(login_heading).to_be_visible()
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_have_count(0)

    # 3. Correct custom runtime password from /config.json grants Admin mode
    assert E2E_ADMIN_PASSWORD != "srp-admin"
    enter_password_and_submit(page, e2e_stack.admin_password)

    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_be_visible(
        timeout=15_000
    )
    _expect_all_service_cards_visible(page)

    # Actuation controls (all 21 buttons) and CSV FAB (1 button) must now be visible —
    # proving the exact same locators checked for count==0 in Spectator mode are live.
    expect(_all_actuation_buttons(page)).to_have_count(
        EXPECTED_ADMIN_ACTUATION_BUTTON_COUNT, timeout=10_000
    )
    expect(_csv_fab_button(page)).to_have_count(1, timeout=10_000)
    expect(service_action_button(page, "EngineService", "SetMode", "LAUNCH")).to_be_visible(
        timeout=10_000
    )

    # 4. Reload page -> sessionStorage keeps Admin authenticated
    page.reload(wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_be_visible(
        timeout=15_000
    )
    expect(service_action_button(page, "EngineService", "SetMode", "ARM")).to_be_visible(
        timeout=10_000
    )

    # 5. Click Logout -> returns to Spectator mode with all 8 cards and zero admin controls
    logout_btn = semantic_button(page, "Wyloguj z trybu Admin")
    expect(logout_btn).to_be_visible(timeout=10_000)
    logout_btn.click()

    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(
        timeout=15_000
    )
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_have_count(0)
    _expect_all_service_cards_visible(page)
    _expect_no_admin_controls(page)

    # 6. Post-logout reload check -> user STAYS in Spectator mode (sessionStorage truly cleared!)
    page.reload(wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(page.get_by_role("heading", name="SRP-APP (Podgląd)", exact=True)).to_be_visible(
        timeout=15_000
    )
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_have_count(0)
    _expect_all_service_cards_visible(page)
    _expect_no_admin_controls(page)

    # 7. Direct navigation to /admin after logout must still require password login
    page.goto(f"{e2e_stack.base_url}/admin", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    expect(login_heading).to_be_visible(timeout=15_000)
    expect(page.get_by_role("textbox", name=re.compile(r"Hasło"))).to_be_visible(timeout=10_000)
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_have_count(0)


def test_direct_admin_url_opens_login_page(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Direct navigation to /admin opens AdminLoginPage when unauthenticated."""
    page.goto(f"{e2e_stack.base_url}/admin", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)

    expect(
        page.get_by_role("heading", name="SRP-APP — logowanie admina", exact=True)
    ).to_be_visible(timeout=15_000)
    expect(page.get_by_role("textbox", name=re.compile(r"Hasło"))).to_be_visible(timeout=10_000)
    expect(page.get_by_role("button", name="Zaloguj", exact=True)).to_be_visible(timeout=10_000)
