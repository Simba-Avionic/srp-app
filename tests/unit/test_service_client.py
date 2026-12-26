from __future__ import annotations

import asyncio
import itertools
import socket
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, replace
from ipaddress import IPv4Address
from types import SimpleNamespace
from typing import Any

import pytest
from loguru import logger
from someipy import TransportLayerProtocol
from someipy._internal.message_types import MessageType
from someipy._internal.someip_header import SomeIpHeader
from someipy._internal.someip_sd_builder import (
    build_offer_service_sd_header,
    build_stop_offer_service_sd_header,
    build_subscribe_eventgroup_ack_entry,
    build_subscribe_eventgroup_ack_sd_header,
)
from someipy._internal.someip_sd_header import SdService
from someipy._internal.store_with_timeout import StoreWithTimeout
from someipy.service_discovery import ServiceDiscoveryProtocol

from codegen.model import EventSpec, MethodSpec, ServiceSpec
from proxy.app import service_client
from proxy.app.codec import Codec
from proxy.app.service_client import EcuOfflineError, ServiceClient
from proxy.app.settings import INTERFACE_IP

pytestmark = pytest.mark.unit

METHOD = MethodSpec(name="SetValve", slug="setvalve", id=1, in_type="uint8", out_type="bool", control="text", confirm=False, options=())
MAX_AGE_MS = 100
EVENT = EventSpec(name="ValveEvent", slug="valveevent", id=0x8001, type="uint8", divisor=None, unit=None, smoothing=None, max_age_ms=None)
SCALED_EVENT = EventSpec(
    name="TempEvent", slug="tempevent", id=0x8002, type="int16", divisor=10, unit="°C", smoothing=None, max_age_ms=MAX_AGE_MS
)
SERVICE = ServiceSpec(
    name="ServoService",
    slug="servoservice",
    id=0x0203,
    major_version=1,
    client_port=10320,
    eventgroup_id=0x8001,
    methods=(METHOD,),
    events=(EVENT, SCALED_EVENT),
)
OPEN = 1
CLOSE = 0
SHORT_TIMEOUT_S = 0.2
# Longer than service_client.OFFLINE_CHECK_INTERVAL_S.
OUTAGE_S = 0.3
# Longer than MAX_AGE_MS.
SILENCE_S = 0.3
LOOPBACK = "127.0.0.1"
SD_MULTICAST_GROUP = "224.224.224.245"
OFFER_TTL_S = 30
MAX_DATAGRAM_BYTES = 2048
OTHER_INSTANCE_ID = 2
OTHER_MINOR_VERSION = 1
SOMEIP_HEADER_AFTER_LENGTH_BYTES = 8
SOMEIP_PROTOCOL_VERSION = 1
SUBSCRIPTION_ACK_TTL_S = 5
SD_SETTLE_S = 0.05
ECU_RESTARTS = 5
# Nothing listens here; an offer only needs an endpoint.
OTHER_ECU_PORT = 9
EXPIRING_OFFER_TTL_S = 0.3
# Stalling the loop across the offer's expiry makes its TTL timer and the command's start due in the same step.
LOOP_STALL_S = 0.1
START_AFTER_EXPIRY_S = 0.001
MAX_REMOVES = 100
# Longer than someipy may take to store an offer while the loop is busy, for example with a burst of SD messages.
BUSY_LOOP_S = 1.5
# Far below someipy's 10 s reply timeout, so a reply that someipy drops fails the test quickly.
REPLY_WAIT_S = 2
# SOME/IP reserves 0x20-0x5E for errors specific to a service or method.
APPLICATION_RETURN_CODE = 0x20
E_OK = 0x00


class StoreFailingOnBusyLoop(StoreWithTimeout):
    # A loop that calls remove without ever yielding would hang the test instead of failing it.
    def __init__(self) -> None:
        super().__init__()
        self.removes = 0

    async def remove(self, object_to_remove: Any) -> None:
        self.removes += 1
        if self.removes > MAX_REMOVES:
            raise RuntimeError(f"remove called {self.removes} times")
        await super().remove(object_to_remove)


class FakeInstance:
    def __init__(self) -> None:
        self.offer_stopped = False
        self.sent: list[bytes] = []
        self.on_event: Callable[[Any], None] | None = None
        self._offered_services = StoreFailingOnBusyLoop()
        self._someip_endpoint = SimpleNamespace(set_someip_callback=lambda callback: None)

    @property
    def found(self) -> bool:
        return bool(self._offered_services.values)

    @found.setter
    def found(self, found: bool) -> None:
        offer = SdService(
            SERVICE.id, 1, SERVICE.major_version, 0, OFFER_TTL_S, (IPv4Address(LOOPBACK), OTHER_ECU_PORT), TransportLayerProtocol.UDP
        )
        self._offered_services.values = {StoreWithTimeout.ObjectWithTtlWrapper(offer)} if found else set()

    def service_found(self) -> bool:
        return self.found

    async def call_method(self, method_id: int, payload: bytes) -> None:
        if self.offer_stopped:
            raise RuntimeError(f"Method 0x{method_id:04x} called, but service 0x0203 with instance 0x0001 not found yet.")
        self.sent.append(payload)

    def register_callback(self, callback: Callable[[Any], None]) -> None:
        self.on_event = callback

    def subscribe_eventgroup(self, eventgroup_id: int) -> None:
        pass

    def handle_stop_offer_service(self, offered_service: SdService) -> None:
        pass

    async def close(self) -> None:
        pass


class FakeServiceDiscovery:
    def __init__(self) -> None:
        self.observers: list[Any] = []

    def attach(self, observer: Any) -> None:
        self.observers.append(observer)


@dataclass
class LoopbackSd:
    client: ServiceClient
    ecu: socket.socket
    deliver: Callable[[Any], None]
    sessions: Iterator[int]

    def offer(
        self,
        instance_id: int = 1,
        major_version: int = SERVICE.major_version,
        minor_version: int = 0,
        port: int | None = None,
    ) -> SdService:
        endpoint = (IPv4Address(LOOPBACK), self.ecu.getsockname()[1] if port is None else port)
        return SdService(SERVICE.id, instance_id, major_version, minor_version, OFFER_TTL_S, endpoint, TransportLayerProtocol.UDP)

    def send_offer(self, offer: SdService) -> None:
        self.deliver(build_offer_service_sd_header([offer], next(self.sessions), True))

    def send_stop_offer(self, offer: SdService) -> None:
        self.deliver(build_stop_offer_service_sd_header([offer], next(self.sessions), True))

    def send_subscribe_ack(self) -> None:
        ack = build_subscribe_eventgroup_ack_entry(SERVICE.id, 1, SERVICE.major_version, SUBSCRIPTION_ACK_TTL_S, SERVICE.eventgroup_id)
        self.deliver(build_subscribe_eventgroup_ack_sd_header(ack, next(self.sessions), True))


def make_event_message(payload: bytes, event: EventSpec = EVENT) -> SimpleNamespace:
    return SimpleNamespace(header=SimpleNamespace(method_id=event.id), payload=payload)


@pytest.fixture
def service_discovery() -> FakeServiceDiscovery:
    return FakeServiceDiscovery()


@pytest.fixture
async def running(
    monkeypatch: pytest.MonkeyPatch, service_discovery: FakeServiceDiscovery
) -> AsyncIterator[tuple[ServiceClient, FakeInstance]]:
    instance = FakeInstance()

    async def construct(**_: Any) -> FakeInstance:
        return instance

    monkeypatch.setattr(service_client, "construct_client_service_instance", construct)
    client = ServiceClient(SERVICE, Codec({}))
    task = asyncio.create_task(client.run(service_discovery))
    while instance.on_event is None:
        await asyncio.sleep(0)
    yield client, instance
    task.cancel()
    await task


@pytest.fixture
def udp_sockets() -> Iterator[Callable[[], socket.socket]]:
    opened: list[socket.socket] = []

    def make_udp_socket() -> socket.socket:
        udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_socket.bind((LOOPBACK, 0))
        udp_socket.setblocking(False)
        opened.append(udp_socket)
        return udp_socket

    yield make_udp_socket
    for udp_socket in opened:
        udp_socket.close()


@pytest.fixture
def error_logs() -> Iterator[list[str]]:
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(message.record["message"]), level="ERROR")
    yield messages
    logger.remove(sink_id)


@pytest.fixture
async def loopback_sd(monkeypatch: pytest.MonkeyPatch, udp_sockets: Callable[[], socket.socket]) -> AsyncIterator[LoopbackSd]:
    monkeypatch.setattr(service_client, "INTERFACE_IP", LOOPBACK)
    monkeypatch.setattr(service_client, "SERVICE_FIND_TIMEOUT_S", SHORT_TIMEOUT_S)
    loop = asyncio.get_running_loop()
    ecu = udp_sockets()
    sd_port = udp_sockets().getsockname()[1]
    service_discovery = ServiceDiscoveryProtocol(SD_MULTICAST_GROUP, LOOPBACK, sd_port)
    sd_transport, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, sock=udp_sockets())
    service_discovery.unicast_transport = sd_transport
    client = ServiceClient(replace(SERVICE, client_port=0), Codec({}))
    running_client = asyncio.create_task(client.run(service_discovery))
    while not service_discovery.attached_observers:
        await asyncio.sleep(0)

    def deliver(sd_header: Any) -> None:
        service_discovery.datagram_received(sd_header.to_buffer(), (LOOPBACK, sd_port))

    yield LoopbackSd(client, ecu, deliver, itertools.count(1))
    running_client.cancel()
    await running_client
    # ServiceClient leaves these to process exit: the stored offers' timeout tasks and the client's SOME/IP socket.
    await client._instance._offered_services.clear()
    client._instance._someip_endpoint.shutdown()
    sd_transport.close()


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
    expected = (f"ServoService (0x0203): ECU not found within {SHORT_TIMEOUT_S}s, command not sent", [])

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
    instance.found = True
    instance.on_event(make_event_message(b"\x07"))
    expected = None

    # when
    instance.on_event(make_event_message(b"\x07\x00"))

    # then
    assert client.value(EVENT.slug) == expected


async def test_should_serve_the_raw_value_divided_by_the_divisor_when_the_event_has_one(running: tuple[ServiceClient, FakeInstance]):
    # given
    client, instance = running
    instance.found = True
    expected = -15.5

    # when
    instance.on_event(make_event_message(Codec({}).encode(SCALED_EVENT.type, -155), SCALED_EVENT))

    # then
    assert client.value(SCALED_EVENT.slug) == expected


async def test_should_serve_each_event_its_own_value_when_a_service_sends_several_events(running: tuple[ServiceClient, FakeInstance]):
    # given
    client, instance = running
    instance.found = True
    expected = {EVENT.slug: 7, SCALED_EVENT.slug: 23.4}

    # when
    instance.on_event(make_event_message(Codec({}).encode(EVENT.type, 7)))
    instance.on_event(make_event_message(Codec({}).encode(SCALED_EVENT.type, 234), SCALED_EVENT))

    # then
    assert {event.slug: client.value(event.slug) for event in SERVICE.events} == expected


async def test_should_forget_the_last_value_when_the_ecu_stops_being_offered(running: tuple[ServiceClient, FakeInstance]):
    # given
    client, instance = running
    instance.found = True
    instance.on_event(make_event_message(b"\x07"))
    expected = None

    # when
    instance.found = False

    # then
    assert client.value(EVENT.slug) == expected


async def test_should_forget_the_last_value_when_the_ecu_keeps_offering_but_stops_sending_the_event(
    running: tuple[ServiceClient, FakeInstance],
):
    # given
    client, instance = running
    instance.found = True
    instance.on_event(make_event_message(Codec({}).encode(SCALED_EVENT.type, 234), SCALED_EVENT))
    expected = (23.4, None)

    # when
    fresh = client.value(SCALED_EVENT.slug)
    await asyncio.sleep(SILENCE_S)

    # then
    assert (fresh, client.value(SCALED_EVENT.slug)) == expected


async def test_should_not_show_the_old_value_again_when_the_ecu_returns_before_its_next_event(
    running: tuple[ServiceClient, FakeInstance],
):
    # given
    client, instance = running
    instance.found = True
    instance.on_event(make_event_message(b"\x07"))
    expected = None

    # when
    instance.found = False
    await asyncio.sleep(OUTAGE_S)
    instance.found = True

    # then
    assert client.value(EVENT.slug) == expected


async def test_should_refuse_the_command_at_once_when_the_client_did_not_start(monkeypatch: pytest.MonkeyPatch):
    # given
    async def construct(**_: Any) -> None:
        raise OSError("address already in use")

    monkeypatch.setattr(service_client, "construct_client_service_instance", construct)
    client = ServiceClient(SERVICE, Codec({}))
    await client.run(FakeServiceDiscovery())
    expected = (
        f"ServoService: SOME/IP client did not start on {INTERFACE_IP}:{SERVICE.client_port}: address already in use",
        "client_not_started",
    )

    # when
    with pytest.raises(EcuOfflineError) as error:
        await client.call(METHOD, OPEN)

    # then
    assert (str(error.value), error.value.reason) == expected


async def test_should_report_the_command_as_not_sent_when_the_ecu_stops_offering_just_before_the_send(
    running: tuple[ServiceClient, FakeInstance],
):
    # given
    client, instance = running
    instance.found = True
    instance.offer_stopped = True
    expected = ("ServoService (0x0203): ECU went offline, command not sent", None, [])

    # when
    with pytest.raises(EcuOfflineError) as error:
        await client.call(METHOD, OPEN)

    # then
    assert (str(error.value), error.value.reason, instance.sent) == expected


async def test_should_log_a_decode_error_once_when_an_event_stays_undecodable(
    running: tuple[ServiceClient, FakeInstance], error_logs: list[str]
):
    # given
    client, instance = running
    bad_message = "ServoService: cannot decode event ValveEvent: uint8 needs 1 bytes, got 2: 0700"
    expected = [bad_message, bad_message]

    # when
    for payload in (b"\x07\x00", b"\x07\x00", b"\x07", b"\x07\x00"):
        instance.on_event(make_event_message(payload))

    # then
    assert error_logs == expected


async def test_should_send_nothing_when_the_ecu_sends_a_stop_offer(loopback_sd: LoopbackSd):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    loopback_sd.send_stop_offer(loopback_sd.offer())
    expected = ("ServoService (0x0203): ECU not found within 0.2s, command not sent", False)

    # when
    with pytest.raises(EcuOfflineError) as error:
        await loopback_sd.client.call(METHOD, OPEN)

    # then
    assert (str(error.value), received_anything(loopback_sd.ecu)) == expected


async def test_should_send_the_command_again_when_the_ecu_offers_the_service_again_after_a_stop_offer(loopback_sd: LoopbackSd):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    loopback_sd.send_stop_offer(loopback_sd.offer())
    loopback_sd.send_offer(loopback_sd.offer())
    expected = True

    # when
    await call_briefly(loopback_sd.client)

    # then
    assert received_anything(loopback_sd.ecu) == expected


async def test_should_send_only_to_the_new_endpoint_when_the_ecu_restarts_on_another_port_after_each_stop_offer(
    loopback_sd: LoopbackSd, udp_sockets: Callable[[], socket.socket]
):
    # given
    ecus = [loopback_sd.ecu] + [udp_sockets() for _ in range(ECU_RESTARTS)]
    loopback_sd.send_offer(loopback_sd.offer())
    expected = [False] + [True] * ECU_RESTARTS

    # when
    # With one restart the stale offer only sometimes wins the call, so the test restarts several times in a row.
    for stopped, restarted in itertools.pairwise(ecus):
        loopback_sd.send_stop_offer(loopback_sd.offer(port=stopped.getsockname()[1]))
        loopback_sd.send_offer(loopback_sd.offer(port=restarted.getsockname()[1]))
        await call_briefly(loopback_sd.client)

    # then
    assert [received_anything(ecu) for ecu in ecus] == expected


@pytest.mark.parametrize(
    "other_offer",
    [
        {"instance_id": OTHER_INSTANCE_ID},
        {"major_version": SERVICE.major_version + 1},
        {"minor_version": OTHER_MINOR_VERSION},
    ],
)
async def test_should_keep_sending_when_another_instance_or_version_of_the_service_stops_its_offer(
    loopback_sd: LoopbackSd, other_offer: dict[str, int]
):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    loopback_sd.send_stop_offer(loopback_sd.offer(**other_offer))
    expected = True

    # when
    await call_briefly(loopback_sd.client)

    # then
    assert received_anything(loopback_sd.ecu) == expected


@pytest.mark.parametrize(
    "other_offer",
    [
        {"instance_id": OTHER_INSTANCE_ID},
        {"major_version": SERVICE.major_version + 1},
    ],
)
async def test_should_send_nothing_when_only_an_offer_the_client_cannot_use_follows_a_stop_offer(
    loopback_sd: LoopbackSd, other_offer: dict[str, int]
):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    loopback_sd.send_stop_offer(loopback_sd.offer())
    loopback_sd.send_offer(loopback_sd.offer(port=OTHER_ECU_PORT, **other_offer))
    expected = False

    # when
    await call_briefly(loopback_sd.client)

    # then
    assert received_anything(loopback_sd.ecu) == expected


async def test_should_send_nothing_when_the_loop_is_busy_before_someipy_stores_the_offer_the_stop_offer_stopped(loopback_sd: LoopbackSd):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    loopback_sd.send_stop_offer(loopback_sd.offer())
    time.sleep(BUSY_LOOP_S)
    loopback_sd.send_offer(loopback_sd.offer(instance_id=OTHER_INSTANCE_ID, port=OTHER_ECU_PORT))
    expected = False

    # when
    await call_briefly(loopback_sd.client)

    # then
    assert received_anything(loopback_sd.ecu) == expected


async def test_should_send_nothing_when_the_stop_offer_arrives_after_the_command_was_checked_but_before_it_is_sent(
    loopback_sd: LoopbackSd,
):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    await asyncio.sleep(SD_SETTLE_S)
    expected = False

    # when
    call = asyncio.create_task(loopback_sd.client.call(METHOD, OPEN))
    asyncio.get_running_loop().call_soon(loopback_sd.send_stop_offer, loopback_sd.offer())
    await finish_briefly(call)

    # then
    assert received_anything(loopback_sd.ecu) == expected


async def test_should_refuse_the_command_when_the_stopped_offer_expires_in_the_step_the_command_starts(
    monkeypatch: pytest.MonkeyPatch, running: tuple[ServiceClient, FakeInstance], service_discovery: FakeServiceDiscovery
):
    # given
    client, instance = running
    monkeypatch.setattr(service_client, "SERVICE_FIND_TIMEOUT_S", SHORT_TIMEOUT_S)
    offer = SdService(
        SERVICE.id, 1, SERVICE.major_version, 0, EXPIRING_OFFER_TTL_S, (IPv4Address(LOOPBACK), OTHER_ECU_PORT), TransportLayerProtocol.UDP
    )
    await instance._offered_services.add(offer)
    for observer in service_discovery.observers:
        observer.handle_offer_service(replace(offer, ttl=0))
    await asyncio.sleep(0)
    loop = asyncio.get_running_loop()
    expires = loop.time() + EXPIRING_OFFER_TTL_S
    loop.call_at(expires - LOOP_STALL_S / 2, time.sleep, LOOP_STALL_S)
    started: asyncio.Future[asyncio.Task[Any]] = loop.create_future()
    loop.call_at(expires + START_AFTER_EXPIRY_S, lambda: started.set_result(asyncio.create_task(client.call(METHOD, OPEN))))
    expected = ("ServoService (0x0203): ECU not found within 0.2s, command not sent", [])

    # when
    with pytest.raises(EcuOfflineError) as error:
        await (await started)

    # then
    assert (str(error.value), instance.sent) == expected


async def test_should_take_event_values_again_when_the_ecu_offers_the_service_again_after_a_stop_offer(loopback_sd: LoopbackSd):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    loopback_sd.send_subscribe_ack()
    loopback_sd.send_stop_offer(loopback_sd.offer())
    loopback_sd.send_offer(loopback_sd.offer())
    await asyncio.sleep(SD_SETTLE_S)
    loopback_sd.send_subscribe_ack()
    client_address = loopback_sd.client._instance._someip_endpoint._transport.get_extra_info("sockname")
    expected = OPEN

    # when
    loopback_sd.ecu.sendto(make_notification(bytes([OPEN])), client_address)
    await asyncio.sleep(SD_SETTLE_S)

    # then
    assert loopback_sd.client.value(EVENT.slug) == expected


async def test_should_forget_the_last_value_when_the_ecu_sends_a_stop_offer(loopback_sd: LoopbackSd):
    # given
    await receive_open_event(loopback_sd)
    expected = (OPEN, None)

    # when
    value_before = loopback_sd.client.value(EVENT.slug)
    loopback_sd.send_stop_offer(loopback_sd.offer())

    # then
    assert (value_before, loopback_sd.client.value(EVENT.slug)) == expected


@pytest.mark.parametrize("new_port", [None, OTHER_ECU_PORT], ids=["same_port", "other_port"])
async def test_should_not_show_the_old_value_again_when_a_new_offer_directly_follows_the_stop_offer(
    loopback_sd: LoopbackSd, new_port: int | None
):
    # given
    await receive_open_event(loopback_sd)
    expected = (OPEN, None)

    # when
    value_before = loopback_sd.client.value(EVENT.slug)
    loopback_sd.send_stop_offer(loopback_sd.offer())
    loopback_sd.send_offer(loopback_sd.offer(port=new_port))
    await asyncio.sleep(SD_SETTLE_S)

    # then
    assert (value_before, loopback_sd.client.value(EVENT.slug)) == expected


async def test_should_serve_event_values_when_the_ecu_restarts_on_another_port_after_a_stop_offer(loopback_sd: LoopbackSd):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    await asyncio.sleep(SD_SETTLE_S)
    loopback_sd.send_stop_offer(loopback_sd.offer())
    loopback_sd.send_offer(loopback_sd.offer(port=OTHER_ECU_PORT))
    await asyncio.sleep(SD_SETTLE_S)
    loopback_sd.send_subscribe_ack()
    client_address = loopback_sd.client._instance._someip_endpoint._transport.get_extra_info("sockname")
    expected = OPEN

    # when
    loopback_sd.ecu.sendto(make_notification(bytes([OPEN])), client_address)
    await asyncio.sleep(OUTAGE_S)

    # then
    assert loopback_sd.client.value(EVENT.slug) == expected


@pytest.mark.parametrize("message_type", [MessageType.RESPONSE, MessageType.ERROR])
async def test_should_return_the_ecu_answer_at_once_when_it_carries_an_application_return_code(
    loopback_sd: LoopbackSd, message_type: MessageType
):
    # given
    loopback_sd.send_offer(loopback_sd.offer())
    answering = asyncio.create_task(answer_once(loopback_sd.ecu, message_type, APPLICATION_RETURN_CODE))
    expected = (message_type, "0x20", b"")

    # when
    async with asyncio.timeout(REPLY_WAIT_S):
        result = await loopback_sd.client.call(METHOD, OPEN)
    await answering

    # then
    assert (result.message_type, result.return_code.name, result.payload) == expected


async def test_should_reach_the_ecu_when_it_offers_a_newer_minor_version(loopback_sd: LoopbackSd):
    # given
    loopback_sd.send_offer(loopback_sd.offer(minor_version=OTHER_MINOR_VERSION))
    answering = asyncio.create_task(answer_once(loopback_sd.ecu, MessageType.RESPONSE, E_OK))
    expected = (MessageType.RESPONSE.value, E_OK)

    # when
    async with asyncio.timeout(REPLY_WAIT_S):
        result = await loopback_sd.client.call(METHOD, OPEN)
    await answering

    # then
    assert (result.message_type.value, result.return_code.value) == expected


async def call_briefly(client: ServiceClient) -> None:
    await finish_briefly(asyncio.create_task(client.call(METHOD, OPEN)))


async def finish_briefly(call: asyncio.Task[Any]) -> None:
    # Long enough for the command to go out, without waiting for a reply that the fake ECU never sends.
    await asyncio.sleep(SHORT_TIMEOUT_S)
    call.cancel()
    with suppress(asyncio.CancelledError, EcuOfflineError):
        await call


async def answer_once(ecu: socket.socket, message_type: MessageType, return_code: int) -> None:
    request, client_address = await asyncio.get_running_loop().sock_recvfrom(ecu, MAX_DATAGRAM_BYTES)
    header = replace(
        SomeIpHeader.from_buffer(request),
        length=SOMEIP_HEADER_AFTER_LENGTH_BYTES,
        message_type=message_type.value,
        return_code=return_code,
    )
    ecu.sendto(header.to_buffer(), client_address)


async def receive_open_event(loopback_sd: LoopbackSd) -> None:
    loopback_sd.send_offer(loopback_sd.offer())
    await asyncio.sleep(SD_SETTLE_S)
    loopback_sd.send_subscribe_ack()
    client_address = loopback_sd.client._instance._someip_endpoint._transport.get_extra_info("sockname")
    loopback_sd.ecu.sendto(make_notification(bytes([OPEN])), client_address)
    await asyncio.sleep(SD_SETTLE_S)


def received_anything(udp_socket: socket.socket) -> bool:
    try:
        udp_socket.recv(MAX_DATAGRAM_BYTES)
    except BlockingIOError:
        return False
    return True


def make_notification(payload: bytes) -> bytes:
    header = SomeIpHeader(
        service_id=SERVICE.id,
        method_id=EVENT.id,
        length=len(payload) + SOMEIP_HEADER_AFTER_LENGTH_BYTES,
        client_id=0,
        session_id=1,
        protocol_version=SOMEIP_PROTOCOL_VERSION,
        interface_version=SERVICE.major_version,
        message_type=MessageType.NOTIFICATION.value,
        return_code=0,
    )
    return header.to_buffer() + payload
