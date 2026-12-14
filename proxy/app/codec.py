from __future__ import annotations

import math
import re
import struct
from collections.abc import Mapping, Sequence
from contextlib import suppress
from typing import Any

from codegen.definitions import BOOL, BYTE_ORDER, FLOAT_TYPES, INTEGER_RANGES, PRIMITIVE_FORMATS, VOID
from codegen.model import MethodSpec, check_value
from codegen.overlay import CONTROL_BUTTONS

# bool is read as a byte so that decode can reject anything but 0 and 1.
WIRE_BOOL_FORMAT = "B"
FLOAT32 = "float32"
WIRE_BOOLS = (0, 1)
FLOAT32_DIGITS = range(1, 10)
INTEGER_TEXT = re.compile(r"-?[0-9]+")
FLOAT_TEXT = re.compile(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")
BOOL_TEXT = {"true": True, "false": False, "0": False, "1": True}


class CodecError(ValueError):
    pass


class InputError(ValueError):
    pass


class Codec:
    def __init__(self, structs: Mapping[str, Sequence[tuple[str, str]]]):
        self._structs = structs

    def encode(self, type_name: str, value: Any) -> bytes:
        if type_name == VOID:
            return b""
        try:
            return _layout((type_name,)).pack(value)
        except (struct.error, OverflowError, TypeError) as error:
            raise CodecError(f"cannot encode {value!r} as {type_name}: {error}") from error

    def decode(self, type_name: str, payload: bytes) -> Any:
        field_types = self._field_types(type_name)
        layout = _layout(field_types)
        if len(payload) != layout.size:
            raise CodecError(f"{type_name} needs {layout.size} bytes, got {len(payload)}: {payload.hex()}")
        fields = zip(field_types, layout.unpack(payload), strict=True)
        values = [_decoded(field_type, value, type_name, payload) for field_type, value in fields]
        if type_name == VOID:
            return None
        if type_name in PRIMITIVE_FORMATS:
            return values[0]
        return values

    def _field_types(self, type_name: str) -> tuple[str, ...]:
        if type_name == VOID:
            return ()
        if type_name in PRIMITIVE_FORMATS:
            return (type_name,)
        fields = self._structs.get(type_name)
        if fields is None:
            raise CodecError(f"unknown type {type_name!r}")
        return tuple(field_type for _, field_type in fields)


def _layout(field_types: tuple[str, ...]) -> struct.Struct:
    formats = (WIRE_BOOL_FORMAT if field_type == BOOL else PRIMITIVE_FORMATS[field_type] for field_type in field_types)
    return struct.Struct(BYTE_ORDER + "".join(formats))


def _decoded(field_type: str, value: Any, type_name: str, payload: bytes) -> Any:
    if field_type == BOOL:
        if value not in WIRE_BOOLS:
            raise CodecError(f"{type_name}: a bool byte must be 0 or 1, got {payload.hex()}")
        return bool(value)
    if field_type in FLOAT_TYPES and not math.isfinite(value):
        return None
    if field_type == FLOAT32:
        return _shortest_float32(value)
    return value


def _shortest_float32(value: float) -> float:
    layout = struct.Struct(BYTE_ORDER + PRIMITIVE_FORMATS[FLOAT32])
    packed = layout.pack(value)
    for digits in FLOAT32_DIGITS:
        candidate = float(f"{value:.{digits}g}")
        # Near the float32 maximum a short decimal can round up past it, and pack refuses it.
        with suppress(OverflowError):
            if layout.pack(candidate) == packed:
                return candidate
    return value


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
    if type_name == BOOL:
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
    number = _integer_text(type_name, raw, where) if isinstance(raw, str) and INTEGER_TEXT.fullmatch(raw) else raw
    if isinstance(number, bool) or not isinstance(number, int):
        raise InputError(f"{where}: {raw!r} is not an integer")
    _check_range(type_name, number, where)
    return number


def _integer_text(type_name: str, raw: str, where: str) -> int:
    try:
        return int(raw)
    except ValueError as error:
        raise InputError(f"{where}: a {len(raw)}-digit number is not a {type_name}") from error


def _to_float(type_name: str, raw: object, where: str) -> float:
    number = float(raw) if isinstance(raw, str) and FLOAT_TEXT.fullmatch(raw) else raw
    if isinstance(number, bool) or not isinstance(number, int | float):
        raise InputError(f"{where}: {raw!r} is not a number")
    try:
        value = float(number)
    except OverflowError as error:
        raise InputError(f"{where}: {raw!r} does not fit a {type_name}") from error
    _check_range(type_name, value, where)
    return value


def _check_range(type_name: str, value: int | float, where: str) -> None:
    try:
        check_value(type_name, value, where)
    except ValueError as error:
        raise InputError(str(error)) from error


def _check_option(method: MethodSpec, value: Any) -> None:
    if method.control != CONTROL_BUTTONS:
        return
    allowed = [option.value for option in method.options]
    if value not in allowed:
        raise InputError(f"{method.slug}: {value!r} is not one of the options {allowed}")
