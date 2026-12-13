from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from loguru import logger

from codegen.model import EventSpec, MethodSpec, ServiceSpec
from proxy.app import service_client
from proxy.app.codec import Codec
from proxy.app.service_client import EcuOfflineError, ServiceClient

pytestmark = pytest.mark.unit

METHOD = MethodSpec(name="SetValve", slug="setvalve", id=1, in_type="uint8", out_type="bool", control="text", confirm=False, options=())
EVENT = EventSpec(name="ValveEvent", slug="valveevent", id=0x8001, type="uint8", divisor=None, unit=None, smoothing=None)
SERVICE = ServiceSpec(
    name="ServoService",
    slug="servoservice",
    id=0x0203,
    major_version=1,
    client_port=10320,
    eventgroup_id=0x8001,
    methods=(METHOD,),
    events=(EVENT,),
)
OPEN = 1
CLOSE = 0
SHORT_TIMEOUT_S = 0.2


class FakeInstance:
    def __init__(self) -> None:
        self.found = False
        self.sent: list[bytes] = []
        self.on_event: Callable[[Any], None] | None = None

    def service_found(self) -> bool:
        return self.found

    async def call_method(self, method_id: int, payload: bytes) -> None:
        self.sent.append(payload)

    def register_callback(self, callback: Callable[[Any], None]) -> None:
        self.on_event = callback

    def subscribe_eventgroup(self, eventgroup_id: int) -> None:
        pass

    async def close(self) -> None:
        pass


class FakeServiceDiscovery:
    def attach(self, instance: FakeInstance) -> None:
        pass


def make_event_message(payload: bytes) -> SimpleNamespace:
    return SimpleNamespace(header=SimpleNamespace(method_id=EVENT.id), payload=payload)


@pytest.fixture
async def running(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[ServiceClient, FakeInstance]]:
    instance = FakeInstance()

    async def construct(**_: Any) -> FakeInstance:
        return instance

    monkeypatch.setattr(service_client, "construct_client_service_instance", construct)
    client = ServiceClient(SERVICE, Codec({}))
    task = asyncio.create_task(client.run(FakeServiceDiscovery()))
    while instance.on_event is None:
        await asyncio.sleep(0)
    yield client, instance
    task.cancel()
    await task


async def test_should_send_queued_commands_in_arrival_order_when_the_ecu_appears_between_polls(running: tuple[ServiceClient, FakeInstance]):
    # given
    client, instance = running
    expected = [bytes([OPEN]), bytes([CLOSE])]

    # when
    first = asyncio.create_task(client.call(METHOD, OPEN))
    await asyncio.sleep(0.25)
    second = asyncio.create_task(client.call(METHOD, CLOSE))
    await asyncio.sleep(0.08)
    instance.found = True
    await asyncio.gather(first, second)

    # then
    assert instance.sent == expected


async def test_should_never_send_the_command_when_the_ecu_appears_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch, running: tuple[ServiceClient, FakeInstance]
):
    # given
    client, instance = running
    monkeypatch.setattr(service_client, "SERVICE_FIND_TIMEOUT_S", SHORT_TIMEOUT_S)
    expected = (f"ServoServiceManager: ECU not found within {SHORT_TIMEOUT_S}s, command not sent", [])

    # when
    with pytest.raises(EcuOfflineError) as error:
        await client.call(METHOD, OPEN)
    instance.found = True
    await asyncio.sleep(SHORT_TIMEOUT_S)

    # then
    assert (str(error.value), instance.sent) == expected


async def test_should_forget_the_last_value_when_an_event_does_not_decode(running: tuple[ServiceClient, FakeInstance]):
    # given
    client, instance = running
    instance.on_event(make_event_message(b"\x07"))
    expected = None

    # when
    instance.on_event(make_event_message(b"\x07\x00"))

    # then
    assert client.value(EVENT.slug) == expected


async def test_should_log_the_error_when_the_client_cannot_start(monkeypatch: pytest.MonkeyPatch):
    # given
    async def construct(**_: Any) -> None:
        raise OSError("address already in use")

    monkeypatch.setattr(service_client, "construct_client_service_instance", construct)
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(message.record["message"]), level="ERROR")
    expected = ["ServoService: cannot start the SOME/IP client"]

    # when
    await ServiceClient(SERVICE, Codec({})).run(FakeServiceDiscovery())
    logger.remove(sink_id)

    # then
    assert messages == expected
