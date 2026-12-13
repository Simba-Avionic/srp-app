from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from codegen.__main__ import DART_PATH, MANIFEST_PATH, main
from codegen.model import load_manifest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBMODULE_SOMEIP = REPO_ROOT / "system_definition" / "someip"
EXIT_OK = 0
EXIT_STALE = 1
EXIT_INVALID = 2
NEW_SERVICE = {
    "package": "srp.apps",
    "data_structure": {"WindData": {"speed": "float32", "direction": "uint16"}},
    "someip": {
        "WindService": {
            "service_id": 600,
            "methods": {"SetFan": {"id": 1, "data_structure": {"in": {"type": "uint8"}, "out": {"type": "bool"}}}},
            "events": {"newWindEvent": {"id": 0x8001, "data_structure": {"out": {"type": "srp.apps.WindData"}}}},
        }
    },
}


def make_output_copy(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    for relative in (MANIFEST_PATH, DART_PATH):
        (out / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, out / relative)
    return out


def make_definitions_with_new_service(tmp_path: Path) -> Path:
    root = tmp_path / "someip"
    shutil.copytree(SUBMODULE_SOMEIP, root)
    (root / "wind_service").mkdir()
    (root / "wind_service" / "service.json").write_text(json.dumps(NEW_SERVICE), encoding="utf-8")
    return root


def test_should_exit_ok_when_the_committed_outputs_are_current():
    # given
    expected = EXIT_OK

    # when
    code = main(["--check"])

    # then
    assert code == expected


def test_should_exit_stale_and_print_a_diff_when_an_output_was_edited(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # given
    out = make_output_copy(tmp_path)
    manifest_path = out / MANIFEST_PATH
    manifest_path.write_text(manifest_path.read_text(encoding="utf-8").replace('"client_port": 10319,', '"client_port": 1,'), encoding="utf-8")
    expected = (EXIT_STALE, True)

    # when
    code = main(["--check", "--out", str(out)])

    # then
    assert (code, '-      "client_port": 1,\n' in capsys.readouterr().out) == expected


def test_should_exit_invalid_when_the_overlay_has_an_unknown_key(tmp_path: Path):
    # given
    overlay = tmp_path / "srp_app.json"
    overlay.write_text(json.dumps({"colour": "red"}), encoding="utf-8")
    out = make_output_copy(tmp_path)
    expected = EXIT_INVALID

    # when
    code = main(["--check", "--overlay", str(overlay), "--out", str(out)])

    # then
    assert code == expected


def test_should_generate_the_new_service_when_only_the_definition_changes(tmp_path: Path):
    # given
    definitions = make_definitions_with_new_service(tmp_path)
    out = tmp_path / "out"
    expected = {
        "manifest": (600, "windservice", ["setfan"], [("newwindevent", "WindData")], (("speed", "float32"), ("direction", "uint16"))),
        "dart": True,
    }

    # when
    main(["--definitions", str(definitions), "--out", str(out)])

    # then
    manifest = load_manifest(out / MANIFEST_PATH)
    wind = next(service for service in manifest.services if service.name == "WindService")
    dart = (out / DART_PATH).read_text(encoding="utf-8")
    assert {
        "manifest": (
            wind.id,
            wind.slug,
            [method.slug for method in wind.methods],
            [(event.slug, event.type) for event in wind.events],
            manifest.structs["WindData"],
        ),
        "dart": 'ServiceDef(name: "WindService", slug: "windservice", id: 600' in dart and 'fields: ["speed", "direction"]' in dart,
    } == expected
