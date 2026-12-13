"""The one way tests read generated/system.json, so expectations follow the system definition."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from codegen.model import MANIFEST_PATH, REPO_ROOT, EventSpec, Manifest, ServiceSpec, load_manifest

SUBMODULE_SOMEIP = REPO_ROOT / "system_definition" / "someip"
REPO_OVERLAY = REPO_ROOT / "srp_app.json"
CSV_TIMESTAMP_COLUMN = "timestamp"
VOID = "void"


@cache
def manifest() -> Manifest:
    return load_manifest(MANIFEST_PATH)


def services() -> tuple[ServiceSpec, ...]:
    return manifest().services


def service(name: str) -> ServiceSpec:
    for candidate in services():
        if candidate.name == name:
            return candidate
    raise KeyError(f"{MANIFEST_PATH} has no service {name!r}")


def event(service_name: str, event_name: str) -> EventSpec:
    for candidate in service(service_name).events:
        if candidate.name == event_name:
            return candidate
    raise KeyError(f"{MANIFEST_PATH} has no event {service_name}.{event_name}")


def namespaces() -> tuple[str, ...]:
    """Socket.IO namespaces, one per service, in id order."""
    return tuple(f"/{spec.slug}" for spec in services())


def csv_columns() -> list[str]:
    """CSV header: timestamp, then `<service slug>_<event slug>` for every event, services and events by id."""
    return [CSV_TIMESTAMP_COLUMN] + [f"{spec.slug}_{event_spec.slug}" for spec in services() for event_spec in spec.events]


def services_with_methods() -> tuple[ServiceSpec, ...]:
    return tuple(spec for spec in services() if spec.methods)


def read_raw_definition(someip_root: Path = SUBMODULE_SOMEIP) -> tuple[dict[str, Any], dict[str, tuple[tuple[str, str], ...]]]:
    """Services and structs of the definition, read with plain json so tests do not trust codegen to read it."""
    raw_services: dict[str, Any] = {}
    structs: dict[str, tuple[tuple[str, str], ...]] = {}
    for path in sorted(someip_root.rglob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for name, fields in document.get("data_structure", {}).items():
            structs[name] = tuple((field, raw_short_type(type_name)) for field, type_name in fields.items())
        raw_services.update(document.get("someip", {}))
    return raw_services, structs


def raw_short_type(type_name: str) -> str:
    return type_name.rsplit(".", 1)[-1]


def raw_payload_type(entry: dict[str, Any], direction: str) -> str:
    return raw_short_type(entry.get("data_structure", {}).get(direction, {}).get("type", VOID))
