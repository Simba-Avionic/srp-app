from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import load_definitions
from codegen.model import Manifest, ManifestError, build_manifest, dump_manifest, load_manifest
from codegen.overlay import load_overlay
from tests.manifest_helpers import REPO_OVERLAY, SUBMODULE_SOMEIP

pytestmark = pytest.mark.unit

COMMIT = "test-commit"
# Not srp_app.json, so errors are seen to name the file actually given.
OVERLAY_NAME = "other_overlay.json"


def make_service(service_id: int, methods: dict[str, Any] | None = None, events: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"service_id": service_id, "methods": methods or {}, "events": events or {}}


def make_event(event_id: int, type_name: str = "uint8") -> dict[str, Any]:
    return {"id": event_id, "data_structure": {"out": {"type": type_name}}}


def make_method(method_id: int, in_type: str) -> dict[str, Any]:
    return {"id": method_id, "data_structure": {"in": {"type": in_type}}}


def make_manifest(tmp_path: Path, files: dict[str, dict[str, Any]], overlay: dict[str, Any] | None = None) -> Manifest:
    root = tmp_path / "someip"
    root.mkdir()
    for name, document in files.items():
        (root / name).write_text(json.dumps(document), encoding="utf-8")
    overlay_path = tmp_path / OVERLAY_NAME
    overlay_path.write_text(json.dumps(overlay or {}), encoding="utf-8")
    return build_manifest(load_definitions(root), load_overlay(overlay_path), COMMIT)


def make_repo_manifest() -> Manifest:
    overlay = load_overlay(REPO_OVERLAY)
    return build_manifest(load_definitions(SUBMODULE_SOMEIP, overlay.known_definition_defects), overlay, COMMIT)


def test_should_number_client_ports_from_the_base_in_service_id_order_when_files_list_them_otherwise(tmp_path: Path):
    # given
    files = {"a.json": {"someip": {"High": make_service(700)}}, "b.json": {"someip": {"Low": make_service(600)}}}
    overlay = {"client_port_base": 20000}
    expected = [("Low", 600, 20000), ("High", 700, 20001)]

    # when
    manifest = make_manifest(tmp_path, files, overlay)

    # then
    assert [(service.name, service.id, service.client_port) for service in manifest.services] == expected


def test_should_use_the_lowest_event_id_as_eventgroup_when_the_service_has_events(tmp_path: Path):
    # given
    files = {
        "a.json": {
            "someip": {
                "Sensors": make_service(600, events={"late": make_event(0x8005), "early": make_event(0x8002)}),
                "Commands": make_service(601, methods={"Go": make_method(1, "void")}),
            }
        }
    }
    expected = {"Sensors": 0x8002, "Commands": None}

    # when
    manifest = make_manifest(tmp_path, files)

    # then
    assert {service.name: service.eventgroup_id for service in manifest.services} == expected


def test_should_default_to_send_for_void_input_and_text_otherwise_when_the_overlay_names_no_control(tmp_path: Path):
    # given
    files = {"a.json": {"someip": {"S": make_service(600, methods={"Go": make_method(1, "void"), "Set": make_method(2, "int16")})}}}
    expected = {"Go": "send", "Set": "text"}

    # when
    manifest = make_manifest(tmp_path, files)

    # then
    assert {method.name: method.control for method in manifest.services[0].methods} == expected


def test_should_refuse_a_method_when_its_input_is_a_struct(tmp_path: Path):
    # given
    files = {
        "a.json": {
            "data_structure": {"Point": {"x": "float32"}},
            "someip": {"S": make_service(600, methods={"Move": make_method(1, "Point")})},
        }
    }
    expected = f"{tmp_path / OVERLAY_NAME}: services.S.methods.Move.control: text needs a primitive input, got Point"

    # when
    with pytest.raises(ManifestError) as error:
        make_manifest(tmp_path, files)

    # then
    assert str(error.value) == expected


def test_should_write_sorted_keys_two_space_indent_and_a_trailing_newline_when_dumping(tmp_path: Path):
    # given
    files = {"a.json": {"someip": {"S": make_service(600, events={"newTemp": make_event(0x8001)})}}}
    manifest = make_manifest(tmp_path, files, {"services": {"S": {"events": {"newTemp": {"unit": "°C"}}}}})
    expected = """{
  "services": [
    {
      "client_port": 10319,
      "eventgroup_id": 32769,
      "events": [
        {
          "divisor": null,
          "id": 32769,
          "max_age_ms": null,
          "name": "newTemp",
          "slug": "newtemp",
          "smoothing": null,
          "type": "uint8",
          "unit": "°C"
        }
      ],
      "id": 600,
      "major_version": 1,
      "methods": [],
      "name": "S",
      "slug": "s"
    }
  ],
  "structs": {},
  "system_definition_commit": "test-commit"
}
"""

    # when
    dumped = dump_manifest(manifest)

    # then
    assert dumped == expected


def test_should_refuse_the_port_base_when_the_last_service_would_pass_the_highest_port(tmp_path: Path):
    # given
    files = {"a.json": {"someip": {"A": make_service(600), "B": make_service(601)}}}
    overlay = {"client_port_base": 65535}
    expected = f"{tmp_path / OVERLAY_NAME}: client_port_base 65535 leaves no room for 2 services"

    # when
    with pytest.raises(ManifestError) as error:
        make_manifest(tmp_path, files, overlay)

    # then
    assert str(error.value) == expected


def test_should_read_back_an_equal_manifest_when_loading_a_dump(tmp_path: Path):
    # given
    expected = make_repo_manifest()
    path = tmp_path / "system.json"
    path.write_text(dump_manifest(expected), encoding="utf-8")

    # when
    loaded = load_manifest(path)

    # then
    assert loaded == expected


def test_should_name_the_overlay_when_a_known_definition_defect_is_gone(tmp_path: Path):
    # given
    files = {"a.json": {"someip": {"S": make_service(600)}}}
    overlay = {"known_definition_defects": ["someip.S.Gone"]}
    expected = f"{tmp_path / OVERLAY_NAME}: known_definition_defects lists someip.S.Gone, but the definition no longer has it"

    # when
    with pytest.raises(ManifestError) as error:
        make_manifest(tmp_path, files, overlay)

    # then
    assert str(error.value) == expected


@pytest.mark.parametrize(
    "document",
    [
        pytest.param([], id="root-list"),
        pytest.param({"system_definition_commit": "c", "structs": [], "services": []}, id="structs-list"),
        pytest.param({"system_definition_commit": "c", "structs": None, "services": []}, id="structs-null"),
        pytest.param({"system_definition_commit": "c", "structs": {}, "services": [[]]}, id="service-entry-list"),
        pytest.param({"system_definition_commit": "c", "structs": {}, "services": [{"methods": [[]], "events": []}]}, id="method-list"),
    ],
)
def test_should_raise_a_manifest_error_naming_the_file_when_the_manifest_has_the_wrong_shape(tmp_path: Path, document: Any):
    # given
    path = tmp_path / "system.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    expected = (ManifestError, f"{path}: not a valid manifest")

    # when
    with pytest.raises(ValueError) as error:
        load_manifest(path)
    raised = (type(error.value), str(error.value).split(" (", 1)[0])

    # then
    assert raised == expected


@pytest.mark.parametrize("divisor", [pytest.param(1e-300, id="tiny-float"), pytest.param(10**400, id="huge-integer")])
def test_should_refuse_event_divisor_when_scaling_integer_extremes_overflows_float(tmp_path: Path, divisor: int | float):
    # given
    files = {"a.json": {"someip": {"S": make_service(600, events={"count": make_event(0x8001, "uint64")})}}}
    overlay = {"services": {"S": {"events": {"count": {"divisor": divisor}}}}}
    expected = f"{tmp_path / OVERLAY_NAME}: services.S.events.count.divisor: scaling uint64 by {divisor!r} does not fit a finite float"

    # when
    with pytest.raises(ManifestError) as error:
        make_manifest(tmp_path, files, overlay)

    # then
    assert str(error.value) == expected
