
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
from proxy.app.dataclasses.gpsservice_dataclass import GPSStatusEventOut
from proxy.app.dataclasses.gpsservice_dataclass import GPSRMCStatusEventOut
from proxy.app.dataclasses.gpsservice_dataclass import GPSVTGStatusEventOut

class GPSServiceManager:
    __instance = None

    def __new__(cls, *args, **kwargs):
        if not cls.__instance:
            cls.__instance = super(GPSServiceManager, cls).__new__(cls)
        return cls.__instance

    def __init__(self):
        if not hasattr(self, 'initialized'):
            self.service_discovery = None
            self.initialized = False
            self.instance = None
            self.gpsstatusevent = None
            self.gpsrmcstatusevent = None
            self.gpsvtgstatusevent = None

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
            id=32769, event_ids=[32769, 32770, 32771]
        )

        gpsservice = (
            ServiceBuilder()
            .with_service_id(519)
            .with_major_version(1).with_eventgroup(event_group)
            .build()
        )

        self.instance = await construct_client_service_instance(
            service=gpsservice,
            instance_id=1,
            endpoint=(ipaddress.IPv4Address(INTERFACE_IP), 10334),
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
                    GPSStatusEvent_msg = GPSStatusEventOut().deserialize(someip_message.payload)
                    self.gpsstatusevent = [GPSStatusEvent_msg.data.latitude.value, GPSStatusEvent_msg.data.longitude.value, GPSStatusEvent_msg.data.altitude.value]
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32770:
                try:
                    GPSRMCStatusEvent_msg = GPSRMCStatusEventOut().deserialize(someip_message.payload)
                    self.gpsrmcstatusevent = [GPSRMCStatusEvent_msg.data.latitude.value, GPSRMCStatusEvent_msg.data.longitude.value, GPSRMCStatusEvent_msg.data.speed.value, GPSRMCStatusEvent_msg.data.angle.value]
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32771:
                try:
                    GPSVTGStatusEvent_msg = GPSVTGStatusEventOut().deserialize(someip_message.payload)
                    self.gpsvtgstatusevent = [GPSVTGStatusEvent_msg.data.trueCourse.value, GPSVTGStatusEvent_msg.data.relativeSpeed.value]
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
    async def shutdown(self):
        if self.instance:
            await self.instance.close()

    def get_gpsstatusevent(self):
        return self.gpsstatusevent
    
    def get_gpsrmcstatusevent(self):
        return self.gpsrmcstatusevent
    
    def get_gpsvtgstatusevent(self):
        return self.gpsvtgstatusevent
    
async def initialize_gpsservice(sd):
    service_manager = GPSServiceManager()
    service_manager.assign_service_discovery(sd)
    await service_manager.setup_manager()
    try:
        await asyncio.Future()
    except asyncio.CancelledError:
        logger.info("Shutting down...")
    finally:
        await service_manager.shutdown()
