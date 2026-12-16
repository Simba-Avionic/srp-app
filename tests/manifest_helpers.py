from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from codegen.definitions import BOOL, FLOAT_TYPES, VOID, csv_column, split_field_type
from codegen.model import MANIFEST_PATH, REPO_ROOT, EventSpec, Manifest, ServiceSpec, load_manifest

SUBMODULE_SOMEIP = REPO_ROOT / "system_definition" / "someip"
REPO_OVERLAY = REPO_ROOT / "srp_app.json"
CSV_TIMESTAMP_COLUMN = "timestamp"
# What a test types into every member of a form; a uint8 array typed like this is zero-filled by the UI.
FORM_MEMBER_SAMPLE = "1"
BYTE_ARRAY_ELEMENT = "uint8"
ZERO_FILL = "0"
# Deeper than CPython recurses, so JSON parsing hits RecursionError.
NESTING_DEEPER_THAN_PYTHON_RECURSES = 100_000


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
    return tuple(f"/{spec.slug}" for spec in services())


def csv_columns() -> list[str]:
    return [CSV_TIMESTAMP_COLUMN] + [csv_column(spec.name, event_spec.name) for spec in services() for event_spec in spec.events]


def services_with_methods() -> tuple[ServiceSpec, ...]:
    return tuple(spec for spec in services() if spec.methods)


def form_sample(struct_name: str) -> tuple[dict[str, Any], str]:
    """A struct input as the form sends it when 1 is typed into every member: the REST body (strings)
    and how the simulators log the decoded struct. The form zero-fills a uint8 array typed as "1";
    any other array needs all its values typed."""
    body: dict[str, Any] = {}
    decoded: dict[str, Any] = {}
    for name, field_type in manifest().structs[struct_name]:
        element, length = split_field_type(field_type)
        one = True if element == BOOL else 1.0 if element in FLOAT_TYPES else 1
        if length is None:
            body[name], decoded[name] = FORM_MEMBER_SAMPLE, one
        elif element == BYTE_ARRAY_ELEMENT:
            body[name] = [FORM_MEMBER_SAMPLE] + [ZERO_FILL] * (length - 1)
            decoded[name] = [one] + [0] * (length - 1)
        else:
            body[name], decoded[name] = [FORM_MEMBER_SAMPLE] * length, [one] * length
    return body, str(decoded)


def simulator_reply(out_type: str) -> Any:
    """Both simulators answer true for bool and zeros otherwise; the backend sends a struct as a list of values."""
    fields = manifest().structs.get(out_type)
    if fields is None:
        return out_type == BOOL or 0
    reply: list[Any] = []
    for _, field_type in fields:
        element, length = split_field_type(field_type)
        zero = False if element == BOOL else 0
        reply.append(zero if length is None else [zero] * length)
    return reply


# Plain json on purpose: the tests must not trust codegen to read the definition.
def read_raw_definition(someip_root: Path = SUBMODULE_SOMEIP) -> tuple[dict[str, Any], dict[str, tuple[tuple[str, str], ...]]]:
    raw_services: dict[str, Any] = {}
    structs: dict[str, tuple[tuple[str, str], ...]] = {}
    for path in sorted(someip_root.rglob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for name, fields in document.get("data_structure", {}).items():
            structs[name] = tuple((field, raw_field_type(type_name)) for field, type_name in fields.items())
        raw_services.update(document.get("someip", {}))
    return raw_services, structs


def raw_field_type(type_name: str | list[Any]) -> str:
    if isinstance(type_name, list):
        element, length = type_name
        return f"{raw_short_type(element)}[{length}]"
    return raw_short_type(type_name)


def raw_short_type(type_name: str) -> str:
    return type_name.rsplit(".", 1)[-1]


def raw_payload_type(entry: dict[str, Any], direction: str) -> str:
    return raw_short_type(entry.get("data_structure", {}).get(direction, {}).get("type", VOID))


def scenario_mismatches(scenario: dict[str, list[dict[str, Any]]]) -> list[str]:
    events = {(spec.name, event_spec.name): event_spec for spec in services() for event_spec in spec.events}
    mismatches: list[str] = []
    for service_name, entries in scenario.items():
        for entry in entries:
            where = f"{service_name}.{entry['event']}"
            event_spec = events.get((service_name, entry["event"]))
            if event_spec is None:
                mismatches.append(f"{where}: {MANIFEST_PATH.name} has no such event")
                continue
            fields = [field for field, _ in manifest().structs.get(event_spec.type, ())]
            if fields and list(entry["value"]) != fields:
                mismatches.append(f"{where}: the scenario sends fields {list(entry['value'])}, the definition has {fields}")
    return mismatches
