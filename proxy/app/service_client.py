from __future__ import annotations

import asyncio
import dataclasses
import ipaddress
import time
from typing import Any

from loguru import logger
from someipy import (
    EventGroup,
    MessageType,
    MethodResult,
    ReturnCode,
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
OFFLINE_CHECK_INTERVAL_S = 0.1
SERVICE_FIND_TIMEOUT_S = 2.5
CLIENT_NOT_STARTED = "client_not_started"
# someipy has no exception class for this; call_method raises it before building or sending the message.
SOMEIPY_NOT_FOUND = "not found yet"
# SOME/IP SD sends StopOfferService as an OfferService entry with TTL 0.
STOP_OFFER_TTL = 0
REPLY_TYPES = frozenset({MessageType.RESPONSE.value, MessageType.ERROR.value})
SOMEIPY_RETURN_CODES = frozenset(code.value for code in ReturnCode)
# Minor versions are backward compatible, so an ECU offering a newer minor than the definition still speaks our methods.
# someipy otherwise requires the client's minor (default 0) exactly, so a minor bump made every command 503 "ECU not found".
ANY_MINOR_VERSION = 0xFFFFFFFF
MS_PER_S = 1000


class EcuOfflineError(RuntimeError):
    def __init__(self, message: str, reason: str | None = None):
        super().__init__(message)
        self.reason = reason


@dataclasses.dataclass(frozen=True)
class ApplicationReturnCode:
    # Stands in for someipy's ReturnCode, which only knows the generic codes 0x00-0x0A.
    value: int

    @property
    def name(self) -> str:
        return f"0x{self.value:02X}"


class ServiceClient:
    def __init__(self, spec: ServiceSpec, codec: Codec):
        self.spec = spec
        self.codec = codec
        self._events_by_id = {event.id: event for event in spec.events}
        self._values: dict[str, Any] = {event.slug: None for event in spec.events}
        self._max_age_s = {event.slug: event.max_age_ms / MS_PER_S for event in spec.events if event.max_age_ms is not None}
        self._received_at: dict[str, float] = {}
        self._instance: Any = None
        self._start_error: Exception | None = None
        self._undecodable: set[str] = set()
        self._send_lock = asyncio.Lock()
        # Stop offers with TTL 0, so an offer matches one when its TTL is set to 0. Each future is done once
        # someipy has stored every offer it received before that stop offer.
        self._stopped_offers: dict[Any, asyncio.Future[None]] = {}

    def value(self, event_slug: str) -> Any:
        self._forget_values_while_offline()
        if self._is_stale(event_slug):
            return None
        return self._values[event_slug]

    async def call(self, method: MethodSpec, value: Any) -> MethodResult:
        payload = self.codec.encode(method.in_type, value)
        reply = await self._send(method.id, payload)
        try:
            return await reply
        except RuntimeError as error:
            # The ECU's offer can time out between the check in _send and the call task's first step.
            if SOMEIPY_NOT_FOUND not in str(error):
                raise
            raise EcuOfflineError(_went_offline(self.spec)) from error

    async def run(self, service_discovery: Any) -> None:
        try:
            await self._start(service_discovery)
            # Also when nobody reads the values: an on-change event must not show its pre-outage value after the ECU returns.
            while True:
                await asyncio.sleep(OFFLINE_CHECK_INTERVAL_S)
                self._forget_values_while_offline()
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
                while not await self._ready_to_send():
                    self._raise_if_not_started()
                    await asyncio.sleep(FIND_POLL_INTERVAL_S)
                # The lock hands over in arrival order. call_method sends before its first await, and this task's
                # first step is scheduled before the next waiter wakes, so commands reach the ECU in FIFO order.
                return asyncio.create_task(self._call_unless_stopped(method_id, payload))
        except TimeoutError as error:
            raise EcuOfflineError(
                f"{self.spec.name} (0x{self.spec.id:04x}): ECU not found within {SERVICE_FIND_TIMEOUT_S}s, command not sent"
            ) from error

    async def _ready_to_send(self) -> bool:
        if not self._instance:
            return False
        await self._forget_stopped_offers()
        return bool(self._instance.service_found()) and not self._stopped_offer_stored()

    async def _forget_stopped_offers(self) -> None:
        # someipy's handle_stop_offer_service cannot do this: SdService equality includes the TTL, so the stop offer
        # (TTL 0) never matches the stored offer (TTL 30), which stays "found" and keeps its endpoint for call_method.
        # The store's own remove is used because it waits for the offer's timeout task, whose late cleanup would
        # otherwise drop an equal offer stored again in the meantime. remove returns without yielding, and leaves the
        # offer stored, when that task has just finished, so this makes one pass and _send polls again.
        offers = self._instance._offered_services
        for offer in [stored.value for stored in offers.values if _as_stop_offer(stored.value) in self._stopped_offers]:
            await offers.remove(offer)

    def _stopped_offer_stored(self) -> bool:
        return any(_as_stop_offer(stored.value) in self._stopped_offers for stored in self._instance._offered_services.values)

    async def _call_unless_stopped(self, method_id: int, payload: bytes) -> MethodResult:
        # A stop offer can arrive after _send checked, and call_method would still pick its stored offer.
        # call_method sends before its first await, so nothing can arrive between this check and the send.
        if self._stopped_offer_stored():
            raise EcuOfflineError(_went_offline(self.spec))
        return await self._instance.call_method(method_id, payload)

    def _online(self) -> bool:
        # someipy's service_found also counts a stopped offer that is still stored. An ECU that restarted on another port
        # has its new offer stored next to the stopped one and sends events, so any offer that was not stopped counts.
        return bool(self._instance) and any(
            _as_stop_offer(stored.value) not in self._stopped_offers for stored in self._instance._offered_services.values
        )

    def _forget_values_while_offline(self) -> None:
        # An ECU that stopped offering (StopOffer or SD TTL lapsed) sends nothing, so its last values would look live.
        if not self._online():
            self._values = dict.fromkeys(self._values)

    def _is_stale(self, event_slug: str) -> bool:
        # An ECU can keep offering while one of its events goes silent: EnvApp skips a pressure update when the
        # sensor read fails and only logs it, so without this the last pressure would look live.
        max_age_s = self._max_age_s.get(event_slug)
        received_at = self._received_at.get(event_slug)
        return max_age_s is not None and received_at is not None and time.monotonic() - received_at > max_age_s

    def _raise_if_not_started(self) -> None:
        if self._start_error is not None:
            raise EcuOfflineError(
                f"{self.spec.name}: SOME/IP client did not start on {INTERFACE_IP}:{self.spec.client_port}: {self._start_error}",
                CLIENT_NOT_STARTED,
            )

    async def _start(self, service_discovery: Any) -> None:
        builder = ServiceBuilder().with_service_id(self.spec.id).with_major_version(self.spec.major_version)
        builder = builder.with_minor_version(ANY_MINOR_VERSION)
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
        self._instance._someip_endpoint.set_someip_callback(self._on_message)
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

    def _on_offer(self, offered_service: Any) -> None:
        self._forget_unneeded_stop_offers()
        if offered_service.ttl != STOP_OFFER_TTL:
            self._stopped_offers.pop(_as_stop_offer(offered_service), None)
            self._instance.handle_offer_service(offered_service)
            return
        if offered_service.service_id != self.spec.id:
            return
        # The offer it stops may still be on its way into someipy's store, so it is removed before each send instead.
        # someipy stores an offer in a task created when the offer arrives; a callback queued now runs after that
        # task's first step, by which time the offer is stored, or an equal one still is while it replaces it.
        loop = asyncio.get_running_loop()
        offers_stored = loop.create_future()
        loop.call_soon(offers_stored.set_result, None)
        self._stopped_offers[offered_service] = offers_stored
        if (offered_service.service_id, offered_service.instance_id) == (self.spec.id, INSTANCE_ID):
            logger.warning("{} (0x{:04x}): ECU stopped offering the service", self.spec.name, self.spec.id)
        # At once: if the ECU offers again before the next check in run, that check finds it online and keeps the old values.
        self._forget_values_while_offline()
        self._instance.handle_stop_offer_service(offered_service)

    def _forget_unneeded_stop_offers(self) -> None:
        # A stop offer is still needed while its offer is stored, or may yet be stored, in someipy.
        stored = {_as_stop_offer(entry.value) for entry in self._instance._offered_services.values}
        self._stopped_offers = {
            stop_offer: offers_stored
            for stop_offer, offers_stored in self._stopped_offers.items()
            if stop_offer in stored or not offers_stored.done()
        }

    def _on_message(self, message: SomeIpMessage, address: tuple[str, int]) -> None:
        header = message.header
        if header.message_type in REPLY_TYPES and header.return_code not in SOMEIPY_RETURN_CODES:
            self._resolve_call(message)
            return
        self._instance.someip_message_received(message, address)

    def _resolve_call(self, message: SomeIpMessage) -> None:
        # The pinned someipy raises ValueError on a return code it does not know (such as an ECU's own 0x20-0x5E)
        # and drops the reply, so the operator saw "sent, not confirmed" after 10 s instead of the ECU's answer.
        # Mirrors someipy's someip_message_received; tests/unit/test_service_client.py runs it against the pinned version.
        header = message.header
        call_future = self._instance._method_call_futures.get(header.session_id)
        if call_future is None or call_future.done() or header.client_id != self._instance._client_id:
            return
        result = MethodResult()
        result.message_type = MessageType(header.message_type)
        result.return_code = ApplicationReturnCode(header.return_code)
        result.payload = message.payload
        call_future.set_result(result)

    def _on_event(self, message: SomeIpMessage) -> None:
        event = self._events_by_id.get(message.header.method_id)
        if event is None:
            logger.debug("{}: ignoring unknown event 0x{:04x}", self.spec.name, message.header.method_id)
            return
        try:
            self._values[event.slug] = _scaled(event, self.codec.decode(event.type, message.payload))
            self._received_at[event.slug] = time.monotonic()
        except CodecError as error:
            self._values[event.slug] = None
            if event.slug not in self._undecodable:
                self._undecodable.add(event.slug)
                logger.error("{}: cannot decode event {}: {}", self.spec.name, event.name, error)
            return
        self._undecodable.discard(event.slug)


def _went_offline(spec: ServiceSpec) -> str:
    return f"{spec.name} (0x{spec.id:04x}): ECU went offline, command not sent"


def _as_stop_offer(offered_service: Any) -> Any:
    return dataclasses.replace(offered_service, ttl=STOP_OFFER_TTL)


def _scaled(event: EventSpec, value: Any) -> Any:
    if event.divisor is None or value is None:
        return value
    return value / event.divisor


class _StopOfferAware:
    # The pinned someipy hands a StopOffer to handle_offer_service as an ordinary offer, which would store it
    # and subscribe again, and never calls handle_stop_offer_service. Catch it here instead.
    def __init__(self, instance: Any, client: ServiceClient):
        self._instance = instance
        self._client = client

    def handle_offer_service(self, offered_service: Any) -> None:
        self._client._on_offer(offered_service)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._instance, name)
