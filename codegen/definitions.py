from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

BYTE_ORDER = "<"
PRIMITIVE_FORMATS = {
    "bool": "?",
    "uint8": "B",
    "uint16": "H",
    "uint32": "I",
    "uint64": "Q",
    "int8": "b",
    "int16": "h",
    "int32": "i",
    "int64": "q",
    "float32": "f",
    "float64": "d",
}
PRIMITIVES = frozenset(PRIMITIVE_FORMATS)
BOOL = "bool"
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
VOID = "void"
FILE_KEYS = frozenset({"include", "package", "someip", "data_structure", "endian"})
SERVICE_KEYS = frozenset({"service_id", "major_version", "minor_version", "methods", "events"})
MEMBER_KEYS = frozenset({"id", "desc", "data_structure"})
METHOD_DIRECTIONS = frozenset({"in", "out"})
EVENT_DIRECTIONS = frozenset({"out"})
PAYLOAD_KEYS = frozenset({"type"})
LITTLE_ENDIAN = "little"
JSON_TOO_DEEP = "the JSON nests too deeply"
NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
# Paths the web build serves or the backend owns; a service slug equal to one would be shadowed.
# Names with a dot (index.html, socket.io, ...) are already ruled out by NAME_PATTERN.
RESERVED_SERVICE_SLUGS = frozenset({"admin", "save", "assets", "icons", "canvaskit", "docs", "redoc"})
# Socket.IO and its Python/Dart clients use these event names themselves; a generated event of that name would be swallowed.
RESERVED_EVENT_SLUGS = frozenset(
    {"connect", "connect_error", "disconnect", "disconnecting", "newlistener", "removelistener", "connected", "event_error"}
)
CSV_COLUMN_SEPARATOR = "_"
SERVICE_ID_RANGE = (1, 0xFFFE)
MAJOR_VERSION_RANGE = (0, 0xFF)
MINOR_VERSION_RANGE = (0, 0xFFFFFFFF)
METHOD_ID_RANGE = (0x0000, 0x7FFF)
EVENT_ID_RANGE = (0x8000, 0xFFFE)
DEFAULT_MAJOR_VERSION = 1
DEFAULT_MINOR_VERSION = 0


class InputError(ValueError):
    pass


@dataclass(frozen=True)
class Method:
    name: str
    id: int
    in_type: str
    out_type: str


@dataclass(frozen=True)
class Event:
    name: str
    id: int
    type: str


@dataclass(frozen=True)
class Service:
    name: str
    id: int
    major_version: int
    methods: tuple[Method, ...]
    events: tuple[Event, ...]


@dataclass(frozen=True)
class Definitions:
    services: tuple[Service, ...]
    structs: dict[str, tuple[tuple[str, str], ...]]


def slug(name: str) -> str:
    return name.lower()


def csv_column(service_name: str, event_name: str) -> str:
    return f"{slug(service_name)}{CSV_COLUMN_SEPARATOR}{slug(event_name)}"


def parse_json(text: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_reject_constant, parse_float=_finite_float)
    except RecursionError as error:
        raise ValueError(JSON_TOO_DEEP) from error


def load_definitions(root: Path, known_defects: Iterable[str] = ()) -> Definitions:
    files = sorted(root.rglob("*.json"))
    if not files:
        raise InputError(f"no SOME/IP definition files under {root}")
    reader = _Reader(frozenset(known_defects))
    for path in files:
        reader.read(path, root)
    reader.check_types()
    services = reader.services()
    _check_across_services(services)
    stale = sorted(set(known_defects) - reader.defects)
    if stale:
        raise InputError(f"known_definition_defects lists {', '.join(stale)}, but the definition no longer has it")
    return Definitions(services=services, structs={name: layout for name, (_, layout) in reader.structs.items()})


def mapping(value: Any, where: str, dotted: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InputError(f"{where}: {dotted or 'the file'} must be an object, got {type(value).__name__}")
    return value


def text(value: Any, where: str, dotted: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{where}: {dotted} must be a non-empty string, got {value!r}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InputError(f"{where}: {dotted} is not valid Unicode text: {value!r}") from error
    return value


def integer(value: Any, where: str, dotted: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InputError(f"{where}: {dotted} must be an integer from {low} to {high}, got {value!r}")
    return value


def require_unique(items: Iterable[tuple[object, str]], prefix: str, what: str) -> None:
    seen: dict[object, str] = {}
    for value, path in items:
        if value in seen:
            raise InputError(f"{prefix}{path} and {seen[value]} share the {what} {value!r}")
        seen[value] = path


class _Reader:
    def __init__(self, known_defects: frozenset[str]) -> None:
        self._known = known_defects
        self._services: dict[str, tuple[str, Service]] = {}
        self.structs: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {}
        self.defects: set[str] = set()

    def read(self, path: Path, root: Path) -> None:
        where = str(path.relative_to(root.parent))
        try:
            document = parse_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise InputError(f"{where}: cannot read: {error}") from error
        self._keys(mapping(document, where, ""), FILE_KEYS, where, "")
        endian = document.get("endian", LITTLE_ENDIAN)
        if endian != LITTLE_ENDIAN:
            raise InputError(f"{where}: endian {endian!r} is not supported (only {LITTLE_ENDIAN!r})")
        for name, fields in mapping(document.get("data_structure", {}), where, "data_structure").items():
            self._struct(name, fields, where)
        for name, body in mapping(document.get("someip", {}), where, "someip").items():
            if name in self._services:
                raise InputError(f"{where}: someip.{name} is already defined in {self._services[name][0]}")
            self._services[name] = (where, self._service(name, body, where))

    def check_types(self) -> None:
        known = PRIMITIVES | {VOID} | self.structs.keys()
        for where, service in self._services.values():
            for method in service.methods:
                for direction, type_ in (("in", method.in_type), ("out", method.out_type)):
                    if type_ not in known:
                        raise InputError(
                            f"{where}: someip.{service.name}.methods.{method.name}.data_structure.{direction}: unknown type {type_!r}"
                        )
            for event in service.events:
                if event.type not in known or event.type == VOID:
                    raise InputError(
                        f"{where}: someip.{service.name}.events.{event.name}.data_structure.out: unknown or void type {event.type!r}"
                    )

    def services(self) -> tuple[Service, ...]:
        return tuple(sorted((service for _, service in self._services.values()), key=lambda service: service.id))

    def _struct(self, name: str, fields: Any, where: str) -> None:
        dotted = f"data_structure.{name}"
        if not NAME_PATTERN.fullmatch(name) or name in PRIMITIVES or name == VOID:
            raise InputError(f"{where}: {dotted}: name must match {NAME_PATTERN.pattern} and not be a primitive or {VOID}")
        fields = mapping(fields, where, dotted)
        if not fields:
            raise InputError(f"{where}: {dotted} has no fields")
        layout = tuple((field, self._field_type(field, type_, where, f"{dotted}.{field}")) for field, type_ in fields.items())
        first_where, known = self.structs.setdefault(name, (where, layout))
        if known != layout:
            raise InputError(f"{where}: {dotted} differs from the definition in {first_where}")

    def _field_type(self, field: str, type_: Any, where: str, dotted: str) -> str:
        _check_name(field, where, dotted)
        short = _short_type(text(type_, where, dotted))
        if short not in PRIMITIVES:
            raise InputError(f"{where}: {dotted}: type {short!r} is not a primitive")
        return short

    def _service(self, name: str, body: Any, where: str) -> Service:
        dotted = f"someip.{name}"
        _check_name(name, where, dotted)
        if slug(name) in RESERVED_SERVICE_SLUGS:
            raise InputError(f"{where}: {dotted}: the path /{slug(name)} is reserved by srp-app")
        body = mapping(body, where, dotted)
        self._keys(body, SERVICE_KEYS, where, dotted)
        methods = tuple(
            self._method(method_name, method, where, f"{dotted}.methods.{method_name}")
            for method_name, method in mapping(body.get("methods", {}), where, f"{dotted}.methods").items()
        )
        events = tuple(
            self._event(event_name, event, where, f"{dotted}.events.{event_name}")
            for event_name, event in mapping(body.get("events", {}), where, f"{dotted}.events").items()
        )
        file_prefix = f"{where}: "
        require_unique(((method.id, f"{dotted}.methods.{method.name}") for method in methods), file_prefix, "method id")
        require_unique(((event.id, f"{dotted}.events.{event.name}") for event in events), file_prefix, "event id")
        members = [(slug(method.name), f"{dotted}.methods.{method.name}") for method in methods]
        members += [(slug(event.name), f"{dotted}.events.{event.name}") for event in events]
        require_unique(members, file_prefix, "lowercase name")
        integer(body.get("minor_version", DEFAULT_MINOR_VERSION), where, f"{dotted}.minor_version", *MINOR_VERSION_RANGE)
        return Service(
            name=name,
            id=integer(body.get("service_id"), where, f"{dotted}.service_id", *SERVICE_ID_RANGE),
            major_version=integer(body.get("major_version", DEFAULT_MAJOR_VERSION), where, f"{dotted}.major_version", *MAJOR_VERSION_RANGE),
            methods=tuple(sorted(methods, key=lambda method: method.id)),
            events=tuple(sorted(events, key=lambda event: event.id)),
        )

    def _method(self, name: str, method: Any, where: str, dotted: str) -> Method:
        _check_name(name, where, dotted)
        types = self._payload(method, METHOD_DIRECTIONS, where, dotted)
        return Method(name=name, id=_id(method, where, dotted, *METHOD_ID_RANGE), in_type=types["in"], out_type=types["out"])

    def _event(self, name: str, event: Any, where: str, dotted: str) -> Event:
        _check_name(name, where, dotted)
        if slug(name) in RESERVED_EVENT_SLUGS:
            raise InputError(f"{where}: {dotted}: the Socket.IO event {slug(name)!r} is reserved")
        type_ = self._payload(event, EVENT_DIRECTIONS, where, dotted)["out"]
        return Event(name=name, id=_id(event, where, dotted, *EVENT_ID_RANGE), type=type_)

    def _payload(self, entry: Any, directions: frozenset[str], where: str, dotted: str) -> dict[str, str]:
        entry = mapping(entry, where, dotted)
        self._keys(entry, MEMBER_KEYS, where, dotted)
        if not isinstance(entry.get("desc", ""), str):
            raise InputError(f"{where}: {dotted}.desc must be a string, got {entry['desc']!r}")
        data_structure = mapping(entry.get("data_structure", {}), where, f"{dotted}.data_structure")
        self._keys(data_structure, directions, where, f"{dotted}.data_structure")
        types = {}
        for direction in sorted(directions):
            payload_path = f"{dotted}.data_structure.{direction}"
            payload = mapping(data_structure.get(direction, {"type": VOID}), where, payload_path)
            self._keys(payload, PAYLOAD_KEYS, where, payload_path)
            types[direction] = _short_type(text(payload.get("type"), where, f"{payload_path}.type"))
        return types

    def _keys(self, entries: dict[str, Any], allowed: frozenset[str], where: str, dotted: str) -> None:
        for key in entries:
            if key in allowed:
                continue
            path = f"{dotted}.{key}" if dotted else key
            if path in self._known:
                self.defects.add(path)
                continue
            raise InputError(f"{where}: unknown key {path} (allowed: {', '.join(sorted(allowed))})")


def _check_across_services(services: tuple[Service, ...]) -> None:
    require_unique(((service.id, f"someip.{service.name}") for service in services), "", "service_id")
    require_unique(((slug(service.name), f"someip.{service.name}") for service in services), "", "lowercase name")
    columns = [
        (csv_column(service.name, event.name), f"someip.{service.name}.events.{event.name}")
        for service in services
        for event in service.events
    ]
    require_unique(columns, "", "CSV column")


def _check_name(name: str, where: str, dotted: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise InputError(f"{where}: {dotted}: name must match {NAME_PATTERN.pattern}")


def _short_type(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _id(entry: Any, where: str, dotted: str, low: int, high: int) -> int:
    return integer(mapping(entry, where, dotted).get("id"), where, f"{dotted}.id", low, high)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for key, value in pairs:
        if key in mapping:
            raise ValueError(f"duplicate key {key!r}")
        mapping[key] = value
    return mapping


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not a number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is not a finite number")
    return value
