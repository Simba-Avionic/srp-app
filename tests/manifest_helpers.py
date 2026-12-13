"""The one way tests read generated/system.json, so expectations follow the system definition."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from codegen.model import EventSpec, Manifest, MethodSpec, ServiceSpec, load_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "generated" / "system.json"
CSV_TIMESTAMP_COLUMN = "timestamp"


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


def method(service_name: str, method_name: str) -> MethodSpec:
    for candidate in service(service_name).methods:
        if candidate.name == method_name:
            return candidate
    raise KeyError(f"{MANIFEST_PATH} has no method {service_name}.{method_name}")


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


def option_value(service_name: str, method_name: str, label: str) -> int | float | bool:
    for option in method(service_name, method_name).options:
        if option.label == label:
            return option.value
    raise KeyError(f"{MANIFEST_PATH} has no option {label!r} on {service_name}.{method_name}")
