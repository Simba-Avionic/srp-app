from __future__ import annotations

import math
import struct
from typing import Any

import pytest

from codegen.model import MethodSpec, load_manifest
from codegen.overlay import Option
from proxy.app.codec import Codec, CodecError, InputError, parse_argument
from tests.manifest_helpers import MANIFEST_PATH

pytestmark = pytest.mark.unit

SLUG = "setvalue"
FLOAT32_MAX_BITS = 0x7F7FFFFF
FLOAT32_SIGN_BIT = 0x80000000
NEAR_MAXIMUM_PATTERNS = 2**14


def make_method(in_type: str, control: str = "text", option_values: tuple[Any, ...] = ()) -> MethodSpec:
    options = tuple(Option(label=f"OPTION{value}", value=value, confirm=False) for value in option_values)
    return MethodSpec(name="SetValue", slug=SLUG, id=1, in_type=in_type, out_type="bool", control=control, confirm=False, options=options)


def make_codec() -> Codec:
    return Codec(load_manifest(MANIFEST_PATH).structs)


@pytest.mark.parametrize(
    ("in_type", "raw", "expected"),
    [
        ("uint8", 7, 7),
        ("uint8", "7", 7),
        ("int16", "-300", -300),
        ("int16", -300, -300),
        ("uint64", str(2**64 - 1), 2**64 - 1),
        ("uint64", "0" * 40 + "1", 1),
        ("bool", True, True),
        ("bool", False, False),
        ("bool", 0, False),
        ("bool", 1, True),
        ("bool", "true", True),
        ("bool", "false", False),
        ("bool", "0", False),
        ("bool", "1", True),
        ("float32", 1.5, 1.5),
        ("float32", 2, 2.0),
        ("float64", "-2.5e3", -2500.0),
        ("float64", ".5", 0.5),
    ],
)
def test_should_accept_the_value_when_it_is_an_allowed_form_of_the_input_type(in_type: str, raw: Any, expected: Any):
    # given
    method = make_method(in_type)

    # when
    value = parse_argument(method, {SLUG: raw})

    # then
    assert (value, type(value)) == (expected, type(expected))


def test_should_return_none_when_a_void_method_gets_an_empty_body():
    # given
    method = make_method("void", control="send")
    expected = None

    # when
    value = parse_argument(method, {})

    # then
    assert value == expected


def test_should_accept_the_value_when_it_matches_a_button_option():
    # given
    method = make_method("uint8", control="buttons", option_values=(1, 0))
    expected = 0

    # when
    value = parse_argument(method, {SLUG: "0"})

    # then
    assert value == expected


@pytest.mark.parametrize(
    ("in_type", "raw", "expected"),
    [
        ("uint8", 1.9, "setvalue: 1.9 is not an integer"),
        ("uint8", 2.0, "setvalue: 2.0 is not an integer"),
        ("uint8", True, "setvalue: True is not an integer"),
        ("uint8", "+3", "setvalue: '+3' is not an integer"),
        ("uint8", " 2 ", "setvalue: ' 2 ' is not an integer"),
        ("uint8", "٣", "setvalue: '٣' is not an integer"),
        ("uint8", "1.0", "setvalue: '1.0' is not an integer"),
        ("uint8", None, "setvalue: None is not an integer"),
        ("uint8", 256, "setvalue: 256 is not a uint8 (0 to 255)"),
        ("uint8", "-1", "setvalue: -1 is not a uint8 (0 to 255)"),
        ("int8", -129, "setvalue: -129 is not a int8 (-128 to 127)"),
        ("bool", 2, 'setvalue: 2 is not a bool (use true, false, 0, 1, "true", "false", "0" or "1")'),
        ("bool", "yes", 'setvalue: \'yes\' is not a bool (use true, false, 0, 1, "true", "false", "0" or "1")'),
        ("bool", 1.0, 'setvalue: 1.0 is not a bool (use true, false, 0, 1, "true", "false", "0" or "1")'),
        ("float32", True, "setvalue: True is not a number"),
        ("float32", "nan", "setvalue: 'nan' is not a number"),
        ("float32", "1e999", "setvalue: inf is not a finite number"),
        ("float32", 1e39, "setvalue: 1e+39 does not fit a float32"),
        ("float32", 10**400, f"setvalue: {10**400!r} does not fit a float32"),
        ("uint64", "9" * 33, f"setvalue: {'9' * 33} is not a uint64 (0 to {2**64 - 1})"),
        ("uint64", "9" * 5000, "setvalue: a 5000-digit number is not a uint64"),
        ("float64", " 2 ", "setvalue: ' 2 ' is not a number"),
    ],
)
def test_should_reject_the_value_when_it_is_not_an_allowed_form_of_the_input_type(in_type: str, raw: Any, expected: str):
    # given
    method = make_method(in_type)

    # when
    with pytest.raises(InputError) as error:
        parse_argument(method, {SLUG: raw})

    # then
    assert str(error.value) == expected


@pytest.mark.parametrize(
    ("in_type", "control", "body", "expected"),
    [
        ("uint8", "text", [1], "setvalue: the body must be a JSON object, got [1]"),
        ("uint8", "text", "1", "setvalue: the body must be a JSON object, got '1'"),
        ("uint8", "text", {}, "setvalue: the body must have exactly the key 'setvalue', got keys []"),
        ("uint8", "text", {"other": 1}, "setvalue: the body must have exactly the key 'setvalue', got keys ['other']"),
        ("uint8", "text", {SLUG: 1, "extra": 2}, "setvalue: the body must have exactly the key 'setvalue', got keys ['extra', 'setvalue']"),
        ("void", "send", {"setvalue": 1}, "setvalue takes no input; send {}, got keys ['setvalue']"),
    ],
)
def test_should_reject_the_body_when_its_keys_do_not_fit_the_method(in_type: str, control: str, body: object, expected: str):
    # given
    method = make_method(in_type, control=control)

    # when
    with pytest.raises(InputError) as error:
        parse_argument(method, body)

    # then
    assert str(error.value) == expected


def test_should_reject_the_value_when_it_is_not_a_button_option():
    # given
    method = make_method("uint8", control="buttons", option_values=(1, 0))
    expected = "setvalue: 7 is not one of the options [1, 0]"

    # when
    with pytest.raises(InputError) as error:
        parse_argument(method, {SLUG: 7})

    # then
    assert str(error.value) == expected


@pytest.mark.parametrize(
    ("type_name", "value", "payload"),
    [
        ("void", None, b""),
        ("bool", True, b"\x01"),
        ("uint8", 200, b"\xc8"),
        ("int16", -123, b"\x85\xff"),
        ("uint16", 300, b"\x2c\x01"),
        ("int32", -70000, struct.pack("<i", -70000)),
        ("uint64", 2**64 - 1, b"\xff" * 8),
        ("float32", 1.5, b"\x00\x00\xc0\x3f"),
        ("float32", 52.229675, struct.pack("<f", 52.2296756)),
        ("float32", -7.276e-42, struct.pack("<I", 0x80001448)),
        ("float64", 2.25, struct.pack("<d", 2.25)),
    ],
)
def test_should_encode_little_endian_and_decode_back_when_the_type_is_known(type_name: str, value: Any, payload: bytes):
    # given
    codec = make_codec()
    expected = (payload, value)

    # when
    encoded = codec.encode(type_name, value)
    decoded = codec.decode(type_name, encoded)

    # then
    assert (encoded, decoded) == expected


@pytest.mark.parametrize(
    ("type_name", "payload", "expected"),
    [
        ("SysStatType", struct.pack("<fff", 12.5, 50.0, 0.25), [12.5, 50.0, 0.25]),
        ("RadioDataType", struct.pack("<HHBBBBB", 1, 2, 3, 4, 5, 6, 7), [1, 2, 3, 4, 5, 6, 7]),
        ("GPSDataStructure", struct.pack("<fff", 52.2296756, 21.0122287, 110.5), [52.229675, 21.012228, 110.5]),
        ("float32", struct.pack("<f", math.nan), None),
        ("float64", struct.pack("<d", -math.inf), None),
        ("GPSDataStructure", struct.pack("<fff", 1.5, math.inf, 2.5), [1.5, None, 2.5]),
        ("float32", struct.pack("<I", FLOAT32_MAX_BITS), 3.4028235e38),
        ("float32", struct.pack("<I", FLOAT32_SIGN_BIT | FLOAT32_MAX_BITS), -3.4028235e38),
    ],
)
def test_should_decode_the_payload_when_it_is_a_struct_or_a_non_finite_float(type_name: str, payload: bytes, expected: Any):
    # given
    codec = make_codec()

    # when
    decoded = codec.decode(type_name, payload)

    # then
    assert decoded == expected


def test_should_decode_every_float32_to_a_number_that_packs_back_to_the_same_bits_when_it_is_near_the_maximum():
    # given
    codec = make_codec()
    patterns = [
        sign | bits for sign in (0, FLOAT32_SIGN_BIT) for bits in range(FLOAT32_MAX_BITS - NEAR_MAXIMUM_PATTERNS, FLOAT32_MAX_BITS + 1)
    ]
    expected: list[int] = []

    # when
    changed = [bits for bits in patterns if struct.pack("<f", codec.decode("float32", struct.pack("<I", bits))) != struct.pack("<I", bits)]

    # then
    assert changed == expected


@pytest.mark.parametrize(
    ("type_name", "payload", "expected"),
    [
        ("bool", b"\x02", "bool: a bool byte must be 0 or 1, got 02"),
        ("uint8", b"", "uint8 needs 1 bytes, got 0: "),
        ("uint8", b"\x01\x02", "uint8 needs 1 bytes, got 2: 0102"),
        ("void", b"\x01", "void needs 0 bytes, got 1: 01"),
        ("GPSVTGDataStructure", bytes(7), "GPSVTGDataStructure needs 8 bytes, got 7: 00000000000000"),
        ("NoSuchType", b"", "unknown type 'NoSuchType'"),
    ],
)
def test_should_raise_codec_error_when_the_payload_does_not_match_the_type(type_name: str, payload: bytes, expected: str):
    # given
    codec = make_codec()

    # when
    with pytest.raises(CodecError) as error:
        codec.decode(type_name, payload)

    # then
    assert str(error.value) == expected
