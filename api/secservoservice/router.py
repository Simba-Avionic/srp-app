
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from loguru import logger
from proxy.app.dataclasses.secservoservice_dataclass import (SetEtanolMainValveOut, SetEthanolVentValveOut)
from proxy.app.services.secservoservice import SecServoServiceManager
from api.common import process_method_result, ecu_offline_response, no_reply_response
from proxy.app.method_errors import EcuOfflineError

router = APIRouter(
    prefix="/secservoservice",
    tags=["secservoservice"]
)


@router.post("/setetanolmainvalve")
async def setetanolmainvalve(data: dict = Body(...)):
    try:
        service_manager = SecServoServiceManager()
        params = data or {}
        method_result = await service_manager.SetEtanolMainValve(**params)
        return process_method_result(method_result, deserialization_class=SetEtanolMainValveOut)
    except EcuOfflineError as e:
        return ecu_offline_response(e)
    except TimeoutError as e:
        return no_reply_response(e)
    except Exception as e:
        logger.exception("Error in setetanolmainvalve handler: %s", e)
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )

@router.post("/setethanolventvalve")
async def setethanolventvalve(data: dict = Body(...)):
    try:
        service_manager = SecServoServiceManager()
        params = data or {}
        method_result = await service_manager.SetEthanolVentValve(**params)
        return process_method_result(method_result, deserialization_class=SetEthanolVentValveOut)
    except EcuOfflineError as e:
        return ecu_offline_response(e)
    except TimeoutError as e:
        return no_reply_response(e)
    except Exception as e:
        logger.exception("Error in setethanolventvalve handler: %s", e)
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )
