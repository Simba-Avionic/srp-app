"""Unit tests covering every SOME/IP dataclass and struct wire layout in proxy/app/dataclasses."""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import math
import struct
from pathlib import Path
from typing import Any

import pytest
from someipy.serialization import Bool, Float32, Sint16, SomeIpPayload, Uint8, Uint16

from proxy.app.dataclasses import structs as structs_mod

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DATACLASSES_DIR = REPO_ROOT / "proxy" / "app" / "dataclasses"

ALL_DATACLASS_FILES = sorted(DATACLASSES_DIR.glob("*_dataclass.py"))


def _discover_service_payload_classes() -> list[tuple[str, str, type[SomeIpPayload]]]:
    items: list[tuple[str, str, type[SomeIpPayload]]] = []
    for path in ALL_DATACLASS_FILES:
        mod_name = f"proxy.app.dataclasses.{path.stem}"
        mod = importlib.import_module(mod_name)
        for cls_name, cls in inspect.getmembers(mod, inspect.isclass):
            if cls.__module__ == mod_name and issubclass(cls, SomeIpPayload):
                items.append((path.stem, cls_name, cls))
    return items


ALL_PAYLOAD_CLASSES = _discover_service_payload_classes()

ALL_STRUCT_CLASSES = {
    name: cls
    for name, cls in inspect.getmembers(structs_mod, inspect.isclass)
    if cls.__module__ == structs_mod.__name__ and dataclasses.is_dataclass(cls)
}


def _classify_payload(cls: type[SomeIpPayload]) -> str:
    inst = cls()
    data = inst.data
    if isinstance(data, Bool):
        return "Bool"
    if isinstance(data, Uint8):
        return "Uint8"
    if isinstance(data, Sint16):
        return "Sint16"
    if isinstance(data, bytes):
        return "void"
    if type(data).__name__ in ALL_STRUCT_CLASSES:
        return f"struct:{type(data).__name__}"
    return f"unknown:{type(data).__name__}"


BOOL_PAYLOADS = [
    pytest.param(cls, id=f"{mod}.{name}")
    for mod, name, cls in ALL_PAYLOAD_CLASSES
    if _classify_payload(cls) == "Bool"
]
UINT8_PAYLOADS = [
    pytest.param(cls, id=f"{mod}.{name}")
    for mod, name, cls in ALL_PAYLOAD_CLASSES
    if _classify_payload(cls) == "Uint8"
]
SINT16_PAYLOADS = [
    pytest.param(cls, id=f"{mod}.{name}")
    for mod, name, cls in ALL_PAYLOAD_CLASSES
    if _classify_payload(cls) == "Sint16"
]
VOID_PAYLOADS = [
    pytest.param(cls, id=f"{mod}.{name}")
    for mod, name, cls in ALL_PAYLOAD_CLASSES
    if _classify_payload(cls) == "void"
]
STRUCT_WRAPPER_PAYLOADS = [
    pytest.param(cls, type(cls().data), id=f"{mod}.{name}")
    for mod, name, cls in ALL_PAYLOAD_CLASSES
    if _classify_payload(cls).startswith("struct:")
]


STRUCT_SPECS: dict[str, dict[str, Any]] = {
    "SysStatType": {
        "cls": structs_mod.SysStatType,
        "fmt": "<BBB",
        "size": 3,
        "fields": ("mem_usage", "cpu_usage", "disk_utilization"),
        "samples": [
            {"mem_usage": 0, "cpu_usage": 0, "disk_utilization": 0},
            {"mem_usage": 42, "cpu_usage": 75, "disk_utilization": 99},
            {"mem_usage": 255, "cpu_usage": 128, "disk_utilization": 1},
        ],
        "string_sample": {"mem_usage": "12", "cpu_usage": "34", "disk_utilization": "56"},
        "is_float": False,
    },
    "FcSysStatType": {
        "cls": structs_mod.FcSysStatType,
        "fmt": "<fff",
        "size": 12,
        "fields": ("mem_usage", "cpu_usage", "disk_utilization"),
        "samples": [
            {"mem_usage": 0.0, "cpu_usage": 0.0, "disk_utilization": 0.0},
            {"mem_usage": 51.25, "cpu_usage": 87.5, "disk_utilization": 12.75},
            {"mem_usage": -1.5, "cpu_usage": 100.0, "disk_utilization": 0.125},
        ],
        "string_sample": {"mem_usage": "22.5", "cpu_usage": "44.25", "disk_utilization": "66.75"},
        "is_float": True,
    },
    "BME280DataStructure": {
        "cls": structs_mod.BME280DataStructure,
        "fmt": "<fff",
        "size": 12,
        "fields": ("temperature", "humidity", "altitude"),
        "samples": [
            {"temperature": 0.0, "humidity": 0.0, "altitude": 0.0},
            {"temperature": 23.5, "humidity": 61.25, "altitude": 1420.75},
            {"temperature": -40.25, "humidity": 100.0, "altitude": -12.5},
        ],
        "string_sample": {"temperature": "-5.5", "humidity": "48.0", "altitude": "300.5"},
        "is_float": True,
    },
    "IMUDataStructure": {
        "cls": structs_mod.IMUDataStructure,
        "fmt": "<ffffff",
        "size": 24,
        "fields": (
            "gyroscope_x",
            "gyroscope_y",
            "gyroscope_z",
            "accel_x",
            "accel_y",
            "accel_z",
        ),
        "samples": [
            {
                "gyroscope_x": 0.0,
                "gyroscope_y": 0.0,
                "gyroscope_z": 0.0,
                "accel_x": 0.0,
                "accel_y": 0.0,
                "accel_z": 0.0,
            },
            {
                "gyroscope_x": -1.25,
                "gyroscope_y": 2.5,
                "gyroscope_z": -3.75,
                "accel_x": 0.125,
                "accel_y": -9.8125,
                "accel_z": 45.5,
            },
        ],
        "string_sample": {
            "gyroscope_x": "1.5",
            "gyroscope_y": "-2.5",
            "gyroscope_z": "3.0",
            "accel_x": "0.5",
            "accel_y": "-1.0",
            "accel_z": "9.8",
        },
        "is_float": True,
    },
    "GPSDataStructure": {
        "cls": structs_mod.GPSDataStructure,
        "fmt": "<fff",
        "size": 12,
        "fields": ("latitude", "longitude", "altitude"),
        "samples": [
            {"latitude": 0.0, "longitude": 0.0, "altitude": 0.0},
            {"latitude": 54.352, "longitude": 18.6466, "altitude": 2150.5},
            {"latitude": -33.8688, "longitude": -151.2093, "altitude": -5.0},
        ],
        "string_sample": {"latitude": "52.25", "longitude": "21.0", "altitude": "100.5"},
        "is_float": True,
    },
    "GPSRMCDataStructure": {
        "cls": structs_mod.GPSRMCDataStructure,
        "fmt": "<ffff",
        "size": 16,
        "fields": ("latitude", "longitude", "speed", "angle"),
        "samples": [
            {"latitude": 0.0, "longitude": 0.0, "speed": 0.0, "angle": 0.0},
            {"latitude": 54.352, "longitude": 18.6466, "speed": 312.5, "angle": 270.25},
            {"latitude": -12.5, "longitude": -77.0, "speed": 0.5, "angle": 359.75},
        ],
        "string_sample": {
            "latitude": "50.5",
            "longitude": "19.25",
            "speed": "120.0",
            "angle": "180.5",
        },
        "is_float": True,
    },
    "GPSVTGDataStructure": {
        "cls": structs_mod.GPSVTGDataStructure,
        "fmt": "<ff",
        "size": 8,
        "fields": ("trueCourse", "relativeSpeed"),
        "samples": [
            {"trueCourse": 0.0, "relativeSpeed": 0.0},
            {"trueCourse": 185.5, "relativeSpeed": 240.25},
            {"trueCourse": 359.75, "relativeSpeed": -1.5},
        ],
        "string_sample": {"trueCourse": "90.25", "relativeSpeed": "55.5"},
        "is_float": True,
    },
    "RadioDataType": {
        "cls": structs_mod.RadioDataType,
        "fmt": "<HHBBBBB",
        "size": 9,
        "fields": ("rxerrors", "fixed", "rssi", "remrssi", "txbuf", "noise", "remnoise"),
        "samples": [
            {
                "rxerrors": 0,
                "fixed": 0,
                "rssi": 0,
                "remrssi": 0,
                "txbuf": 0,
                "noise": 0,
                "remnoise": 0,
            },
            {
                "rxerrors": 0x1234,
                "fixed": 0xABCD,
                "rssi": 180,
                "remrssi": 175,
                "txbuf": 64,
                "noise": 22,
                "remnoise": 19,
            },
            {
                "rxerrors": 65535,
                "fixed": 65535,
                "rssi": 255,
                "remrssi": 255,
                "txbuf": 255,
                "noise": 255,
                "remnoise": 255,
            },
        ],
        "string_sample": {
            "rxerrors": "1024",
            "fixed": "512",
            "rssi": "99",
            "remrssi": "88",
            "txbuf": "77",
            "noise": "11",
            "remnoise": "10",
        },
        "is_float": False,
    },
}


def _pack_struct(spec: dict[str, Any], sample: dict[str, Any]) -> bytes:
    values = [sample[f] for f in spec["fields"]]
    return struct.pack(spec["fmt"], *values)


def test_all_17_service_dataclass_modules_and_8_structs_discovered():
    assert len(ALL_DATACLASS_FILES) == 17
    assert len(ALL_STRUCT_CLASSES) == 8
    assert set(ALL_STRUCT_CLASSES.keys()) == set(STRUCT_SPECS.keys())
    unknown = [
        (mod, name, _classify_payload(cls))
        for mod, name, cls in ALL_PAYLOAD_CLASSES
        if _classify_payload(cls).startswith("unknown:")
    ]
    assert unknown == [], f"Found unclassified payload classes: {unknown}"
    total_classified = (
        len(BOOL_PAYLOADS)
        + len(UINT8_PAYLOADS)
        + len(SINT16_PAYLOADS)
        + len(VOID_PAYLOADS)
        + len(STRUCT_WRAPPER_PAYLOADS)
    )
    assert total_classified == len(ALL_PAYLOAD_CLASSES)


@pytest.mark.parametrize("payload_cls", BOOL_PAYLOADS)
@pytest.mark.parametrize(
    ("raw_input", "expected_bool", "expected_bytes"),
    [
        (False, False, b"\x00"),
        (True, True, b"\x01"),
        (0, False, b"\x00"),
        (1, True, b"\x01"),
        ("", False, b"\x00"),
        ("1", True, b"\x01"),
    ],
)
def test_bool_payload_roundtrip(
    payload_cls: type[SomeIpPayload],
    raw_input: Any,
    expected_bool: bool,
    expected_bytes: bytes,
):
    obj = payload_cls()
    obj.from_json(raw_input)
    assert obj.data.value is expected_bool
    wire = obj.serialize()
    assert wire == expected_bytes
    assert len(wire) == 1

    decoded = payload_cls().deserialize(wire)
    assert decoded.data.value is expected_bool


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN WIRE BUG: Bool.from_json uses Python bool() so 'false' and '0' serialize as True",
)
@pytest.mark.parametrize("payload_cls", BOOL_PAYLOADS)
@pytest.mark.parametrize("falsy_str", ["false", "False", "0"])
def test_bool_payload_from_json_falsy_strings_should_serialize_false(
    payload_cls: type[SomeIpPayload], falsy_str: str
):
    obj = payload_cls()
    obj.from_json(falsy_str)
    assert obj.data.value is False
    assert obj.serialize() == b"\x00"


@pytest.mark.parametrize("payload_cls", BOOL_PAYLOADS)
def test_bool_payload_rejects_empty_wire(payload_cls: type[SomeIpPayload]):
    with pytest.raises(struct.error):
        payload_cls().deserialize(b"")


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN WIRE BUG: someipy Bool.deserialize silently ignores non-0/1 wire bytes (0x02..0xFF) instead of raising ValueError",
)
@pytest.mark.parametrize("invalid_byte", [b"\x02", b"\xff"])
def test_bool_deserialize_rejects_non_binary_wire_bytes(invalid_byte: bytes):
    with pytest.raises(ValueError):
        Bool().deserialize(invalid_byte)


@pytest.mark.parametrize("payload_cls", UINT8_PAYLOADS)
@pytest.mark.parametrize(
    ("raw_input", "expected_int"),
    [
        (0, 0),
        (1, 1),
        (64, 64),
        (127, 127),
        (255, 255),
        ("0", 0),
        ("1", 1),
        ("64", 64),
        ("255", 255),
    ],
)
def test_uint8_payload_roundtrip_and_boundaries(
    payload_cls: type[SomeIpPayload], raw_input: Any, expected_int: int
):
    obj = payload_cls()
    obj.from_json(raw_input)
    assert obj.data.value == expected_int
    wire = obj.serialize()
    assert wire == struct.pack("<B", expected_int)
    assert len(wire) == 1

    decoded = payload_cls().deserialize(wire)
    assert decoded.data.value == expected_int


@pytest.mark.parametrize("payload_cls", UINT8_PAYLOADS)
@pytest.mark.parametrize("bad_value", [-1, 256, 65535])
def test_uint8_payload_out_of_range_fails_serialize(
    payload_cls: type[SomeIpPayload], bad_value: int
):
    obj = payload_cls()
    obj.from_json(bad_value)
    with pytest.raises(struct.error):
        obj.serialize()


@pytest.mark.parametrize("payload_cls", UINT8_PAYLOADS)
def test_uint8_payload_invalid_inputs(payload_cls: type[SomeIpPayload]):
    with pytest.raises(ValueError):
        payload_cls().from_json("not_an_int")
    with pytest.raises(TypeError):
        payload_cls().from_json(None)
    with pytest.raises(struct.error):
        payload_cls().deserialize(b"")


@pytest.mark.parametrize("payload_cls", SINT16_PAYLOADS)
@pytest.mark.parametrize(
    ("raw_input", "expected_int"),
    [
        (-32768, -32768),
        (-1234, -1234),
        (-1, -1),
        (0, 0),
        (1, 1),
        (1234, 1234),
        (32767, 32767),
        ("-32768", -32768),
        ("0", 0),
        ("32767", 32767),
    ],
)
def test_sint16_payload_roundtrip_and_little_endian(
    payload_cls: type[SomeIpPayload], raw_input: Any, expected_int: int
):
    obj = payload_cls()
    obj.from_json(raw_input)
    assert obj.data.value == expected_int
    wire = obj.serialize()
    assert wire == struct.pack("<h", expected_int)
    assert len(wire) == 2

    decoded = payload_cls().deserialize(wire)
    assert decoded.data.value == expected_int


@pytest.mark.parametrize("payload_cls", SINT16_PAYLOADS)
@pytest.mark.parametrize("bad_value", [-32769, 32768, 100000])
def test_sint16_payload_out_of_range_fails_serialize(
    payload_cls: type[SomeIpPayload], bad_value: int
):
    obj = payload_cls()
    obj.from_json(bad_value)
    with pytest.raises(struct.error):
        obj.serialize()


@pytest.mark.parametrize("payload_cls", SINT16_PAYLOADS)
def test_sint16_payload_invalid_inputs_and_short_wire(payload_cls: type[SomeIpPayload]):
    with pytest.raises(ValueError):
        payload_cls().from_json("invalid")
    with pytest.raises(TypeError):
        payload_cls().from_json(None)
    for short_wire in (b"", b"\x01"):
        with pytest.raises(struct.error):
            payload_cls().deserialize(short_wire)


@pytest.mark.parametrize("payload_cls", VOID_PAYLOADS)
def test_void_payload_defaults_to_empty_bytes(payload_cls: type[SomeIpPayload]):
    obj = payload_cls()
    assert obj.data == b""


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN WIRE BUG: void payload classes define data: bytes = b'' on SomeIpPayload, raising AttributeError on serialize()",
)
@pytest.mark.parametrize("payload_cls", VOID_PAYLOADS)
def test_void_payload_serialize_should_return_empty_bytes(payload_cls: type[SomeIpPayload]):
    assert payload_cls().serialize() == b""


@pytest.mark.parametrize(("payload_cls", "struct_cls"), STRUCT_WRAPPER_PAYLOADS)
def test_struct_wrapper_from_json_and_deserialize(
    payload_cls: type[SomeIpPayload], struct_cls: type
):
    spec = STRUCT_SPECS[struct_cls.__name__]
    for sample in spec["samples"]:
        via_json = payload_cls()
        via_json.from_json(sample)

        wire = _pack_struct(spec, sample)
        assert len(wire) == spec["size"]

        wrapper = payload_cls()
        returned = wrapper.deserialize(wire)
        assert returned is wrapper

        for field_name in spec["fields"]:
            expected = sample[field_name]
            json_val = getattr(via_json.data, field_name).value
            wire_val = getattr(wrapper.data, field_name).value
            if spec["is_float"]:
                assert json_val == pytest.approx(expected, rel=1e-6, abs=1e-6)
                assert wire_val == pytest.approx(expected, rel=1e-6, abs=1e-6)
            else:
                assert json_val == expected
                assert wire_val == expected

    with pytest.raises(struct.error):
        payload_cls().deserialize(b"\x00" * (spec["size"] - 1))


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN WIRE BUG: structs.py classes do not implement serialize(), so wrapper.serialize() raises AttributeError",
)
@pytest.mark.parametrize(("payload_cls", "struct_cls"), STRUCT_WRAPPER_PAYLOADS)
def test_struct_wrapper_serialize_should_match_wire_layout(
    payload_cls: type[SomeIpPayload], struct_cls: type
):
    spec = STRUCT_SPECS[struct_cls.__name__]
    sample = spec["samples"][-1]
    wrapper = payload_cls()
    wrapper.from_json(sample)
    assert wrapper.serialize() == _pack_struct(spec, sample)


@pytest.mark.parametrize("struct_name", sorted(STRUCT_SPECS.keys()))
def test_struct_exact_wire_layout_and_field_serialization(struct_name: str):
    spec = STRUCT_SPECS[struct_name]
    struct_cls = spec["cls"]
    assert struct.calcsize(spec["fmt"]) == spec["size"]

    for sample in spec["samples"]:
        inst = struct_cls()
        inst.from_json(sample)

        # Verify concatenating each field's little-endian someipy serialization
        # matches struct.pack("<...") byte-for-byte
        concatenated = b"".join(
            getattr(inst, field_name).serialize() for field_name in spec["fields"]
        )
        expected_wire = _pack_struct(spec, sample)
        assert len(concatenated) == spec["size"]
        assert concatenated == expected_wire

        decoded = struct_cls()
        decoded.deserialize(expected_wire)
        for field_name in spec["fields"]:
            actual = getattr(decoded, field_name).value
            expected = sample[field_name]
            if spec["is_float"]:
                assert math.isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-6)
            else:
                assert actual == expected


@pytest.mark.parametrize("struct_name", sorted(STRUCT_SPECS.keys()))
def test_struct_string_coercion_and_error_handling(struct_name: str):
    spec = STRUCT_SPECS[struct_name]
    struct_cls = spec["cls"]

    # String coercion
    inst = struct_cls()
    inst.from_json(spec["string_sample"])
    for field_name, raw_str in spec["string_sample"].items():
        actual = getattr(inst, field_name).value
        if spec["is_float"]:
            assert actual == pytest.approx(float(raw_str), rel=1e-6)
        else:
            assert actual == int(raw_str)

    # Missing required field -> KeyError
    incomplete = dict(spec["string_sample"])
    incomplete.pop(spec["fields"][0])
    with pytest.raises(KeyError):
        struct_cls().from_json(incomplete)

    # Non-numeric value -> ValueError
    invalid = dict(spec["string_sample"])
    invalid[spec["fields"][0]] = "bad_value"
    with pytest.raises(ValueError):
        struct_cls().from_json(invalid)


@pytest.mark.parametrize("struct_name", sorted(STRUCT_SPECS.keys()))
def test_struct_truncated_payloads_rejected(struct_name: str):
    spec = STRUCT_SPECS[struct_name]
    struct_cls = spec["cls"]

    # Every length shorter than exact wire size must fail deserialization
    for bad_len in range(0, spec["size"]):
        with pytest.raises((struct.error, ValueError)):
            struct_cls().deserialize(b"\x00" * bad_len)


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN WIRE BUG: structs.py deserialize() slices payload without checking exact length, silently corrupting oversized payloads",
)
@pytest.mark.parametrize("struct_name", sorted(STRUCT_SPECS.keys()))
def test_struct_oversized_payload_must_raise_value_error(struct_name: str):
    spec = STRUCT_SPECS[struct_name]
    struct_cls = spec["cls"]
    sample = spec["samples"][-1]
    padded = _pack_struct(spec, sample) + b"\xde\xad\xbe\xef"
    with pytest.raises(ValueError):
        struct_cls().deserialize(padded)


@pytest.mark.parametrize("bad_u16", [-1, 65536, 100000])
def test_radio_data_type_uint16_field_overflow_raises_struct_error(bad_u16: int):
    radio = structs_mod.RadioDataType()
    radio.rxerrors.value = bad_u16
    with pytest.raises(struct.error):
        radio.rxerrors.serialize()

    radio2 = structs_mod.RadioDataType()
    radio2.fixed.value = bad_u16
    with pytest.raises(struct.error):
        radio2.fixed.serialize()


@pytest.mark.parametrize("bad_u8", [-1, 256, 1024])
def test_struct_uint8_field_overflow_raises_struct_error(bad_u8: int):
    radio = structs_mod.RadioDataType()
    radio.rssi.value = bad_u8
    with pytest.raises(struct.error):
        radio.rssi.serialize()

    stat = structs_mod.SysStatType()
    stat.mem_usage.value = bad_u8
    with pytest.raises(struct.error):
        stat.mem_usage.serialize()


def test_radio_data_type_little_endian_uint16_byte_order():
    # rxerrors=0x1234 -> 34 12, fixed=0xABCD -> cd ab, followed by 5 uint8 fields
    raw = bytes([0x34, 0x12, 0xCD, 0xAB, 0x10, 0x20, 0x30, 0x40, 0x50])
    assert len(raw) == 9
    decoded = structs_mod.RadioDataType()
    decoded.deserialize(raw)
    assert decoded.rxerrors.value == 0x1234
    assert decoded.fixed.value == 0xABCD
    assert decoded.rssi.value == 0x10
    assert decoded.remrssi.value == 0x20
    assert decoded.txbuf.value == 0x30
    assert decoded.noise.value == 0x40
    assert decoded.remnoise.value == 0x50
    assert isinstance(decoded.rxerrors, Uint16)
    assert isinstance(decoded.rssi, Uint8)


def test_float32_struct_special_edge_values_and_nan_inf_overflow():
    # +Inf, -Inf, -0.0 (preserving IEEE-754 sign bit via copysign)
    raw = struct.pack("<fff", float("inf"), float("-inf"), -0.0)
    decoded = structs_mod.BME280DataStructure()
    decoded.deserialize(raw)
    assert math.isinf(decoded.temperature.value) and decoded.temperature.value > 0
    assert math.isinf(decoded.humidity.value) and decoded.humidity.value < 0
    assert decoded.altitude.value == 0.0
    assert math.copysign(1.0, decoded.altitude.value) == -1.0
    assert isinstance(decoded.temperature, Float32)

    # NaN roundtrip across IEEE-754 Float32 struct fields
    nan_raw = struct.pack("<fff", float("nan"), float("inf"), float("-inf"))
    nan_decoded = structs_mod.GPSDataStructure()
    nan_decoded.deserialize(nan_raw)
    assert math.isnan(nan_decoded.latitude.value)
    assert math.isinf(nan_decoded.longitude.value) and nan_decoded.longitude.value > 0
    assert math.isinf(nan_decoded.altitude.value) and nan_decoded.altitude.value < 0

    # NaN / Inf serialization roundtrip on Float32
    f_nan = Float32()
    f_nan.value = float("nan")
    f_nan_back = Float32()
    f_nan_back.deserialize(f_nan.serialize())
    assert math.isnan(f_nan_back.value)

    f_inf = Float32()
    f_inf.value = float("inf")
    f_inf_back = Float32()
    f_inf_back.deserialize(f_inf.serialize())
    assert math.isinf(f_inf_back.value) and f_inf_back.value > 0

    # Float32 overflow (> ~3.4e38) must raise OverflowError on serialize()
    for huge in (1e39, -1e39):
        overflow_struct = structs_mod.BME280DataStructure()
        overflow_struct.temperature.value = huge
        with pytest.raises(OverflowError):
            overflow_struct.temperature.serialize()
