"""Full-stack Playwright E2E live telemetry tests (SOME/IP -> Proxy -> Socket.IO -> Flutter Web)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page

from tests.e2e_web.conftest import (
    UI_SERVICES,
    FullE2EStack,
    event_label,
    observed_text,
    pinned_display,
    shown_event_label,
    shows_a_value,
    wait_for_flutter_ready,
)

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]


def test_should_render_every_live_event_and_no_null_when_telemetry_flows_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    # given
    events = [(service.name, event.name) for service in UI_SERVICES for event in service.events]
    pinned = {key: pinned_display(*key) for key in events}
    expected = (
        {key: True if display is None else shown_event_label(*key, display) for key, display in pinned.items()},
        (0, 0),
    )

    # when
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)
    shown = {key: _shown(page, key, display) for key, display in pinned.items()}
    nulls = (page.get_by_text(re.compile(r":\s*null\b", re.IGNORECASE)).count(), page.get_by_text("null", exact=True).count())

    # then
    assert (shown, nulls) == expected


def _shown(page: Page, key: tuple[str, str], display: str | None) -> str | bool | None:
    """A pinned event's exact text; for any other event, whether it shows a value."""
    label = event_label(page, *key)
    if display is None:
        accept = shows_a_value(*key)
        text = observed_text(label, accept)
        return text is not None and accept(text)
    wanted = shown_event_label(*key, display)
    return observed_text(label, lambda text: text == wanted)
