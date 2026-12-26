"""Integration tests for every HTTP POST RPC endpoint of every manifest service with methods.

Exercises the simulator (127.0.0.2) <-> REAL ``srp-app`` (127.0.0.1) stack over UDP SOME/IP and
checks both the exact HTTP response and the exact calls the simulator logged. Every subject comes from the manifest.
"""

from __future__ import annotations

from typing import Any

import pytest

from codegen.definitions import INTEGER_RANGES
from tests import manifest_helpers
from tests.conftest import LiveSomeIpStack, post_commands
from tests.manifest_helpers import MethodCall, typed

pytestmark = [pytest.mark.integration, pytest.mark.someip]

UNKNOWN_ROUTE_SUFFIX = "_unknown"
NOT_FOUND_BODY = {"detail": "Not Found"}

METHOD_CALLS: list[MethodCall] = manifest_helpers.method_calls()
INTEGER_INPUT_CALLS: list[MethodCall] = [call for call in METHOD_CALLS if call.method.in_type in INTEGER_RANGES]


def _params(calls: list[MethodCall]) -> list[Any]:
    return [pytest.param(call, id=call.test_id) for call in calls]


def _accepted(call: MethodCall) -> tuple[int, Any]:
    return 200, typed({"result": call.reply})


@pytest.mark.parametrize("call", _params(METHOD_CALLS))
async def test_should_reach_the_ecu_once_and_return_its_reply_when_a_manifest_command_is_posted(
    live_someip_stack: LiveSomeIpStack, call: MethodCall
) -> None:
    # given
    expected = ([_accepted(call)], [call.ecu_call])

    # when
    observed = await post_commands(live_someip_stack, [(call.path, call.payload)], [call.ecu_call])

    # then
    assert observed == expected


@pytest.mark.parametrize("call", _params(INTEGER_INPUT_CALLS))
async def test_should_send_the_number_when_an_integer_input_arrives_as_text(live_someip_stack: LiveSomeIpStack, call: MethodCall) -> None:
    # given
    text_payload = {call.method.slug: str(call.value)}
    expected = ([_accepted(call)], [call.ecu_call])

    # when
    observed = await post_commands(live_someip_stack, [(call.path, text_payload)], [call.ecu_call])

    # then
    assert observed == expected


async def test_should_answer_404_and_send_nothing_when_the_route_is_not_in_the_manifest(live_someip_stack: LiveSomeIpStack) -> None:
    # given
    call = next(call for call in METHOD_CALLS if call.value is not None)
    unknown_post = (call.path + UNKNOWN_ROUTE_SUFFIX, {call.method.slug + UNKNOWN_ROUTE_SUFFIX: call.value})
    expected = ([(404, typed(NOT_FOUND_BODY))], [])

    # when
    observed = await post_commands(live_someip_stack, [unknown_post], [])

    # then
    assert observed == expected


async def test_should_deliver_every_command_once_when_every_service_is_called_at_the_same_time(live_someip_stack: LiveSomeIpStack) -> None:
    # given
    calls = manifest_helpers.first_of_each(METHOD_CALLS, key=lambda call: call.service.name)
    expected = ([_accepted(call) for call in calls], sorted(call.ecu_call for call in calls))

    # when
    observed = await post_commands(live_someip_stack, [(call.path, call.payload) for call in calls], [call.ecu_call for call in calls])

    # then
    assert observed == expected


async def test_should_deliver_every_command_once_when_every_method_of_one_service_is_called_at_the_same_time(
    live_someip_stack: LiveSomeIpStack,
) -> None:
    # given
    busiest = max(manifest_helpers.services_with_methods(), key=lambda service: len(service.methods))
    calls = manifest_helpers.first_of_each([call for call in METHOD_CALLS if call.service == busiest], key=lambda call: call.method.name)
    expected = ([_accepted(call) for call in calls], sorted(call.ecu_call for call in calls))

    # when
    observed = await post_commands(live_someip_stack, [(call.path, call.payload) for call in calls], [call.ecu_call for call in calls])

    # then
    assert observed == expected
