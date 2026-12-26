from __future__ import annotations

import pytest

from tests import manifest_helpers
from tests.e2e_web.conftest import E2E_TELEMETRY_SCENARIO
from tests.integration.test_csv_durability import CSV_TEST_SCENARIO
from tests.integration.test_safety_and_failure_modes import SAFETY_SCENARIO
from tests.integration.test_socketio_events_someip import TELEMETRY_SCENARIO
from tests.manifest_helpers import raw_payload_type, read_raw_definition, scenario_mismatches

pytestmark = pytest.mark.unit

# Pinned by hand: a change to what asks for confirmation or how a reading is scaled must show up as a test change.
CONFIRMED_COMMANDS = {
    ("EngineService", "SetMode", "ARM"),
    ("EngineService", "SetMode", "LAUNCH"),
    ("FuelService", "StartRefueling", None),
    ("MainService", "setMode", None),
    ("PrimerService", "StartPrime", None),
    ("RecoveryService", "OpenReefedParachute", None),
    ("RecoveryService", "UnreefeParachute", None),
}
# Only events the overlay names, so a definition-only change never edits this table.
SCALED_EVENTS = {
    ("EnvApp", "newTempEvent_1"): (10, "°C"),
    ("EnvApp", "newTempEvent_2"): (10, "°C"),
    ("EnvApp", "newTempEvent_3"): (10, "°C"),
    ("EnvApp", "newBoardTempEvent1"): (10, "°C"),
    ("EnvApp", "newBoardTempEvent2"): (10, "°C"),
    ("EnvApp", "newBoardTempEvent3"): (10, "°C"),
    ("EnvApp", "newOxidizerPressEvent"): (100, "bar"),
    ("EnvApp", "newPressureFeedPressEvent"): (100, "bar"),
    ("EnvApp", "newChamberPressEvent1"): (100, "bar"),
    ("EnvAppFc", "newBoardTempEvent_1"): (10, "°C"),
    ("EnvAppFc", "newBoardTempEvent_2"): (10, "°C"),
    ("EnvAppFc", "newBoardTempEvent_3"): (10, "°C"),
    ("SecEnvApp", "newBoardTempEvent1"): (10, "°C"),
    ("SecEnvApp", "newBoardTempEvent2"): (10, "°C"),
    ("SecEnvApp", "newBoardTempEvent3"): (10, "°C"),
    ("SecEnvApp", "newEthanolPressEvent"): (100, "bar"),
    ("SecEnvApp", "newChamberPressEvent2"): (100, "bar"),
    ("SecEnvApp", "newChamberPressEvent3"): (100, "bar"),
}
# Every scenario a test plays, so a scenario never names an event or struct field the definition lacks.
SCENARIOS = (TELEMETRY_SCENARIO, CSV_TEST_SCENARIO, SAFETY_SCENARIO, E2E_TELEMETRY_SCENARIO)


def test_should_list_every_definition_service_method_and_event_when_reading_the_manifest():
    # given
    raw_services, _ = read_raw_definition()
    expected = {
        name: (
            body["service_id"],
            body.get("major_version", 1),
            {
                method_name: (method["id"], raw_payload_type(method, "in"), raw_payload_type(method, "out"))
                for method_name, method in body.get("methods", {}).items()
            },
            {event_name: (event["id"], raw_payload_type(event, "out")) for event_name, event in body.get("events", {}).items()},
        )
        for name, body in raw_services.items()
    }

    # when
    services = {
        service.name: (
            service.id,
            service.major_version,
            {method.name: (method.id, method.in_type, method.out_type) for method in service.methods},
            {event.name: (event.id, event.type) for event in service.events},
        )
        for service in manifest_helpers.services()
    }

    # then
    assert services == expected


def test_should_keep_every_struct_field_in_definition_order_when_reading_the_manifest():
    # given
    _, expected = read_raw_definition()

    # when
    structs = manifest_helpers.manifest().structs

    # then
    assert structs == expected


def test_should_ask_for_confirmation_exactly_on_the_pinned_commands_when_reading_the_manifest():
    # given
    expected = CONFIRMED_COMMANDS

    # when
    confirmed = {
        (service.name, method.name, option.label)
        for service in manifest_helpers.services()
        for method in service.methods
        for option in method.options
        if option.confirm
    } | {(service.name, method.name, None) for service in manifest_helpers.services() for method in service.methods if method.confirm}

    # then
    assert confirmed == expected


def test_should_scale_exactly_the_pinned_events_by_the_pinned_divisors_when_reading_the_manifest():
    # given
    expected = SCALED_EVENTS

    # when
    scaled = {
        (service.name, event.name): (event.divisor, event.unit)
        for service in manifest_helpers.services()
        for event in service.events
        if event.divisor is not None or event.unit is not None
    }

    # then
    assert scaled == expected


def test_should_name_only_defined_events_and_struct_fields_when_a_test_plays_a_scenario():
    # given
    expected: list[str] = []

    # when
    mismatches = [mismatch for scenario in SCENARIOS for mismatch in scenario_mismatches(scenario)]

    # then
    assert mismatches == expected
