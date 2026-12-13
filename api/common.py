from __future__ import annotations

from typing import Any

from fastapi import status
from fastapi.responses import JSONResponse
from loguru import logger
from someipy import MessageType, MethodResult, ReturnCode

from proxy.app.codec import Codec


def method_result_response(method_result: MethodResult, codec: Codec, out_type: str) -> dict[str, Any] | JSONResponse:
    if method_result.message_type != MessageType.RESPONSE:
        logger.error("ECU returned message type {}", method_result.message_type)
        return error_response(status.HTTP_500_INTERNAL_SERVER_ERROR, "Server error occurred")
    if method_result.return_code != ReturnCode.E_OK:
        logger.warning("Method call returned an error: {}", method_result.return_code)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "Error in method call", "code": method_result.return_code.name},
        )
    result = codec.decode(out_type, method_result.payload)
    logger.info("Method result: {}", result)
    return {"result": result}


def error_response(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": message})


def ecu_offline_response(error: Exception) -> JSONResponse:
    logger.warning("{}", error)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"error": str(error), "sent": False},
    )


def no_reply_response(error: Exception) -> JSONResponse:
    logger.warning("Command sent but the ECU did not reply in time: {!r}", error)
    return JSONResponse(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        content={"error": "Command sent, but the ECU did not confirm it", "sent": True},
    )
