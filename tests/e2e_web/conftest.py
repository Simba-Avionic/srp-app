"""Full-stack Playwright + Flutter Web + FastAPI + SOME/IP E2E test fixtures and helpers."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from playwright.sync_api import (
    Browser,
    BrowserContext,
    CDPSession,
    ConsoleMessage,
    Locator,
    Page,
    Playwright,
    Request,
    expect,
    sync_playwright,
)

from codegen.model import EventSpec, ServiceSpec, check_value
from codegen.model import MethodSpec as ManifestMethodSpec
from tests import manifest_helpers
from tests.conftest import REPO_ROOT, LiveSomeIpStack, start_live_someip_stack
from tests.harness import SrpWebProxyServer
from tests.manifest_helpers import TelemetrySample, telemetry_sample

pytestmark = [pytest.mark.e2e_web, pytest.mark.slow, pytest.mark.timeout(180)]

# Non-default runtime password proving /config.json is loaded and honored by Flutter Web.
E2E_ADMIN_PASSWORD = "rocket-e2e-secret-42"

WEB_BUILD_DIR = REPO_ROOT / "desktop" / "build" / "web"
WEB_INDEX_HTML = WEB_BUILD_DIR / "index.html"
TEST_RESULTS_DIR = REPO_ROOT / "test-results" / "e2e_web"

_LOG_TAIL_CHARS = 32_768
_RPC_CALL_LINE_RE = re.compile(r"[A-Za-z_]\w*\.[A-Za-z_]\w*\([^)]*\)\s+called from\s+\S+")


# The UI renders every service of the generated model (desktop/lib/generated/system.g.dart), in id order.
UI_SERVICES: tuple[ServiceSpec, ...] = manifest_helpers.services()
UI_SERVICE_NAMES: tuple[str, ...] = tuple(service.name for service in UI_SERVICES)
SEND_SUFFIX = "SEND"
CONFIRM_SEND_LABEL = "SEND"
CONFIRM_CANCEL_LABEL = "CANCEL"
# EventWidget._noValue in desktop/lib/widgets/event_widget.dart.
NO_VALUE_TEXT = "-"

TEXT_BOX_TAKEOVER_TIMEOUT_S = 10.0
TEXT_BOX_TAKEOVER_POLL_MS = 20
_FOCUSED_ELEMENT_OBJECT_GROUP = "focused-text-box"
TEXT_BOX_SETTLE_TIMEOUT_MS = 10_000
# Resolves once the box lies wholly inside the viewport and has not moved for two frames.
SETTLE_IN_VIEW_JS = """async (box, timeoutMs) => {
  const deadline = performance.now() + timeoutMs;
  const frame = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const where = () => JSON.stringify(box.getBoundingClientRect());
  let previous = where();
  for (;;) {
    await frame();
    const current = where();
    const rect = box.getBoundingClientRect();
    const inView = rect.top >= 0 && rect.left >= 0 && rect.bottom <= window.innerHeight && rect.right <= window.innerWidth;
    if (current === previous && inView) return;
    if (performance.now() > deadline) {
      throw new Error(`${box.getAttribute('aria-label')} did not come to rest wholly in view within ${timeoutMs} ms: ${current}`);
    }
    previous = current;
  }
}"""


def method_button_suffixes(method: ManifestMethodSpec) -> tuple[str, ...]:
    """Semantic suffix of each button a method shows: one per option, or SEND."""
    if method.control == "buttons":
        return tuple(option.label for option in method.options)
    return (SEND_SUFFIX,)


# Hand-picked values for the events the definition has today; their exact rendering is pinned in
# test_live_telemetry_e2e.py. Any other event, or one whose type no longer fits the value, gets its
# manifest_helpers sample, so a definition change needs no edit here.
_PINNED_TELEMETRY: dict[str, list[dict[str, Any]]] = {
    "EngineService": [
        {"event": "CurrentMode", "value": 2, "seconds_after_start": 0.25},
    ],
    "EnvApp": [
        {"event": "newTempEvent_1", "value": 235, "seconds_after_start": 0.25},
        {"event": "newTempEvent_2", "value": -155, "seconds_after_start": 0.25},
        {"event": "newTempEvent_3", "value": 0, "seconds_after_start": 0.25},
        {"event": "newOxidizerPressEvent", "value": 4525, "seconds_after_start": 0.25},
        {"event": "newPressureFeedPressEvent", "value": 3050, "seconds_after_start": 0.25},
        {"event": "newChamberPressEvent1", "value": 1875, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent1", "value": 315, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent2", "value": 328, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent3", "value": -45, "seconds_after_start": 0.25},
    ],
    "ServoService": [
        {"event": "newOxidizerMainValveEvent", "value": 1, "seconds_after_start": 0.25},
        {"event": "newOxidizerVentValveEvent", "value": 0, "seconds_after_start": 0.25},
        {"event": "newOxidizerDumpValveEvent", "value": 1, "seconds_after_start": 0.25},
        {"event": "newPressureFeedMainValveEvent", "value": 1, "seconds_after_start": 0.25},
        {"event": "newPressureFeedVentValveEvent", "value": 0, "seconds_after_start": 0.25},
    ],
    "FileLoggerApp": [
        {"event": "LoggingState", "value": 1, "seconds_after_start": 0.25},
    ],
    "SecServoService": [
        {"event": "newEthanolMainValveEvent", "value": 1, "seconds_after_start": 0.25},
        {"event": "newEthanolVentValveEvent", "value": 0, "seconds_after_start": 0.25},
    ],
    "SysStatService": [
        {
            "event": "NewSystemUsage",
            "value": {"mem_usage": 42.5, "cpu_usage": 31.25, "disk_utilization": 68.75},
            "seconds_after_start": 0.25,
        },
    ],
    "SecEnvApp": [
        {"event": "newEthanolPressEvent", "value": 3215, "seconds_after_start": 0.25},
        {"event": "newChamberPressEvent2", "value": 1920, "seconds_after_start": 0.25},
        {"event": "newChamberPressEvent3", "value": 1945, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent1", "value": 285, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent2", "value": 290, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent3", "value": -35, "seconds_after_start": 0.25},
    ],
    "PrimerService": [
        {"event": "primeStatusEvent", "value": 1, "seconds_after_start": 0.25},
    ],
    "GPSService": [
        {
            "event": "GPSStatusEvent",
            "value": {"latitude": 52.2296756, "longitude": 21.0122393, "altitude": 125.375},
            "seconds_after_start": 0.25,
        },
        {
            "event": "GPSRMCStatusEvent",
            "value": {"latitude": 52.2296756, "longitude": 21.0122393, "speed": 15.625, "angle": 182.345},
            "seconds_after_start": 0.25,
        },
        {"event": "GPSVTGStatusEvent", "value": {"trueCourse": 185.25, "relativeSpeed": 16.5}, "seconds_after_start": 0.25},
    ],
    "RecoveryService": [
        {"event": "NewParachuteStatusEvent", "value": 2, "seconds_after_start": 0.25},
    ],
    "MainService": [
        {"event": "CurrentModeStatusEvent", "value": 3, "seconds_after_start": 0.25},
    ],
    "FcSysStatService": [
        {
            "event": "NewSystemUsage",
            "value": {"mem_usage": 51.25, "cpu_usage": 23.5, "disk_utilization": 78.75},
            "seconds_after_start": 0.25,
        },
    ],
    "EnvAppFc": [
        {"event": "newBoardTempEvent_1", "value": 265, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent_2", "value": 272, "seconds_after_start": 0.25},
        {"event": "newBoardTempEvent_3", "value": -50, "seconds_after_start": 0.25},
        {
            "event": "newBME280Event",
            "value": {"temperature": 24.125, "humidity": 55.375, "altitude": 1234.567},
            "seconds_after_start": 0.25,
        },
        {
            "event": "newIMUEvent",
            "value": {"gyroscope_x": 0.25, "gyroscope_y": -0.5, "gyroscope_z": 0.75, "accel_x": 0.0, "accel_y": -0.25, "accel_z": 9.75},
            "seconds_after_start": 0.25,
        },
    ],
    "RadioService": [
        {
            "event": "RadioStatusEvent",
            "value": {"rxerrors": 300, "fixed": 512, "rssi": 195, "remrssi": 190, "txbuf": 85, "noise": 30, "remnoise": 32},
            "seconds_after_start": 0.25,
        },
    ],
    "FcFileLoggerApp": [
        {"event": "LoggingState", "value": 1, "seconds_after_start": 0.25},
    ],
    "FcRadioService": [
        {
            "event": "RadioStatusEvent",
            "value": {"rxerrors": 4660, "fixed": 1281, "rssi": 180, "remrssi": 175, "txbuf": 90, "noise": 40, "remnoise": 42},
            "seconds_after_start": 0.25,
        },
        {"event": "GSEOxidizerTankPressEvent", "value": 1234, "seconds_after_start": 0.25},
        {"event": "GSERocketMassEvent", "value": -321, "seconds_after_start": 0.25},
        {"event": "GSEPressureFeedSystemTankPressEvent", "value": 2345, "seconds_after_start": 0.25},
    ],
    "ApogeeDetectService": [
        {"event": "newApogeeDetected", "value": True, "seconds_after_start": 0.25},
        {"event": "newMainParachuteDetected", "value": False, "seconds_after_start": 0.25},
    ],
}


def _fits(event: EventSpec, value: Any) -> bool:
    fields = manifest_helpers.manifest().structs.get(event.type)
    if fields is not None:
        return isinstance(value, dict) and list(value) == [field for field, _ in fields]
    try:
        check_value(event.type, value, event.name)
    except ValueError:
        return False
    return True


def _e2e_samples() -> tuple[tuple[TelemetrySample, ...], frozenset[tuple[str, str]]]:
    pinned = {(service_name, entry["event"]): entry["value"] for service_name, entries in _PINNED_TELEMETRY.items() for entry in entries}
    samples = []
    used: set[tuple[str, str]] = set()
    for sample in manifest_helpers.telemetry_samples():
        key = (sample.service.name, sample.event.name)
        if key in pinned and _fits(sample.event, pinned[key]):
            sample = telemetry_sample(sample.service, sample.event, pinned[key])
            used.add(key)
        samples.append(sample)
    return tuple(samples), frozenset(used)


# Every event of every UI service carries a value: the pinned one where it fits, else its sample (--loop).
E2E_SAMPLES, PINNED_EVENTS = _e2e_samples()
E2E_TELEMETRY_SCENARIO: dict[str, list[dict[str, Any]]] = manifest_helpers.telemetry_scenario(E2E_SAMPLES)


@dataclass(frozen=True)
class TelemetryExpectation:
    """Expected rendered UI value for a live SOME/IP event, before the manifest unit is appended.

    A struct event gives one value per field; the field names come from the manifest when the test runs,
    so a renamed struct type or field never breaks this table.
    """

    service_name: str
    event_name: str
    display_value: str | tuple[str, ...]

    def shown(self, struct_name: str) -> str:
        if isinstance(self.display_value, str):
            return self.display_value
        fields = manifest_helpers.manifest().structs[struct_name]
        return ", ".join(f"{field}: {value}" for (field, _), value in zip(fields, self.display_value, strict=True))


# Exact rendering of the hand-picked values in conftest.py, for the events that still carry them (PINNED_EVENTS).
# Scaling (divisor) is applied by the backend; the unit and smoothing come from the manifest.
PINNED_TELEMETRY_EXPECTATIONS: tuple[TelemetryExpectation, ...] = (
    TelemetryExpectation("EngineService", "CurrentMode", "2"),
    TelemetryExpectation("EnvApp", "newTempEvent_1", "23.50"),
    TelemetryExpectation("EnvApp", "newTempEvent_2", "-15.50"),
    TelemetryExpectation("EnvApp", "newTempEvent_3", "0"),
    TelemetryExpectation("EnvApp", "newBoardTempEvent1", "31.50"),
    TelemetryExpectation("EnvApp", "newBoardTempEvent2", "32.80"),
    TelemetryExpectation("EnvApp", "newBoardTempEvent3", "-4.50"),
    TelemetryExpectation("EnvApp", "newOxidizerPressEvent", "45.25"),
    TelemetryExpectation("EnvApp", "newPressureFeedPressEvent", "30.50"),
    TelemetryExpectation("EnvApp", "newChamberPressEvent1", "18.75"),
    TelemetryExpectation("SecEnvApp", "newEthanolPressEvent", "32.15"),
    TelemetryExpectation("SecEnvApp", "newChamberPressEvent2", "19.20"),
    TelemetryExpectation("SecEnvApp", "newChamberPressEvent3", "19.45"),
    TelemetryExpectation("SecEnvApp", "newBoardTempEvent1", "28.50"),
    TelemetryExpectation("SecEnvApp", "newBoardTempEvent2", "29"),
    TelemetryExpectation("SecEnvApp", "newBoardTempEvent3", "-3.50"),
    TelemetryExpectation("ServoService", "newOxidizerMainValveEvent", "1"),
    TelemetryExpectation("ServoService", "newOxidizerVentValveEvent", "0"),
    TelemetryExpectation("ServoService", "newOxidizerDumpValveEvent", "1"),
    TelemetryExpectation("ServoService", "newPressureFeedMainValveEvent", "1"),
    TelemetryExpectation("ServoService", "newPressureFeedVentValveEvent", "0"),
    TelemetryExpectation("SecServoService", "newEthanolMainValveEvent", "1"),
    TelemetryExpectation("SecServoService", "newEthanolVentValveEvent", "0"),
    TelemetryExpectation("PrimerService", "primeStatusEvent", "1"),
    TelemetryExpectation("FileLoggerApp", "LoggingState", "1"),
    TelemetryExpectation("SysStatService", "NewSystemUsage", ("42.5", "31.25", "68.75")),
    # The backend sends the shortest decimal that round-trips the float32: 52.2296756 -> 52.229675.
    TelemetryExpectation("GPSService", "GPSStatusEvent", ("52.229675", "21.01224", "125.375")),
    TelemetryExpectation("GPSService", "GPSRMCStatusEvent", ("52.229675", "21.01224", "15.625", "182.345")),
    TelemetryExpectation("GPSService", "GPSVTGStatusEvent", ("185.25", "16.5")),
    TelemetryExpectation("RecoveryService", "NewParachuteStatusEvent", "2"),
    TelemetryExpectation("MainService", "CurrentModeStatusEvent", "3"),
    TelemetryExpectation("FcSysStatService", "NewSystemUsage", ("51.25", "23.5", "78.75")),
    TelemetryExpectation("EnvAppFc", "newBoardTempEvent_1", "26.50"),
    TelemetryExpectation("EnvAppFc", "newBoardTempEvent_2", "27.20"),
    TelemetryExpectation("EnvAppFc", "newBoardTempEvent_3", "-5"),
    TelemetryExpectation("EnvAppFc", "newBME280Event", ("24.125", "55.375", "1234.567")),
    TelemetryExpectation("EnvAppFc", "newIMUEvent", ("0.25", "-0.5", "0.75", "0", "-0.25", "9.75")),
    TelemetryExpectation("RadioService", "RadioStatusEvent", ("300", "512", "195", "190", "85", "30", "32")),
    TelemetryExpectation("FcFileLoggerApp", "LoggingState", "1"),
    TelemetryExpectation("FcRadioService", "RadioStatusEvent", ("4660", "1281", "180", "175", "90", "40", "42")),
    TelemetryExpectation("FcRadioService", "GSEOxidizerTankPressEvent", "1234"),
    TelemetryExpectation("FcRadioService", "GSERocketMassEvent", "-321"),
    TelemetryExpectation("FcRadioService", "GSEPressureFeedSystemTankPressEvent", "2345"),
    TelemetryExpectation("ApogeeDetectService", "newApogeeDetected", "true"),
    TelemetryExpectation("ApogeeDetectService", "newMainParachuteDetected", "false"),
)


def pinned_display(service_name: str, event_name: str) -> str | None:
    """The exact text pinned for an event that still carries its hand-picked value, else None."""
    if (service_name, event_name) not in PINNED_EVENTS:
        return None
    for item in PINNED_TELEMETRY_EXPECTATIONS:
        if (item.service_name, item.event_name) == (service_name, event_name):
            return item.shown(manifest_helpers.event(service_name, event_name).type)
    return None


@dataclass
class FullE2EStack:
    """Running full stack: srp-simulations + srp-app backend + SrpWebProxyServer."""

    someip: LiveSomeIpStack
    web_proxy: SrpWebProxyServer
    admin_password: str

    @property
    def base_url(self) -> str:
        return self.web_proxy.base_url

    @property
    def backend_url(self) -> str:
        return self.someip.base_url

    @property
    def csv_path(self) -> Path:
        return self.someip.csv_path

    def sim_log_offset(self) -> int:
        return self.someip.sim.log_offset()

    def read_sim_logs(self, start_offset: int = 0) -> str:
        return self.someip.sim.read_logs(start_offset=start_offset)

    def read_backend_logs(self, start_offset: int = 0) -> str:
        return self.someip.backend.read_logs(start_offset=start_offset)

    def expected_rpc_log(self, sim_service: str, sim_method: str, sim_arg: str) -> str:
        return f"{sim_service}.{sim_method}({sim_arg}) called from {self.someip.backend.interface_ip}"

    def assert_exact_sim_rpc(
        self,
        *,
        sim_service: str,
        sim_method: str,
        sim_arg: str,
        start_offset: int,
        timeout: float = 8.0,
    ) -> str:
        """Verify simulator logs contain EXACTLY 1 matching RPC call after ``start_offset``.

        Fails fast if ``srp-simulations`` exited, catches double-fires (count > 1),
        and catches unintended collateral RPC calls on any other service/method.
        """
        expected = self.expected_rpc_log(sim_service, sim_method, sim_arg)
        self.someip.sim.wait_for_log(
            expected,
            timeout=timeout,
            start_offset=start_offset,
        )
        assert self.someip.sim.is_running, f"srp-simulations exited unexpectedly while verifying RPC {expected!r}"
        delta = self.read_sim_logs(start_offset=start_offset)
        rpc_calls = _RPC_CALL_LINE_RE.findall(delta)
        assert rpc_calls == [expected], (
            f"Expected exactly 1 simulator RPC call {expected!r} after byte offset "
            f"{start_offset}, but observed {len(rpc_calls)} call(s): {rpc_calls}.\n"
            f"Log slice:\n{delta[-2000:]}"
        )
        return delta

    def assert_no_sim_rpcs(self, *, start_offset: int) -> None:
        """Assert zero SOME/IP RPC calls were received by the simulator after ``start_offset``."""
        assert self.someip.sim.is_running, "srp-simulations exited unexpectedly while verifying zero RPCs"
        delta = self.read_sim_logs(start_offset=start_offset)
        rpc_calls = _RPC_CALL_LINE_RE.findall(delta)
        assert not rpc_calls, (
            f"Expected ZERO simulator RPC calls after byte offset {start_offset}, but observed: {rpc_calls}.\nLog slice:\n{delta[-2000:]}"
        )

    def reset_csv_state(self) -> None:
        """Ensure CSV recording is stopped and any previous data.csv is removed."""
        with httpx.Client(base_url=self.backend_url, timeout=10.0) as client:
            stop_resp = client.post("/save/stop")
            stop_resp.raise_for_status()
            stop_payload = stop_resp.json()
            assert stop_payload.get("status") != "error", f"/save/stop failed during reset_csv_state: {stop_payload}"

            reset_resp = client.post("/save/reset")
            reset_resp.raise_for_status()
            reset_payload = reset_resp.json()
            assert reset_payload.get("status") != "error", f"/save/reset failed during reset_csv_state: {reset_payload}"

            status_resp = client.get("/save/status")
            status_resp.raise_for_status()
            status_payload = status_resp.json()
            assert status_payload.get("collecting") is False, f"CSV recorder still collecting after reset: {status_payload}"
            assert status_payload.get("exists") is False, f"CSV file still exists after reset: {status_payload}"


@dataclass
class PageErrorTracker:
    """Captures all browser console output, errors, failed requests, and uncaught page exceptions."""

    all_console_messages: list[str] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    _allowed_console_patterns: list[re.Pattern[str]] = field(default_factory=list)

    def attach(self, page: Page) -> None:
        def _on_console(msg: ConsoleMessage) -> None:
            self.all_console_messages.append(f"[{msg.type}] {msg.text}")
            if msg.type == "error":
                self.console_errors.append(msg.text)

        def _on_pageerror(exc: Exception) -> None:
            self.page_errors.append(str(exc))

        def _on_requestfailed(req: Request) -> None:
            self.failed_requests.append(f"{req.method} {req.url} -> {req.failure}")

        page.on("console", _on_console)
        page.on("pageerror", _on_pageerror)
        page.on("requestfailed", _on_requestfailed)

    def allow_console_pattern(self, pattern: str) -> None:
        """Permit a narrowly scoped expected console error (e.g. intentional 500 injection)."""
        self._allowed_console_patterns.append(re.compile(pattern))

    def unexpected_console_errors(self) -> list[str]:
        return [err for err in self.console_errors if not any(pat.search(err) for pat in self._allowed_console_patterns)]

    def is_dirty(self) -> bool:
        return bool(self.page_errors or self.unexpected_console_errors())

    def format_log(self) -> str:
        sections = [
            "=== PAGE ERRORS ===",
            *(self.page_errors or ["(none)"]),
            "",
            "=== CONSOLE ERRORS ===",
            *(self.console_errors or ["(none)"]),
            "",
            "=== FAILED REQUESTS ===",
            *(self.failed_requests or ["(none)"]),
            "",
            "=== ALL CONSOLE MESSAGES ===",
            *(self.all_console_messages or ["(none)"]),
            "",
        ]
        return "\n".join(sections)

    def assert_clean(self) -> None:
        unexpected_console = self.unexpected_console_errors()
        assert not self.page_errors, f"Uncaught pageerror(s) detected in Chromium: {self.page_errors}"
        assert not unexpected_console, f"Unexpected browser console error(s) detected in Chromium: {unexpected_console}"


def _resolve_chromium_launch_kwargs(playwright_instance: Playwright) -> dict[str, Any]:
    """Resolve Chromium launch kwargs: explicit env -> Playwright bundled/headless shell -> system."""
    kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--disable-dev-shm-usage"],
    }

    explicit_exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if explicit_exe:
        if not os.path.exists(explicit_exe):
            pytest.fail(f"PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH={explicit_exe!r} does not exist.")
        kwargs["executable_path"] = explicit_exe
        return kwargs

    bundled_exe = playwright_instance.chromium.executable_path
    if bundled_exe and os.path.exists(bundled_exe):
        return kwargs

    # Support CI setups using `playwright install --only-shell chromium` (headless shell).
    if bundled_exe:
        bundled_path = Path(bundled_exe)
        if len(bundled_path.parents) > 2:
            cache_root = bundled_path.parents[2]
            if cache_root.is_dir() and any(cache_root.glob("chromium_headless_shell-*")):
                return kwargs

    for candidate in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        resolved = shutil.which(candidate)
        if resolved:
            kwargs["executable_path"] = resolved
            return kwargs

    pytest.fail(
        "Neither Playwright bundled Chromium/headless-shell nor system Chromium/Chrome was found. "
        "Set PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH, install Chromium, or run "
        "`playwright install chromium`."
    )


def _sanitize_artifact_name(nodeid: str) -> str:
    """Turn a pytest nodeid into a filesystem-safe directory name."""
    short = nodeid.split("::", 1)[-1] if "::" in nodeid else nodeid
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", short).strip("_") or "unknown_test"


def _tail_text(text: str, limit: int = _LOG_TAIL_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"... [truncated {len(text) - limit} chars] ...\n{text[-limit:]}"


def _save_failure_artifacts(
    test_name: str,
    page: Page,
    page_errors: PageErrorTracker,
    e2e_stack: FullE2EStack,
) -> Path:
    """Persist screenshot, console/pageerror log, and simulator/backend log tails on failure."""
    artifact_dir = TEST_RESULTS_DIR / test_name
    artifact_dir.mkdir(parents=True, exist_ok=True)

    try:
        if not page.is_closed():
            page.screenshot(path=str(artifact_dir / "failure.png"), full_page=True)
    except Exception as exc:
        (artifact_dir / "screenshot_error.txt").write_text(str(exc), encoding="utf-8")

    (artifact_dir / "console.log").write_text(page_errors.format_log(), encoding="utf-8")
    (artifact_dir / "simulator_tail.log").write_text(
        _tail_text(e2e_stack.read_sim_logs()),
        encoding="utf-8",
    )
    (artifact_dir / "backend_tail.log").write_text(
        _tail_text(e2e_stack.read_backend_logs()),
        encoding="utf-8",
    )
    return artifact_dir


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    item: pytest.Item,
    call: pytest.CallInfo[Any],
) -> Iterator[None]:
    """Record per-phase test reports on ``item`` so fixtures can capture failure artifacts."""
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)


def wait_for_flutter_ready(page: Page, timeout: int = 20_000) -> None:
    """Wait until Flutter Web CanvasKit finishes bootstrapping and mounts semantics."""
    ready_heading = page.get_by_role("heading", name=re.compile(r"^SRP-APP")).first
    expect(ready_heading).to_be_visible(timeout=timeout)


def service_card(page: Page, service_name: str) -> Locator:
    """Return the semantic group locator for a specific ServiceWidget card."""
    return page.get_by_role("group", name=f"Service {service_name}", exact=True)


def semantic_button(page: Page, label: str) -> Locator:
    """Return the unique anchored button locator for a Semantics-labeled Flutter button.

    Matches exact ``label`` (or ``label label`` when a Flutter Web hover ``Tooltip``
    duplicates the accessible name via ``aria-owns``) without ``.last``.
    """
    escaped = re.escape(label)
    return page.get_by_role("button", name=re.compile(rf"^{escaped}(?:\s+{escaped})?$"))


def service_action_button(
    page: Page,
    service_name: str,
    method_name: str,
    action_suffix: str,
) -> Locator:
    """Return a service-card-scoped, exact-match locator for a MethodWidget action button."""
    return service_card(page, service_name).get_by_role(
        "button",
        name=f"{service_name} {method_name} {action_suffix}",
        exact=True,
    )


def confirm_dialog_button(page: Page, label: str) -> Locator:
    """A button of the confirm dialog; its name is the bare label (method buttons carry service and method)."""
    return page.get_by_role("button", name=label, exact=True)


def method_input(page: Page, service_name: str, method_name: str, member: str | None = None) -> Locator:
    """The input box of a ``text`` control, or of one member of a ``form`` control."""
    name = f"{service_name} {method_name} input" if member is None else f"{service_name} {method_name} {member} input"
    return page.get_by_role("textbox", name=name)


def expect_event_value(
    page: Page,
    service_name: str,
    event_name: str,
    expected_display: str,
    *,
    timeout: int = 20_000,
) -> None:
    """Assert that an EventWidget shows ``expected_display`` followed by the event's manifest unit, if any."""
    unit = manifest_helpers.event(service_name, event_name).unit
    shown = expected_display if unit is None else f"{expected_display} {unit}"
    exact_label = f"{service_name} {event_name}: {shown}"
    expect(service_card(page, service_name).get_by_text(exact_label, exact=True)).to_be_visible(timeout=timeout)


TEXT_POLL_MS = 100


def observed_text(locator: Locator, accept: Callable[[str], bool], *, timeout: int = 20_000) -> str | None:
    """Poll the first element's text until ``accept`` takes it; return the last text seen (None if never shown).

    For tests that compare what the page shows against an expected value in one assert, instead of asserting while waiting.
    """
    page = locator.page
    deadline = time.monotonic() + timeout / 1000
    text: str | None = None
    while True:
        if locator.count():
            text = locator.first.text_content()
            if text is not None and accept(text):
                return text
        if time.monotonic() > deadline:
            return text
        page.wait_for_timeout(TEXT_POLL_MS)


def event_label(page: Page, service_name: str, event_name: str) -> Locator:
    return service_card(page, service_name).get_by_text(re.compile(rf"^{re.escape(service_name)} {re.escape(event_name)}: "))


def shown_event_label(service_name: str, event_name: str, display_value: str) -> str:
    """The exact text of an EventWidget showing ``display_value``, with the event's manifest unit if any."""
    unit = manifest_helpers.event(service_name, event_name).unit
    return f"{service_name} {event_name}: {display_value if unit is None else f'{display_value} {unit}'}"


def shows_a_value(service_name: str, event_name: str) -> Callable[[str], bool]:
    placeholder = f"{service_name} {event_name}: {NO_VALUE_TEXT}"
    return lambda text: text != placeholder


def expect_event_shows_a_value(page: Page, service_name: str, event_name: str, *, timeout: int = 20_000) -> None:
    """Assert that an EventWidget shows a value instead of its placeholder."""
    shown = re.compile(rf"^{re.escape(service_name)} {re.escape(event_name)}: (?!{re.escape(NO_VALUE_TEXT)}$).+$")
    expect(service_card(page, service_name).get_by_text(shown)).to_be_visible(timeout=timeout)


def expect_method_result(
    page: Page,
    service_name: str,
    method_name: str,
    expected_result: str,
    *,
    timeout: int = 15_000,
) -> None:
    """Assert that a MethodWidget result inside ``service_name`` shows ``expected_result``."""
    exact_label = f"{service_name} {method_name} result: {expected_result}"
    expect(service_card(page, service_name).get_by_text(exact_label, exact=True)).to_be_visible(timeout=timeout)


def enter_password_and_submit(page: Page, password: str) -> None:
    """Replace the text of the login page's password box with ``password`` and click Zaloguj."""
    password_input = page.get_by_role("textbox", name=re.compile(r"Hasło"))
    expect(password_input).to_be_visible(timeout=10_000)
    type_into_text_box(page, password_input, password)
    page.get_by_role("button", name="Zaloguj", exact=True).click()


def type_into_text_box(page: Page, text_box: Locator, text: str) -> None:
    """Replace the text of a Flutter text box with ``text``, typed as real key events.

    Flutter web ignores a DOM value set by ``fill()``. Chromium focuses the ``<input>`` at once, but Flutter takes it
    over only on its next frame: it writes its own text into the box and then starts listening for ``input`` events.
    Keys typed before that are wiped, so neither focus nor the box's value says Flutter is ready.
    """
    # A box focused while partly outside the viewport (Flutter then scrolls it on screen) or still moving sometimes
    # lost the focus to <body> before Flutter took it over, or lost the typed keys. So it gets focus only once it
    # lies wholly in view and has stopped moving.
    text_box.evaluate("box => box.scrollIntoView({block: 'center', inline: 'nearest'})")
    text_box.evaluate(SETTLE_IN_VIEW_JS, TEXT_BOX_SETTLE_TIMEOUT_MS)
    # A click on a box that already has focus, like the autofocused password box, moves the focus to <flutter-view>.
    text_box.focus()
    expect(text_box).to_be_focused(timeout=10_000)
    _wait_until_flutter_listens_to_focused_element(page)
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.type(text)
    expect(text_box).to_have_value(text, timeout=10_000)


def _wait_until_flutter_listens_to_focused_element(page: Page) -> None:
    session = page.context.new_cdp_session(page)
    deadline = time.monotonic() + TEXT_BOX_TAKEOVER_TIMEOUT_S
    try:
        while not _focused_element_listens_for_input(session):
            if time.monotonic() > deadline:
                raise TimeoutError(f"Flutter did not take over the focused text box within {TEXT_BOX_TAKEOVER_TIMEOUT_S} s")
            page.wait_for_timeout(TEXT_BOX_TAKEOVER_POLL_MS)
    finally:
        session.detach()


def _focused_element_listens_for_input(session: CDPSession) -> bool:
    focused = session.send("Runtime.evaluate", {"expression": "document.activeElement", "objectGroup": _FOCUSED_ELEMENT_OBJECT_GROUP})
    try:
        listeners = session.send("DOMDebugger.getEventListeners", {"objectId": focused["result"]["objectId"]})["listeners"]
    finally:
        session.send("Runtime.releaseObjectGroup", {"objectGroup": _FOCUSED_ELEMENT_OBJECT_GROUP})
    return any(listener["type"] == "input" for listener in listeners)


def login_as_admin(
    page: Page,
    base_url: str,
    password: str = E2E_ADMIN_PASSWORD,
    *,
    via_appbar: bool = False,
) -> None:
    """Authenticate through the real AdminLoginPage and wait for Admin AppShell."""
    if via_appbar:
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        wait_for_flutter_ready(page)
        semantic_button(page, "Zaloguj jako Admin").click()
    else:
        page.goto(f"{base_url}/admin", wait_until="domcontentloaded")
        wait_for_flutter_ready(page)

    expect(page.get_by_role("heading", name="SRP-APP — logowanie admina")).to_be_visible(timeout=20_000)
    enter_password_and_submit(page, password)
    expect(page.get_by_role("heading", name="SRP-APP (Admin)")).to_be_visible(timeout=15_000)


def assert_web_build_fresh() -> None:
    """Fail fast if any Flutter source file is newer than desktop/build/web/main.dart.js."""
    if os.environ.get("SRP_SKIP_WEB_STALENESS_CHECK", "").strip().lower() in {"1", "true", "yes"}:
        return
    main_js = WEB_BUILD_DIR / "main.dart.js"
    if not main_js.is_file():
        pytest.fail(f"Compiled Flutter Web entrypoint missing at {main_js}. Run `make build-web-e2e` before executing tests/e2e_web.")
    bundle_mtime = main_js.stat().st_mtime
    desktop_dir = REPO_ROOT / "desktop"
    watch_paths: list[Path] = []
    for rel in ("lib", "web"):
        root = desktop_dir / rel
        if root.is_dir():
            watch_paths.extend(p for p in root.rglob("*") if p.is_file())
    pubspec = desktop_dir / "pubspec.yaml"
    if pubspec.is_file():
        watch_paths.append(pubspec)

    newest_src = max(watch_paths, key=lambda p: p.stat().st_mtime, default=None)
    if newest_src is not None and newest_src.stat().st_mtime > bundle_mtime + 1.0:
        pytest.fail(
            f"Flutter Web bundle at {main_js} is STALE: "
            f"{newest_src.relative_to(REPO_ROOT)} was modified after the last web build. "
            "Run `make build-web-e2e` before executing tests/e2e_web "
            "(or set SRP_SKIP_WEB_STALENESS_CHECK=1 to override)."
        )


@pytest.fixture(scope="package")
def e2e_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Path | None,
) -> Iterator[FullE2EStack]:
    """Package-scoped full stack: srp-simulations + srp-app backend + SrpWebProxyServer.

    Scoped to ``package`` (not ``session``) so UDP SOME/IP ports are released cleanly
    before other test packages run in a combined ``pytest tests/`` invocation.
    """
    if not WEB_INDEX_HTML.is_file():
        pytest.fail(f"Flutter Web bundle not found at {WEB_INDEX_HTML}. Run `make build-web-e2e` before executing tests/e2e_web.")
    assert_web_build_fresh()

    work_dir = tmp_path_factory.mktemp("e2e_web_stack")
    with start_live_someip_stack(
        scenario=E2E_TELEMETRY_SCENARIO,
        loop=True,
        work_dir=work_dir,
    ) as someip_stack:
        proxy = SrpWebProxyServer(
            backend_base_url=someip_stack.base_url,
            static_dir=WEB_BUILD_DIR,
            admin_password=E2E_ADMIN_PASSWORD,
        )
        proxy.start()
        try:
            yield FullE2EStack(
                someip=someip_stack,
                web_proxy=proxy,
                admin_password=E2E_ADMIN_PASSWORD,
            )
        finally:
            proxy.stop()


@pytest.fixture(scope="package")
def playwright_instance() -> Iterator[Playwright]:
    with sync_playwright() as p:
        yield p


def _cleanup_empty_dirs(*dirs: Path) -> None:
    for directory in dirs:
        try:
            directory.rmdir()
        except OSError:
            pass


@pytest.fixture(scope="package")
def browser(playwright_instance: Playwright) -> Iterator[Browser]:
    launch_kwargs = _resolve_chromium_launch_kwargs(playwright_instance)

    # Snap-confined Chromium uses a private /tmp mount namespace and blocks hidden
    # dotfiles in $HOME, so placing Playwright's downloads_path under a non-hidden
    # workspace test-results directory keeps downloads readable by both Chromium and
    # pytest while cleaning up completely on teardown.
    downloads_parent = TEST_RESULTS_DIR / "_downloads"
    downloads_parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(
            prefix="pw_downloads_",
            dir=downloads_parent,
        ) as downloads_dir:
            launch_kwargs["downloads_path"] = downloads_dir
            launched = playwright_instance.chromium.launch(**launch_kwargs)
            try:
                yield launched
            finally:
                launched.close()
    finally:
        _cleanup_empty_dirs(downloads_parent, TEST_RESULTS_DIR, TEST_RESULTS_DIR.parent)


@pytest.fixture
def browser_context(
    request: pytest.FixtureRequest,
    browser: Browser,
    page_errors: PageErrorTracker,
) -> Iterator[BrowserContext]:
    context = browser.new_context(
        viewport={"width": 1600, "height": 1000},
        accept_downloads=True,
        locale="en-US",
    )
    tracing_started = False
    try:
        context.tracing.start(screenshots=True, snapshots=True)
        tracing_started = True
        yield context
    finally:
        if tracing_started:
            rep_call = getattr(request.node, "rep_call", None)
            call_failed = bool(rep_call is not None and rep_call.failed)
            call_was_xfail = bool(rep_call is not None and getattr(rep_call, "wasxfail", False))
            errors_dirty = (not call_was_xfail) and page_errors.is_dirty()
            try:
                if call_failed or errors_dirty:
                    artifact_dir = TEST_RESULTS_DIR / _sanitize_artifact_name(request.node.nodeid)
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    context.tracing.stop(path=str(artifact_dir / "trace.zip"))
                else:
                    context.tracing.stop()
            except Exception as exc:
                if call_failed or errors_dirty:
                    artifact_dir = TEST_RESULTS_DIR / _sanitize_artifact_name(request.node.nodeid)
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    (artifact_dir / "trace_error.txt").write_text(str(exc), encoding="utf-8")
        context.close()


@pytest.fixture
def page_errors() -> PageErrorTracker:
    return PageErrorTracker()


@pytest.fixture
def page(
    request: pytest.FixtureRequest,
    e2e_stack: FullE2EStack,
    browser_context: BrowserContext,
    page_errors: PageErrorTracker,
) -> Iterator[Page]:
    new_page = browser_context.new_page()
    page_errors.attach(new_page)
    try:
        yield new_page
    finally:
        rep_call = getattr(request.node, "rep_call", None)
        call_failed = bool(rep_call is not None and rep_call.failed)
        call_was_xfail = bool(rep_call is not None and getattr(rep_call, "wasxfail", False))
        errors_dirty = (not call_was_xfail) and page_errors.is_dirty()

        if call_failed or errors_dirty:
            _save_failure_artifacts(
                test_name=_sanitize_artifact_name(request.node.nodeid),
                page=new_page,
                page_errors=page_errors,
                e2e_stack=e2e_stack,
            )

        new_page.close()

        # Only fail in teardown for unexpected browser/console errors when the test body
        # itself did not already fail (or xfail), so primary assertion failures are never masked.
        if not call_failed and not call_was_xfail:
            page_errors.assert_clean()
