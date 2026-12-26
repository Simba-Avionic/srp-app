from __future__ import annotations

from typing import Any

from fastapi import status
from fastapi.responses import JSONResponse
from loguru import logger
from someipy import MessageType, MethodResult, ReturnCode

from proxy.app.codec import Codec, CodecError
from proxy.app.service_client import EcuOfflineError


def method_result_response(method_result: MethodResult, codec: Codec, out_type: str, where: str) -> dict[str, Any] | JSONResponse:
    if method_result.message_type == MessageType.ERROR:
        logger.warning("{}: ECU answered with an error message: {}", where, method_result.return_code)
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"error": "ECU answered with an error message", "return_code": method_result.return_code.name},
        )
    if method_result.message_type != MessageType.RESPONSE:
        message = f"ECU answered with message type {method_result.message_type.name}, expected RESPONSE"
        logger.error("{}: {}", where, message)
        return error_response(status.HTTP_500_INTERNAL_SERVER_ERROR, message)
    if method_result.return_code != ReturnCode.E_OK:
        logger.warning("{}: method call returned an error: {}", where, method_result.return_code)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "Error in method call", "code": method_result.return_code.name},
        )
    try:
        result = codec.decode(out_type, method_result.payload)
    except CodecError as error:
        logger.error("{}: ECU confirmed, but its reply does not decode: {}", where, error)
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={
                "error": f"ECU confirmed, but its reply does not match {out_type}",
                "sent": True,
                "payload": method_result.payload.hex(),
            },
        )
    logger.info("{}: method result: {}", where, result)
    return {"result": result}


def error_response(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": message})


def ecu_offline_response(error: EcuOfflineError) -> JSONResponse:
    logger.warning("{}", error)
    content: dict[str, Any] = {"error": str(error), "sent": False}
    if error.reason is not None:
        content["reason"] = error.reason
    return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=content)


def no_reply_response(error: Exception, where: str) -> JSONResponse:
    logger.warning("{}: command sent but the ECU did not reply in time: {!r}", where, error)
    return JSONResponse(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        content={"error": "Command sent, but the ECU did not confirm it", "sent": True},
    )
