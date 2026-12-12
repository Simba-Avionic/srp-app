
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
from proxy.app.pressure import pressure_from_raw
from proxy.app.temperature import temperature_from_raw
from proxy.app.dataclasses.envapp_dataclass import NewTempEvent_1Out
from proxy.app.dataclasses.envapp_dataclass import NewTempEvent_2Out
from proxy.app.dataclasses.envapp_dataclass import NewTempEvent_3Out
from proxy.app.dataclasses.envapp_dataclass import NewOxidizerPressEventOut
from proxy.app.dataclasses.envapp_dataclass import NewPressureFeedPressEventOut
from proxy.app.dataclasses.envapp_dataclass import NewChamberPressEvent1Out
from proxy.app.dataclasses.envapp_dataclass import NewBoardTempEvent1Out
from proxy.app.dataclasses.envapp_dataclass import NewBoardTempEvent2Out
from proxy.app.dataclasses.envapp_dataclass import NewBoardTempEvent3Out

class EnvAppManager:
    __instance = None

    def __new__(cls, *args, **kwargs):
        if not cls.__instance:
            cls.__instance = super(EnvAppManager, cls).__new__(cls)
        return cls.__instance

    def __init__(self):
        if not hasattr(self, 'initialized'):
            self.service_discovery = None
            self.initialized = False
            self.instance = None
            self.newtempevent_1 = None
            self.newtempevent_2 = None
            self.newtempevent_3 = None
            self.newoxidizerpressevent = None
            self.newpressurefeedpressevent = None
            self.newchamberpressevent1 = None
            self.newboardtempevent1 = None
            self.newboardtempevent2 = None
            self.newboardtempevent3 = None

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
            id=32769, event_ids=[32769, 32770, 32771, 32772, 32773, 32774, 32775, 32776, 32777]
        )

        envapp = (
            ServiceBuilder()
            .with_service_id(514)
            .with_major_version(1).with_eventgroup(event_group)
            .build()
        )

        self.instance = await construct_client_service_instance(
            service=envapp,
            instance_id=1,
            endpoint=(ipaddress.IPv4Address(INTERFACE_IP), 10320),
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
                    newTempEvent_1_msg = NewTempEvent_1Out().deserialize(someip_message.payload)
                    self.newtempevent_1 = temperature_from_raw(newTempEvent_1_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32770:
                try:
                    newTempEvent_2_msg = NewTempEvent_2Out().deserialize(someip_message.payload)
                    self.newtempevent_2 = temperature_from_raw(newTempEvent_2_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32771:
                try:
                    newTempEvent_3_msg = NewTempEvent_3Out().deserialize(someip_message.payload)
                    self.newtempevent_3 = temperature_from_raw(newTempEvent_3_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32772:
                try:
                    newOxidizerPressEvent_msg = NewOxidizerPressEventOut().deserialize(someip_message.payload)
                    self.newoxidizerpressevent = pressure_from_raw(newOxidizerPressEvent_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32773:
                try:
                    newPressureFeedPressEvent_msg = NewPressureFeedPressEventOut().deserialize(someip_message.payload)
                    self.newpressurefeedpressevent = pressure_from_raw(newPressureFeedPressEvent_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32774:
                try:
                    newChamberPressEvent1_msg = NewChamberPressEvent1Out().deserialize(someip_message.payload)
                    self.newchamberpressevent1 = pressure_from_raw(newChamberPressEvent1_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32775:
                try:
                    newBoardTempEvent1_msg = NewBoardTempEvent1Out().deserialize(someip_message.payload)
                    self.newboardtempevent1 = temperature_from_raw(newBoardTempEvent1_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32776:
                try:
                    newBoardTempEvent2_msg = NewBoardTempEvent2Out().deserialize(someip_message.payload)
                    self.newboardtempevent2 = temperature_from_raw(newBoardTempEvent2_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
            case 32777:
                try:
                    newBoardTempEvent3_msg = NewBoardTempEvent3Out().deserialize(someip_message.payload)
                    self.newboardtempevent3 = temperature_from_raw(newBoardTempEvent3_msg.data.value)
                except Exception as e:
                    logger.exception(f"Error in deserialization: {e}")
    
    async def shutdown(self):
        if self.instance:
            await self.instance.close()

    def get_newtempevent_1(self):
        return self.newtempevent_1
    
    def get_newtempevent_2(self):
        return self.newtempevent_2
    
    def get_newtempevent_3(self):
        return self.newtempevent_3
    
    def get_newoxidizerpressevent(self):
        return self.newoxidizerpressevent
    
    def get_newpressurefeedpressevent(self):
        return self.newpressurefeedpressevent
    
    def get_newchamberpressevent1(self):
        return self.newchamberpressevent1
    
    def get_newboardtempevent1(self):
        return self.newboardtempevent1
    
    def get_newboardtempevent2(self):
        return self.newboardtempevent2
    
    def get_newboardtempevent3(self):
        return self.newboardtempevent3
    
async def initialize_envapp(sd):
    service_manager = EnvAppManager()
    service_manager.assign_service_discovery(sd)
    await service_manager.setup_manager()
    try:
        await asyncio.Future()
    except asyncio.CancelledError:
        logger.info("Shutting down...")
    finally:
        await service_manager.shutdown()
