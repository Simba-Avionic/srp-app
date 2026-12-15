from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import replace
from ipaddress import IPv4Address
from types import SimpleNamespace
from typing import Any

import pytest
from loguru import logger
from someipy import TransportLayerProtocol
from someipy._internal.someip_sd_builder import build_offer_service_sd_header, build_stop_offer_service_sd_header
from someipy._internal.someip_sd_header import SdService
from someipy._internal.utils import DatagramAdapter
from someipy.service_discovery import ServiceDiscoveryProtocol

from codegen.model import EventSpec, MethodSpec, ServiceSpec
from proxy.app import service_client
from proxy.app.codec import Codec
from proxy.app.service_client import EcuOfflineError, ServiceClient
from proxy.app.settings import INTERFACE_IP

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
LOOPBACK = "127.0.0.1"
SD_MULTICAST_GROUP = "224.224.224.245"
OFFER_TTL_S = 30
MAX_DATAGRAM_BYTES = 2048


class FakeInstance:
    def __init__(self) -> None:
        self.found = False
        self.offer_stopped = False
        self.sent: list[bytes] = []
        self.on_event: Callable[[Any], None] | None = None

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
    instance.on_event(make_event_message(b"\x07"))
    expected = None

    # when
    instance.on_event(make_event_message(b"\x07\x00"))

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


async def test_should_send_nothing_when_the_ecu_sends_a_stop_offer(
    monkeypatch: pytest.MonkeyPatch, udp_sockets: Callable[[], socket.socket]
):
    # given
    monkeypatch.setattr(service_client, "INTERFACE_IP", LOOPBACK)
    monkeypatch.setattr(service_client, "SERVICE_FIND_TIMEOUT_S", SHORT_TIMEOUT_S)
    loop = asyncio.get_running_loop()
    ecu = udp_sockets()
    sd_port = udp_sockets().getsockname()[1]
    service_discovery = ServiceDiscoveryProtocol(SD_MULTICAST_GROUP, LOOPBACK, sd_port)
    sd_transport, _ = await loop.create_datagram_endpoint(lambda: DatagramAdapter(target=None), sock=udp_sockets())
    service_discovery.unicast_transport = sd_transport
    client = ServiceClient(replace(SERVICE, client_port=0), Codec({}))
    running_client = asyncio.create_task(client.run(service_discovery))
    while not service_discovery.attached_observers:
        await asyncio.sleep(0)
    offer = SdService(
        SERVICE.id, 1, SERVICE.major_version, 0, OFFER_TTL_S, (IPv4Address(LOOPBACK), ecu.getsockname()[1]), TransportLayerProtocol.UDP
    )
    service_discovery.datagram_received(build_offer_service_sd_header([offer], 1, True).to_buffer(), (LOOPBACK, sd_port))
    service_discovery.datagram_received(build_stop_offer_service_sd_header([offer], 2, True).to_buffer(), (LOOPBACK, sd_port))
    expected = ("ServoService (0x0203): ECU not found within 0.2s, command not sent", False)

    # when
    with pytest.raises(EcuOfflineError) as error:
        await client.call(METHOD, OPEN)
    running_client.cancel()
    await running_client
    sd_transport.close()

    # then
    assert (str(error.value), received_anything(ecu)) == expected


def received_anything(udp_socket: socket.socket) -> bool:
    try:
        udp_socket.recv(MAX_DATAGRAM_BYTES)
    except BlockingIOError:
        return False
    return True
