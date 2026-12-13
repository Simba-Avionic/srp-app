from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import load_definitions
from codegen.model import ManifestError, build_manifest
from codegen.overlay import OverlayError, load_overlay

pytestmark = pytest.mark.unit

COMMIT = "test-commit"
DEFINITION = {
    "data_structure": {"Point": {"x": "float32", "y": "float32"}},
    "someip": {
        "Valves": {
            "service_id": 600,
            "methods": {
                "SetValve": {"id": 1, "data_structure": {"in": {"type": "uint8"}, "out": {"type": "bool"}}},
                "Reset": {"id": 2},
            },
            "events": {
                "newTemp": {"id": 0x8001, "data_structure": {"out": {"type": "int16"}}},
                "newPos": {"id": 0x8002, "data_structure": {"out": {"type": "Point"}}},
            },
        }
    },
}


def make_overlay_file(tmp_path: Path, document: dict[str, Any]) -> Path:
    path = tmp_path / "srp_app.json"
    path.write_text(json.dumps(document), encoding="utf-8")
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


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param({"extra": 1}, "unknown key extra (allowed: client_port_base, known_definition_defects, services)", id="unknown-top-key"),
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
            make_event_overlay("newTemp", {"smoothing": 1}),
            "services.Valves.events.newTemp.smoothing must be an integer from 2 to 10000, got 1",
            id="smoothing-too-small",
        ),
        pytest.param(
            make_event_overlay("newTemp", {"smoothing": 10_001}),
            "services.Valves.events.newTemp.smoothing must be an integer from 2 to 10000, got 10001",
            id="smoothing-too-large",
        ),
    ],
)
def test_should_name_the_file_and_path_when_the_overlay_is_malformed(tmp_path: Path, document: dict[str, Any], expected: str):
    # given
    path = make_overlay_file(tmp_path, document)
    expected_message = f"{path}: {expected}"

    # when
    with pytest.raises(OverlayError) as error:
        load_overlay(path)

    # then
    assert str(error.value) == expected_message


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param(
            {"services": {"Nope": {}}},
            "srp_app.json services.Nope: no such service (known: Valves)",
            id="unknown-service",
        ),
        pytest.param(
            make_method_overlay("Nope", {}),
            "srp_app.json services.Valves.methods.Nope: no such member (known: Reset, SetValve)",
            id="unknown-method",
        ),
        pytest.param(
            make_event_overlay("Nope", {}),
            "srp_app.json services.Valves.events.Nope: no such member (known: newPos, newTemp)",
            id="unknown-event",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "buttons", "options": [{"label": "OPEN", "value": 256}]}),
            "srp_app.json services.Valves.methods.SetValve.options[0].value: 256 is not a uint8 (0 to 255)",
            id="option-out-of-range",
        ),
        pytest.param(
            make_event_overlay("newPos", {"divisor": 10}),
            "srp_app.json services.Valves.events.newPos.divisor: needs a numeric event, got Point",
            id="divisor-on-struct",
        ),
        pytest.param(
            make_event_overlay("newPos", {"smoothing": 10}),
            "srp_app.json services.Valves.events.newPos.smoothing: needs a numeric event, got Point",
            id="smoothing-on-struct",
        ),
        pytest.param(
            make_method_overlay("SetValve", {"control": "send"}),
            "srp_app.json services.Valves.methods.SetValve.control: send does not fit input type uint8",
            id="send-on-non-void",
        ),
    ],
)
def test_should_name_the_overlay_path_when_it_does_not_fit_the_definition(tmp_path: Path, document: dict[str, Any], expected: str):
    # given
    definitions = load_definitions(make_definitions(tmp_path))
    overlay = load_overlay(make_overlay_file(tmp_path, document))

    # when
    with pytest.raises(ManifestError) as error:
        build_manifest(definitions, overlay, COMMIT)

    # then
    assert str(error.value) == expected
