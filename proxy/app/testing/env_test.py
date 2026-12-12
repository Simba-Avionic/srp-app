import asyncio
import contextlib
import ipaddress
import logging
import os
import random
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from someipy import (  # noqa: E402
    EventGroup,
    ServiceBuilder,
    TransportLayerProtocol,
    construct_server_service_instance,
)
from someipy.logging import set_someipy_log_level  # noqa: E402
from someipy.service_discovery import construct_service_discovery  # noqa: E402

from proxy.app.dataclasses.envapp_dataclass import (  # noqa: E402
    NewBoardTempEvent1Out,
    NewBoardTempEvent2Out,
    NewBoardTempEvent3Out,
    NewChamberPressEvent1Out,
    NewOxidizerPressEventOut,
    NewPressureFeedPressEventOut,
    NewTempEvent_1Out,
    NewTempEvent_2Out,
    NewTempEvent_3Out,
)

SD_MULTICAST_GROUP = os.environ.get("MULTICAST_GROUP") or "224.224.224.245"
SD_PORT = int(os.environ.get("SD_PORT") or "30490")
INTERFACE_IP = os.environ.get("INTERFACE_IP") or "127.0.0.3"

ENV_SERVICE_ID = 514
ENV_EVENTGROUP_ID = 32769
ENV_INSTANCE_ID = 1

ENV_EVENT_TYPES = {
    32769: NewTempEvent_1Out,
    32770: NewTempEvent_2Out,
    32771: NewTempEvent_3Out,
    32772: NewOxidizerPressEventOut,
    32773: NewPressureFeedPressEventOut,
    32774: NewChamberPressEvent1Out,
    32775: NewBoardTempEvent1Out,
    32776: NewBoardTempEvent2Out,
    32777: NewBoardTempEvent3Out,
}
ENV_EVENT_IDS = list(ENV_EVENT_TYPES.keys())


def create_env_message(msg):
    """Populate a Sint16 EnvApp telemetry message across negative cryogenic and positive ranges."""
    msg.data.value = random.randint(-2000, 4500)
    return msg


async def setup_service_discovery():
    interface_ip = os.environ.get("INTERFACE_IP") or INTERFACE_IP
    multicast_group = os.environ.get("MULTICAST_GROUP") or SD_MULTICAST_GROUP
    sd_port = int(os.environ.get("SD_PORT") or SD_PORT)
    return await construct_service_discovery(multicast_group, sd_port, interface_ip)


async def setup_server_service(service_discovery):
    interface_ip = os.environ.get("INTERFACE_IP") or INTERFACE_IP
    env_eventgroup = EventGroup(
        id=ENV_EVENTGROUP_ID,
        event_ids=ENV_EVENT_IDS,
    )
    env_service = (
        ServiceBuilder()
        .with_service_id(ENV_SERVICE_ID)
        .with_major_version(1)
        .with_eventgroup(env_eventgroup)
        .build()
    )

    service_instance = await construct_server_service_instance(
        env_service,
        instance_id=ENV_INSTANCE_ID,
        endpoint=(ipaddress.IPv4Address(interface_ip), 3111),
        ttl=5,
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


async def main_send():
    set_someipy_log_level(logging.INFO)
    service_discovery = await setup_service_discovery()
    service_instance = None

    try:
        service_instance = await setup_server_service(service_discovery)
        while True:
            await asyncio.sleep(0.1)
            for event_id, msg_cls in ENV_EVENT_TYPES.items():
                msg = create_env_message(msg_cls())
                payload = msg.serialize()
                service_instance.send_event(ENV_EVENTGROUP_ID, event_id, payload)
    except asyncio.CancelledError:
        print("Stopping service offer...")
    finally:
        await _cleanup(service_instance, service_discovery)


if __name__ == "__main__":
    try:
        asyncio.run(main_send())
    except KeyboardInterrupt:
        pass
