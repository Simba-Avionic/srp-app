"""The committed manifest is the system definition: read the raw submodule JSON independently and compare."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import load_definitions
from codegen.model import build_manifest
from codegen.overlay import load_overlay
from tests import manifest_helpers

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBMODULE_SOMEIP = REPO_ROOT / "system_definition" / "someip"
REPO_OVERLAY = REPO_ROOT / "srp_app.json"
VOID = "void"


def make_raw_definition() -> tuple[dict[str, Any], dict[str, Any]]:
    services: dict[str, Any] = {}
    structs: dict[str, Any] = {}
    for path in sorted(SUBMODULE_SOMEIP.rglob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for name, fields in document.get("data_structure", {}).items():
            structs[name] = tuple((field, make_short_type(type_name)) for field, type_name in fields.items())
        services.update(document.get("someip", {}))
    return services, structs


def make_short_type(type_name: str) -> str:
    return type_name.rsplit(".", 1)[-1]


def make_direction_type(entry: dict[str, Any], direction: str) -> str:
    return make_short_type(entry.get("data_structure", {}).get(direction, {}).get("type", VOID))


def test_should_equal_a_fresh_build_when_reading_the_committed_manifest():
    # given
    overlay = load_overlay(REPO_OVERLAY)
    definitions = load_definitions(SUBMODULE_SOMEIP, overlay.known_definition_defects)
    expected = build_manifest(definitions, overlay, manifest_helpers.manifest().system_definition_commit)

    # when
    committed = manifest_helpers.manifest()

    # then
    assert committed == expected


def test_should_list_every_definition_service_method_and_event_when_reading_the_manifest():
    # given
    raw_services, _ = make_raw_definition()
    expected = {
        name: (
            body["service_id"],
            body.get("major_version", 1),
            {
                method_name: (method["id"], make_direction_type(method, "in"), make_direction_type(method, "out"))
                for method_name, method in body.get("methods", {}).items()
            },
            {event_name: (event["id"], make_direction_type(event, "out")) for event_name, event in body.get("events", {}).items()},
        )
        for name, body in raw_services.items()
    }

    # when
    services = manifest_helpers.services()

    # then
    assert {
        service.name: (
            service.id,
            service.major_version,
            {method.name: (method.id, method.in_type, method.out_type) for method in service.methods},
            {event.name: (event.id, event.type) for event in service.events},
        )
        for service in services
    } == expected


def test_should_keep_every_struct_field_in_definition_order_when_reading_the_manifest():
    # given
    _, expected = make_raw_definition()

    # when
    structs = manifest_helpers.manifest().structs

    # then
    assert structs == expected
