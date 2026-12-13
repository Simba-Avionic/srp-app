"""Full-stack Playwright E2E live telemetry tests (SOME/IP -> Proxy -> Socket.IO -> Flutter Web)."""

from __future__ import annotations

from dataclasses import dataclass
import re

from playwright.sync_api import Page, expect
import pytest

from tests import manifest_helpers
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
    """Expected rendered UI value for a live SOME/IP event, before the manifest unit is appended."""

    service_name: str
    event_name: str
    display_value: str


def _struct_display(struct_name: str, *values: str) -> str:
    """Struct events show ``field: value`` pairs, fields from the manifest in definition order."""
    fields = manifest_helpers.manifest().structs[struct_name]
    assert len(fields) == len(values), f"{struct_name} has {len(fields)} fields, got {len(values)} values"
    return ", ".join(f"{field}: {value}" for (field, _), value in zip(fields, values))


# One expectation per event of every service, matching E2E_TELEMETRY_SCENARIO in conftest.py.
# Scaling (divisor) is applied by the backend; the unit and smoothing come from the manifest.
LIVE_TELEMETRY_EXPECTATIONS: tuple[TelemetryExpectation, ...] = (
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
    TelemetryExpectation("SysStatService", "NewSystemUsage", _struct_display("SysStatType", "42.50", "31.25", "68.75")),
    TelemetryExpectation("GPSService", "GPSStatusEvent", _struct_display("GPSDataStructure", "52.25", "21", "125.50")),
    TelemetryExpectation("GPSService", "GPSRMCStatusEvent", _struct_display("GPSRMCDataStructure", "52.25", "21", "15.75", "182.50")),
    TelemetryExpectation("GPSService", "GPSVTGStatusEvent", _struct_display("GPSVTGDataStructure", "185.25", "16.50")),
    TelemetryExpectation("RecoveryService", "NewParachuteStatusEvent", "2"),
    TelemetryExpectation("MainService", "CurrentModeStatusEvent", "3"),
    TelemetryExpectation("FcSysStatService", "NewSystemUsage", _struct_display("FcSysStatType", "51.25", "23.50", "78.75")),
    TelemetryExpectation("EnvAppFc", "newBoardTempEvent_1", "26.50"),
    TelemetryExpectation("EnvAppFc", "newBoardTempEvent_2", "27.20"),
    TelemetryExpectation("EnvAppFc", "newBoardTempEvent_3", "-5"),
    TelemetryExpectation("EnvAppFc", "newBME280Event", _struct_display("BME280DataStructure", "24.50", "55.25", "1234.50")),
    TelemetryExpectation(
        "EnvAppFc", "newIMUEvent", _struct_display("IMUDataStructure", "0.25", "-0.50", "0.75", "0", "-0.25", "9.75")
    ),
    TelemetryExpectation("RadioService", "RadioStatusEvent", _struct_display("RadioDataType", "300", "512", "195", "190", "85", "30", "32")),
    TelemetryExpectation("FcFileLoggerApp", "LoggingState", "1"),
    TelemetryExpectation(
        "FcRadioService", "RadioStatusEvent", _struct_display("RadioDataType", "4660", "1281", "180", "175", "90", "40", "42")
    ),
    TelemetryExpectation("FcRadioService", "GSEOxidizerTankPressEvent", "1234"),
    TelemetryExpectation("FcRadioService", "GSERocketMassEvent", "-321"),
    TelemetryExpectation("FcRadioService", "GSEPressureFeedSystemTankPressEvent", "2345"),
    TelemetryExpectation("ApogeeDetectService", "newApogeeDetected", "true"),
    TelemetryExpectation("ApogeeDetectService", "newMainParachuteDetected", "false"),
)


def test_ui_model_is_generated_from_the_committed_manifest() -> None:
    """The Dart model the UI renders equals a fresh render of generated/system.json."""
    assert_ui_services_parity()


def test_every_manifest_event_has_a_telemetry_expectation() -> None:
    """Adding an event upstream must add an expectation here, so no rendered event goes unchecked."""
    covered_events = [(item.service_name, item.event_name) for item in LIVE_TELEMETRY_EXPECTATIONS]
    catalog_events = [(svc.name, ev.name) for svc in UI_SERVICES for ev in svc.events]
    assert sorted(covered_events) == sorted(catalog_events)


def test_live_someip_telemetry_renders_scaled_values_in_browser(
    e2e_stack: FullE2EStack,
    page: Page,
) -> None:
    """Verify every live SOME/IP event of every service renders its exact value and unit."""
    page.goto(f"{e2e_stack.base_url}/", wait_until="domcontentloaded")
    wait_for_flutter_ready(page)

    # Verify every expected service + event semantic label updates to the exact rendered value.
    for item in LIVE_TELEMETRY_EXPECTATIONS:
        expect_event_value(
            page,
            item.service_name,
            item.event_name,
            item.display_value,
            timeout=20_000,
        )

    # Zero literal 'null' text may appear anywhere in the rendered telemetry UI.
    expect(page.get_by_text(re.compile(r":\s*null\b", re.IGNORECASE))).to_have_count(0)
    expect(page.get_by_text("null", exact=True)).to_have_count(0)
