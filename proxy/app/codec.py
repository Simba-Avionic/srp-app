from __future__ import annotations

import math
import re
import struct
from collections.abc import Mapping, Sequence
from typing import Any

from codegen.model import FLOAT_TYPES, INTEGER_RANGES, ManifestError, MethodSpec, check_value

VOID = "void"
BYTE_ORDER = "<"
FORMATS = {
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
INTEGER_TEXT = re.compile(r"-?[0-9]+")
FLOAT_TEXT = re.compile(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")
MAX_INTEGER_TEXT_LENGTH = 32
BOOL_TEXT = {"true": True, "false": False, "0": False, "1": True}


class CodecError(ValueError):
    pass


class InputError(ValueError):
    pass


class Codec:
    def __init__(self, structs: Mapping[str, Sequence[tuple[str, str]]]):
        self._structs = structs

    def encode(self, type_name: str, value: Any) -> bytes:
        layout = self._layout(type_name)
        try:
            if type_name == VOID:
                return b""
            if type_name in FORMATS:
                return layout.pack(value)
            return layout.pack(*value)
        except (struct.error, OverflowError, TypeError) as error:
            raise CodecError(f"cannot encode {value!r} as {type_name}: {error}") from error

    def decode(self, type_name: str, payload: bytes) -> Any:
        layout = self._layout(type_name)
        try:
            values = layout.unpack_from(payload)
        except struct.error as error:
            raise CodecError(f"{type_name} needs {layout.size} bytes, got {len(payload)}: {payload.hex()}") from error
        if type_name == VOID:
            return None
        if type_name in FORMATS:
            return values[0]
        return list(values)

    def _layout(self, type_name: str) -> struct.Struct:
        if type_name == VOID:
            return struct.Struct(BYTE_ORDER)
        if type_name in FORMATS:
            return struct.Struct(BYTE_ORDER + FORMATS[type_name])
        fields = self._structs.get(type_name)
        if fields is None:
            raise CodecError(f"unknown type {type_name!r}")
        return struct.Struct(BYTE_ORDER + "".join(FORMATS[field_type] for _, field_type in fields))


def parse_argument(method: MethodSpec, body: object) -> Any:
    if not isinstance(body, dict):
        raise InputError(f"{method.slug}: the body must be a JSON object, got {body!r}")
    if method.in_type == VOID:
        if body:
            raise InputError(f"{method.slug} takes no input; send {{}}, got keys {sorted(body)}")
        return None
    if list(body) != [method.slug]:
        raise InputError(f"{method.slug}: the body must have exactly the key {method.slug!r}, got keys {sorted(body)}")
    value = _convert(method.in_type, body[method.slug], method.slug)
    _check_option(method, value)
    return value


def _convert(type_name: str, raw: object, where: str) -> Any:
    if type_name == "bool":
        return _to_bool(raw, where)
    if type_name in INTEGER_RANGES:
        return _to_integer(type_name, raw, where)
    if type_name in FLOAT_TYPES:
        return _to_float(type_name, raw, where)
    raise InputError(f"{where}: input type {type_name} is not supported")


def _to_bool(raw: object, where: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str) and raw in BOOL_TEXT:
        return BOOL_TEXT[raw]
    raise InputError(f'{where}: {raw!r} is not a bool (use true, false, 0, 1, "true", "false", "0" or "1")')


def _to_integer(type_name: str, raw: object, where: str) -> int:
    number = int(raw) if isinstance(raw, str) and INTEGER_TEXT.fullmatch(raw) and len(raw) <= MAX_INTEGER_TEXT_LENGTH else raw
    if isinstance(number, bool) or not isinstance(number, int):
        raise InputError(f"{where}: {raw!r} is not an integer")
    _check_range(type_name, number, where)
    return number


def _to_float(type_name: str, raw: object, where: str) -> float:
    number = float(raw) if isinstance(raw, str) and FLOAT_TEXT.fullmatch(raw) else raw
    if isinstance(number, bool) or not isinstance(number, int | float):
        raise InputError(f"{where}: {raw!r} is not a number")
    value = float(number)
    if not math.isfinite(value):
        raise InputError(f"{where}: {raw!r} is not a finite number")
    _check_range(type_name, value, where)
    try:
        struct.pack(BYTE_ORDER + FORMATS[type_name], value)
    except OverflowError as error:
        raise InputError(f"{where}: {raw!r} does not fit a {type_name}") from error
    return value


def _check_range(type_name: str, value: int | float, where: str) -> None:
    try:
        check_value(type_name, value, where)
    except ManifestError as error:
        raise InputError(str(error)) from error


def _check_option(method: MethodSpec, value: Any) -> None:
    if method.control != "buttons":
        return
    allowed = [option.value for option in method.options]
    if value not in allowed:
        raise InputError(f"{method.slug}: {value!r} is not one of the options {allowed}")
