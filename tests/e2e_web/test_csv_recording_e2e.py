"""Full-stack Playwright E2E tests for CSV recording, stop confirmation, preview, and download."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
import re
import time
from typing import Iterator

import httpx
from playwright.sync_api import Page, expect
import pytest

from tests.e2e_web.conftest import (
    FullE2EStack,
    expect_event_value,
    login_as_admin,
    semantic_button,
)

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.csv,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]


@pytest.fixture(autouse=True)
def _clean_csv_around_test(e2e_stack: FullE2EStack) -> Iterator[None]:
    """Ensure every CSV E2E test starts and ends with clean backend CSV state."""
    e2e_stack.reset_csv_state()
    try:
        yield
    finally:
        e2e_stack.reset_csv_state()


def _wait_for_csv_rows(
    page: Page,
    backend_url: str,
    *,
    min_rows: int = 5,
    timeout_s: float = 10.0,
) -> dict[str, object]:
    """Poll GET /save/status (pumping Playwright events) until ``min_rows`` are recorded."""
    deadline = time.monotonic() + timeout_s
    last_status: dict[str, object] = {}
    with httpx.Client(base_url=backend_url, timeout=10.0) as client:
        while time.monotonic() < deadline:
            resp = client.get("/save/status")
            resp.raise_for_status()
            last_status = resp.json()
            if (
                last_status.get("collecting") is True
                and int(last_status.get("row_count", 0)) >= min_rows
            ):
                return last_status
            page.wait_for_timeout(100)
    raise AssertionError(
        f"Timed out after {timeout_s:.1f}s waiting for CSV recorder to write >= {min_rows} rows; "
        f"last /save/status={last_status}"
    )


def test_csv_recording_cancel_stop_preview_and_download_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
    tmp_path: Path,
) -> None:
    """Full CSV lifecycle in Chromium: start -> cancel stop -> confirm stop -> preview -> download."""
    login_as_admin(page, e2e_stack.base_url)

    # Wait until live telemetry from srp-simulations is flowing before recording CSV
    expect_event_value(page, "EnvApp", "newTempEvent_1", "23.50", timeout=20_000)
    expect_event_value(page, "EnvApp", "newOxidizerPressEvent", "45.25", timeout=15_000)
    expect_event_value(page, "SecEnvApp", "newEthanolPressEvent", "32.15", timeout=15_000)

    # 1. Start CSV recording via FAB
    start_fab = semantic_button(page, "Zapisz dane")
    expect(start_fab).to_be_visible(timeout=10_000)
    with page.expect_response(
        lambda r: r.url.endswith("/save/start") and r.request.method == "POST",
        timeout=15_000,
    ) as start_resp:
        start_fab.click()
    assert start_resp.value.status == 200

    stop_fab = semantic_button(page, "Zatrzymaj zapis")
    expect(stop_fab).to_be_visible(timeout=10_000)

    # Poll /save/status instead of sleeping until at least 5 live telemetry rows are persisted
    _wait_for_csv_rows(page, e2e_stack.backend_url, min_rows=5, timeout_s=10.0)

    # 2. Click Stop FAB -> confirmation dialog appears -> click Cancel ('Nie') -> STILL recording!
    stop_fab.click()
    dialog_title = page.get_by_text("Zatrzymać zapis danych?", exact=True)
    expect(dialog_title).to_be_visible(timeout=10_000)
    semantic_button(page, "Nie").click()

    expect(dialog_title).to_have_count(0, timeout=10_000)
    expect(stop_fab).to_be_visible(timeout=10_000)

    with httpx.Client(base_url=e2e_stack.backend_url, timeout=10.0) as client:
        status_still_running = client.get("/save/status").json()
    assert status_still_running["collecting"] is True

    # 3. Click Stop FAB again -> click Confirm ('Tak') -> recording stops
    stop_fab.click()
    expect(dialog_title).to_be_visible(timeout=10_000)
    with page.expect_response(
        lambda r: r.url.endswith("/save/stop") and r.request.method == "POST",
        timeout=15_000,
    ) as stop_resp:
        semantic_button(page, "Tak").click()
    assert stop_resp.value.status == 200

    expect(start_fab).to_be_visible(timeout=10_000)

    with httpx.Client(base_url=e2e_stack.backend_url, timeout=10.0) as client:
        status_stopped = client.get("/save/status").json()
    assert status_stopped["collecting"] is False
    assert status_stopped["exists"] is True
    assert status_stopped["row_count"] >= 5

    # 4. Click 'Podgląd CSV' in sidebar -> verify CsvDataScreen opens with header + data rows
    preview_btn = semantic_button(page, "Podgląd CSV")
    expect(preview_btn).to_be_visible(timeout=10_000)
    preview_btn.click()

    expect(page.get_by_role("heading", name="Dane CSV", exact=True)).to_be_visible(timeout=15_000)
    expect(page.get_by_text("No data available in the CSV file.", exact=True)).to_have_count(0)
    expect(page.get_by_text("timestamp", exact=True)).to_be_visible(timeout=10_000)
    # Verify recorded telemetry row values render inside the CSV data table
    # (Flutter's SliverList merges row cells into a group text node; matching the exact
    # consecutive EnvApp pressure columns, in event-id order 45.25, 30.50, 18.75, cannot
    # false-match timestamps).
    expect(
        page.get_by_text(re.compile(r"\b45\.25\s+30\.50\s+18\.75\b")).first
    ).to_be_visible(timeout=10_000)

    # 5. Navigate back to AppShell and click 'Pobierz CSV' -> capture real browser download
    back_btn = page.get_by_role("button", name=re.compile(r"^(?:Back|Wstecz)$", re.IGNORECASE))
    expect(back_btn).to_be_visible(timeout=10_000)
    back_btn.click()
    expect(page.get_by_role("heading", name="SRP-APP (Admin)", exact=True)).to_be_visible(
        timeout=15_000
    )

    download_btn = semantic_button(page, "Pobierz CSV")
    expect(download_btn).to_be_visible(timeout=10_000)

    with page.expect_download(timeout=15_000) as download_info:
        download_btn.click()

    download = download_info.value
    assert download.suggested_filename == "data.csv"

    downloaded_path = tmp_path / "downloaded_data.csv"
    download.save_as(downloaded_path)
    assert downloaded_path.is_file()
    raw_content = downloaded_path.read_text(encoding="utf-8")
    assert raw_content.strip(), "Downloaded data.csv is empty"

    rows = list(csv.reader(raw_content.splitlines()))
    assert len(rows) >= 6, f"Expected header + >= 5 data rows, got {len(rows)} total rows"

    header = rows[0]
    data_rows = rows[1:]
    assert header[0] == "timestamp"
    assert len(header) == len(set(header)), "Duplicate columns in downloaded CSV header"
    assert len(data_rows) >= 5

    timestamps: list[datetime] = []
    for idx, row in enumerate(data_rows):
        assert len(row) == len(header), (
            f"Row {idx} column count mismatch: {len(row)} != {len(header)}"
        )
        timestamps.append(datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S.%f"))

    for earlier, later in zip(timestamps, timestamps[1:]):
        assert later >= earlier, f"Timestamps not monotonic: {earlier} -> {later}"

    col_idx = {col: i for i, col in enumerate(header)}
    last_row = data_rows[-1]
    assert float(last_row[col_idx["envapp_newtempevent_1"]]) == pytest.approx(23.5)
    assert float(last_row[col_idx["envapp_newoxidizerpressevent"]]) == pytest.approx(45.25)
    assert float(last_row[col_idx["secenvapp_newethanolpressevent"]]) == pytest.approx(32.15)
    assert int(last_row[col_idx["engineservice_currentmode"]]) == 2
