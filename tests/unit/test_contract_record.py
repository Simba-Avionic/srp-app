from __future__ import annotations

import pytest

from tests.contract.record import EVENT_BASE_VALUES

pytestmark = pytest.mark.unit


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
