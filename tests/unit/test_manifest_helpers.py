from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from tests import manifest_helpers

pytestmark = pytest.mark.unit

STRUCT = "SetConfigRequest"
# The pinned system_definition may have no struct input and no array, so the suites run on it do not cover them.
STRUCTS = {STRUCT: (("key", "uint16"), ("value", "uint8[4]"))}
SEED = 2
THIRTY_TWO_BIT_MAX = 2**32 - 1


def test_should_sample_a_value_past_32_bits_when_the_type_is_64_bit():
    # given
    expected = {"uint64": True, "int64": True}

    # when
    past_32_bits = {type_name: abs(manifest_helpers.raw_value(type_name, SEED)) > THIRTY_TWO_BIT_MAX for type_name in expected}

    # then
    assert past_32_bits == expected


def test_should_send_every_struct_member_when_a_form_method_takes_a_struct_with_an_array(monkeypatch: pytest.MonkeyPatch):
    # given
    monkeypatch.setattr(manifest_helpers, "manifest", lambda: SimpleNamespace(structs=STRUCTS))
    expected = ({"key": "1", "value": ["1", "0", "0", "0"]}, "{'key': 1, 'value': [1, 0, 0, 0]}")

    # when
    sample = manifest_helpers.form_sample(STRUCT)

    # then
    assert sample == expected


def test_should_fill_and_pack_every_array_value_when_an_event_struct_has_an_array_member(monkeypatch: pytest.MonkeyPatch):
    # given
    monkeypatch.setattr(manifest_helpers, "manifest", lambda: SimpleNamespace(structs=STRUCTS))
    expected = ({"key": 258, "value": [4, 5, 6, 7]}, struct.pack("<H4B", 258, 4, 5, 6, 7))

    # when
    raw = manifest_helpers.raw_value(STRUCT, SEED)
    payload = manifest_helpers.wire_payload(STRUCT, raw)

    # then
    assert (raw, payload) == expected
