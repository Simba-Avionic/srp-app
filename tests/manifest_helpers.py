from __future__ import annotations

import json
import re
import struct
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import BOOL, BYTE_ORDER, FLOAT_TYPES, INTEGER_RANGES, PRIMITIVE_FORMATS, VOID, csv_column, split_field_type
from codegen.model import MANIFEST_PATH, REPO_ROOT, EventSpec, Manifest, MethodSpec, ServiceSpec, load_manifest
from codegen.overlay import CONTROL_BUTTONS, CONTROL_FORM, CONTROL_SEND

SUBMODULE_SOMEIP = REPO_ROOT / "system_definition" / "someip"
REPO_OVERLAY = REPO_ROOT / "srp_app.json"
CSV_TIMESTAMP_COLUMN = "timestamp"
# What a test types into every member of a form; a uint8 array typed like this is zero-filled by the UI.
FORM_MEMBER_SAMPLE = "1"
BYTE_ARRAY_ELEMENT = "uint8"
ZERO_FILL = "0"
# Deeper than CPython recurses, so JSON parsing hits RecursionError.
NESTING_DEEPER_THAN_PYTHON_RECURSES = 100_000
SCENARIO_START_S = 0.2
FLOAT32 = "float32"
FLOAT32_LAYOUT = struct.Struct("<f")
FLOAT32_MAX_DIGITS = 9
# Values past one byte, so a multi-byte integer is checked for byte order; a quarter is exact in float32.
SINGLE_BYTE_MAX = 255
# A 64-bit value past 32 bits, so a codec that reads only 4 of its 8 bytes gets it wrong.
THIRTY_TWO_BIT_MAX = 2**32 - 1
FLOAT_FRACTION = 0.25
# The value every test types into a text box, and posts to a method without options.
TEXT_CONTROL_SAMPLE = 1
SEND_LABEL = "send"
TEXT_LABEL = "text"
FORM_LABEL = "form"
WIRE_BOOL_FORMAT = "B"
# How both simulators log a call they received: "<Service>.<Method>(<argument>) called from <address>".
ECU_CALL_LINE = re.compile(r"\b(\w+\.\w+\([^)]*\)) called from \S+")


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


def method(service_name: str, method_name: str) -> MethodSpec:
    for candidate in service(service_name).methods:
        if candidate.name == method_name:
            return candidate
    raise KeyError(f"{MANIFEST_PATH} has no method {service_name}.{method_name}")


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
    """What both simulators answer every method with: true for bool, zero for a number, zeros for a struct, null for void."""
    structs = manifest().structs
    if out_type in structs:
        return [_zero(field_type) for _, field_type in structs[out_type]]
    if out_type == VOID:
        return None
    return True if out_type == BOOL else _zero(out_type)


def _zero(type_name: str) -> Any:
    """Zero as the backend decodes it: False for bool, 0.0 for a float, element by element for an array."""
    element, length = split_field_type(type_name)
    zero = False if element == BOOL else 0.0 if element in FLOAT_TYPES else 0
    return zero if length is None else [zero] * length


@dataclass(frozen=True)
class MethodCall:
    """One accepted call: a button option, a SEND without input, or the sample value for a text box."""

    service: ServiceSpec
    method: MethodSpec
    label: str
    value: Any
    argument: str

    @property
    def path(self) -> str:
        return method_path(self.service, self.method)

    @property
    def payload(self) -> dict[str, Any]:
        return method_payload(self.method, self.value)

    @property
    def ecu_call(self) -> str:
        return f"{self.service.name}.{self.method.name}({self.argument})"

    @property
    def reply(self) -> Any:
        return simulator_reply(self.method.out_type)

    @property
    def test_id(self) -> str:
        return f"{self.service.name}.{self.method.name}-{self.label}"


def method_calls() -> list[MethodCall]:
    calls = []
    for spec in services_with_methods():
        for method_spec in spec.methods:
            calls.extend(MethodCall(spec, method_spec, *accepted) for accepted in _accepted_values(method_spec))
    return calls


def _accepted_values(method_spec: MethodSpec) -> list[tuple[str, Any, str]]:
    """(label, value posted, argument as the simulator logs it) for each accepted call."""
    if method_spec.control == CONTROL_SEND:
        return [(SEND_LABEL, None, "")]
    if method_spec.control == CONTROL_BUTTONS:
        return [(option.label, option.value, ecu_argument(method_spec.in_type, option.value)) for option in method_spec.options]
    if method_spec.control == CONTROL_FORM:
        return [(FORM_LABEL, *form_sample(method_spec.in_type))]
    return [(TEXT_LABEL, TEXT_CONTROL_SAMPLE, ecu_argument(method_spec.in_type, TEXT_CONTROL_SAMPLE))]


def method_path(spec: ServiceSpec, method_spec: MethodSpec) -> str:
    return f"/{spec.slug}/{method_spec.slug}"


def method_payload(method_spec: MethodSpec, value: Any) -> dict[str, Any]:
    return {} if value is None else {method_spec.slug: value}


def ecu_call(spec: ServiceSpec, method_spec: MethodSpec, value: Any) -> str:
    """The call as the simulator logs it, e.g. ``ServoService.SetValve(1)``."""
    return f"{spec.name}.{method_spec.name}({ecu_argument(method_spec.in_type, value)})"


def ecu_argument(in_type: str, value: Any) -> str:
    """The argument as the simulator logs it after decoding: a float input arrives as a float (1 -> 1.0)."""
    if value is None:
        return ""
    return str(float(value)) if in_type in FLOAT_TYPES else str(value)


def ecu_calls(log_text: str) -> list[str]:
    """Every call the simulator logged, in order."""
    return ECU_CALL_LINE.findall(log_text)


def wire_payload(type_name: str, raw: Any) -> bytes:
    """The SOME/IP payload of a value, packed here with struct, so a codec bug cannot hide behind its own encoder."""
    fields = manifest().structs.get(type_name)
    if fields is None:
        return _pack(type_name, raw)
    return b"".join(_pack(field_type, raw[field]) for field, field_type in fields)


def _pack(type_name: str, value: Any) -> bytes:
    element, length = split_field_type(type_name)
    if length is not None:
        return b"".join(_pack(element, item) for item in value)
    wire_format = WIRE_BOOL_FORMAT if type_name == BOOL else PRIMITIVE_FORMATS[type_name]
    return struct.pack(BYTE_ORDER + wire_format, value)


@dataclass(frozen=True)
class TelemetrySample:
    """A value the simulator emits for one event, and what the backend must serve for it."""

    service: ServiceSpec
    event: EventSpec
    raw: Any
    served: Any

    @property
    def namespace(self) -> str:
        return f"/{self.service.slug}"

    @property
    def key(self) -> tuple[str, str]:
        return self.namespace, self.event.slug

    @property
    def csv_column(self) -> str:
        return csv_column(self.service.name, self.event.name)

    @property
    def scenario_entry(self) -> dict[str, Any]:
        return {"event": self.event.name, "value": self.raw, "seconds_after_start": SCENARIO_START_S}


def telemetry_samples() -> tuple[TelemetrySample, ...]:
    """One distinct value per event (and per struct field): signed types negative every other time, wide types past one byte."""
    samples: list[TelemetrySample] = []
    for spec in services():
        for event_spec in spec.events:
            samples.append(telemetry_sample(spec, event_spec, raw_value(event_spec.type, len(samples))))
    return tuple(samples)


def telemetry_sample(spec: ServiceSpec, event_spec: EventSpec, raw: Any) -> TelemetrySample:
    return TelemetrySample(spec, event_spec, raw, served_value(event_spec, raw))


def served_value(event_spec: EventSpec, raw: Any) -> Any:
    """A struct is served as a list in field order; a number with a divisor is divided by it."""
    fields = manifest().structs.get(event_spec.type)
    if fields is not None:
        return [_on_the_wire(field_type, raw[field]) for field, field_type in fields]
    value = _on_the_wire(event_spec.type, raw)
    if event_spec.divisor is None:
        return value
    return value / event_spec.divisor


def _on_the_wire(type_name: str, value: Any) -> Any:
    """A float32 arrives rounded to float32 and is served as the shortest decimal that rounds back to it."""
    element, length = split_field_type(type_name)
    if length is not None:
        return [_on_the_wire(element, item) for item in value]
    if type_name != FLOAT32:
        return value
    packed = FLOAT32_LAYOUT.pack(value)
    rounded = FLOAT32_LAYOUT.unpack(packed)[0]
    for digits in range(1, FLOAT32_MAX_DIGITS + 1):
        candidate = float(f"{rounded:.{digits}g}")
        if FLOAT32_LAYOUT.pack(candidate) == packed:
            return candidate
    return rounded


def raw_value(type_name: str, seed: int) -> Any:
    fields = manifest().structs.get(type_name)
    if fields is not None:
        return {field: _primitive_value(field_type, seed + position) for position, (field, field_type) in enumerate(fields)}
    return _primitive_value(type_name, seed)


def _primitive_value(type_name: str, seed: int) -> Any:
    element, length = split_field_type(type_name)
    if length is not None:
        return [_primitive_value(element, seed + index) for index in range(length)]
    if type_name == BOOL:
        return seed % 2 == 0
    negative = seed % 2 == 1
    if type_name in FLOAT_TYPES:
        magnitude: int | float = seed + 1 + FLOAT_FRACTION
        return -magnitude if negative else magnitude
    low, high = INTEGER_RANGES[type_name]
    if high > THIRTY_TWO_BIT_MAX:
        magnitude = THIRTY_TWO_BIT_MAX + 1 + seed
    elif high > SINGLE_BYTE_MAX:
        magnitude = SINGLE_BYTE_MAX + 1 + seed
    else:
        magnitude = 1 + seed % (min(high, -low or high) - 1)
    return -magnitude if negative and low < 0 else magnitude


def telemetry_scenario(samples: tuple[TelemetrySample, ...] | list[TelemetrySample]) -> dict[str, list[dict[str, Any]]]:
    scenario: dict[str, list[dict[str, Any]]] = {}
    for sample in samples:
        scenario.setdefault(sample.service.name, []).append(sample.scenario_entry)
    return scenario


def csv_recording_case() -> tuple[list[TelemetrySample], dict[str, str]]:
    """The events to emit while recording, and the exact text each event column must hold.

    The first scaled event carries 0, so a scaled zero is written "0.0"; the last event is never emitted, so its
    cell stays "" (never "None"). Both subjects are ones any definition has: scaled events are named by the overlay.
    """
    samples = telemetry_samples()
    zero_scaled = first_sample(is_scaled, "event with a divisor")
    unemitted = next(sample for sample in reversed(samples) if sample.key != zero_scaled.key)
    emitted = [
        telemetry_sample(sample.service, sample.event, 0) if sample.key == zero_scaled.key else sample
        for sample in samples
        if sample.key != unemitted.key
    ]
    cells = {
        **{sample.csv_column: str(sample.served) for sample in emitted},
        zero_scaled.csv_column: "0.0",
        unemitted.csv_column: "",
    }
    return emitted, cells


def first_of_each[Item](items: Iterable[Item], key: Callable[[Item], Hashable]) -> list[Item]:
    """The first item of each group, in order: e.g. the first event of each service."""
    firsts: dict[Hashable, Item] = {}
    for item in items:
        firsts.setdefault(key(item), item)
    return list(firsts.values())


def required(items: list[Any], what: str) -> list[Any]:
    """The subjects of a test; fails, never passes vacuously, when the definition has none."""
    if not items:
        pytest.fail(f"the system definition has no {what}, so this test has nothing to check; give it another subject")
    return items


def first_sample(matches: Callable[[TelemetrySample], bool], what: str) -> TelemetrySample:
    """The subject of a test that checks a generic behaviour on a member the overlay picks; fails, never skips, without one.

    Only for subjects srp_app.json names (scaled events). A behaviour of a type (bool, plain integer) is tested on a
    synthetic service instead, so removing every member of that type from the definition keeps the suites green.
    """
    for sample in telemetry_samples():
        if matches(sample):
            return sample
    pytest.fail(f"the system definition has no {what}, so this test has nothing to check; give it another subject")


def is_scaled(sample: TelemetrySample) -> bool:
    return sample.event.divisor is not None


def typed(value: Any) -> Any:
    """Pairs every value with its type, so True never equals 1 and 2.0 never equals 2."""
    if isinstance(value, dict):
        return {key: typed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [typed(item) for item in value]
    return type(value).__name__, value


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
