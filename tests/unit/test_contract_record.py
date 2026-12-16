from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests import manifest_helpers
from tests.contract.record import EVENT_BASE_VALUES, event_value, method_argument

pytestmark = pytest.mark.unit

STRUCT = "SetConfigRequest"
# The pinned system_definition has no struct input and no array, so the contract recording itself does not cover them.
STRUCTS = {STRUCT: (("key", "uint16"), ("value", "uint8[4]"))}


def test_should_record_a_different_event_value_for_every_primitive_type_when_building_the_contract_scenario():
    # given
    expected: dict[str, list[str]] = {}

    # when
    types_by_value: dict[str, list[str]] = {}
    for type_name, value in EVENT_BASE_VALUES.items():
        types_by_value.setdefault(repr(value), []).append(type_name)
    shared_values = {value: type_names for value, type_names in types_by_value.items() if len(type_names) > 1}

    # then
    assert shared_values == expected


def test_should_send_every_struct_member_when_the_recorded_method_takes_a_struct_with_an_array(monkeypatch: pytest.MonkeyPatch):
    # given
    monkeypatch.setattr(manifest_helpers, "manifest", lambda: SimpleNamespace(structs=STRUCTS))
    expected = {"key": "1", "value": ["1", "0", "0", "0"]}

    # when
    argument = method_argument(STRUCT)

    # then
    assert argument == expected


def test_should_fill_the_whole_array_when_a_recorded_event_struct_has_an_array_member():
    # given
    expected = {"key": 302, "value": [6, 6, 6, 6]}

    # when
    value = event_value(STRUCT, STRUCTS, event_index=2)

    # then
    assert value == expected
