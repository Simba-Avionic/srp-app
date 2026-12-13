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

from codegen.model import EventSpec, Manifest, MethodSpec, ServiceSpec
from proxy.app.codec import Codec
from proxy.app.method_errors import SERVICE_FIND_TIMEOUT_S, EcuOfflineError
from proxy.app.settings import INTERFACE_IP

INSTANCE_ID = 1
SUBSCRIPTION_TTL_S = 5
FIND_POLL_INTERVAL_S = 0.1


class ServiceClient:
    def __init__(self, spec: ServiceSpec, manifest: Manifest):
        self.spec = spec
        self.codec = Codec(manifest.structs)
        self._events_by_id = {event.id: event for event in spec.events}
        self._values: dict[str, Any] = {event.slug: None for event in spec.events}
        self._instance: Any = None

    def value(self, event_slug: str) -> Any:
        return self._values[event_slug]

    async def call(self, method: MethodSpec, value: Any) -> MethodResult:
        payload = self.codec.encode(method.in_type, value)
        await self._find_service()
        return await self._instance.call_method(method.id, payload)

    async def run(self, service_discovery: Any) -> None:
        await self._start(service_discovery)
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            logger.info("{}: shutting down", self.spec.name)
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._instance:
            await self._instance.close()

    async def _find_service(self) -> None:
        # Give up quickly and never send later: a command queued for an offline ECU
        # (e.g. ABORT) must not fire when the ECU comes back minutes afterwards.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SERVICE_FIND_TIMEOUT_S
        while not self._instance or not self._instance.service_found():
            if loop.time() >= deadline:
                raise EcuOfflineError(f"{self.spec.name}Manager: ECU not found within {SERVICE_FIND_TIMEOUT_S}s, command not sent")
            await asyncio.sleep(FIND_POLL_INTERVAL_S)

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
        service_discovery.attach(self._instance)

    def _on_event(self, message: SomeIpMessage) -> None:
        event = self._events_by_id.get(message.header.method_id)
        if event is None:
            logger.debug("{}: ignoring unknown event 0x{:04x}", self.spec.name, message.header.method_id)
            return
        try:
            self._values[event.slug] = _scaled(event, self.codec.decode(event.type, message.payload))
        except Exception:
            logger.exception("{}: cannot decode event {} from {}", self.spec.name, event.name, message.payload.hex())


def _scaled(event: EventSpec, value: Any) -> Any:
    if event.divisor is None:
        return value
    return value / event.divisor
