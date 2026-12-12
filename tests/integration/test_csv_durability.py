"""CSV telemetry durability, lifecycle, concurrency, and schema integration tests.

Exercises the full ``/save/*`` API against live ``srp-simulations`` UDP SOME/IP
telemetry in an isolated temporary ``SRP_CSV_DATA_DIR`` (never touching
``desktop/data/csv/data.csv``).
"""

from __future__ import annotations

import ast
import asyncio
import csv
from datetime import datetime
import io
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from typing import Any, Callable, Iterator

import httpx
import pytest
import socketio

from tests.conftest import LiveSomeIpStack, start_live_someip_stack
from tests.harness import SrpBackendProcess, SrpSimulatorProcess

pytestmark = [pytest.mark.integration, pytest.mark.csv, pytest.mark.someip]

REPO_ROOT = Path(__file__).resolve().parents[2]
REPO_DATA_CSV = REPO_ROOT / "desktop" / "data" / "csv" / "data.csv"

EXPECTED_CSV_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "fcfileloggerapp_loggingstate",
    "engineservice_currentmode",
    "envapp_newboardtempevent1",
    "envapp_newboardtempevent2",
    "envapp_newboardtempevent3",
    "envapp_newchamberpressevent1",
    "envapp_newoxidizerpressevent",
    "envapp_newpressurefeedpressevent",
    "envapp_newtempevent_1",
    "envapp_newtempevent_2",
    "envapp_newtempevent_3",
    "secenvapp_newboardtempevent1",
    "secenvapp_newboardtempevent2",
    "secenvapp_newboardtempevent3",
    "secenvapp_newchamberpressevent2",
    "secenvapp_newchamberpressevent3",
    "secenvapp_newethanolpressevent",
    "servoservice_newoxidizerdumpvalveevent",
    "servoservice_newoxidizermainvalveevent",
    "servoservice_newoxidizerventvalveevent",
    "servoservice_newpressurefeedmainevent",
    "servoservice_newpressurefeedventevent",
    "secservoservice_newethanolmainvalveevent",
    "secservoservice_newethanolventvalveevent",
    "sysstatservice_newsystemusage",
    "envappfc_newbme280event",
    "envappfc_newboardtempevent_1",
    "envappfc_newboardtempevent_2",
    "envappfc_newboardtempevent_3",
    "envappfc_newimuevent",
    "recoveryservice_newparachutestatusevent",
    "gpsservice_gpsrmcstatusevent",
    "gpsservice_gpsstatusevent",
    "gpsservice_gpsvtgstatusevent",
    "primerservice_primestatusevent",
    "fcsysstatservice_newsystemusage",
    "mainservice_currentmodestatusevent",
)

CSV_TEST_SCENARIO: dict[str, list[dict[str, Any]]] = {
    "EngineService": [
        {"event": "CurrentMode", "value": 2, "seconds_after_start": 0.2},
    ],
    "EnvApp": [
        {"event": "newTempEvent_1", "value": -125, "seconds_after_start": 0.2},
        {"event": "newTempEvent_3", "value": 0, "seconds_after_start": 0.2},
        {"event": "newOxidizerPressEvent", "value": 4525, "seconds_after_start": 0.2},
        {"event": "newPressureFeedPressEvent", "value": 3100, "seconds_after_start": 0.2},
    ],
    "SecEnvApp": [
        {"event": "newEthanolPressEvent", "value": 2875, "seconds_after_start": 0.2},
    ],
    "ServoService": [
        {"event": "newOxidizerMainValveEvent", "value": 1, "seconds_after_start": 0.2},
        {"event": "newOxidizerVentValveEvent", "value": 0, "seconds_after_start": 0.2},
    ],
    "SecServoService": [
        {"event": "newEthanolMainValveEvent", "value": 1, "seconds_after_start": 0.2},
        {"event": "newEthanolVentValveEvent", "value": 0, "seconds_after_start": 0.2},
    ],
    "RecoveryService": [
        {"event": "NewParachuteStatusEvent", "value": 2, "seconds_after_start": 0.2},
    ],
    "PrimerService": [
        {"event": "primeStatusEvent", "value": 1, "seconds_after_start": 0.2},
    ],
    "MainService": [
        {"event": "CurrentModeStatusEvent", "value": 3, "seconds_after_start": 0.2},
    ],
    "FcFileLoggerApp": [
        {"event": "LoggingState", "value": 1, "seconds_after_start": 0.2},
    ],
    "EnvAppFc": [
        {
            "event": "newBME280Event",
            "value": {"temperature": 22.5, "humidity": 48.0, "altitude": 150.25},
            "seconds_after_start": 0.2,
        },
    ],
    "FcSysStatService": [
        {
            "event": "NewSystemUsage",
            "value": {"mem_usage": 35.5, "cpu_usage": 21.25, "disk_utilization": 60.0},
            "seconds_after_start": 0.2,
        },
    ],
    "GPSService": [
        {
            "event": "GPSStatusEvent",
            "value": {"latitude": 52.2297, "longitude": 21.0122, "altitude": 125.5},
            "seconds_after_start": 0.2,
        },
    ],
    "ApogeeDetectService": [
        {"event": "newApogeeDetected", "value": True, "seconds_after_start": 0.2},
    ],
    "RadioService": [
        {
            "event": "RadioStatusEvent",
            "value": {
                "rxerrors": 1,
                "fixed": 2,
                "rssi": 180,
                "remrssi": 175,
                "txbuf": 90,
                "noise": 40,
                "remnoise": 42,
            },
            "seconds_after_start": 0.2,
        },
    ],
    "FcRadioService": [
        {
            "event": "RadioStatusEvent",
            "value": {
                "rxerrors": 3,
                "fixed": 4,
                "rssi": 170,
                "remrssi": 165,
                "txbuf": 88,
                "noise": 38,
                "remnoise": 39,
            },
            "seconds_after_start": 0.2,
        },
    ],
    "FileLoggerApp": [
        {"event": "LoggingState", "value": 1, "seconds_after_start": 0.2},
    ],
}


def _snapshot_repo_csv() -> tuple[bool, int | None, int | None, bytes | None]:
    """Snapshot existence, mtime_ns, size, and exact bytes of repo desktop/data/csv/data.csv."""
    if not REPO_DATA_CSV.exists():
        return (False, None, None, None)
    st = REPO_DATA_CSV.stat()
    return (True, st.st_mtime_ns, st.st_size, REPO_DATA_CSV.read_bytes())


async def _wait_for_live_telemetry(base_url: str, timeout: float = 12.0) -> None:
    """Block until SOME/IP SD + events have delivered live telemetry into managers."""
    checks = [
        ("/engineservice", "currentmode"),
        ("/envapp", "newtempevent_1"),
        ("/envapp", "newtempevent_3"),
        ("/envapp", "newoxidizerpressevent"),
        ("/envapp", "newpressurefeedpressevent"),
        ("/secenvapp", "newethanolpressevent"),
        ("/servoservice", "newoxidizerventvalveevent"),
        ("/secservoservice", "newethanolmainvalveevent"),
        ("/recoveryservice", "newparachutestatusevent"),
        ("/primerservice", "primestatusevent"),
        ("/mainservice", "currentmodestatusevent"),
        ("/fcfileloggerapp", "loggingstate"),
        ("/envappfc", "newbme280event"),
        ("/fcsysstatservice", "newsystemusage"),
        ("/gpsservice", "gpsstatusevent"),
    ]
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    populated: set[tuple[str, str]] = set()
    any_update = asyncio.Event()
    server_errors: list[tuple[str, Any]] = []

    for ns, ev in checks:
        def _make_handler(key: tuple[str, str]):
            async def _handler(payload: Any) -> None:
                if isinstance(payload, dict) and payload.get("response") is not None:
                    populated.add(key)
                any_update.set()
            return _handler

        client.on(ev, _make_handler((ns, ev)), namespace=ns)

    namespaces = sorted({ns for ns, _ in checks})
    for ns in namespaces:
        def _make_err(ns_name: str):
            async def _on_err(payload: Any) -> None:
                server_errors.append((ns_name, payload))
                any_update.set()
            return _on_err

        client.on("event_error", _make_err(ns), namespace=ns)

    try:
        await client.connect(base_url, namespaces=namespaces, transports=["websocket"])
        deadline = time.monotonic() + timeout
        while len(populated) < len(checks) and time.monotonic() < deadline:
            if server_errors:
                raise RuntimeError(f"Server emitted event_error: {server_errors!r}")
            any_update.clear()
            for key in checks:
                if key in populated:
                    continue
                ns, ev = key
                await client.emit(ev, "Requesting event data", namespace=ns)
            try:
                await asyncio.wait_for(any_update.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
            if len(populated) < len(checks):
                await asyncio.sleep(0.15)
        if len(populated) < len(checks):
            raise TimeoutError(
                f"Timed out waiting for live telemetry before CSV test; "
                f"missing {set(checks) - populated}"
            )
    finally:
        if client.connected:
            await client.disconnect()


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
    raise TimeoutError(
        f"Timed out waiting for CSV row_count >= {min_rows}; last status: {last_status!r}"
    )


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

    async def test_idle_stop_and_reset_without_csv_succeed_cleanly(
        self, csv_live_stack: LiveSomeIpStack
    ) -> None:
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

    async def test_full_csv_lifecycle_durability_cadence_escaping_and_concurrency(
        self, csv_live_stack: LiveSomeIpStack
    ) -> None:
        base_url = csv_live_stack.base_url
        csv_path = csv_live_stack.csv_path
        repo_csv_before = _snapshot_repo_csv()

        # Ensure live SOME/IP telemetry is flowing into the managers first.
        await _wait_for_live_telemetry(base_url)

        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            # Ensure clean starting slate even if another test ran first
            await client.post("/save/stop")
            await client.post("/save/reset")

            # 1. Clean initial state before start
            status_before = (await client.get("/save/status")).json()
            assert status_before["collecting"] is False
            assert status_before["exists"] is False
            assert status_before["row_count"] == 0
            assert status_before["size_bytes"] == 0
            assert status_before["task_running"] is False
            assert Path(status_before["file"]) == csv_path

            data_before = await client.get("/save/data")
            assert data_before.status_code == 200
            assert data_before.json() == {"rows": []}

            download_before = await client.get("/save/download")
            assert download_before.status_code == 404

            # 2. Start collecting + verify idempotent double start
            start_1 = await client.post("/save/start")
            assert start_1.status_code == 200
            assert start_1.json()["status"] == "Started collecting data"

            start_2 = await client.post("/save/start")
            assert start_2.status_code == 200
            assert start_2.json()["status"] == "Already collecting data"

            # Wait until at least 3 rows are written before testing active reset & concurrent reads
            await _wait_for_row_count(client, min_rows=3)

            # 3. While actively collecting: test reset rejection AND concurrent reads with full validation
            reset_while_active = await client.post("/save/reset")
            assert reset_while_active.status_code == 200
            reset_body = reset_while_active.json()
            assert reset_body["status"] == "error"
            assert reset_body["message"] == "Stop collecting before reset"
            assert csv_path.is_file(), "Reset while collecting must NOT delete data.csv"

            # Concurrent GET /save/status and GET /save/data while recording at 10 Hz
            status_tasks = [client.get("/save/status") for _ in range(5)]
            data_tasks = [client.get("/save/data") for _ in range(5)]
            all_resps = await asyncio.gather(*status_tasks, *data_tasks)
            concurrent_statuses = all_resps[:5]
            concurrent_datas = all_resps[5:]

            for resp in concurrent_statuses:
                assert resp.status_code == 200
                body = resp.json()
                assert body["collecting"] is True
                assert body["exists"] is True
                assert body["row_count"] >= 3

            for resp in concurrent_datas:
                assert resp.status_code == 200
                rows_snap = resp.json()["rows"]
                assert len(rows_snap) >= 4, f"Expected header + >=3 rows, got {len(rows_snap)}"
                snap_header = rows_snap[0]
                assert snap_header[0] == "timestamp"
                for row_idx, row in enumerate(rows_snap[1:]):
                    assert len(row) == len(snap_header), (
                        f"Concurrent /save/data torn row {row_idx}: "
                        f"{len(row)} cols != header {len(snap_header)}"
                    )
                    datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S.%f")

            # Wait until >= 12 rows are recorded so median cadence is statistically meaningful
            await _wait_for_row_count(client, min_rows=12)

            # 4. Stop cleanly
            stop_resp = await client.post("/save/stop")
            assert stop_resp.status_code == 200
            assert stop_resp.json()["status"] == "Stopped collecting data"

            status_after = (await client.get("/save/status")).json()
            assert status_after["collecting"] is False
            assert status_after["task_running"] is False
            assert status_after["exists"] is True
            assert status_after["row_count"] >= 12
            assert status_after["size_bytes"] == csv_path.stat().st_size > 0

            # 5. Validate CSV schema, timestamps, real cadence, row widths, escaping, and values
            data_resp = await client.get("/save/data")
            assert data_resp.status_code == 200
            rows = data_resp.json()["rows"]
            assert len(rows) >= 13  # header + >= 12 data rows
            header = rows[0]
            data_rows = rows[1:]

            assert header[0] == "timestamp"
            assert len(header) == len(set(header)), "CSV header contains duplicate column names"
            assert len(data_rows) == status_after["row_count"]

            timestamps: list[datetime] = []
            for idx, row in enumerate(data_rows):
                assert len(row) == len(header), (
                    f"Row {idx} has {len(row)} cols != header {len(header)} cols"
                )
                ts = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S.%f")
                timestamps.append(ts)

            # Strict monotonicity across EVERY row + real cadence (~10 Hz)
            intervals: list[float] = []
            for earlier, later in zip(timestamps, timestamps[1:]):
                assert later > earlier, (
                    f"Timestamps not strictly increasing: {earlier} -> {later}"
                )
                intervals.append((later - earlier).total_seconds())

            assert timestamps[-1] > timestamps[0], (
                f"All CSV timestamps were identical: {timestamps[0]}"
            )
            median_dt = statistics.median(intervals)
            assert 0.07 <= median_dt <= 0.35, (
                f"Expected ~10 Hz CSV cadence (median dt in [0.07, 0.35]s), "
                f"got median={median_dt:.4f}s (intervals={intervals})"
            )

            col_idx = {name: i for i, name in enumerate(header)}
            missing_cols = set(EXPECTED_CSV_COLUMNS) - set(header)
            assert not missing_cols, (
                f"Flight CSV is missing expected columns (dropped service/getter?): "
                f"{sorted(missing_cols)}"
            )
            assert len(header) >= len(EXPECTED_CSV_COLUMNS)

            # Verify live scaled telemetry, ethanol valves, parachute, FC services,
            # 0 / 0.0 / None cell formatting, and GPS list escaping
            last_row = data_rows[-1]
            assert float(last_row[col_idx["envapp_newtempevent_1"]]) == pytest.approx(-12.5)
            assert float(last_row[col_idx["envapp_newoxidizerpressevent"]]) == pytest.approx(45.25)
            assert float(last_row[col_idx["envapp_newpressurefeedpressevent"]]) == pytest.approx(31.0)
            assert float(last_row[col_idx["secenvapp_newethanolpressevent"]]) == pytest.approx(28.75)
            assert int(last_row[col_idx["engineservice_currentmode"]]) == 2
            assert int(last_row[col_idx["secservoservice_newethanolmainvalveevent"]]) == 1
            assert last_row[col_idx["secservoservice_newethanolventvalveevent"]] == "0"
            assert int(last_row[col_idx["recoveryservice_newparachutestatusevent"]]) == 2
            assert int(last_row[col_idx["primerservice_primestatusevent"]]) == 1
            assert int(last_row[col_idx["mainservice_currentmodestatusevent"]]) == 3
            assert int(last_row[col_idx["fcfileloggerapp_loggingstate"]]) == 1
            assert ast.literal_eval(
                last_row[col_idx["envappfc_newbme280event"]]
            ) == pytest.approx([22.5, 48.0, 150.25], rel=1e-4)
            assert ast.literal_eval(
                last_row[col_idx["fcsysstatservice_newsystemusage"]]
            ) == pytest.approx([35.5, 21.25, 60.0], rel=1e-4)

            # Falsy 0 / 0.0 / None formatting assertions
            assert last_row[col_idx["servoservice_newoxidizerventvalveevent"]] == "0", (
                f"Expected '0' for closed valve int 0, got "
                f"{last_row[col_idx['servoservice_newoxidizerventvalveevent']]!r}"
            )
            assert last_row[col_idx["envapp_newtempevent_3"]] == "0.0", (
                f"Expected '0.0' for 0.0 degC temp, got "
                f"{last_row[col_idx['envapp_newtempevent_3']]!r}"
            )
            assert last_row[col_idx["envapp_newboardtempevent1"]] == "", (
                f"Expected '' for uninitialized None cell, got "
                f"{last_row[col_idx['envapp_newboardtempevent1']]!r}"
            )

            # GPSService list cell escaping: parsed cleanly without shifting column counts
            gps_cell = last_row[col_idx["gpsservice_gpsstatusevent"]]
            parsed_gps = ast.literal_eval(gps_cell)
            assert isinstance(parsed_gps, list) and len(parsed_gps) == 3
            assert parsed_gps == pytest.approx([52.2297, 21.0122, 125.5], rel=1e-5)

            # 6. Verify /save/download matches data.csv byte-for-byte, with text/csv & clean CSV parse
            download_resp = await client.get("/save/download")
            assert download_resp.status_code == 200
            assert "text/csv" in download_resp.headers.get("content-type", "")
            assert download_resp.content == csv_path.read_bytes()

            downloaded_rows = list(csv.reader(io.StringIO(download_resp.text)))
            assert len(downloaded_rows) == len(rows)
            assert all(len(r) == len(header) for r in downloaded_rows)
            assert ast.literal_eval(
                downloaded_rows[-1][col_idx["gpsservice_gpsstatusevent"]]
            ) == pytest.approx([52.2297, 21.0122, 125.5], rel=1e-5)

            # 7. Reset after stop deletes file and resets first_write cleanly
            reset_after = await client.post("/save/reset")
            assert reset_after.status_code == 200
            assert reset_after.json()["status"] == "CSV file reset"
            assert not csv_path.exists()

            # Subsequent start/stop writes a fresh single header + rows
            assert (await client.post("/save/start")).status_code == 200
            await _wait_for_row_count(client, min_rows=3)
            assert (await client.post("/save/stop")).status_code == 200

            with csv_path.open("r", encoding="utf-8", newline="") as f:
                fresh_rows = list(csv.reader(f))
            assert len(fresh_rows) >= 4
            assert fresh_rows[0] == header
            header_occurrences = sum(1 for r in fresh_rows if r and r[0] == "timestamp")
            assert header_occurrences == 1, (
                f"Expected exactly 1 header after reset + restart, found {header_occurrences}"
            )

        # Verify repo desktop/data/csv/data.csv was NEVER modified
        repo_csv_after = _snapshot_repo_csv()
        assert repo_csv_after == repo_csv_before, (
            "Test unexpectedly modified repo desktop/data/csv/data.csv!"
        )

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="KNOWN CSV GAP: ApogeeDetectService, RadioService, FcRadioService, and FileLoggerApp are omitted from save_to_file managers list",
    )
    async def test_csv_includes_apogee_radio_fcradio_and_filelogger_columns(
        self, csv_live_stack: LiveSomeIpStack
    ) -> None:
        """Target rewrite contract: CSV should record telemetry from all 17 services (including FcRadioService)."""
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
        header = rows[0]
        assert any(col.startswith("apogeedetectservice_") for col in header)
        assert any(col.startswith("radioservice_") for col in header)
        assert any(col.startswith("fcradioservice_") for col in header)
        assert any(col.startswith("fileloggerapp_") for col in header)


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

    assert len(rows) >= rows_before_stop + 1, (
        f"Expected header + >= {rows_before_stop} flushed rows after shutdown, got {len(rows)}"
    )
    header = rows[0]
    data_rows = rows[1:]
    assert header[0] == "timestamp"
    assert len(header) == len(set(header))

    timestamps: list[datetime] = []
    for idx, row in enumerate(data_rows):
        assert len(row) == len(header), (
            f"Corrupt/truncated row {idx} after shutdown: {len(row)} cols != {len(header)}"
        )
        timestamps.append(datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S.%f"))

    for earlier, later in zip(timestamps, timestamps[1:]):
        assert later > earlier, (
            f"Timestamps not strictly increasing after shutdown: {earlier} -> {later}"
        )

    # Verify lifespan shutdown executed stop_collecting(), awaited save_task exit,
    # and flushed loguru logs cleanly with zero tracebacks.
    backend_logs = backend.read_logs()
    app_logs = backend.read_app_logs()
    assert "Application shutdown complete" in backend_logs, (
        f"Expected clean uvicorn shutdown in backend.log:\n{backend_logs[-2000:]}"
    )
    assert "Save task finished, collect_data_flag reset to False" in app_logs, (
        f"Expected save_task graceful finish log in app_*.log:\n{app_logs[-2000:]}"
    )
    assert "Stopped collecting data" in app_logs, (
        f"Expected lifespan stop_collecting() log in app_*.log:\n{app_logs[-2000:]}"
    )
    assert "Traceback" not in backend_logs, (
        f"Unexpected Traceback in backend.log during shutdown:\n{backend_logs[-2000:]}"
    )
    assert "Traceback" not in app_logs, (
        f"Unexpected Traceback in app_*.log during shutdown:\n{app_logs[-2000:]}"
    )

    # Verify repo desktop/data/csv/data.csv was untouched
    assert _snapshot_repo_csv() == repo_csv_before


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="KNOWN CSV BUG: first_write defaults to True on backend restart, appending a duplicate header row mid-file into existing data.csv",
)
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
    assert header_rows == [0], (
        f"Duplicate CSV header appended on restart at row indices {header_rows}"
    )
