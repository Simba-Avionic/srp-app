from __future__ import annotations

import json
import math
import struct
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from codegen.definitions import (
    BOOL,
    BYTE_ORDER,
    FLOAT_TYPES,
    INTEGER_RANGES,
    PRIMITIVE_FORMATS,
    PRIMITIVES,
    VOID,
    Definitions,
    Event,
    Method,
    Service,
    parse_json,
    slug,
)
from codegen.overlay import (
    CONTROL_BUTTONS,
    CONTROL_FORM,
    CONTROL_SEND,
    CONTROL_TEXT,
    MAX_PORT,
    EventOverlay,
    MethodOverlay,
    Option,
    Overlay,
    ServiceOverlay,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_RELATIVE_PATH = Path("generated/system.json")
MANIFEST_PATH = REPO_ROOT / MANIFEST_RELATIVE_PATH
DART_RELATIVE_PATH = Path("desktop/lib/generated/system.g.dart")
NUMERIC_TYPES = FLOAT_TYPES | INTEGER_RANGES.keys()
# Dart compiled to JavaScript holds integers as doubles; a larger option value would not compile for the web.
MAX_SAFE_INTEGER = 2**53 - 1


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class MethodSpec:
    name: str
    slug: str
    id: int
    in_type: str
    out_type: str
    control: str
    confirm: bool
    options: tuple[Option, ...]


@dataclass(frozen=True)
class EventSpec:
    name: str
    slug: str
    id: int
    type: str
    divisor: int | float | None
    unit: str | None
    smoothing: int | None
    max_age_ms: int | None


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    slug: str
    id: int
    major_version: int
    client_port: int
    eventgroup_id: int | None
    methods: tuple[MethodSpec, ...]
    events: tuple[EventSpec, ...]


@dataclass(frozen=True)
class Manifest:
    system_definition_commit: str
    structs: dict[str, tuple[tuple[str, str], ...]]
    services: tuple[ServiceSpec, ...]


def build_manifest(definitions: Definitions, overlay: Overlay, commit: str) -> Manifest:
    _check_overlay_names(definitions, overlay)
    stale = sorted(set(overlay.known_definition_defects) - definitions.ignored_defects)
    if stale:
        raise ManifestError(f"{overlay.source}: known_definition_defects lists {', '.join(stale)}, but the definition no longer has it")
    base = overlay.client_port_base
    if base + len(definitions.services) - 1 > MAX_PORT:
        raise ManifestError(f"{overlay.source}: client_port_base {base} leaves no room for {len(definitions.services)} services")
    return Manifest(
        system_definition_commit=commit,
        structs=dict(sorted(definitions.structs.items())),
        services=tuple(
            _service(service, overlay.services.get(service.name, ServiceOverlay()), base + index, overlay.source)
            for index, service in enumerate(definitions.services)
        ),
    )


def dump_manifest(manifest: Manifest) -> str:
    return json.dumps(asdict(manifest), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"


def load_manifest(path: Path) -> Manifest:
    try:
        document = parse_json(path.read_text(encoding="utf-8"))
        return Manifest(
            system_definition_commit=document["system_definition_commit"],
            structs={name: tuple((field, type_) for field, type_ in fields) for name, fields in document["structs"].items()},
            services=tuple(_service_from_json(service) for service in document["services"]),
        )
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        raise ManifestError(f"{path}: not a valid manifest ({error!r}); run `make generate`") from error


def check_value(type_name: str, value: Any, where: str) -> None:
    if type_name == BOOL:
        if not isinstance(value, bool) and not (isinstance(value, int) and value in (0, 1)):
            raise ValueError(f"{where}: {value!r} is not a bool (use true, false, 0 or 1)")
        return
    if type_name in INTEGER_RANGES:
        low, high = INTEGER_RANGES[type_name]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{where}: {value!r} is not a {type_name} ({low} to {high})")
        return
    if type_name in FLOAT_TYPES:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{where}: {value!r} is not a {type_name}")
        try:
            struct.pack(BYTE_ORDER + PRIMITIVE_FORMATS[type_name], float(value))
        except OverflowError as error:
            raise ValueError(f"{where}: {value!r} does not fit a {type_name}") from error
        if not math.isfinite(value):
            raise ValueError(f"{where}: {value!r} is not a finite number")
        return
    raise ValueError(f"{where}: type {type_name} takes no value")


def _check_overlay_names(definitions: Definitions, overlay: Overlay) -> None:
    services = {service.name: service for service in definitions.services}
    for service_name, service_overlay in overlay.services.items():
        service = services.get(service_name)
        if service is None:
            raise ManifestError(f"{overlay.source}: services.{service_name}: no such service (known: {', '.join(sorted(services))})")
        _check_members(
            service_overlay.methods, {method.name for method in service.methods}, f"{overlay.source}: services.{service_name}.methods"
        )
        _check_members(
            service_overlay.events, {event.name for event in service.events}, f"{overlay.source}: services.{service_name}.events"
        )


def _check_members(entries: dict[str, Any], known: set[str], dotted: str) -> None:
    for name in entries:
        if name not in known:
            raise ManifestError(f"{dotted}.{name}: no such member (known: {', '.join(sorted(known)) or 'none'})")


def _service(service: Service, overlay: ServiceOverlay, client_port: int, source: str) -> ServiceSpec:
    dotted = f"{source}: services.{service.name}"
    return ServiceSpec(
        name=service.name,
        slug=slug(service.name),
        id=service.id,
        major_version=service.major_version,
        client_port=client_port,
        eventgroup_id=min((event.id for event in service.events), default=None),
        methods=tuple(
            _method(method, overlay.methods.get(method.name, MethodOverlay()), f"{dotted}.methods.{method.name}")
            for method in service.methods
        ),
        events=tuple(
            _event(event, overlay.events.get(event.name, EventOverlay()), f"{dotted}.events.{event.name}") for event in service.events
        ),
    )


def _method(method: Method, overlay: MethodOverlay, dotted: str) -> MethodSpec:
    control = overlay.control or _default_control(method.in_type)
    if (control == CONTROL_SEND) != (method.in_type == VOID):
        raise ManifestError(f"{dotted}.control: {control} does not fit input type {method.in_type}")
    if control in {CONTROL_TEXT, CONTROL_BUTTONS} and method.in_type not in PRIMITIVES:
        raise ManifestError(f"{dotted}.control: {control} needs a primitive input, got {method.in_type}")
    if control == CONTROL_FORM and method.in_type in PRIMITIVES:
        raise ManifestError(f"{dotted}.control: {control} needs a struct input, got {method.in_type}")
    for index, option in enumerate(overlay.options):
        where = f"{dotted}.options[{index}].value"
        try:
            check_value(method.in_type, option.value, where)
        except ValueError as error:
            raise ManifestError(str(error)) from error
        if isinstance(option.value, int) and abs(option.value) > MAX_SAFE_INTEGER:
            raise ManifestError(f"{where}: {option.value!r} is beyond ±{MAX_SAFE_INTEGER}, the largest integer the web UI can hold")
    return MethodSpec(
        name=method.name,
        slug=slug(method.name),
        id=method.id,
        in_type=method.in_type,
        out_type=method.out_type,
        control=control,
        confirm=overlay.confirm,
        options=overlay.options,
    )


def _default_control(in_type: str) -> str:
    if in_type == VOID:
        return CONTROL_SEND
    if in_type in PRIMITIVES:
        return CONTROL_TEXT
    return CONTROL_FORM


def _event(event: Event, overlay: EventOverlay, dotted: str) -> EventSpec:
    for key, value in (("divisor", overlay.divisor), ("unit", overlay.unit), ("smoothing", overlay.smoothing)):
        if value is not None and event.type not in NUMERIC_TYPES:
            raise ManifestError(f"{dotted}.{key}: needs a numeric event, got {event.type}")
    if overlay.divisor is not None and event.type in FLOAT_TYPES:
        raise ManifestError(f"{dotted}.divisor: a {event.type} is already in engineering units")
    if overlay.divisor is not None and not _divisor_fits_float(overlay.divisor, event.type):
        raise ManifestError(f"{dotted}.divisor: scaling {event.type} by {overlay.divisor!r} does not fit a finite float")
    return EventSpec(
        name=event.name,
        slug=slug(event.name),
        id=event.id,
        type=event.type,
        divisor=overlay.divisor,
        unit=overlay.unit,
        smoothing=overlay.smoothing,
        max_age_ms=overlay.max_age_ms,
    )


def _divisor_fits_float(divisor: int | float, event_type: str) -> bool:
    try:
        return all(math.isfinite(bound / float(divisor)) for bound in INTEGER_RANGES[event_type])
    except OverflowError:
        return False


def _service_from_json(service: dict[str, Any]) -> ServiceSpec:
    return ServiceSpec(
        **{key: value for key, value in service.items() if key not in {"methods", "events"}},
        methods=tuple(
            MethodSpec(
                **{key: value for key, value in method.items() if key != "options"},
                options=tuple(Option(**option) for option in method["options"]),
            )
            for method in service["methods"]
        ),
        events=tuple(EventSpec(**event) for event in service["events"]),
    )
