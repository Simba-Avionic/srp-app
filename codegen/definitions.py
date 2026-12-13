from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PRIMITIVES = frozenset({"bool", "uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64"})
VOID = "void"
FILE_KEYS = frozenset({"include", "package", "someip", "data_structure", "endian"})
SERVICE_KEYS = frozenset({"service_id", "major_version", "minor_version", "methods", "events"})
METHOD_KEYS = frozenset({"id", "desc", "data_structure"})
EVENT_KEYS = frozenset({"id", "desc", "data_structure"})
METHOD_DIRECTIONS = frozenset({"in", "out"})
EVENT_DIRECTIONS = frozenset({"out"})
PAYLOAD_KEYS = frozenset({"type"})
LITTLE_ENDIAN = "little"
NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
# Paths the web build serves or the backend owns; a service slug equal to one would be shadowed.
RESERVED_SERVICE_SLUGS = frozenset(
    {
        "admin",
        "save",
        "socket.io",
        "config.json",
        "assets",
        "icons",
        "canvaskit",
        "index.html",
        "main.dart.js",
        "flutter.js",
        "flutter_bootstrap.js",
        "flutter_service_worker.js",
        "manifest.json",
        "version.json",
        "favicon.png",
        "docs",
        "openapi.json",
        "redoc",
    }
)
METHOD_ID_RANGE = (0x0000, 0x7FFF)
EVENT_ID_RANGE = (0x8000, 0xFFFE)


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
    minor_version: int
    methods: tuple[Method, ...]
    events: tuple[Event, ...]


@dataclass(frozen=True)
class Definitions:
    services: tuple[Service, ...]
    structs: dict[str, tuple[tuple[str, str], ...]]
    defects: frozenset[str]


def short_type(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def slug(name: str) -> str:
    return name.lower()


def load_definitions(root: Path, known_defects: Iterable[str] = ()) -> Definitions:
    files = sorted(root.rglob("*.json"))
    if not files:
        raise DefinitionError(f"no SOME/IP definition files under {root}")
    reader = _Reader(frozenset(known_defects))
    for path in files:
        reader.read(path, root)
    definitions = Definitions(services=reader.services(), structs=reader.structs, defects=frozenset(reader.defects))
    _check_names(definitions)
    _check_types(definitions)
    _check_unique(definitions)
    stale = sorted(set(known_defects) - reader.defects)
    if stale:
        raise DefinitionError(f"known_definition_defects lists {', '.join(stale)}, but the definition no longer has it")
    return definitions


class _Reader:
    def __init__(self, known_defects: frozenset[str]) -> None:
        self._known = known_defects
        self._services: dict[str, tuple[Path, Service]] = {}
        self.structs: dict[str, tuple[tuple[str, str], ...]] = {}
        self._struct_files: dict[str, str] = {}
        self.defects: set[str] = set()

    def read(self, path: Path, root: Path) -> None:
        where = str(path.relative_to(root.parent) if root.parent in path.parents else path)
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DefinitionError(f"{where}: cannot read: {error}") from error
        _require_mapping(document, where, "")
        self._keys(document, FILE_KEYS, where, "")
        endian = document.get("endian", LITTLE_ENDIAN)
        if endian != LITTLE_ENDIAN:
            raise DefinitionError(f"{where}: endian {endian!r} is not supported (only {LITTLE_ENDIAN!r})")
        for name, fields in _mapping(document.get("data_structure", {}), where, "data_structure").items():
            self._struct(name, fields, where, path)
        for name, body in _mapping(document.get("someip", {}), where, "someip").items():
            if name in self._services:
                other = self._services[name][0]
                raise DefinitionError(f"{where}: someip.{name} is already defined in {other}")
            self._services[name] = (path, self._service(name, body, where))

    def services(self) -> tuple[Service, ...]:
        return tuple(sorted((service for _, service in self._services.values()), key=lambda service: service.id))

    def _struct(self, name: str, fields: Any, where: str, path: Path) -> None:
        dotted = f"data_structure.{name}"
        fields = _mapping(fields, where, dotted)
        if not fields:
            raise DefinitionError(f"{where}: {dotted} has no fields")
        layout = tuple((field, short_type(_text(type_, where, f"{dotted}.{field}"))) for field, type_ in fields.items())
        known = self.structs.setdefault(name, layout)
        if known != layout:
            raise DefinitionError(f"{where}: {dotted} differs from the definition in {self._struct_files[name]}")
        self._struct_files.setdefault(name, where)

    def _service(self, name: str, body: Any, where: str) -> Service:
        dotted = f"someip.{name}"
        body = _mapping(body, where, dotted)
        self._keys(body, SERVICE_KEYS, where, dotted)
        methods = tuple(
            Method(name=method_name, id=_id(method, where, f"{dotted}.methods.{method_name}", *METHOD_ID_RANGE), **types)
            for method_name, method in _mapping(body.get("methods", {}), where, f"{dotted}.methods").items()
            for types in [self._method_types(method, where, f"{dotted}.methods.{method_name}")]
        )
        events = tuple(
            Event(
                name=event_name,
                id=_id(event, where, f"{dotted}.events.{event_name}", *EVENT_ID_RANGE),
                type=self._payload(event, EVENT_KEYS, EVENT_DIRECTIONS, where, f"{dotted}.events.{event_name}")["out"],
            )
            for event_name, event in _mapping(body.get("events", {}), where, f"{dotted}.events").items()
        )
        return Service(
            name=name,
            id=_int(body.get("service_id"), where, f"{dotted}.service_id", 1, 0xFFFE),
            major_version=_int(body.get("major_version", 1), where, f"{dotted}.major_version", 0, 0xFF),
            minor_version=_int(body.get("minor_version", 0), where, f"{dotted}.minor_version", 0, 0xFFFFFFFF),
            methods=tuple(sorted(methods, key=lambda method: method.id)),
            events=tuple(sorted(events, key=lambda event: event.id)),
        )

    def _method_types(self, method: Any, where: str, dotted: str) -> dict[str, str]:
        types = self._payload(method, METHOD_KEYS, METHOD_DIRECTIONS, where, dotted)
        return {"in_type": types["in"], "out_type": types["out"]}

    def _payload(self, entry: Any, keys: frozenset[str], directions: frozenset[str], where: str, dotted: str) -> dict[str, str]:
        entry = _mapping(entry, where, dotted)
        self._keys(entry, keys, where, dotted)
        data_structure = _mapping(entry.get("data_structure", {}), where, f"{dotted}.data_structure")
        self._keys(data_structure, directions, where, f"{dotted}.data_structure")
        types = {}
        for direction in sorted(directions):
            payload_path = f"{dotted}.data_structure.{direction}"
            payload = _mapping(data_structure.get(direction, {"type": VOID}), where, payload_path)
            self._keys(payload, PAYLOAD_KEYS, where, payload_path)
            types[direction] = short_type(_text(payload.get("type"), where, f"{payload_path}.type"))
        return types

    def _keys(self, mapping: dict[str, Any], allowed: frozenset[str], where: str, dotted: str) -> None:
        for key in mapping:
            if key in allowed:
                continue
            path = f"{dotted}.{key}" if dotted else key
            if path in self._known:
                self.defects.add(path)
                continue
            raise DefinitionError(f"{where}: unknown key {path} (allowed: {', '.join(sorted(allowed))})")


def _check_types(definitions: Definitions) -> None:
    for struct_name, fields in definitions.structs.items():
        for field, type_ in fields:
            if type_ not in PRIMITIVES:
                raise DefinitionError(f"data_structure.{struct_name}.{field}: type {type_!r} is not a primitive")
    known = PRIMITIVES | {VOID} | definitions.structs.keys()
    for service in definitions.services:
        for method in service.methods:
            for direction, type_ in (("in", method.in_type), ("out", method.out_type)):
                if type_ not in known:
                    raise DefinitionError(f"someip.{service.name}.methods.{method.name}.data_structure.{direction}: unknown type {type_!r}")
        for event in service.events:
            if event.type not in known or event.type == VOID:
                raise DefinitionError(f"someip.{service.name}.events.{event.name}.data_structure.out: unknown or void type {event.type!r}")


def _check_names(definitions: Definitions) -> None:
    for service in definitions.services:
        dotted = f"someip.{service.name}"
        names = [(service.name, dotted)] + [(method.name, f"{dotted}.methods.{method.name}") for method in service.methods]
        names += [(event.name, f"{dotted}.events.{event.name}") for event in service.events]
        for name, path in names:
            if not NAME_PATTERN.fullmatch(name):
                raise DefinitionError(f"{path}: name must match {NAME_PATTERN.pattern}")
        if slug(service.name) in RESERVED_SERVICE_SLUGS:
            raise DefinitionError(f"{dotted}: the path /{slug(service.name)} is reserved by srp-app")


def _check_unique(definitions: Definitions) -> None:
    _unique(((service.id, f"someip.{service.name}") for service in definitions.services), "service_id")
    _unique(((slug(service.name), f"someip.{service.name}") for service in definitions.services), "lowercase name")
    for service in definitions.services:
        dotted = f"someip.{service.name}"
        _unique(((method.id, f"{dotted}.methods.{method.name}") for method in service.methods), "method id")
        _unique(((event.id, f"{dotted}.events.{event.name}") for event in service.events), "event id")
        members = [(slug(method.name), f"{dotted}.methods.{method.name}") for method in service.methods]
        members += [(slug(event.name), f"{dotted}.events.{event.name}") for event in service.events]
        _unique(members, "lowercase name")


def _unique(items: Iterable[tuple[object, str]], what: str) -> None:
    seen: dict[object, str] = {}
    for value, path in items:
        if value in seen:
            raise DefinitionError(f"{path} and {seen[value]} share the {what} {value!r}")
        seen[value] = path


def _mapping(value: Any, where: str, dotted: str) -> dict[str, Any]:
    _require_mapping(value, where, dotted)
    return value


def _require_mapping(value: Any, where: str, dotted: str) -> None:
    if not isinstance(value, dict):
        raise DefinitionError(f"{where}: {dotted or 'the file'} must be an object, got {type(value).__name__}")


def _text(value: Any, where: str, dotted: str) -> str:
    if not isinstance(value, str) or not value:
        raise DefinitionError(f"{where}: {dotted} must be a non-empty string, got {value!r}")
    return value


def _id(entry: Any, where: str, dotted: str, low: int, high: int) -> int:
    return _int(_mapping(entry, where, dotted).get("id"), where, f"{dotted}.id", low, high)


def _int(value: Any, where: str, dotted: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise DefinitionError(f"{where}: {dotted} must be an integer from {low} to {high}, got {value!r}")
    return value
