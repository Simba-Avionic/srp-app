from __future__ import annotations

import json
from pathlib import Path

import pytest

from codegen.definitions import load_definitions
from codegen.emit import render_dart
from codegen.model import build_manifest
from codegen.overlay import load_overlay

pytestmark = pytest.mark.unit

COMMIT = "test-commit"
DEFINITION = {
    "someip": {
        "Pump": {
            "service_id": 600,
            "methods": {"SetOn": {"id": 1, "data_structure": {"in": {"type": "bool"}}}},
            "events": {"newCost": {"id": 0x8001, "data_structure": {"out": {"type": "uint16"}}}},
        }
    }
}
OVERLAY = {
    "services": {
        "Pump": {
            "methods": {"SetOn": {"control": "buttons", "options": [{"label": "ON", "value": True}, {"label": "OFF", "value": False}]}},
            "events": {"newCost": {"unit": "$/h"}},
        }
    }
}


def make_files(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "someip"
    root.mkdir()
    (root / "pump.json").write_text(json.dumps(DEFINITION), encoding="utf-8")
    overlay = tmp_path / "srp_app.json"
    overlay.write_text(json.dumps(OVERLAY), encoding="utf-8")
    return root, overlay


def test_should_escape_dollars_and_write_bools_as_numbers_when_rendering_dart(tmp_path: Path):
    # given
    root, overlay = make_files(tmp_path)
    manifest = build_manifest(load_definitions(root), load_overlay(overlay), COMMIT)
    expected = (
        '  ServiceDef(name: "Pump", slug: "pump", id: 600, methods: [MethodDef(name: "SetOn", slug: "seton", inType: "bool", '
        'control: MethodControl.buttons, confirm: false, options: [OptionDef(label: "ON", value: 1, confirm: false), '
        'OptionDef(label: "OFF", value: 0, confirm: false)])], events: [EventDef(name: "newCost", slug: "newcost", fields: null, '
        'unit: "\\$/h", smoothing: null)]),'
    )

    # when
    dart = render_dart(manifest)

    # then
    assert dart.splitlines()[4] == expected
