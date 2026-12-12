import asyncio
import contextlib
import ipaddress
import logging
import os
import random
import sys
from pathlib import Path
from typing import Tuple

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from someipy import (  # noqa: E402
    EventGroup,
    MessageType,
    MethodResult,
    ReturnCode,
    ServiceBuilder,
    TransportLayerProtocol,
    construct_server_service_instance,
)
from someipy.logging import set_someipy_log_level  # noqa: E402
from someipy.service import Method  # noqa: E402
from someipy.service_discovery import construct_service_discovery  # noqa: E402

from proxy.app.dataclasses.engineservice_dataclass import (  # noqa: E402
    CurrentModeOut,
    SetModeIn,
    SetModeOut,
)

SD_MULTICAST_GROUP = os.environ.get("MULTICAST_GROUP") or "224.224.224.245"
SD_PORT = int(os.environ.get("SD_PORT") or "30490")
INTERFACE_IP = os.environ.get("INTERFACE_IP") or "127.0.0.2"

SERVICE_ID = 518
SET_MODE_METHOD_ID = 2
EVENTGROUP_ID = 32769
EVENT_ID = 32769
INSTANCE_ID = 1

VALID_ENGINE_MODES = (1, 2, 3, 64)
_current_mode: int = 1


async def set_mode_method_handler(input_data: bytes, addr: Tuple[str, int]) -> MethodResult:
    global _current_mode
    print(
        f"Received SetMode data: {' '.join(f'0x{b:02x}' for b in input_data)} "
        f"from IP: {addr[0]} Port: {addr[1]}"
    )

    result = MethodResult()
    if len(input_data) != 1:
        print(f"Error during deserialization: expected 1-byte SetMode payload, got {len(input_data)} bytes")
        result.message_type = MessageType.RESPONSE
        result.return_code = ReturnCode.E_MALFORMED_MESSAGE
        return result

    try:
        in_data = SetModeIn().deserialize(input_data)
        _current_mode = int(in_data.data.value)
        print(f"Requested engine mode: {_current_mode}")
    except Exception as e:
        print(f"Error during deserialization: {e}")
        result.message_type = MessageType.RESPONSE
        result.return_code = ReturnCode.E_MALFORMED_MESSAGE
        return result

    out = SetModeOut()
    out.data.value = True
    payload = out.serialize()
    print(f"Send back: {' '.join(f'0x{b:02x}' for b in payload)}")

    result.message_type = MessageType.RESPONSE
    result.return_code = ReturnCode.E_OK
    result.payload = payload
    return result


def create_engine_message(msg: CurrentModeOut, *, randomize: bool = False) -> CurrentModeOut:
    msg.data.value = random.choice(VALID_ENGINE_MODES) if randomize else _current_mode
    return msg


async def setup_service_discovery():
    interface_ip = os.environ.get("INTERFACE_IP") or INTERFACE_IP
    multicast_group = os.environ.get("MULTICAST_GROUP") or SD_MULTICAST_GROUP
    sd_port = int(os.environ.get("SD_PORT") or SD_PORT)
    return await construct_service_discovery(multicast_group, sd_port, interface_ip)


async def setup_instances(service_discovery):
    interface_ip = os.environ.get("INTERFACE_IP") or INTERFACE_IP
    setmode_method = Method(id=SET_MODE_METHOD_ID, method_handler=set_mode_method_handler)
    engine_eventgroup = EventGroup(id=EVENTGROUP_ID, event_ids=[EVENT_ID])

    service = (
        ServiceBuilder()
        .with_service_id(SERVICE_ID)
        .with_major_version(1)
        .with_method(setmode_method)
        .with_eventgroup(engine_eventgroup)
        .build()
    )

    service_instance = await construct_server_service_instance(
        service,
        instance_id=INSTANCE_ID,
        endpoint=(ipaddress.IPv4Address(interface_ip), 3000),
        ttl=255,
        sd_sender=service_discovery,
        cyclic_offer_delay_ms=2000,
        protocol=TransportLayerProtocol.UDP,
    )
    service_discovery.attach(service_instance)
    service_instance.start_offer()
    return service_instance


async def _cleanup(service_instance, service_discovery) -> None:
    try:
        if service_instance is not None:
            try:
                await service_instance.stop_offer()
            except (asyncio.CancelledError, Exception):
                pass
            if service_discovery is not None and hasattr(service_discovery, "detach"):
                with contextlib.suppress(Exception):
                    service_discovery.detach(service_instance)
            endpoint = getattr(service_instance, "_someip_endpoint", None)
            if endpoint is not None and hasattr(endpoint, "shutdown"):
                with contextlib.suppress(Exception):
                    endpoint.shutdown()
    finally:
        if service_discovery is not None:
            with contextlib.suppress(Exception):
                service_discovery.close()


async def main():
    set_someipy_log_level(logging.INFO)
    service_discovery = await setup_service_discovery()
    service_instance = None
    try:
        service_instance = await setup_instances(service_discovery)
        msg = CurrentModeOut()
        while True:
            await asyncio.sleep(0.1)
            engine_msg = create_engine_message(msg)
            payload = engine_msg.serialize()
            service_instance.send_event(EVENTGROUP_ID, EVENT_ID, payload)
    except asyncio.CancelledError:
        pass
    finally:
        await _cleanup(service_instance, service_discovery)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
