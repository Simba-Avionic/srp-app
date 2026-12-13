from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from codegen.definitions import PRIMITIVES, VOID, Definitions, Event, Method, Service, slug
from codegen.overlay import MAX_PORT, EventOverlay, MethodOverlay, Option, Overlay, ServiceOverlay

INSTANCE_ID = 1
INTEGER_RANGES = {
    "uint8": (0, 2**8 - 1),
    "uint16": (0, 2**16 - 1),
    "uint32": (0, 2**32 - 1),
    "uint64": (0, 2**64 - 1),
    "int8": (-(2**7), 2**7 - 1),
    "int16": (-(2**15), 2**15 - 1),
    "int32": (-(2**31), 2**31 - 1),
    "int64": (-(2**63), 2**63 - 1),
}
FLOAT_TYPES = frozenset({"float32", "float64"})
NUMERIC_TYPES = FLOAT_TYPES | INTEGER_RANGES.keys()


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class NetworkSpec:
    sd_multicast_ip: str
    sd_port: int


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


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    slug: str
    id: int
    major_version: int
    instance_id: int
    client_port: int
    eventgroup_id: int | None
    methods: tuple[MethodSpec, ...]
    events: tuple[EventSpec, ...]


@dataclass(frozen=True)
class Manifest:
    system_definition_commit: str
    network: NetworkSpec
    structs: dict[str, tuple[tuple[str, str], ...]]
    services: tuple[ServiceSpec, ...]


def build_manifest(definitions: Definitions, overlay: Overlay, commit: str) -> Manifest:
    _check_overlay_names(definitions, overlay)
    network = overlay.network
    last_port = network.client_port_base + len(definitions.services) - 1
    if last_port > MAX_PORT:
        raise ManifestError(f"network.client_port_base {network.client_port_base} leaves no room for {len(definitions.services)} services")
    if network.client_port_base <= network.sd_port <= last_port:
        raise ManifestError(f"client ports {network.client_port_base}-{last_port} overlap network.sd_port {network.sd_port}")
    return Manifest(
        system_definition_commit=commit,
        network=NetworkSpec(sd_multicast_ip=network.sd_multicast_ip, sd_port=network.sd_port),
        structs=dict(sorted(definitions.structs.items())),
        services=tuple(
            _service(service, overlay.services.get(service.name, ServiceOverlay()), network.client_port_base + index)
            for index, service in enumerate(definitions.services)
        ),
    )


def dump_manifest(manifest: Manifest) -> str:
    return json.dumps(asdict(manifest), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load_manifest(path: Path) -> Manifest:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        return Manifest(
            system_definition_commit=document["system_definition_commit"],
            network=NetworkSpec(**document["network"]),
            structs={name: tuple((field, type_) for field, type_ in fields) for name, fields in document["structs"].items()},
            services=tuple(_service_from_json(service) for service in document["services"]),
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise ManifestError(f"{path}: not a valid manifest ({error!r}); run `make generate`") from error


def _check_overlay_names(definitions: Definitions, overlay: Overlay) -> None:
    services = {service.name: service for service in definitions.services}
    for service_name, service_overlay in overlay.services.items():
        service = services.get(service_name)
        if service is None:
            raise ManifestError(f"srp_app.json services.{service_name}: no such service (known: {', '.join(sorted(services))})")
        _check_members(service_overlay.methods, {method.name for method in service.methods}, f"services.{service_name}.methods")
        _check_members(service_overlay.events, {event.name for event in service.events}, f"services.{service_name}.events")


def _check_members(entries: dict[str, Any], known: set[str], dotted: str) -> None:
    for name in entries:
        if name not in known:
            raise ManifestError(f"srp_app.json {dotted}.{name}: no such member (known: {', '.join(sorted(known)) or 'none'})")


def _service(service: Service, overlay: ServiceOverlay, client_port: int) -> ServiceSpec:
    dotted = f"services.{service.name}"
    return ServiceSpec(
        name=service.name,
        slug=slug(service.name),
        id=service.id,
        major_version=service.major_version,
        instance_id=INSTANCE_ID,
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
    control = overlay.control or ("send" if method.in_type == VOID else "text")
    if (control == "send") != (method.in_type == VOID):
        raise ManifestError(f"srp_app.json {dotted}.control: {control} does not fit input type {method.in_type}")
    if control in {"text", "buttons"} and method.in_type not in PRIMITIVES:
        raise ManifestError(f"srp_app.json {dotted}.control: {control} needs a primitive input, got {method.in_type}")
    for index, option in enumerate(overlay.options):
        check_value(method.in_type, option.value, f"srp_app.json {dotted}.options[{index}].value")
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


def _event(event: Event, overlay: EventOverlay, dotted: str) -> EventSpec:
    if overlay.divisor is not None and event.type not in NUMERIC_TYPES:
        raise ManifestError(f"srp_app.json {dotted}.divisor: needs a numeric event, got {event.type}")
    if overlay.smoothing is not None and event.type not in NUMERIC_TYPES:
        raise ManifestError(f"srp_app.json {dotted}.smoothing: needs a numeric event, got {event.type}")
    return EventSpec(
        name=event.name,
        slug=slug(event.name),
        id=event.id,
        type=event.type,
        divisor=overlay.divisor,
        unit=overlay.unit,
        smoothing=overlay.smoothing,
    )


def check_value(type_name: str, value: Any, where: str) -> None:
    if type_name == "bool":
        if not isinstance(value, bool) and value not in (0, 1):
            raise ManifestError(f"{where}: {value!r} is not a bool (use true, false, 0 or 1)")
        return
    if type_name in INTEGER_RANGES:
        low, high = INTEGER_RANGES[type_name]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ManifestError(f"{where}: {value!r} is not a {type_name} ({low} to {high})")
        return
    if type_name in FLOAT_TYPES:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ManifestError(f"{where}: {value!r} is not a {type_name}")
        return
    raise ManifestError(f"{where}: type {type_name} takes no value")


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
