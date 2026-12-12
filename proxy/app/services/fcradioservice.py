
import ipaddress
import asyncio
from loguru import logger

from someipy import (
    construct_client_service_instance,
    TransportLayerProtocol,
    ServiceBuilder, 
    SomeIpMessage,
    EventGroup
)
from proxy.app.settings import INTERFACE_IP
from proxy.app.method_errors import EcuOfflineError, SERVICE_FIND_TIMEOUT_S
from proxy.app.dataclasses.fcradioservice_dataclass import RadioStatusEventOut

class FcRadioServiceManager:
    __instance = None

    def __new__(cls, *args, **kwargs):
        if not cls.__instance:
            cls.__instance = super(FcRadioServiceManager, cls).__new__(cls)
        return cls.__instance

    def __init__(self):
        if not hasattr(self, 'initialized'):
            self.service_discovery = None
            self.initialized = False
            self.instance = None
            self.radiostatusevent = None

    async def find_service(self):
        # Give up quickly and never send later: a command queued for an offline ECU
        # (e.g. ABORT) must not fire when the ECU comes back minutes afterwards.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SERVICE_FIND_TIMEOUT_S
        while not self.instance or not self.instance.service_found():
            if loop.time() >= deadline:
                raise EcuOfflineError(
                    f"{type(self).__name__}: ECU not found within {SERVICE_FIND_TIMEOUT_S}s, command not sent"
                )
            logger.debug("Waiting for service")
            await asyncio.sleep(0.1)

    def assign_service_discovery(self, new_sd):
        self.service_discovery = new_sd

    async def setup_manager(self) -> None:            
        event_group = EventGroup(
            id=32769, event_ids=[32769]
        )

        fcradioservice = (
            ServiceBuilder()
            .with_service_id(545)
            .with_major_version(1).with_eventgroup(event_group)
            .build()
        )

        self.instance = await construct_client_service_instance(
            service=fcradioservice,
            instance_id=1,
            endpoint=(ipaddress.IPv4Address(INTERFACE_IP), 10324),
            ttl=5,
            sd_sender=self.service_discovery,
            protocol=TransportLayerProtocol.UDP,
        )
        self.instance.register_callback(self.event_callback)
        self.instance.subscribe_eventgroup(event_group.id)
        self.service_discovery.attach(self.instance)
        
    def event_callback(self, someip_message: SomeIpMessage) -> None:
        match someip_message.header.method_id:
            case 32769:
                try:
                    RadioStatusEvent_msg = RadioStatusEventOut().deserialize(someip_message.payload)
                    self.radiostatusevent = [RadioStatusEvent_msg.data.rxerrors.value, RadioStatusEvent_msg.data.fixed.value, RadioStatusEvent_msg.data.rssi.value, RadioStatusEvent_msg.data.remrssi.value, RadioStatusEvent_msg.data.txbuf.value, RadioStatusEvent_msg.data.noise.value, RadioStatusEvent_msg.data.remnoise.value]
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
    async def shutdown(self):
        if self.instance:
            await self.instance.close()

    def get_radiostatusevent(self):
        return self.radiostatusevent
    
async def initialize_fcradioservice(sd):
    service_manager = FcRadioServiceManager()
    service_manager.assign_service_discovery(sd)
    await service_manager.setup_manager()
    try:
        await asyncio.Future()
    except asyncio.CancelledError:
        logger.info("Shutting down...")
    finally:
        await service_manager.shutdown()
