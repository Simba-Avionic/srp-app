from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import pytest

from codegen.model import MethodSpec, load_manifest
from codegen.overlay import Option
from proxy.app.codec import Codec, InputError, parse_argument

MANIFEST_PATH = Path(__file__).resolve().parents[2] / "generated" / "system.json"
SLUG = "setvalue"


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
def test_should_accept_the_value_when_it_is_an_allowed_form_of_the_input_type(in_type: str, raw: Any, expected: Any) -> None:
    # given
    method = make_method(in_type)

    # when
    value = parse_argument(method, {SLUG: raw})

    # then
    assert (value, type(value)) == (expected, type(expected))


def test_should_return_none_when_a_void_method_gets_an_empty_body() -> None:
    # given
    method = make_method("void", control="send")
    expected = None

    # when
    value = parse_argument(method, {})

    # then
    assert value == expected


def test_should_accept_the_value_when_it_matches_a_button_option() -> None:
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
        ("float32", "1e999", "setvalue: '1e999' is not a finite number"),
        ("float32", 1e39, "setvalue: 1e+39 does not fit a float32"),
        ("float64", " 2 ", "setvalue: ' 2 ' is not a number"),
    ],
)
def test_should_reject_the_value_when_it_is_not_an_allowed_form_of_the_input_type(in_type: str, raw: Any, expected: str) -> None:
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
def test_should_reject_the_body_when_its_keys_do_not_fit_the_method(in_type: str, control: str, body: object, expected: str) -> None:
    # given
    method = make_method(in_type, control=control)

    # when
    with pytest.raises(InputError) as error:
        parse_argument(method, body)

    # then
    assert str(error.value) == expected


def test_should_reject_the_value_when_it_is_not_a_button_option() -> None:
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
        ("float64", 2.25, struct.pack("<d", 2.25)),
        ("SysStatType", [12.5, 50.0, 0.25], struct.pack("<fff", 12.5, 50.0, 0.25)),
        ("RadioDataType", [1, 2, 3, 4, 5, 6, 7], struct.pack("<HHBBBBB", 1, 2, 3, 4, 5, 6, 7)),
    ],
)
def test_should_encode_little_endian_and_decode_back_when_the_type_is_known(type_name: str, value: Any, payload: bytes) -> None:
    # given
    codec = make_codec()
    expected = (payload, value)

    # when
    encoded = codec.encode(type_name, value)
    decoded = codec.decode(type_name, encoded)

    # then
    assert (encoded, decoded) == expected


def test_should_decode_sysstattype_as_three_float32_when_given_twelve_bytes() -> None:
    # given
    codec = make_codec()
    payload = bytes.fromhex("0000c03f000020410000a0c0")
    expected = [1.5, 10.0, -5.0]

    # when
    decoded = codec.decode("SysStatType", payload)

    # then
    assert decoded == expected
