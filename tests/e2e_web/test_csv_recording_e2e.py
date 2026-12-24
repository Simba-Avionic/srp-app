"""Full-stack Playwright E2E tests for CSV recording, stop confirmation, preview, and download."""

from __future__ import annotations

import csv
import re
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page

from tests.e2e_web.conftest import (
    E2E_SAMPLES,
    FullE2EStack,
    expect_event_shows_a_value,
    login_as_admin,
    observed_text,
    semantic_button,
)
from tests.manifest_helpers import TelemetrySample, csv_columns, required

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.csv,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]


# Exact cell text of every event column: every event is emitted, so none is empty.
EXPECTED_LAST_ROW = {sample.csv_column: str(sample.served) for sample in E2E_SAMPLES}
MIN_ROWS = 5
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def _shown_in_table(value: float) -> str:
    """_formatFloatingPoint (desktop/lib/utils/format_utils.dart): 0, a whole number as an integer, else two decimals."""
    if value == 0:
        return "0"
    if value % 1 == 0:
        return str(int(value))
    formatted = f"{value:.2f}"
    return "0.00" if formatted == "-0.00" else formatted


def _adjacent_runs(scaled: list[TelemetrySample]) -> list[tuple[TelemetrySample, ...]]:
    """The scaled columns grouped into runs that sit next to each other in the CSV, in column order."""
    position = {column: index for index, column in enumerate(csv_columns())}
    runs: list[list[TelemetrySample]] = []
    for sample in sorted(scaled, key=lambda sample: position[sample.csv_column]):
        if runs and position[sample.csv_column] == position[runs[-1][-1].csv_column] + 1:
            runs[-1].append(sample)
        else:
            runs.append([sample])
    return [tuple(run) for run in runs]


def _table_run(run: tuple[TelemetrySample, ...]) -> re.Pattern[str]:
    """Consecutive cells of one preview row, in column order, never a piece of a longer number or of a timestamp."""
    cells = r"\s+".join(re.escape(_shown_in_table(sample.served)) for sample in run)
    return re.compile(rf"(?<![\d.]){cells}(?![\d])")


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
            if last_status.get("collecting") is True and int(last_status.get("row_count", 0)) >= min_rows:
                return last_status
            page.wait_for_timeout(100)
    raise AssertionError(
        f"Timed out after {timeout_s:.1f}s waiting for CSV recorder to write >= {min_rows} rows; last /save/status={last_status}"
    )


def test_should_record_preview_and_download_the_exact_rows_when_recording_is_stopped_after_one_cancel_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
    tmp_path: Path,
) -> None:
    # given
    scaled = required([sample for sample in E2E_SAMPLES if sample.event.divisor is not None], "event with a divisor")
    login_as_admin(page, e2e_stack.base_url)
    for sample in E2E_SAMPLES:
        expect_event_shows_a_value(page, sample.service.name, sample.event.name, timeout=20_000)
    expected = {
        "start status": 200,
        "recording after cancel": True,
        "stop status": 200,
        "status after stop": (False, True, True),
        "preview": (0, True, {tuple(sample.csv_column for sample in run): True for run in _adjacent_runs(scaled)}),
        "download name": "data.csv",
        "header": csv_columns(),
        "rows": (True, True, True),
        "last row": EXPECTED_LAST_ROW,
    }

    # when
    observed = _record_preview_and_download(e2e_stack, page, tmp_path, scaled)

    # then
    assert observed == expected


def _record_preview_and_download(e2e_stack: FullE2EStack, page: Page, tmp_path: Path, scaled: list[TelemetrySample]) -> dict[str, object]:
    """Start, cancel a stop, confirm a stop, open the preview, go back and download; what each step showed."""
    observed: dict[str, object] = {}
    start_fab = semantic_button(page, "Zapisz dane")
    start_fab.wait_for(timeout=10_000)
    with page.expect_response(lambda r: r.url.endswith("/save/start") and r.request.method == "POST", timeout=15_000) as start:
        start_fab.click()
    observed["start status"] = start.value.status
    stop_fab = semantic_button(page, "Zatrzymaj zapis")
    stop_fab.wait_for(timeout=10_000)
    _wait_for_csv_rows(page, e2e_stack.backend_url, min_rows=MIN_ROWS, timeout_s=10.0)

    stop_fab.click()
    dialog_title = page.get_by_text("Zatrzymać zapis danych?", exact=True)
    dialog_title.wait_for(timeout=10_000)
    semantic_button(page, "Nie").click()
    dialog_title.wait_for(state="detached", timeout=10_000)
    with httpx.Client(base_url=e2e_stack.backend_url, timeout=10.0) as client:
        observed["recording after cancel"] = client.get("/save/status").json()["collecting"]

    stop_fab.click()
    dialog_title.wait_for(timeout=10_000)
    with page.expect_response(lambda r: r.url.endswith("/save/stop") and r.request.method == "POST", timeout=15_000) as stop:
        semantic_button(page, "Tak").click()
    observed["stop status"] = stop.value.status
    start_fab.wait_for(timeout=10_000)
    with httpx.Client(base_url=e2e_stack.backend_url, timeout=10.0) as client:
        status = client.get("/save/status").json()
    observed["status after stop"] = (status["collecting"], status["exists"], status["row_count"] >= MIN_ROWS)

    semantic_button(page, "Podgląd CSV").click()
    page.get_by_role("heading", name="Dane CSV", exact=True).wait_for(timeout=15_000)
    page.get_by_text("timestamp", exact=True).wait_for(timeout=10_000)
    observed["preview"] = (
        page.get_by_text("No data available in the CSV file.", exact=True).count(),
        page.get_by_text("timestamp", exact=True).count() > 0,
        {
            tuple(sample.csv_column for sample in run): observed_text(page.get_by_text(_table_run(run)), lambda _text: True, timeout=10_000)
            is not None
            for run in _adjacent_runs(scaled)
        },
    )

    page.get_by_role("button", name=re.compile(r"^(?:Back|Wstecz)$", re.IGNORECASE)).click()
    page.get_by_role("heading", name="SRP-APP (Admin)", exact=True).wait_for(timeout=15_000)
    with page.expect_download(timeout=15_000) as download_info:
        semantic_button(page, "Pobierz CSV").click()
    download = download_info.value
    observed["download name"] = download.suggested_filename
    downloaded_path = tmp_path / "downloaded_data.csv"
    download.save_as(downloaded_path)
    header, *data_rows = list(csv.reader(downloaded_path.read_text(encoding="utf-8").splitlines())) or [[]]
    complete = all(len(row) == len(header) for row in data_rows)
    timestamps = [datetime.strptime(row[0], TIMESTAMP_FORMAT) for row in data_rows] if complete else []
    observed["header"] = header
    observed["rows"] = (
        len(data_rows) >= MIN_ROWS,
        complete,
        all(later >= earlier for earlier, later in zip(timestamps, timestamps[1:], strict=False)),
    )
    observed["last row"] = {column: cell for column, cell in zip(header, data_rows[-1], strict=True) if column in EXPECTED_LAST_ROW}
    return observed
