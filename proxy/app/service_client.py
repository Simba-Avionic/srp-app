from __future__ import annotations

import asyncio
import ipaddress
from typing import Any

from loguru import logger
from someipy import (
    EventGroup,
    MethodResult,
    ServiceBuilder,
    SomeIpMessage,
    TransportLayerProtocol,
    construct_client_service_instance,
)

from codegen.model import EventSpec, MethodSpec, ServiceSpec
from proxy.app.codec import Codec, CodecError
from proxy.app.settings import INTERFACE_IP

INSTANCE_ID = 1
SUBSCRIPTION_TTL_S = 5
FIND_POLL_INTERVAL_S = 0.1
SERVICE_FIND_TIMEOUT_S = 2.5
CLIENT_NOT_STARTED = "client_not_started"
# someipy has no exception class for this; call_method raises it before building or sending the message.
SOMEIPY_NOT_FOUND = "not found yet"
# SOME/IP SD sends StopOfferService as an OfferService entry with TTL 0.
STOP_OFFER_TTL = 0


class EcuOfflineError(RuntimeError):
    def __init__(self, message: str, reason: str | None = None):
        super().__init__(message)
        self.reason = reason


class ServiceClient:
    def __init__(self, spec: ServiceSpec, codec: Codec):
        self.spec = spec
        self.codec = codec
        self._events_by_id = {event.id: event for event in spec.events}
        self._values: dict[str, Any] = {event.slug: None for event in spec.events}
        self._instance: Any = None
        self._start_error: Exception | None = None
        self._undecodable: set[str] = set()
        self._send_lock = asyncio.Lock()
        self._offer_stopped = False

    def value(self, event_slug: str) -> Any:
        return self._values[event_slug]

    async def call(self, method: MethodSpec, value: Any) -> MethodResult:
        payload = self.codec.encode(method.in_type, value)
        reply = await self._send(method.id, payload)
        try:
            return await reply
        except RuntimeError as error:
            # The ECU can stop offering the service between the check in _send and the call task's first step.
            if SOMEIPY_NOT_FOUND not in str(error):
                raise
            raise EcuOfflineError(f"{self.spec.name} (0x{self.spec.id:04x}): ECU went offline, command not sent") from error

    async def run(self, service_discovery: Any) -> None:
        try:
            await self._start(service_discovery)
            await asyncio.Future()
        except asyncio.CancelledError:
            logger.info("{}: shutting down", self.spec.name)
        except Exception as error:
            self._start_error = error
            logger.exception("{}: cannot start the SOME/IP client", self.spec.name)
        finally:
            await self._shutdown()

    async def _send(self, method_id: int, payload: bytes) -> asyncio.Task[MethodResult]:
        # Give up quickly and never send later: a command queued for an offline ECU
        # (e.g. ABORT) must not fire when the ECU comes back minutes afterwards.
        try:
            async with asyncio.timeout(SERVICE_FIND_TIMEOUT_S), self._send_lock:
                while not self._instance or self._offer_stopped or not self._instance.service_found():
                    self._raise_if_not_started()
                    await asyncio.sleep(FIND_POLL_INTERVAL_S)
                # The lock hands over in arrival order. call_method sends before its first await, and this task's
                # first step is scheduled before the next waiter wakes, so commands reach the ECU in FIFO order.
                return asyncio.create_task(self._instance.call_method(method_id, payload))
        except TimeoutError as error:
            raise EcuOfflineError(
                f"{self.spec.name} (0x{self.spec.id:04x}): ECU not found within {SERVICE_FIND_TIMEOUT_S}s, command not sent"
            ) from error

    def _raise_if_not_started(self) -> None:
        if self._start_error is not None:
            raise EcuOfflineError(
                f"{self.spec.name}: SOME/IP client did not start on {INTERFACE_IP}:{self.spec.client_port}: {self._start_error}",
                CLIENT_NOT_STARTED,
            )

    async def _start(self, service_discovery: Any) -> None:
        builder = ServiceBuilder().with_service_id(self.spec.id).with_major_version(self.spec.major_version)
        if self.spec.eventgroup_id is not None:
            builder = builder.with_eventgroup(EventGroup(id=self.spec.eventgroup_id, event_ids=list(self._events_by_id)))
        self._instance = await construct_client_service_instance(
            service=builder.build(),
            instance_id=INSTANCE_ID,
            endpoint=(ipaddress.IPv4Address(INTERFACE_IP), self.spec.client_port),
            ttl=SUBSCRIPTION_TTL_S,
            sd_sender=service_discovery,
            protocol=TransportLayerProtocol.UDP,
        )
        if self.spec.eventgroup_id is not None:
            self._instance.register_callback(self._on_event)
            self._instance.subscribe_eventgroup(self.spec.eventgroup_id)
        service_discovery.attach(_StopOfferAware(self._instance, self))
        logger.info(
            "{} (0x{:04x}, major version {}): SOME/IP client on {}:{}",
            self.spec.name,
            self.spec.id,
            self.spec.major_version,
            INTERFACE_IP,
            self.spec.client_port,
        )

    async def _shutdown(self) -> None:
        if self._instance:
            await self._instance.close()

    def _on_offer(self, offered_service: Any) -> bool:
        if offered_service.service_id != self.spec.id:
            return True
        self._offer_stopped = offered_service.ttl == STOP_OFFER_TTL
        if self._offer_stopped:
            logger.warning("{} (0x{:04x}): ECU stopped offering the service", self.spec.name, self.spec.id)
            self._instance.handle_stop_offer_service(offered_service)
        return not self._offer_stopped

    def _on_event(self, message: SomeIpMessage) -> None:
        event = self._events_by_id.get(message.header.method_id)
        if event is None:
            logger.debug("{}: ignoring unknown event 0x{:04x}", self.spec.name, message.header.method_id)
            return
        try:
            self._values[event.slug] = _scaled(event, self.codec.decode(event.type, message.payload))
        except CodecError as error:
            self._values[event.slug] = None
            if event.slug not in self._undecodable:
                self._undecodable.add(event.slug)
                logger.error("{}: cannot decode event {}: {}", self.spec.name, event.name, error)
            return
        self._undecodable.discard(event.slug)


def _scaled(event: EventSpec, value: Any) -> Any:
    if event.divisor is None or value is None:
        return value
    return value / event.divisor


class _StopOfferAware:
    # The pinned someipy hands a StopOffer to handle_offer_service as an ordinary offer, so the service stays
    # "found" until the last offer's TTL runs out and the client subscribes again. Catch it here instead.
    def __init__(self, instance: Any, client: ServiceClient):
        self._instance = instance
        self._client = client

    def handle_offer_service(self, offered_service: Any) -> None:
        if self._client._on_offer(offered_service):
            self._instance.handle_offer_service(offered_service)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._instance, name)
