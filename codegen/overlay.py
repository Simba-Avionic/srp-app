from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codegen.definitions import DefinitionError, check_keys, read_json, require_integer, require_object, require_text, require_unique

CONTROL_SEND = "send"
CONTROL_TEXT = "text"
CONTROL_BUTTONS = "buttons"
CONTROL_FORM = "form"
CONTROLS = frozenset({CONTROL_SEND, CONTROL_TEXT, CONTROL_BUTTONS, CONTROL_FORM})
TOP_KEYS = frozenset({"client_port_base", "known_definition_defects", "services"})
SERVICE_KEYS = frozenset({"methods", "events"})
METHOD_KEYS = frozenset({"control", "options", "confirm"})
OPTION_KEYS = frozenset({"label", "value", "confirm"})
EVENT_KEYS = frozenset({"divisor", "unit", "smoothing", "max_age_ms"})
DEFAULT_CLIENT_PORT_BASE = 10319
MAX_PORT = 65535
MIN_SMOOTHING = 2
MAX_SMOOTHING = 10_000
MIN_MAX_AGE_MS = 1
MAX_MAX_AGE_MS = 3_600_000
MIN_PORT = 1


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
    max_age_ms: int | None = None


@dataclass(frozen=True)
class ServiceOverlay:
    methods: dict[str, MethodOverlay] = field(default_factory=dict)
    events: dict[str, EventOverlay] = field(default_factory=dict)


@dataclass(frozen=True)
class Overlay:
    source: str
    client_port_base: int
    known_definition_defects: tuple[str, ...]
    services: dict[str, ServiceOverlay]


def load_overlay(path: Path) -> Overlay:
    where = str(path)
    document = require_object(read_json(path, where), where, "")
    check_keys(document, TOP_KEYS, where, "")
    defects = document.get("known_definition_defects", [])
    if not isinstance(defects, list) or not all(isinstance(item, str) and item for item in defects):
        raise DefinitionError(f"{where}: known_definition_defects must be a list of dotted paths")
    services = require_object(document.get("services", {}), where, "services")
    return Overlay(
        source=where,
        client_port_base=require_integer(
            document.get("client_port_base", DEFAULT_CLIENT_PORT_BASE), where, "client_port_base", MIN_PORT, MAX_PORT
        ),
        known_definition_defects=tuple(defects),
        services={name: _service(entry, where, f"services.{name}") for name, entry in services.items()},
    )


def _object_with_keys(value: Any, allowed: frozenset[str], where: str, dotted: str) -> dict[str, Any]:
    entries = require_object(value, where, dotted)
    check_keys(entries, allowed, where, dotted)
    return entries


def _service(body: Any, where: str, dotted: str) -> ServiceOverlay:
    body = _object_with_keys(body, SERVICE_KEYS, where, dotted)
    methods = require_object(body.get("methods", {}), where, f"{dotted}.methods")
    events = require_object(body.get("events", {}), where, f"{dotted}.events")
    return ServiceOverlay(
        methods={name: _method(entry, where, f"{dotted}.methods.{name}") for name, entry in methods.items()},
        events={name: _event(entry, where, f"{dotted}.events.{name}") for name, entry in events.items()},
    )


def _method(entry: Any, where: str, dotted: str) -> MethodOverlay:
    entry = _object_with_keys(entry, METHOD_KEYS, where, dotted)
    control = entry.get("control")
    if control is not None and (not isinstance(control, str) or control not in CONTROLS):
        raise DefinitionError(f"{where}: {dotted}.control must be one of {', '.join(sorted(CONTROLS))}, got {control!r}")
    options = entry.get("options", [])
    if not isinstance(options, list):
        raise DefinitionError(f"{where}: {dotted}.options must be a list")
    parsed = tuple(_option(option, where, f"{dotted}.options[{index}]") for index, option in enumerate(options))
    if (control == CONTROL_BUTTONS) != bool(parsed) or (control != CONTROL_BUTTONS and "options" in entry):
        raise DefinitionError(f"{where}: {dotted}: options are required for control buttons and allowed only there")
    file_prefix = f"{where}: "
    require_unique(
        ((_widget_key(option.label), f"{dotted}.options[{index}].label") for index, option in enumerate(parsed)), file_prefix, "widget key"
    )
    require_unique(((option.value, f"{dotted}.options[{index}].value") for index, option in enumerate(parsed)), file_prefix, "value")
    if "confirm" in entry and control == CONTROL_BUTTONS:
        raise DefinitionError(f"{where}: {dotted}.confirm: set confirm on each option for control buttons")
    return MethodOverlay(control=control, options=parsed, confirm=_boolean(entry.get("confirm", False), where, f"{dotted}.confirm"))


def _option(option: Any, where: str, dotted: str) -> Option:
    option = _object_with_keys(option, OPTION_KEYS, where, dotted)
    if "label" not in option or "value" not in option:
        raise DefinitionError(f"{where}: {dotted} needs label and value")
    label = require_text(option["label"], where, f"{dotted}.label")
    if not (label.isascii() and label.isprintable()):
        raise DefinitionError(f"{where}: {dotted}.label must be printable ASCII, got {label!r}")
    value = option["value"]
    if not isinstance(value, int | float):
        raise DefinitionError(f"{where}: {dotted}.value must be a number or boolean, got {value!r}")
    return Option(label=label, value=value, confirm=_boolean(option.get("confirm", False), where, f"{dotted}.confirm"))


def _widget_key(label: str) -> str:
    # Same as OptionDef.keySuffix in desktop/lib/data/system_model.dart; two labels with one key would share a widget key.
    return label.lower().replace(" ", "-")


def _boolean(value: Any, where: str, dotted: str) -> bool:
    if not isinstance(value, bool):
        raise DefinitionError(f"{where}: {dotted} must be true or false, got {value!r}")
    return value


def _event(entry: Any, where: str, dotted: str) -> EventOverlay:
    entry = _object_with_keys(entry, EVENT_KEYS, where, dotted)
    divisor = entry.get("divisor")
    if divisor is not None and (isinstance(divisor, bool) or not isinstance(divisor, int | float) or divisor <= 0):
        raise DefinitionError(f"{where}: {dotted}.divisor must be a positive number, got {divisor!r}")
    unit = entry.get("unit")
    smoothing = entry.get("smoothing")
    max_age_ms = entry.get("max_age_ms")
    return EventOverlay(
        divisor=divisor,
        unit=None if unit is None else require_text(unit, where, f"{dotted}.unit"),
        smoothing=None if smoothing is None else require_integer(smoothing, where, f"{dotted}.smoothing", MIN_SMOOTHING, MAX_SMOOTHING),
        max_age_ms=(
            None if max_age_ms is None else require_integer(max_age_ms, where, f"{dotted}.max_age_ms", MIN_MAX_AGE_MS, MAX_MAX_AGE_MS)
        ),
    )
