"""Full-stack Playwright E2E live telemetry tests (SOME/IP -> Proxy -> Socket.IO -> Flutter Web)."""

from __future__ import annotations

from dataclasses import dataclass
import re

from playwright.sync_api import Page, expect
import pytest

from tests.e2e_web.conftest import (
    FullE2EStack,
    UI_SERVICES,
    assert_ui_services_parity,
    expect_event_value,
    wait_for_flutter_ready,
)

pytestmark = [
    pytest.mark.e2e_web,
    pytest.mark.slow,
    pytest.mark.someip,
    pytest.mark.timeout(180),
]


@dataclass(frozen=True)
class TelemetryExpectation:
    """Expected rendered UI value for a live SOME/IP event."""

    service_name: str
    event_name: str
    expected_display: str


# Data-driven expectations matching E2E_TELEMETRY_SCENARIO in conftest.py for the 7 services
# whose SOME/IP wire contracts match srp-simulations (SysStatService is tested separately below).
# Covers raw-to-SI scaling (/10.0 temps incl. negative, /100.0 pressures through MovingAverage(40)),
# SecEnvApp EventGroup 32772, valve states, primer status, engine mode, and logger state.
LIVE_TELEMETRY_EXPECTATIONS: tuple[TelemetryExpectation, ...] = (
    # EngineService (exact uint8)
    TelemetryExpectation("EngineService", "CurrentMode", "2"),
    # EnvApp temperatures (raw / 10.0)
    TelemetryExpectation("EnvApp", "newTempEvent_1", "23.50"),
    TelemetryExpectation("EnvApp", "newTempEvent_2", "-15.50"),
    TelemetryExpectation("EnvApp", "newTempEvent_3", "0"),
    TelemetryExpectation("EnvApp", "newBoardTempEvent1", "31.50"),
    TelemetryExpectation("EnvApp", "newBoardTempEvent2", "32.80"),
    TelemetryExpectation("EnvApp", "newBoardTempEvent3", "-4.50"),
    # EnvApp pressures (raw / 100.0 through MovingAverage(40))
    TelemetryExpectation("EnvApp", "newOxidizerPressEvent", "45.25"),
    TelemetryExpectation("EnvApp", "newPressureFeedPressEvent", "30.50"),
    TelemetryExpectation("EnvApp", "newChamberPressEvent1", "18.75"),
    # SecEnvApp (EventGroup 32772! pressures / 100.0, board temps / 10.0)
    TelemetryExpectation("SecEnvApp", "newEthanolPressEvent", "32.15"),
    TelemetryExpectation("SecEnvApp", "newChamberPressEvent2", "19.20"),
    TelemetryExpectation("SecEnvApp", "newChamberPressEvent3", "19.45"),
    TelemetryExpectation("SecEnvApp", "newBoardTempEvent1", "28.50"),
    TelemetryExpectation("SecEnvApp", "newBoardTempEvent2", "29"),
    TelemetryExpectation("SecEnvApp", "newBoardTempEvent3", "-3.50"),
    # ServoService valves
    TelemetryExpectation("ServoService", "newOxidizerMainValveEvent", "1"),
    TelemetryExpectation("ServoService", "newOxidizerVentValveEvent", "0"),
    TelemetryExpectation("ServoService", "newOxidizerDumpValveEvent", "1"),
    TelemetryExpectation("ServoService", "newPressureFeedMainEvent", "1"),
    TelemetryExpectation("ServoService", "newPressureFeedVentEvent", "0"),
    # SecServoService valves
    TelemetryExpectation("SecServoService", "newEthanolMainValveEvent", "1"),
    TelemetryExpectation("SecServoService", "newEthanolVentValveEvent", "0"),
    # PrimerService & FileLoggerApp
    TelemetryExpectation("PrimerService", "primeStatusEvent", "1"),
    TelemetryExpectation("FileLoggerApp", "LoggingState", "1"),
)


def test_ui_services_catalog_matches_flutter_services_config() -> None:
    """Verify ``UI_SERVICES`` stays in exact parity with ``desktop/lib/data/services_config.dart``."""
    assert_ui_services_parity()


def test_live_someip_telemetry_renders_scaled_values_in_browser(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Verify live SOME/IP events across all 7 contract-aligned UI services render exact values."""
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)

    # Verify every expected service + event semantic label updates to the exact rendered value.
    for item in LIVE_TELEMETRY_EXPECTATIONS:
        expect_event_value(
            page,
            item.service_name,
            item.event_name,
            item.expected_display,
            timeout=20_000,
        )

    # Zero literal 'null' text may appear anywhere in the rendered telemetry UI.
    expect(page.get_by_text(re.compile(r":\s*null\b", re.IGNORECASE))).to_have_count(0)
    expect(page.get_by_text("null", exact=True)).to_have_count(0)

    # Full (service_name, event_name) parity check against UI_SERVICES catalog.
    covered_events = {
        (item.service_name, item.event_name) for item in LIVE_TELEMETRY_EXPECTATIONS
    } | {("SysStatService", "NewSystemUsage")}
    catalog_events = {
        (svc.service_name, ev.name)
        for svc in UI_SERVICES
        for ev in svc.events
    }
    assert covered_events == catalog_events


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN CONTRACT DRIFT: SysStatType is float32 in srp-simulations vs Uint8 in srp-app",
)
def test_sysstatservice_renders_exact_float32_telemetry_e2e(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """SysStatService.NewSystemUsage must render exact float32 values [42.5, 31.25, 68.75].

    Strictly xfailed until ``proxy/app/dataclasses/structs.py:SysStatType`` matches
    ``system_definition`` / ``srp-simulations`` (3x Float32 instead of 3x Uint8), at which
    point this test will automatically flip to XPASS.
    """
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)

    # Confirm live SOME/IP + Socket.IO telemetry pipeline is active first.
    expect_event_value(page, "EngineService", "CurrentMode", "2", timeout=20_000)

    expect(page.get_by_text(re.compile(r":\s*null\b", re.IGNORECASE))).to_have_count(0)
    expect_event_value(
        page,
        "SysStatService",
        "NewSystemUsage",
        "[42.5, 31.25, 68.75]",
        timeout=3_000,
    )
