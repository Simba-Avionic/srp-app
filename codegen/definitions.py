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
MAX_JSON_DEPTH = 32
JSON_TOO_DEEP = "the JSON nests too deeply"
JSON_DEPTH_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"?|([{}[\]])', re.DOTALL)
NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
# A struct field written as [primitive, length] is a fixed-length array; the manifest spells its type "uint8[768]".
ARRAY_TYPE = re.compile(r"(?P<element>[a-z0-9]+)\[(?P<length>[0-9]+)\]")
ARRAY_FORM_ITEMS = 2
MIN_ARRAY_LENGTH = 1
# A bound against typos: no SOME/IP message over UDP holds more elements than this.
MAX_ARRAY_LENGTH = 65_535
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
SUBMODULE_HINT = "run `git submodule update --init`"
DEFAULT_MAJOR_VERSION = 1
DEFAULT_MINOR_VERSION = 0


class DefinitionError(ValueError):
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
    ignored_defects: frozenset[str]


def slug(name: str) -> str:
    return name.lower()


def array_type(element: str, length: int) -> str:
    return f"{element}[{length}]"


def split_field_type(type_name: str) -> tuple[str, int | None]:
    match = ARRAY_TYPE.fullmatch(type_name)
    if match is None:
        return type_name, None
    return match["element"], int(match["length"])


def csv_column(service_name: str, event_name: str) -> str:
    return f"{slug(service_name)}{CSV_COLUMN_SEPARATOR}{slug(event_name)}"


def parse_json(text: str) -> Any:
    _check_json_depth(text)
    try:
        return json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_reject_constant, parse_float=_finite_float)
    except RecursionError as error:
        raise ValueError(JSON_TOO_DEEP) from error


def _check_json_depth(text: str) -> None:
    depth = 0
    for match in JSON_DEPTH_TOKEN.finditer(text):
        bracket = match.group(1)
        if bracket is None:
            continue
        if bracket in ("{", "["):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError(JSON_TOO_DEEP)
        else:
            depth = max(0, depth - 1)


def load_definitions(root: Path, known_defects: Iterable[str] = ()) -> Definitions:
    files = sorted(root.rglob("*.json"))
    if not files:
        raise DefinitionError(
            f"no SOME/IP definition files under {root} (is the system_definition submodule checked out? {SUBMODULE_HINT})"
        )
    reader = _Reader(frozenset(known_defects))
    for path in files:
        reader.read(path, root)
    reader.check_types()
    reader.check_across_services()
    return Definitions(
        services=reader.services(),
        structs={name: layout for name, (_, layout) in reader.structs.items()},
        ignored_defects=frozenset(reader.defects),
    )


def read_json(path: Path, where: str) -> Any:
    try:
        return parse_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise DefinitionError(f"{where}: cannot read: {error}") from error


def check_keys(
    entries: dict[str, Any], allowed: frozenset[str], where: str, dotted: str, tolerated: frozenset[str] = frozenset()
) -> set[str]:
    found = set()
    for key in entries:
        path = f"{dotted}.{key}" if dotted else key
        if key in allowed:
            continue
        if path not in tolerated:
            raise DefinitionError(f"{where}: unknown key {path} (allowed: {', '.join(sorted(allowed))})")
        found.add(path)
    return found


def require_object(value: Any, where: str, dotted: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DefinitionError(f"{where}: {dotted or 'the file'} must be an object, got {type(value).__name__}")
    return value


def require_text(value: Any, where: str, dotted: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DefinitionError(f"{where}: {dotted} must be a non-empty string, got {value!r}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise DefinitionError(f"{where}: {dotted} is not valid Unicode text: {value!r}") from error
    return value


def require_integer(value: Any, where: str, dotted: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise DefinitionError(f"{where}: {dotted} must be an integer from {low} to {high}, got {value!r}")
    return value


def require_unique(items: Iterable[tuple[object, str]], prefix: str, what: str) -> None:
    seen: dict[object, str] = {}
    for value, path in items:
        if value in seen:
            raise DefinitionError(f"{prefix}{path} and {seen[value]} share the {what} {value!r}")
        seen[value] = path


class _Reader:
    def __init__(self, known_defects: frozenset[str]) -> None:
        self._known = known_defects
        self._services: dict[str, tuple[str, Service]] = {}
        self.structs: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {}
        self.defects: set[str] = set()

    def read(self, path: Path, root: Path) -> None:
        where = str(path.relative_to(root.parent))
        document = read_json(path, where)
        self._keys(require_object(document, where, ""), FILE_KEYS, where, "")
        endian = document.get("endian", LITTLE_ENDIAN)
        if endian != LITTLE_ENDIAN:
            raise DefinitionError(f"{where}: endian {endian!r} is not supported (only {LITTLE_ENDIAN!r})")
        for name, fields in require_object(document.get("data_structure", {}), where, "data_structure").items():
            self._struct(name, fields, where)
        for name, body in require_object(document.get("someip", {}), where, "someip").items():
            if name in self._services:
                raise DefinitionError(f"{where}: someip.{name} is already defined in {self._services[name][0]}")
            self._services[name] = (where, self._service(name, body, where))

    def check_types(self) -> None:
        known = PRIMITIVES | {VOID} | self.structs.keys()
        for where, service in self._services.values():
            for method in service.methods:
                for direction, type_ in (("in", method.in_type), ("out", method.out_type)):
                    if type_ not in known:
                        raise DefinitionError(
                            f"{where}: someip.{service.name}.methods.{method.name}.data_structure.{direction}: unknown type {type_!r}"
                        )
            for event in service.events:
                if event.type not in known or event.type == VOID:
                    raise DefinitionError(
                        f"{where}: someip.{service.name}.events.{event.name}.data_structure.out: unknown or void type {event.type!r}"
                    )

    def check_across_services(self) -> None:
        located = [(f"{where}: someip.{service.name}", service) for where, service in self._services.values()]
        require_unique(((service.id, path) for path, service in located), "", "service_id")
        require_unique(((slug(service.name), path) for path, service in located), "", "lowercase name")
        columns = [
            (csv_column(service.name, event.name), f"{path}.events.{event.name}") for path, service in located for event in service.events
        ]
        require_unique(columns, "", "CSV column")

    def services(self) -> tuple[Service, ...]:
        return tuple(sorted((service for _, service in self._services.values()), key=lambda service: service.id))

    def _struct(self, name: str, fields: Any, where: str) -> None:
        dotted = f"data_structure.{name}"
        if not NAME_PATTERN.fullmatch(name) or name in PRIMITIVES or name == VOID:
            raise DefinitionError(f"{where}: {dotted}: name must match {NAME_PATTERN.pattern} and not be a primitive or {VOID}")
        fields = require_object(fields, where, dotted)
        if not fields:
            raise DefinitionError(f"{where}: {dotted} has no fields")
        layout = tuple((field, self._field_type(field, type_, where, f"{dotted}.{field}")) for field, type_ in fields.items())
        first_where, known = self.structs.setdefault(name, (where, layout))
        if known != layout:
            raise DefinitionError(f"{where}: {dotted} differs from the definition in {first_where}")

    def _field_type(self, field: str, type_: Any, where: str, dotted: str) -> str:
        _check_name(field, where, dotted)
        if isinstance(type_, list):
            return _array_field_type(type_, where, dotted)
        short = _short_type(require_text(type_, where, dotted))
        if short not in PRIMITIVES:
            raise DefinitionError(f"{where}: {dotted}: type {short!r} is not a primitive")
        return short

    def _service(self, name: str, body: Any, where: str) -> Service:
        dotted = f"someip.{name}"
        _check_name(name, where, dotted)
        if slug(name) in RESERVED_SERVICE_SLUGS:
            raise DefinitionError(f"{where}: {dotted}: the path /{slug(name)} is reserved by srp-app")
        body = require_object(body, where, dotted)
        self._keys(body, SERVICE_KEYS, where, dotted)
        methods = tuple(
            self._method(method_name, method, where, f"{dotted}.methods.{method_name}")
            for method_name, method in require_object(body.get("methods", {}), where, f"{dotted}.methods").items()
        )
        events = tuple(
            self._event(event_name, event, where, f"{dotted}.events.{event_name}")
            for event_name, event in require_object(body.get("events", {}), where, f"{dotted}.events").items()
        )
        file_prefix = f"{where}: "
        require_unique(((method.id, f"{dotted}.methods.{method.name}") for method in methods), file_prefix, "method id")
        require_unique(((event.id, f"{dotted}.events.{event.name}") for event in events), file_prefix, "event id")
        members = [(slug(method.name), f"{dotted}.methods.{method.name}") for method in methods]
        members += [(slug(event.name), f"{dotted}.events.{event.name}") for event in events]
        require_unique(members, file_prefix, "lowercase name")
        require_integer(body.get("minor_version", DEFAULT_MINOR_VERSION), where, f"{dotted}.minor_version", *MINOR_VERSION_RANGE)
        return Service(
            name=name,
            id=require_integer(body.get("service_id"), where, f"{dotted}.service_id", *SERVICE_ID_RANGE),
            major_version=require_integer(
                body.get("major_version", DEFAULT_MAJOR_VERSION), where, f"{dotted}.major_version", *MAJOR_VERSION_RANGE
            ),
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
            raise DefinitionError(f"{where}: {dotted}: the Socket.IO event {slug(name)!r} is reserved")
        type_ = self._payload(event, EVENT_DIRECTIONS, where, dotted)["out"]
        return Event(name=name, id=_id(event, where, dotted, *EVENT_ID_RANGE), type=type_)

    def _payload(self, entry: Any, directions: frozenset[str], where: str, dotted: str) -> dict[str, str]:
        entry = require_object(entry, where, dotted)
        self._keys(entry, MEMBER_KEYS, where, dotted)
        if not isinstance(entry.get("desc", ""), str):
            raise DefinitionError(f"{where}: {dotted}.desc must be a string, got {entry['desc']!r}")
        data_structure = require_object(entry.get("data_structure", {}), where, f"{dotted}.data_structure")
        self._keys(data_structure, directions, where, f"{dotted}.data_structure")
        types = {}
        for direction in sorted(directions):
            payload_path = f"{dotted}.data_structure.{direction}"
            payload = require_object(data_structure.get(direction, {"type": VOID}), where, payload_path)
            self._keys(payload, PAYLOAD_KEYS, where, payload_path)
            types[direction] = _short_type(require_text(payload.get("type"), where, f"{payload_path}.type"))
        return types

    def _keys(self, entries: dict[str, Any], allowed: frozenset[str], where: str, dotted: str) -> None:
        self.defects |= check_keys(entries, allowed, where, dotted, self._known)


def _check_name(name: str, where: str, dotted: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise DefinitionError(f"{where}: {dotted}: name must match {NAME_PATTERN.pattern}")


def _array_field_type(form: list[Any], where: str, dotted: str) -> str:
    if len(form) != ARRAY_FORM_ITEMS:
        raise DefinitionError(f"{where}: {dotted} must be [element type, length], got {form!r}")
    element = _short_type(require_text(form[0], where, f"{dotted}[0]"))
    if element not in PRIMITIVES:
        raise DefinitionError(f"{where}: {dotted}[0]: array element type {element!r} is not a primitive")
    length = require_integer(form[1], where, f"{dotted}[1]", MIN_ARRAY_LENGTH, MAX_ARRAY_LENGTH)
    return array_type(element, length)


def _short_type(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _id(entry: Any, where: str, dotted: str, low: int, high: int) -> int:
    return require_integer(require_object(entry, where, dotted).get("id"), where, f"{dotted}.id", low, high)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    entries: dict[str, Any] = {}
    for key, value in pairs:
        if key in entries:
            raise ValueError(f"duplicate key {key!r}")
        entries[key] = value
    return entries


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not a number")


def _finite_float(literal: str) -> float:
    value = float(literal)
    if not math.isfinite(value):
        raise ValueError(f"{literal} is not a finite number")
    return value
