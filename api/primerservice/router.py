
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from loguru import logger
from proxy.app.dataclasses.primerservice_dataclass import (StartPrimeOut)
from proxy.app.services.primerservice import PrimerServiceManager
from api.common import process_method_result, ecu_offline_response, no_reply_response
from proxy.app.method_errors import EcuOfflineError

router = APIRouter(
    prefix="/primerservice",
    tags=["primerservice"]
)


@router.post("/startprime")
async def startprime(data: dict = Body(...)):
    try:
        service_manager = PrimerServiceManager()
        params = data or {}
        method_result = await service_manager.StartPrime(**params)
        return process_method_result(method_result, deserialization_class=StartPrimeOut)
    except EcuOfflineError as e:
        return ecu_offline_response(e)
    except TimeoutError as e:
        return no_reply_response(e)
    except Exception as e:
        logger.exception("Error in startprime handler: %s", e)
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )
