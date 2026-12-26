"""CSV telemetry durability, lifecycle, concurrency, and schema integration tests.

Exercises the full ``/save/*`` API against live ``srp-simulations`` UDP SOME/IP
telemetry in an isolated temporary ``SRP_CSV_DATA_DIR`` (never touching
``desktop/data/csv/data.csv``).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests import manifest_helpers
from tests.conftest import LiveSomeIpStack, has_value, poll_events, start_live_someip_stack
from tests.harness import SrpBackendProcess, SrpSimulatorProcess
from tests.manifest_helpers import typed

pytestmark = [pytest.mark.integration, pytest.mark.csv, pytest.mark.someip]

REPO_ROOT = Path(__file__).resolve().parents[2]
REPO_DATA_CSV = REPO_ROOT / "desktop" / "data" / "csv" / "data.csv"

EXPECTED_CSV_COLUMNS: tuple[str, ...] = tuple(manifest_helpers.csv_columns())

ROTATED_CSV_NAME = re.compile(r"data_\d{8}_\d{6}_\d{6}\.csv")

EMITTED_SAMPLES, EXPECTED_LAST_ROW = manifest_helpers.csv_recording_case()
CSV_TEST_SCENARIO: dict[str, list[dict[str, Any]]] = manifest_helpers.telemetry_scenario(EMITTED_SAMPLES)


def _event_cells(header: list[str], row: list[str]) -> dict[str, str]:
    return {column: cell for column, cell in zip(header, row, strict=True) if column in EXPECTED_LAST_ROW}


TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
CONCURRENT_READS = 5
LIFECYCLE_MIN_ROWS = 12
FIRST_ROWS = 3
CADENCE_BAND_S = (0.07, 0.35)
IN_CADENCE_BAND = "about 10 Hz"


def _complete_and_timestamped(rows: list[list[str]], width: int) -> bool:
    try:
        return all(len(row) == width and datetime.strptime(row[0], TIMESTAMP_FORMAT) for row in rows)
    except ValueError:
        return False


def _timestamps(rows: list[list[str]]) -> list[datetime]:
    return [datetime.strptime(row[0], TIMESTAMP_FORMAT) for row in rows]


def _cadence(timestamps: list[datetime]) -> str | list[float]:
    """IN_CADENCE_BAND when the median interval is about 10 Hz, else every interval, so a failure shows them."""
    intervals = [(later - earlier).total_seconds() for earlier, later in zip(timestamps, timestamps[1:], strict=False)]
    low, high = CADENCE_BAND_S
    return IN_CADENCE_BAND if intervals and low <= statistics.median(intervals) <= high else intervals


async def _record_through_the_lifecycle(stack: LiveSomeIpStack) -> dict[str, Any]:
    """Start twice, reset while recording, read concurrently, stop, read, download, reset, record again."""
    csv_path = stack.csv_path
    observed: dict[str, Any] = {}
    async with httpx.AsyncClient(base_url=stack.base_url, timeout=15.0) as client:
        await client.post("/save/stop")
        await client.post("/save/reset")
        observed["status before"] = (await client.get("/save/status")).json()
        data_before = await client.get("/save/data")
        observed["data before"] = (data_before.status_code, data_before.json())
        observed["download before"] = (await client.get("/save/download")).status_code
        starts = [await client.post("/save/start"), await client.post("/save/start")]
        observed["starts"] = [(response.status_code, response.json()["status"]) for response in starts]
        await _wait_for_row_count(client, min_rows=FIRST_ROWS)

        reset_while_recording = await client.post("/save/reset")
        observed["reset while recording"] = (reset_while_recording.status_code, reset_while_recording.json(), csv_path.is_file())
        reads = await asyncio.gather(
            *(client.get("/save/status") for _ in range(CONCURRENT_READS)), *(client.get("/save/data") for _ in range(CONCURRENT_READS))
        )
        statuses = [(response.status_code, response.json()) for response in reads[:CONCURRENT_READS]]
        observed["concurrent statuses"] = [
            (code, body["collecting"], body["exists"], body["row_count"] >= FIRST_ROWS) for code, body in statuses
        ]
        snapshots = [(response.status_code, response.json()["rows"]) for response in reads[CONCURRENT_READS:]]
        observed["concurrent snapshots"] = [
            (code, len(rows) > FIRST_ROWS and rows[0][0] == "timestamp", _complete_and_timestamped(rows[1:], len(rows[0])))
            for code, rows in snapshots
        ]
        await _wait_for_row_count(client, min_rows=LIFECYCLE_MIN_ROWS)

        stop = await client.post("/save/stop")
        observed["stop"] = (stop.status_code, stop.json()["status"])
        status_after = (await client.get("/save/status")).json()
        observed["status after"] = (
            status_after["collecting"],
            status_after["task_running"],
            status_after["exists"],
            status_after["row_count"] >= LIFECYCLE_MIN_ROWS,
            status_after["size_bytes"] == csv_path.stat().st_size > 0,
        )
        rows = (await client.get("/save/data")).json()["rows"]
        header, data_rows = rows[0], rows[1:]
        complete = _complete_and_timestamped(data_rows, len(header))
        timestamps = _timestamps(data_rows) if complete else []
        observed["header"] = header
        observed["rows match the status count"] = len(data_rows) == status_after["row_count"]
        observed["rows complete and timestamped"] = complete
        observed["timestamps strictly increasing"] = (
            all(later > earlier for earlier, later in zip(timestamps, timestamps[1:], strict=False)) and len(set(timestamps)) > 1
        )
        observed["cadence"] = _cadence(timestamps)
        observed["last row"] = _event_cells(header, data_rows[-1])

        download = await client.get("/save/download")
        observed["download"] = (
            download.status_code,
            "text/csv" in download.headers.get("content-type", ""),
            download.headers.get("content-disposition"),
            download.content == csv_path.read_bytes(),
            list(csv.reader(io.StringIO(download.text))) == rows,
        )

        reset_after = await client.post("/save/reset")
        observed["reset after stop"] = (reset_after.status_code, reset_after.json()["status"], csv_path.exists())
        await client.post("/save/start")
        await _wait_for_row_count(client, min_rows=FIRST_ROWS)
        await client.post("/save/stop")
        with csv_path.open("r", encoding="utf-8", newline="") as csv_file:
            fresh_rows = list(csv.reader(csv_file))
        observed["restarted file"] = (
            fresh_rows[0],
            sum(1 for row in fresh_rows if row and row[0] == "timestamp"),
            len(fresh_rows) > FIRST_ROWS,
        )
    return observed


def _snapshot_repo_csv() -> tuple[bool, int | None, int | None, bytes | None]:
    """Snapshot existence, mtime_ns, size, and exact bytes of repo desktop/data/csv/data.csv."""
    if not REPO_DATA_CSV.exists():
        return (False, None, None, None)
    st = REPO_DATA_CSV.stat()
    return (True, st.st_mtime_ns, st.st_size, REPO_DATA_CSV.read_bytes())


async def _wait_for_live_telemetry(base_url: str) -> None:
    """Block until every emitted event is served with its exact value."""
    expected = {sample.key: typed(sample.served) for sample in EMITTED_SAMPLES}
    await poll_events(base_url, expected, accept=lambda key, payload: has_value(payload) and typed(payload["response"]) == expected[key])


async def _wait_for_row_count(
    client: httpx.AsyncClient,
    min_rows: int,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Poll GET /save/status until ``row_count >= min_rows``."""
    deadline = time.monotonic() + timeout
    last_status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = await client.get("/save/status")
        assert resp.status_code == 200
        last_status = resp.json()
        if last_status.get("row_count", 0) >= min_rows:
            return last_status
        await asyncio.sleep(0.1)
    raise TimeoutError(f"Timed out waiting for CSV row_count >= {min_rows}; last status: {last_status!r}")


@pytest.fixture(scope="class")
def csv_live_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Any,
) -> Iterator[LiveSomeIpStack]:
    """Class-scoped live SOME/IP stack so teardown completes before restart/shutdown tests."""
    work_dir = tmp_path_factory.mktemp("csv_durability_stack")
    with start_live_someip_stack(
        scenario=CSV_TEST_SCENARIO,
        loop=True,
        work_dir=work_dir,
    ) as stack:
        yield stack


class TestCsvRecordingLifecycle:
    """Full lifecycle tests for /save/* against a live SOME/IP telemetry stream."""

    async def test_idle_stop_and_reset_without_csv_succeed_cleanly(self, csv_live_stack: LiveSomeIpStack) -> None:
        """Edge cases: POST /save/stop when idle and POST /save/reset when no CSV exists."""
        async with httpx.AsyncClient(base_url=csv_live_stack.base_url, timeout=15.0) as client:
            # Ensure clean idle state first
            await client.post("/save/stop")
            await client.post("/save/reset")
            assert not csv_live_stack.csv_path.exists()

            # Idle POST /save/stop (not collecting)
            idle_stop = await client.post("/save/stop")
            assert idle_stop.status_code == 200
            assert idle_stop.json()["status"] == "Stopped collecting data"

            status = (await client.get("/save/status")).json()
            assert status["collecting"] is False
            assert status["task_running"] is False
            assert status["exists"] is False

            # POST /save/reset when no CSV file exists on disk
            missing_reset = await client.post("/save/reset")
            assert missing_reset.status_code == 200
            assert missing_reset.json()["status"] == "CSV file reset"
            assert not csv_live_stack.csv_path.exists()

    async def test_should_record_every_row_exactly_and_serve_it_unchanged_when_recording_runs_through_its_whole_lifecycle(
        self, csv_live_stack: LiveSomeIpStack
    ) -> None:
        # given
        csv_path = csv_live_stack.csv_path
        repo_csv_before = _snapshot_repo_csv()
        await _wait_for_live_telemetry(csv_live_stack.base_url)
        expected = {
            "status before": {
                "collecting": False,
                "exists": False,
                "row_count": 0,
                "size_bytes": 0,
                "task_running": False,
                "file": str(csv_path),
            },
            "data before": (200, {"rows": []}),
            "download before": 404,
            "starts": [(200, "Started collecting data"), (200, "Already collecting data")],
            "reset while recording": (200, {"status": "error", "message": "Stop collecting before reset"}, True),
            "concurrent statuses": [(200, True, True, True)] * CONCURRENT_READS,
            "concurrent snapshots": [(200, True, True)] * CONCURRENT_READS,
            "stop": (200, "Stopped collecting data"),
            "status after": (False, False, True, True, True),
            "header": list(EXPECTED_CSV_COLUMNS),
            "rows match the status count": True,
            "rows complete and timestamped": True,
            "timestamps strictly increasing": True,
            "cadence": IN_CADENCE_BAND,
            "last row": EXPECTED_LAST_ROW,
            "download": (200, True, 'attachment; filename="data.csv"', True, True),
            "reset after stop": (200, "CSV file reset", False),
            "restarted file": (list(EXPECTED_CSV_COLUMNS), 1, True),
            "repo csv untouched": True,
        }

        # when
        observed = await _record_through_the_lifecycle(csv_live_stack)
        observed["repo csv untouched"] = _snapshot_repo_csv() == repo_csv_before

        # then
        assert observed == expected

    async def test_csv_header_has_a_column_for_every_manifest_event_in_id_order(self, csv_live_stack: LiveSomeIpStack) -> None:
        """CSV columns: timestamp, then <service slug>_<event slug> for every event, services and events by id."""
        async with httpx.AsyncClient(base_url=csv_live_stack.base_url, timeout=10.0) as client:
            if not csv_live_stack.csv_path.exists():
                start_resp = await client.post("/save/start")
                if start_resp.status_code != 200:
                    raise RuntimeError(f"/save/start failed: {start_resp.status_code}")
                await _wait_for_row_count(client, min_rows=1)
                stop_resp = await client.post("/save/stop")
                if stop_resp.status_code != 200:
                    raise RuntimeError(f"/save/stop failed: {stop_resp.status_code}")
            data_resp = await client.get("/save/data")
            if data_resp.status_code != 200:
                raise RuntimeError(f"/save/data failed: {data_resp.status_code}")
            rows = data_resp.json()["rows"]

        if not rows:
            raise RuntimeError("CSV has no header row to inspect")
        assert rows[0] == list(EXPECTED_CSV_COLUMNS)


def test_csv_format_value_handles_zero_false_and_none_in_isolation(tmp_path: Path) -> None:
    """Verify _format_value formats 0 -> '0', False -> 'False', None -> '' without touching repo dirs."""
    repo_csv_before = _snapshot_repo_csv()
    env = os.environ.copy()
    env["SRP_CSV_DATA_DIR"] = str(tmp_path / "csv")
    env["SRP_LOGS_DIR"] = str(tmp_path / "logs")

    code = (
        "import json; "
        "from api.save_to_file.router import _format_value; "
        "print(json.dumps({"
        "'zero_int': _format_value(0), "
        "'zero_float': _format_value(0.0), "
        "'false_bool': _format_value(False), "
        "'true_bool': _format_value(True), "
        "'none_val': _format_value(None), "
        "'list_val': _format_value([52.23, 21.01, 125.5])"
        "}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Subprocess failed: {proc.stderr}"
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result == {
        "zero_int": "0",
        "zero_float": "0.0",
        "false_bool": "False",
        "true_bool": "True",
        "none_val": "",
        "list_val": "[52.23, 21.01, 125.5]",
    }
    assert _snapshot_repo_csv() == repo_csv_before


async def test_clean_backend_shutdown_while_recording_flushes_valid_csv(
    tmp_path: Path,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    """Stopping backend via SIGTERM while recording is active triggers lifespan stop_collecting() cleanly."""
    repo_csv_before = _snapshot_repo_csv()
    csv_dir = tmp_path / "shutdown_csv"
    sim_factory(scenario=CSV_TEST_SCENARIO, loop=True)
    backend = backend_factory(csv_dir=csv_dir, log_dir=tmp_path / "shutdown_backend_logs")

    await _wait_for_live_telemetry(backend.base_url)

    async with httpx.AsyncClient(base_url=backend.base_url, timeout=15.0) as client:
        assert (await client.post("/save/start")).status_code == 200
        status_active = await _wait_for_row_count(client, min_rows=5)
        assert status_active["collecting"] is True
        rows_before_stop = status_active["row_count"]

    # Deliberately do NOT call POST /save/stop: invoke SrpBackendProcess.stop() (SIGTERM)
    # so api/app.py lifespan's finally block executes `await stop_collecting()` and
    # `await loguru_logger.complete()`.
    backend.stop()

    csv_path = csv_dir / "data.csv"
    assert csv_path.is_file(), "CSV file missing after graceful shutdown during active recording"

    raw_bytes = csv_path.read_bytes()
    assert raw_bytes.endswith(b"\n"), "Final CSV row was truncated (missing trailing newline) on SIGTERM"

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))

    assert len(rows) >= rows_before_stop + 1, f"Expected header + >= {rows_before_stop} flushed rows after shutdown, got {len(rows)}"
    header = rows[0]
    data_rows = rows[1:]
    assert header[0] == "timestamp"
    assert len(header) == len(set(header))

    timestamps: list[datetime] = []
    for idx, row in enumerate(data_rows):
        assert len(row) == len(header), f"Corrupt/truncated row {idx} after shutdown: {len(row)} cols != {len(header)}"
        timestamps.append(datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S.%f"))

    for earlier, later in zip(timestamps, timestamps[1:]):
        assert later > earlier, f"Timestamps not strictly increasing after shutdown: {earlier} -> {later}"

    # Verify lifespan shutdown executed stop_collecting(), awaited save_task exit,
    # and flushed loguru logs cleanly with zero tracebacks.
    backend_logs = backend.read_logs()
    app_logs = backend.read_app_logs()
    assert "Application shutdown complete" in backend_logs, f"Expected clean uvicorn shutdown in backend.log:\n{backend_logs[-2000:]}"
    assert "Save task finished, collect_data_flag reset to False" in app_logs, (
        f"Expected save_task graceful finish log in app_*.log:\n{app_logs[-2000:]}"
    )
    assert "Stopped collecting data" in app_logs, f"Expected lifespan stop_collecting() log in app_*.log:\n{app_logs[-2000:]}"
    assert "Traceback" not in backend_logs, f"Unexpected Traceback in backend.log during shutdown:\n{backend_logs[-2000:]}"
    assert "Traceback" not in app_logs, f"Unexpected Traceback in app_*.log during shutdown:\n{app_logs[-2000:]}"

    # Verify repo desktop/data/csv/data.csv was untouched
    assert _snapshot_repo_csv() == repo_csv_before


async def test_server_restart_with_existing_csv_does_not_duplicate_header(
    tmp_path: Path,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    """Restarting srp-app against an existing data.csv must NOT append a second header mid-file."""
    shared_csv_dir = tmp_path / "persisted_csv"
    sim_factory(scenario=CSV_TEST_SCENARIO, loop=True)

    # First backend run: create data.csv with header + several rows
    backend_1 = backend_factory(csv_dir=shared_csv_dir, log_dir=tmp_path / "backend_1_logs")
    async with httpx.AsyncClient(base_url=backend_1.base_url, timeout=10.0) as client:
        r1 = await client.post("/save/start")
        if r1.status_code != 200:
            raise RuntimeError(f"backend_1 /save/start failed: {r1.status_code}")
        await _wait_for_row_count(client, min_rows=3)
        r2 = await client.post("/save/stop")
        if r2.status_code != 200:
            raise RuntimeError(f"backend_1 /save/stop failed: {r2.status_code}")
    backend_1.stop()

    csv_path = shared_csv_dir / "data.csv"
    if not csv_path.is_file():
        raise RuntimeError("backend_1 did not create data.csv")

    # Second backend run pointing at the SAME SRP_CSV_DATA_DIR
    backend_2 = backend_factory(csv_dir=shared_csv_dir, log_dir=tmp_path / "backend_2_logs")
    async with httpx.AsyncClient(base_url=backend_2.base_url, timeout=10.0) as client:
        r3 = await client.post("/save/start")
        if r3.status_code != 200:
            raise RuntimeError(f"backend_2 /save/start failed: {r3.status_code}")
        await _wait_for_row_count(client, min_rows=6)
        r4 = await client.post("/save/stop")
        if r4.status_code != 200:
            raise RuntimeError(f"backend_2 /save/stop failed: {r4.status_code}")

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        all_rows = list(csv.reader(f))

    header_rows = [i for i, row in enumerate(all_rows) if row and row[0] == "timestamp"]
    assert header_rows == [0], f"Duplicate CSV header appended on restart at row indices {header_rows}"


async def test_should_rotate_the_old_file_and_start_a_new_one_when_the_existing_header_differs(
    tmp_path: Path,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    # given
    csv_dir = tmp_path / "rotated_csv"
    csv_dir.mkdir()
    csv_path = csv_dir / "data.csv"
    old_content = "timestamp,old_sensor_a,old_sensor_b\r\n2026-01-01 00:00:00.000000,11,22\r\n"
    csv_path.write_text(old_content, encoding="utf-8", newline="")
    sim_factory(scenario=CSV_TEST_SCENARIO, loop=True)
    backend = backend_factory(csv_dir=csv_dir, log_dir=tmp_path / "rotated_backend_logs")
    await _wait_for_live_telemetry(backend.base_url)
    expected = {
        "rotated file names match": [True],
        "rotated content": [old_content],
        "new header": list(EXPECTED_CSV_COLUMNS),
        "header rows in new file": [0],
        "last row": EXPECTED_LAST_ROW,
    }

    # when
    async with httpx.AsyncClient(base_url=backend.base_url, timeout=15.0) as client:
        await client.post("/save/start")
        await _wait_for_row_count(client, min_rows=3)
        await client.post("/save/stop")
    rotated = sorted(path for path in csv_dir.iterdir() if path.name != csv_path.name)
    with csv_path.open("r", encoding="utf-8", newline="") as csv_file:
        new_rows = list(csv.reader(csv_file))
    observed = {
        "rotated file names match": [ROTATED_CSV_NAME.fullmatch(path.name) is not None for path in rotated],
        "rotated content": [path.read_bytes().decode("utf-8") for path in rotated],
        "new header": new_rows[0],
        "header rows in new file": [index for index, row in enumerate(new_rows) if row and row[0] == "timestamp"],
        "last row": _event_cells(new_rows[0], new_rows[-1]),
    }

    # then
    assert observed == expected
