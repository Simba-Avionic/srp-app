
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from loguru import logger
from proxy.app.dataclasses.engineservice_dataclass import (SetModeOut)
from proxy.app.services.engineservice import EngineServiceManager
from api.common import process_method_result, ecu_offline_response, no_reply_response
from proxy.app.method_errors import EcuOfflineError

router = APIRouter(
    prefix="/engineservice",
    tags=["engineservice"]
)


@router.post("/setmode")
async def setmode(data: dict = Body(...)):
    try:
        service_manager = EngineServiceManager()
        params = data or {}
        method_result = await service_manager.SetMode(**params)
        return process_method_result(method_result, deserialization_class=SetModeOut)
    except EcuOfflineError as e:
        return ecu_offline_response(e)
    except TimeoutError as e:
        return no_reply_response(e)
    except Exception as e:
        logger.exception("Error in setmode handler: %s", e)
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )
