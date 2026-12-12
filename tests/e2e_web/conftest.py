"""Full-stack Playwright + Flutter Web + FastAPI + SOME/IP E2E test fixtures and helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Iterator

import httpx
from playwright.sync_api import (
    Browser,
    BrowserContext,
    ConsoleMessage,
    Locator,
    Page,
    Playwright,
    Request,
    expect,
    sync_playwright,
)
import pytest

from tests.conftest import REPO_ROOT, LiveSomeIpStack, start_live_someip_stack
from tests.harness import SrpWebProxyServer

pytestmark = [pytest.mark.e2e_web, pytest.mark.slow, pytest.mark.timeout(180)]

# Non-default runtime password proving /config.json is loaded and honored by Flutter Web.
E2E_ADMIN_PASSWORD = "rocket-e2e-secret-42"

WEB_BUILD_DIR = REPO_ROOT / "desktop" / "build" / "web"
WEB_INDEX_HTML = WEB_BUILD_DIR / "index.html"
SERVICES_CONFIG_DART = REPO_ROOT / "desktop" / "lib" / "data" / "services_config.dart"
TEST_RESULTS_DIR = REPO_ROOT / "test-results" / "e2e_web"

_LOG_TAIL_CHARS = 32_768
_RPC_CALL_LINE_RE = re.compile(
    r"[A-Za-z_]\w*\.[A-Za-z_]\w*\([^)]*\)\s+called from\s+\S+"
)


@dataclass(frozen=True)
class MethodSpec:
    """Data-driven specification of a single UI actuation method."""

    name: str
    method_id: int
    in_type: str
    sim_method: str | None = None  # Defaults to ``name`` when identical

    @property
    def effective_sim_method(self) -> str:
        return self.sim_method or self.name

    @property
    def is_valve(self) -> bool:
        return "Valve" in self.name and self.in_type != "void"

    @property
    def is_set_mode(self) -> bool:
        return self.name == "SetMode" and self.in_type != "void"


@dataclass(frozen=True)
class EventSpec:
    """Data-driven specification of a single UI telemetry event."""

    name: str
    event_id: int


@dataclass(frozen=True)
class UiServiceSpec:
    """Data-driven specification of an active Flutter Web service card.

    Adding the remaining 9 Flight Computer services to the UI only requires
    appending entries to ``UI_SERVICES`` below.
    """

    service_name: str
    service_id: int
    methods: tuple[MethodSpec, ...] = ()
    events: tuple[EventSpec, ...] = ()

    @property
    def namespace(self) -> str:
        return self.service_name.lower().strip()


# Data-driven catalog mirroring desktop/lib/data/services_config.dart (8 active UI services).
UI_SERVICES: tuple[UiServiceSpec, ...] = (
    UiServiceSpec(
        service_name="EngineService",
        service_id=518,
        methods=(MethodSpec("SetMode", 2, "uint8"),),
        events=(EventSpec("CurrentMode", 32769),),
    ),
    UiServiceSpec(
        service_name="EnvApp",
        service_id=514,
        events=(
            EventSpec("newTempEvent_1", 32769),
            EventSpec("newTempEvent_2", 32770),
            EventSpec("newTempEvent_3", 32771),
            EventSpec("newOxidizerPressEvent", 32772),
            EventSpec("newPressureFeedPressEvent", 32773),
            EventSpec("newChamberPressEvent1", 32774),
            EventSpec("newBoardTempEvent1", 32775),
            EventSpec("newBoardTempEvent2", 32776),
            EventSpec("newBoardTempEvent3", 32777),
        ),
    ),
    UiServiceSpec(
        service_name="ServoService",
        service_id=515,
        methods=(
            MethodSpec("SetOxidizerMainValve", 1, "uint8"),
            MethodSpec("SetOxidizerVentValve", 3, "uint8"),
            MethodSpec("SetOxidizerDumpValve", 5, "uint8"),
            MethodSpec("SetPressureFeedMainValve", 7, "uint8"),
            MethodSpec("SetPressureFeedVentValve", 9, "uint8"),
        ),
        events=(
            EventSpec("newOxidizerMainValveEvent", 32769),
            EventSpec("newOxidizerVentValveEvent", 32770),
            EventSpec("newOxidizerDumpValveEvent", 32771),
            EventSpec("newPressureFeedMainEvent", 32772),
            EventSpec("newPressureFeedVentEvent", 32773),
        ),
    ),
    UiServiceSpec(
        service_name="FileLoggerApp",
        service_id=517,
        methods=(
            MethodSpec("Start", 1, "void"),
            MethodSpec("Stop", 2, "void"),
        ),
        events=(EventSpec("LoggingState", 32769),),
    ),
    UiServiceSpec(
        service_name="SecServoService",
        service_id=525,
        methods=(
            MethodSpec("SetEtanolMainValve", 1, "uint8"),
            MethodSpec("SetEthanolVentValve", 2, "uint8"),
        ),
        events=(
            EventSpec("newEthanolMainValveEvent", 32769),
            EventSpec("newEthanolVentValveEvent", 32770),
        ),
    ),
    UiServiceSpec(
        service_name="SysStatService",
        service_id=522,
        events=(EventSpec("NewSystemUsage", 32769),),
    ),
    UiServiceSpec(
        service_name="SecEnvApp",
        service_id=526,
        events=(
            EventSpec("newEthanolPressEvent", 32772),
            EventSpec("newChamberPressEvent2", 32773),
            EventSpec("newChamberPressEvent3", 32774),
            EventSpec("newBoardTempEvent1", 32775),
            EventSpec("newBoardTempEvent2", 32776),
            EventSpec("newBoardTempEvent3", 32777),
        ),
    ),
    UiServiceSpec(
        service_name="PrimerService",
        service_id=516,
        methods=(MethodSpec("StartPrime", 3, "void"),),
        events=(EventSpec("primeStatusEvent", 32769),),
    ),
)

UI_SERVICE_NAMES: tuple[str, ...] = tuple(s.service_name for s in UI_SERVICES)


def parse_flutter_services_config(
    dart_path: Path = SERVICES_CONFIG_DART,
) -> tuple[UiServiceSpec, ...]:
    """Parse ``desktop/lib/data/services_config.dart`` into ``UiServiceSpec`` entries."""
    raw = dart_path.read_text(encoding="utf-8")
    # Strip line comments and extract the literal Dart list assigned to serviceDefinitions.
    no_comments = re.sub(r"//.*", "", raw)
    match = re.search(
        r"serviceDefinitions\s*=\s*(\[.*\])\s*;",
        no_comments,
        flags=re.DOTALL,
    )
    if match is None:
        raise ValueError(f"Could not locate serviceDefinitions list in {dart_path}")

    json_like = re.sub(r",(\s*[}\]])", r"\1", match.group(1))
    parsed = json.loads(json_like)
    specs: list[UiServiceSpec] = []
    for entry in parsed:
        methods = tuple(
            MethodSpec(
                name=m["name"],
                method_id=int(m["id"]),
                in_type=m["in_type"],
            )
            for m in entry.get("methods", [])
        )
        events = tuple(
            EventSpec(
                name=e["name"],
                event_id=int(e["id"]),
            )
            for e in entry.get("events", [])
        )
        specs.append(
            UiServiceSpec(
                service_name=entry["serviceName"],
                service_id=int(entry["serviceId"]),
                methods=methods,
                events=events,
            )
        )
    return tuple(specs)


def assert_ui_services_parity() -> None:
    """Assert ``UI_SERVICES`` matches ``desktop/lib/data/services_config.dart`` exactly."""
    dart_specs = parse_flutter_services_config()
    assert UI_SERVICES == dart_specs, (
        "UI_SERVICES in tests/e2e_web/conftest.py drifted from "
        f"{SERVICES_CONFIG_DART}.\nExpected from Dart: {dart_specs}\nActual in Python: {UI_SERVICES}"
    )


# Deterministic multi-service SOME/IP scenario covering all 8 active UI services (--loop).
E2E_TELEMETRY_SCENARIO: dict[str, list[dict[str, Any]]] = {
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
        # system_definition names include "Valve"; matched via SOME/IP event IDs 32772 & 32773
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
}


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
        return (
            f"{sim_service}.{sim_method}({sim_arg}) called from "
            f"{self.someip.backend.interface_ip}"
        )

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
        assert self.someip.sim.is_running, (
            f"srp-simulations exited unexpectedly while verifying RPC {expected!r}"
        )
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
        assert self.someip.sim.is_running, (
            "srp-simulations exited unexpectedly while verifying zero RPCs"
        )
        delta = self.read_sim_logs(start_offset=start_offset)
        rpc_calls = _RPC_CALL_LINE_RE.findall(delta)
        assert not rpc_calls, (
            f"Expected ZERO simulator RPC calls after byte offset {start_offset}, "
            f"but observed: {rpc_calls}.\nLog slice:\n{delta[-2000:]}"
        )

    def reset_csv_state(self) -> None:
        """Ensure CSV recording is stopped and any previous data.csv is removed."""
        with httpx.Client(base_url=self.backend_url, timeout=10.0) as client:
            stop_resp = client.post("/save/stop")
            stop_resp.raise_for_status()
            stop_payload = stop_resp.json()
            assert stop_payload.get("status") != "error", (
                f"/save/stop failed during reset_csv_state: {stop_payload}"
            )

            reset_resp = client.post("/save/reset")
            reset_resp.raise_for_status()
            reset_payload = reset_resp.json()
            assert reset_payload.get("status") != "error", (
                f"/save/reset failed during reset_csv_state: {reset_payload}"
            )

            status_resp = client.get("/save/status")
            status_resp.raise_for_status()
            status_payload = status_resp.json()
            assert status_payload.get("collecting") is False, (
                f"CSV recorder still collecting after reset: {status_payload}"
            )
            assert status_payload.get("exists") is False, (
                f"CSV file still exists after reset: {status_payload}"
            )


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
        return [
            err
            for err in self.console_errors
            if not any(pat.search(err) for pat in self._allowed_console_patterns)
        ]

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
        assert not self.page_errors, (
            f"Uncaught pageerror(s) detected in Chromium: {self.page_errors}"
        )
        assert not unexpected_console, (
            f"Unexpected browser console error(s) detected in Chromium: {unexpected_console}"
        )


def _resolve_chromium_launch_kwargs(playwright_instance: Playwright) -> dict[str, Any]:
    """Resolve Chromium launch kwargs: explicit env -> Playwright bundled/headless shell -> system."""
    kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--disable-dev-shm-usage"],
    }

    explicit_exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if explicit_exe:
        if not os.path.exists(explicit_exe):
            pytest.fail(
                f"PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH={explicit_exe!r} does not exist."
            )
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


def expect_event_value(
    page: Page,
    service_name: str,
    event_name: str,
    expected_display: str,
    *,
    timeout: int = 20_000,
) -> None:
    """Assert that a specific EventWidget inside ``service_name`` displays ``expected_display``."""
    exact_label = f"{service_name} {event_name}: {expected_display}"
    expect(service_card(page, service_name).get_by_text(exact_label, exact=True)).to_be_visible(
        timeout=timeout
    )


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
    expect(service_card(page, service_name).get_by_text(exact_label, exact=True)).to_be_visible(
        timeout=timeout
    )


def enter_password_and_submit(page: Page, password: str) -> None:
    """Type password reliably into Flutter Web's CanvasKit TextField and click Zaloguj.

    Using DOM ``.focus()`` + ``.fill("")`` verified with ``to_have_value("")`` before
    ``press_sequentially`` keeps Flutter's ``TextEditingController`` and DOM ``<input>``
    100% synchronized without blind sleeps.
    """
    password_input = page.get_by_role("textbox", name=re.compile(r"Hasło"))
    expect(password_input).to_be_visible(timeout=10_000)

    for _attempt in range(3):
        password_input.focus()
        password_input.fill("")
        expect(password_input).to_have_value("", timeout=5_000)
        password_input.press_sequentially(password, delay=10)
        if password_input.input_value() == password:
            break

    expect(password_input).to_have_value(password, timeout=5_000)
    page.get_by_role("button", name="Zaloguj", exact=True).click()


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

    expect(
        page.get_by_role("heading", name="SRP-APP — logowanie admina")
    ).to_be_visible(timeout=20_000)
    enter_password_and_submit(page, password)
    expect(page.get_by_role("heading", name="SRP-APP (Admin)")).to_be_visible(timeout=15_000)


def assert_web_build_fresh() -> None:
    """Fail fast if any Flutter source file is newer than desktop/build/web/main.dart.js."""
    if os.environ.get("SRP_SKIP_WEB_STALENESS_CHECK", "").strip().lower() in {"1", "true", "yes"}:
        return
    main_js = WEB_BUILD_DIR / "main.dart.js"
    if not main_js.is_file():
        pytest.fail(
            f"Compiled Flutter Web entrypoint missing at {main_js}. "
            "Run `make build-web-e2e` before executing tests/e2e_web."
        )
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
        pytest.fail(
            f"Flutter Web bundle not found at {WEB_INDEX_HTML}. "
            "Run `make build-web-e2e` before executing tests/e2e_web."
        )
    assert_web_build_fresh()
    assert_ui_services_parity()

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
            call_was_xfail = bool(
                rep_call is not None and getattr(rep_call, "wasxfail", False)
            )
            errors_dirty = (not call_was_xfail) and page_errors.is_dirty()
            try:
                if call_failed or errors_dirty:
                    artifact_dir = TEST_RESULTS_DIR / _sanitize_artifact_name(
                        request.node.nodeid
                    )
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    context.tracing.stop(path=str(artifact_dir / "trace.zip"))
                else:
                    context.tracing.stop()
            except Exception as exc:
                if call_failed or errors_dirty:
                    artifact_dir = TEST_RESULTS_DIR / _sanitize_artifact_name(
                        request.node.nodeid
                    )
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    (artifact_dir / "trace_error.txt").write_text(
                        str(exc), encoding="utf-8"
                    )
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
