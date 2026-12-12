
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from loguru import logger
from proxy.app.dataclasses.recoveryservice_dataclass import (OpenReefedParachuteOut, UnreefeParachuteOut)
from proxy.app.services.recoveryservice import RecoveryServiceManager
from api.common import process_method_result, ecu_offline_response, no_reply_response
from proxy.app.method_errors import EcuOfflineError

router = APIRouter(
    prefix="/recoveryservice",
    tags=["recoveryservice"]
)


@router.post("/openreefedparachute")
async def openreefedparachute(data: dict = Body(...)):
    try:
        service_manager = RecoveryServiceManager()
        params = data or {}
        method_result = await service_manager.OpenReefedParachute(**params)
        return process_method_result(method_result, deserialization_class=OpenReefedParachuteOut)
    except EcuOfflineError as e:
        return ecu_offline_response(e)
    except TimeoutError as e:
        return no_reply_response(e)
    except Exception as e:
        logger.exception("Error in openreefedparachute handler: %s", e)
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )

@router.post("/unreefeparachute")
async def unreefeparachute(data: dict = Body(...)):
    try:
        service_manager = RecoveryServiceManager()
        params = data or {}
        method_result = await service_manager.UnreefeParachute(**params)
        return process_method_result(method_result, deserialization_class=UnreefeParachuteOut)
    except EcuOfflineError as e:
        return ecu_offline_response(e)
    except TimeoutError as e:
        return no_reply_response(e)
    except Exception as e:
        logger.exception("Error in unreefeparachute handler: %s", e)
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )
