"""A real backend process and a fake ECU that speaks SOME/IP SD and RPC over UDP on loopback."""

from __future__ import annotations

import asyncio
import itertools
import socket
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, replace
from ipaddress import IPv4Address
from typing import Any

import httpx
import pytest
from someipy import TransportLayerProtocol
from someipy._internal.message_types import MessageType
from someipy._internal.someip_header import SomeIpHeader
from someipy._internal.someip_sd_builder import build_offer_service_sd_header, build_stop_offer_service_sd_header
from someipy._internal.someip_sd_header import SdService

from proxy.app.service_client import SERVICE_FIND_TIMEOUT_S
from tests.harness import SrpBackendProcess

pytestmark = [pytest.mark.integration, pytest.mark.safety, pytest.mark.someip]

ECU_IP = "127.0.0.2"
BACKEND_IP = "127.0.0.1"
SD_PORT = 30490
ENGINE_SERVICE_ID = 0x0206
ENGINE_MAJOR_VERSION = 1
ENGINE_MINOR_VERSION = 0
INSTANCE_ID = 1
SET_MODE_METHOD_ID = 2
SET_MODE_PATH = "/engineservice/setmode"
SET_MODE_BODY = {"setmode": 1}
OFFER_TTL_S = 30
ACCEPTED = b"\x01"
SOMEIP_HEADER_AFTER_LENGTH_BYTES = 8
OK = 200
SERVICE_UNAVAILABLE = 503
# Long enough for the backend to handle a stop offer that was already sent over loopback.
SD_SETTLE_S = 0.3
# The backend refuses after SERVICE_FIND_TIMEOUT_S; a command that was sent waits up to 10 s for the reply.
FAST_REFUSAL_S = SERVICE_FIND_TIMEOUT_S + 1.0
HTTP_TIMEOUT_S = 15.0


class FakeEcuEndpoint(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.requests: list[int] = []
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.DatagramTransport)
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        request = SomeIpHeader.from_buffer(data)
        self.requests.append(request.method_id)
        response = replace(
            request,
            message_type=MessageType.RESPONSE.value,
            length=len(ACCEPTED) + SOMEIP_HEADER_AFTER_LENGTH_BYTES,
        )
        assert self.transport is not None
        self.transport.sendto(response.to_buffer() + ACCEPTED, addr)


@dataclass
class FakeEcu:
    endpoint: FakeEcuEndpoint
    port: int
    sd_socket: socket.socket
    sessions: Iterator[int]

    def offer(self) -> None:
        self._send_sd(build_offer_service_sd_header([self._service()], next(self.sessions), True))

    def stop_offer(self) -> None:
        self._send_sd(build_stop_offer_service_sd_header([self._service()], next(self.sessions), True))

    def _service(self) -> SdService:
        return SdService(
            ENGINE_SERVICE_ID,
            INSTANCE_ID,
            ENGINE_MAJOR_VERSION,
            ENGINE_MINOR_VERSION,
            OFFER_TTL_S,
            (IPv4Address(ECU_IP), self.port),
            TransportLayerProtocol.UDP,
        )

    def _send_sd(self, sd_header: Any) -> None:
        self.sd_socket.sendto(sd_header.to_buffer(), (BACKEND_IP, SD_PORT))


@pytest.fixture
async def fake_ecu() -> AsyncIterator[FakeEcu]:
    # The backend's service discovery ignores datagrams that do not come from the SD port.
    sd_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sd_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sd_socket.bind((ECU_IP, SD_PORT))
    transport, endpoint = await asyncio.get_running_loop().create_datagram_endpoint(FakeEcuEndpoint, local_addr=(ECU_IP, 0))
    yield FakeEcu(endpoint, transport.get_extra_info("sockname")[1], sd_socket, itertools.count(1))
    transport.close()
    sd_socket.close()


async def test_should_refuse_commands_fast_and_send_nothing_after_a_stop_offer_until_the_ecu_offers_again(
    backend_factory: Callable[..., SrpBackendProcess], fake_ecu: FakeEcu
):
    # given
    backend = backend_factory()
    expected = {
        "before the stop offer": OK,
        "after the stop offer": (SERVICE_UNAVAILABLE, False, True),
        "after the new offer": OK,
        "requests the ECU received": [SET_MODE_METHOD_ID, SET_MODE_METHOD_ID],
    }

    async with httpx.AsyncClient(base_url=backend.base_url, timeout=HTTP_TIMEOUT_S) as http:
        fake_ecu.offer()
        before_stop = await http.post(SET_MODE_PATH, json=SET_MODE_BODY)

        # when
        fake_ecu.stop_offer()
        await asyncio.sleep(SD_SETTLE_S)
        started = time.monotonic()
        after_stop = await http.post(SET_MODE_PATH, json=SET_MODE_BODY)
        refused_fast = time.monotonic() - started < FAST_REFUSAL_S
        fake_ecu.offer()
        after_new_offer = await http.post(SET_MODE_PATH, json=SET_MODE_BODY)

    # then
    assert {
        "before the stop offer": before_stop.status_code,
        "after the stop offer": (after_stop.status_code, after_stop.json().get("sent"), refused_fast),
        "after the new offer": after_new_offer.status_code,
        "requests the ECU received": fake_ecu.endpoint.requests,
    } == expected
