from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import DefinitionError, load_definitions
from codegen.model import ManifestError, build_manifest
from codegen.overlay import load_overlay
from tests.manifest_helpers import NESTING_DEEPER_THAN_PYTHON_RECURSES

pytestmark = pytest.mark.unit

COMMIT = "test-commit"
MAX_WEB_INTEGER = 2**53 - 1
DEFINITION = {
    "data_structure": {"Point": {"x": "float32", "y": "float32"}},
    "someip": {
        "Valves": {
            "service_id": 600,
            "methods": {
                "SetValve": {"id": 1, "data_structure": {"in": {"type": "uint8"}, "out": {"type": "bool"}}},
                "Reset": {"id": 2},
                "SetArmed": {"id": 3, "data_structure": {"in": {"type": "bool"}}},
                "SetLevel": {"id": 4, "data_structure": {"in": {"type": "float32"}}},
                "SetCount": {"id": 5, "data_structure": {"in": {"type": "uint64"}}},
                "SetOffset": {"id": 6, "data_structure": {"in": {"type": "int64"}}},
                "MoveTo": {"id": 7, "data_structure": {"in": {"type": "Point"}}},
            },
            "events": {
                "newTemp": {"id": 0x8001, "data_structure": {"out": {"type": "int16"}}},
                "newPos": {"id": 0x8002, "data_structure": {"out": {"type": "Point"}}},
                "newRate": {"id": 0x8003, "data_structure": {"out": {"type": "float32"}}},
            },
        }
    },
}


def make_overlay_file(tmp_path: Path, document: dict[str, Any] | str) -> Path:
    path = tmp_path / "srp_app.json"
    path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    return path


def make_definitions(tmp_path: Path) -> Path:
    root = tmp_path / "someip"
    root.mkdir()
    (root / "valves.json").write_text(json.dumps(DEFINITION), encoding="utf-8")
    return root


def make_method_overlay(method: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {"services": {"Valves": {"methods": {method: entry}}}}


def make_event_overlay(event: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {"services": {"Valves": {"events": {event: entry}}}}


def make_buttons_overlay(method: str, *options: tuple[str, Any]) -> dict[str, Any]:
    return make_method_overlay(method, {"control": "buttons", "options": [{"label": label, "value": value} for label, value in options]})


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param(
            {"extra": 1}, "unknown key extra (allowed: client_port_base, known_definition_defects, services)", id="unknown-top-key"
        ),
        pytest.param(
            make_method_overlay("SetValve", {"colour": "red"}),
            "unknown key services.Valves.methods.SetValve.colour (allowed: confirm, control, options)",
            id="unknown-method-key",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "buttons"}),
            "services.Valves.methods.SetValve: options are required for control buttons and allowed only there",
            id="buttons-without-options",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "text", "options": [{"label": "OPEN", "value": 1}]}),
            "services.Valves.methods.SetValve: options are required for control buttons and allowed only there",
            id="options-without-buttons",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "text", "options": []}),
            "services.Valves.methods.SetValve: options are required for control buttons and allowed only there",
            id="empty-options-on-text",
        ),
        pytest.param(
            make_method_overlay("Reset", {"control": "send", "options": []}),
            "services.Valves.methods.Reset: options are required for control buttons and allowed only there",
            id="empty-options-on-send",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"options": []}),
            "services.Valves.methods.SetValve: options are required for control buttons and allowed only there",
            id="empty-options-on-default-control",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"smoothing": 1}),
            "services.Valves.events.newTemp.smoothing must be an integer from 2 to 10000, got 1",
            id="smoothing-too-small",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"smoothing": 10_001}),
            "services.Valves.events.newTemp.smoothing must be an integer from 2 to 10000, got 10001",
            id="smoothing-too-large",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"max_age_ms": 0}),
            "services.Valves.events.newTemp.max_age_ms must be an integer from 1 to 3600000, got 0",
            id="max-age-zero",
        ),
        pytest.param(
            make_buttons_overlay("SetValve", ("Half Open", 1), ("HALF-OPEN", 2)),
            "services.Valves.methods.SetValve.options[1].label and services.Valves.methods.SetValve.options[0].label "
            "share the widget key 'half-open'",
            id="labels-share-a-widget-key",
        ),
        pytest.param(
            make_buttons_overlay("SetValve", ("OPEN", 1), ("ALSO OPEN", 1)),
            "services.Valves.methods.SetValve.options[1].value and services.Valves.methods.SetValve.options[0].value share the value 1",
            id="duplicate-option-value",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "buttons", "confirm": True, "options": [{"label": "OPEN", "value": 1}]}),
            "services.Valves.methods.SetValve.confirm: set confirm on each option for control buttons",
            id="method-confirm-with-buttons",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"divisor": 0}),
            "services.Valves.events.newTemp.divisor must be a positive number, got 0",
            id="divisor-zero",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "slider"}),
            "services.Valves.methods.SetValve.control must be one of buttons, form, send, text, got 'slider'",
            id="unknown-control",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": ["buttons"]}),
            "services.Valves.methods.SetValve.control must be one of buttons, form, send, text, got ['buttons']",
            id="list-control",
        ),
        pytest.param(
            make_buttons_overlay("SetValve", ("OPEN", "1")),
            "services.Valves.methods.SetValve.options[0].value must be a number or boolean, got '1'",
            id="string-option-value",
        ),
        pytest.param(
            {"known_definition_defects": "someip.Valves.extra"},
            "known_definition_defects must be a list of dotted paths",
            id="defects-not-a-list",
        ),
        pytest.param(
            '{"services": {"Valves": {"methods": {"SetValve": {"confirm": true}}}, "Valves": {}}}',
            "cannot read: duplicate key 'Valves'",
            id="duplicate-json-key",
        ),
        pytest.param(
            '{"services": {"Valves": {"events": {"newTemp": {"divisor": Infinity}}}}}',
            "cannot read: Infinity is not a number",
            id="infinity",
        ),
        pytest.param(
            "[" * NESTING_DEEPER_THAN_PYTHON_RECURSES + "]" * NESTING_DEEPER_THAN_PYTHON_RECURSES,
            "cannot read: the JSON nests too deeply",
            id="deep-nesting",
        ),
        pytest.param(
            make_buttons_overlay("SetValve", ("  ", 1)),
            "services.Valves.methods.SetValve.options[0].label must be a non-empty string, got '  '",
            id="blank-label",
        ),
        pytest.param(
            make_buttons_overlay("SetValve", ("İ", 1)),
            "services.Valves.methods.SetValve.options[0].label must be printable ASCII, got 'İ'",
            id="non-ascii-label",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "buttons", "options": [{"value": 1}]}),
            "services.Valves.methods.SetValve.options[0] needs label and value",
            id="option-without-label",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"unit": " "}),
            "services.Valves.events.newTemp.unit must be a non-empty string, got ' '",
            id="blank-unit",
        ),
        pytest.param(
            '{"services": {"Valves": {"events": {"newTemp": {"unit": "\\ud800"}}}}}',
            "services.Valves.events.newTemp.unit is not valid Unicode text: '\\ud800'",
            id="lone-surrogate-unit",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"divisor": True}),
            "services.Valves.events.newTemp.divisor must be a positive number, got True",
            id="divisor-true",
        ),
    ],
)
def test_should_name_the_file_and_path_when_the_overlay_is_malformed(tmp_path: Path, document: dict[str, Any] | str, expected: str):
    # given
    path = make_overlay_file(tmp_path, document)
    expected_message = f"{path}: {expected}"

    # when
    with pytest.raises(DefinitionError) as error:
        load_overlay(path)

    # then
    assert str(error.value) == expected_message


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param(
            {"services": {"Nope": {}}},
            "services.Nope: no such service (known: Valves)",
            id="unknown-service",
        ),
        pytest.param(
            make_method_overlay("Nope", {}),
            "services.Valves.methods.Nope: no such member (known: MoveTo, Reset, SetArmed, SetCount, SetLevel, SetOffset, SetValve)",
            id="unknown-method",
        ),
        pytest.param(
            make_event_overlay("Nope", {}),
            "services.Valves.events.Nope: no such member (known: newPos, newRate, newTemp)",
            id="unknown-event",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "buttons", "options": [{"label": "OPEN", "value": 256}]}),
            "services.Valves.methods.SetValve.options[0].value: 256 is not a uint8 (0 to 255)",
            id="option-out-of-range",
        ),
        pytest.param(
            make_event_overlay("newPos", {"divisor": 10}),
            "services.Valves.events.newPos.divisor: needs a numeric event, got Point",
            id="divisor-on-struct",
        ),
        pytest.param(
            make_event_overlay("newPos", {"smoothing": 10}),
            "services.Valves.events.newPos.smoothing: needs a numeric event, got Point",
            id="smoothing-on-struct",
        ),
        pytest.param(
            make_method_overlay("MoveTo", {"control": "text"}),
            "services.Valves.methods.MoveTo.control: text needs a primitive input, got Point",
            id="text-on-struct",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "form"}),
            "services.Valves.methods.SetValve.control: form needs a struct input, got uint8",
            id="form-on-primitive",
        ),
        pytest.param(
            make_method_overlay("Reset", {"control": "form"}),
            "services.Valves.methods.Reset.control: form does not fit input type void",
            id="form-on-void",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "send"}),
            "services.Valves.methods.SetValve.control: send does not fit input type uint8",
            id="send-on-non-void",
        ),
        pytest.param(
            make_buttons_overlay("SetArmed", ("ON", 7)),
            "services.Valves.methods.SetArmed.options[0].value: 7 is not a bool (use true, false, 0 or 1)",
            id="bool-option-seven",
        ),
        pytest.param(
            make_buttons_overlay("SetArmed", ("ON", 1.0)),
            "services.Valves.methods.SetArmed.options[0].value: 1.0 is not a bool (use true, false, 0 or 1)",
            id="bool-option-float",
        ),
        pytest.param(
            make_buttons_overlay("SetLevel", ("MAX", 1e39)),
            "services.Valves.methods.SetLevel.options[0].value: 1e+39 does not fit a float32",
            id="float32-option-overflow",
        ),
        pytest.param(
            make_buttons_overlay("SetCount", ("MANY", 2**53)),
            "services.Valves.methods.SetCount.options[0].value: 9007199254740992 is beyond ±9007199254740991, "
            "the largest integer the web UI can hold",
            id="option-beyond-web-integers",
        ),
        pytest.param(
            make_event_overlay("newPos", {"unit": "m"}),
            "services.Valves.events.newPos.unit: needs a numeric event, got Point",
            id="unit-on-struct",
        ),
        pytest.param(
            make_event_overlay("newRate", {"divisor": 10}),
            "services.Valves.events.newRate.divisor: a float32 is already in engineering units",
            id="divisor-on-float",
        ),
        pytest.param(
            make_buttons_overlay("SetOffset", ("LOW", -MAX_WEB_INTEGER - 1)),
            "services.Valves.methods.SetOffset.options[0].value: -9007199254740992 is beyond ±9007199254740991, "
            "the largest integer the web UI can hold",
            id="option-below-web-integers",
        ),
        pytest.param(
            make_buttons_overlay("SetLevel", ("ON", True)),
            "services.Valves.methods.SetLevel.options[0].value: True is not a float32",
            id="bool-option-on-float",
        ),
        pytest.param(
            make_buttons_overlay("SetLevel", ("HUGE", 10**39)),
            f"services.Valves.methods.SetLevel.options[0].value: {10**39!r} does not fit a float32",
            id="float32-huge-int-option",
        ),
        pytest.param(
            make_buttons_overlay("SetLevel", ("GIANT", 10**309)),
            f"services.Valves.methods.SetLevel.options[0].value: {10**309!r} does not fit a float32",
            id="float32-giant-int-option",
        ),
    ],
)
def test_should_name_the_overlay_path_when_it_does_not_fit_the_definition(tmp_path: Path, document: dict[str, Any], expected: str):
    # given
    definitions = load_definitions(make_definitions(tmp_path))
    overlay_path = make_overlay_file(tmp_path, document)
    overlay = load_overlay(overlay_path)
    expected_message = f"{overlay_path}: {expected}"

    # when
    with pytest.raises(ManifestError) as error:
        build_manifest(definitions, overlay, COMMIT)

    # then
    assert str(error.value) == expected_message


def test_should_keep_options_at_the_web_integer_limits_when_building(tmp_path: Path):
    # given
    definitions = load_definitions(make_definitions(tmp_path))
    overlay = load_overlay(
        make_overlay_file(tmp_path, make_buttons_overlay("SetOffset", ("LOW", -MAX_WEB_INTEGER), ("HIGH", MAX_WEB_INTEGER)))
    )
    expected = [-MAX_WEB_INTEGER, MAX_WEB_INTEGER]

    # when
    methods = build_manifest(definitions, overlay, COMMIT).services[0].methods
    values = [option.value for method in methods if method.name == "SetOffset" for option in method.options]

    # then
    assert values == expected
