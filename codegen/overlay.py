from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONTROLS = frozenset({"send", "buttons", "text"})
NETWORK_KEYS = frozenset({"sd_multicast_ip", "sd_port", "client_port_base"})
TOP_KEYS = frozenset({"network", "known_definition_defects", "services"})
SERVICE_KEYS = frozenset({"methods", "events"})
METHOD_KEYS = frozenset({"control", "options", "confirm"})
OPTION_KEYS = frozenset({"label", "value", "confirm"})
EVENT_KEYS = frozenset({"divisor", "unit", "smoothing"})
DEFAULT_NETWORK = {"sd_multicast_ip": "224.224.224.245", "sd_port": 30490, "client_port_base": 10319}
MAX_PORT = 65535
MAX_SMOOTHING = 10_000


class OverlayError(ValueError):
    pass


@dataclass(frozen=True)
class Option:
    label: str
    value: int | float | bool
    confirm: bool


@dataclass(frozen=True)
class MethodOverlay:
    control: str | None = None
    options: tuple[Option, ...] = ()
    confirm: bool = False


@dataclass(frozen=True)
class EventOverlay:
    divisor: int | float | None = None
    unit: str | None = None
    smoothing: int | None = None


@dataclass(frozen=True)
class ServiceOverlay:
    methods: dict[str, MethodOverlay] = field(default_factory=dict)
    events: dict[str, EventOverlay] = field(default_factory=dict)


@dataclass(frozen=True)
class Network:
    sd_multicast_ip: str
    sd_port: int
    client_port_base: int


@dataclass(frozen=True)
class Overlay:
    network: Network
    known_definition_defects: tuple[str, ...]
    services: dict[str, ServiceOverlay]


def load_overlay(path: Path) -> Overlay:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise OverlayError(f"{path}: cannot read: {error}") from error
    try:
        return _overlay(document)
    except OverlayError as error:
        raise OverlayError(f"{path}: {error}") from error


def _overlay(document: Any) -> Overlay:
    _keys(document, TOP_KEYS, "")
    network = DEFAULT_NETWORK | _keys(document.get("network", {}), NETWORK_KEYS, "network")
    defects = document.get("known_definition_defects", [])
    if not isinstance(defects, list) or not all(isinstance(item, str) and item for item in defects):
        raise OverlayError("known_definition_defects must be a list of dotted paths")
    services = _keys(document.get("services", {}), None, "services")
    return Overlay(
        network=Network(
            sd_multicast_ip=_text(network["sd_multicast_ip"], "network.sd_multicast_ip"),
            sd_port=_integer(network["sd_port"], "network.sd_port", 1, MAX_PORT),
            client_port_base=_integer(network["client_port_base"], "network.client_port_base", 1, MAX_PORT),
        ),
        known_definition_defects=tuple(defects),
        services={name: _service(body, f"services.{name}") for name, body in services.items()},
    )


def _service(body: Any, dotted: str) -> ServiceOverlay:
    _keys(body, SERVICE_KEYS, dotted)
    methods = _keys(body.get("methods", {}), None, f"{dotted}.methods")
    events = _keys(body.get("events", {}), None, f"{dotted}.events")
    return ServiceOverlay(
        methods={name: _method(entry, f"{dotted}.methods.{name}") for name, entry in methods.items()},
        events={name: _event(entry, f"{dotted}.events.{name}") for name, entry in events.items()},
    )


def _method(entry: Any, dotted: str) -> MethodOverlay:
    _keys(entry, METHOD_KEYS, dotted)
    control = entry.get("control")
    if control is not None and control not in CONTROLS:
        raise OverlayError(f"{dotted}.control must be one of {', '.join(sorted(CONTROLS))}, got {control!r}")
    options = entry.get("options", [])
    if not isinstance(options, list):
        raise OverlayError(f"{dotted}.options must be a list")
    parsed = tuple(_option(option, f"{dotted}.options[{index}]") for index, option in enumerate(options))
    if (control == "buttons") != bool(parsed):
        raise OverlayError(f"{dotted}: options are required for control buttons and allowed only there")
    labels = [option.label for option in parsed]
    if len(set(labels)) != len(labels):
        raise OverlayError(f"{dotted}.options: labels must be unique")
    if "confirm" in entry and control == "buttons":
        raise OverlayError(f"{dotted}.confirm: set confirm on each option for control buttons")
    return MethodOverlay(control=control, options=parsed, confirm=_boolean(entry.get("confirm", False), f"{dotted}.confirm"))


def _option(option: Any, dotted: str) -> Option:
    _keys(option, OPTION_KEYS, dotted)
    if "label" not in option or "value" not in option:
        raise OverlayError(f"{dotted} needs label and value")
    value = option["value"]
    if not isinstance(value, int | float):
        raise OverlayError(f"{dotted}.value must be a number or boolean, got {value!r}")
    return Option(
        label=_text(option["label"], f"{dotted}.label"),
        value=value,
        confirm=_boolean(option.get("confirm", False), f"{dotted}.confirm"),
    )


def _event(entry: Any, dotted: str) -> EventOverlay:
    _keys(entry, EVENT_KEYS, dotted)
    divisor = entry.get("divisor")
    if divisor is not None and (isinstance(divisor, bool) or not isinstance(divisor, int | float) or divisor <= 0):
        raise OverlayError(f"{dotted}.divisor must be a positive number, got {divisor!r}")
    unit = entry.get("unit")
    smoothing = entry.get("smoothing")
    return EventOverlay(
        divisor=divisor,
        unit=None if unit is None else _text(unit, f"{dotted}.unit"),
        smoothing=None if smoothing is None else _integer(smoothing, f"{dotted}.smoothing", 2, MAX_SMOOTHING),
    )


def _keys(value: Any, allowed: frozenset[str] | None, dotted: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OverlayError(f"{dotted or 'the overlay'} must be an object, got {type(value).__name__}")
    if allowed is not None:
        for key in value:
            if key not in allowed:
                path = f"{dotted}.{key}" if dotted else key
                raise OverlayError(f"unknown key {path} (allowed: {', '.join(sorted(allowed))})")
    return value


def _text(value: Any, dotted: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OverlayError(f"{dotted} must be a non-empty string, got {value!r}")
    return value


def _boolean(value: Any, dotted: str) -> bool:
    if not isinstance(value, bool):
        raise OverlayError(f"{dotted} must be true or false, got {value!r}")
    return value


def _integer(value: Any, dotted: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise OverlayError(f"{dotted} must be an integer from {low} to {high}, got {value!r}")
    return value
