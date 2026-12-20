from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from socketio import ASGIApp, AsyncServer
from someipy.logging import set_someipy_log_level
from someipy.service_discovery import construct_service_discovery

from api.common import ecu_offline_response, error_response, method_result_response, no_reply_response
from api.save_to_file.router import save_router, set_columns, stop_collecting
from codegen.definitions import csv_column, parse_json
from codegen.model import MANIFEST_PATH, REPO_ROOT, MethodSpec, load_manifest
from proxy.app.codec import Codec, InputError, parse_argument
from proxy.app.service_client import EcuOfflineError, ServiceClient
from proxy.app.settings import CORS_ALLOWED_ORIGINS, INTERFACE_IP, MULTICAST_GROUP, SD_PORT

LOGS_DIR = Path(os.environ.get("SRP_LOGS_DIR") or REPO_ROOT / "logs")
LOG_FILE_PATTERN = "app_{time}.log"
LOG_ROTATION = "2 GB"
LOG_COMPRESSION = "zip"
SOMEIPY_LOGGERS = ("someipy", "someipy.client_service_instance", "someipy.service_discovery", "someipy.server_service_instance")
QUIET_LOGGERS = ("socketio", "engineio")
SERVER_HOST = "0.0.0.0"
SERVER_PORT = 5000
DEFAULT_LOG_LEVEL = "INFO"
JSON_MEDIA_TYPE = "application/json"
# Methods a browser page on another origin can send without changing anything here.
READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOCALHOST = "localhost"


class _LoguruHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        with suppress(Exception):
            logger.opt(exception=record.exc_info).bind(logger_name=record.name).log(record.levelname, record.getMessage())


def _configure_logging() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(
        str(LOGS_DIR.resolve() / LOG_FILE_PATTERN),
        rotation=LOG_ROTATION,
        compression=LOG_COMPRESSION,
        level=os.environ.get("LOG_LEVEL") or DEFAULT_LOG_LEVEL,
        enqueue=True,
        backtrace=True,
        diagnose=False,
    )
    root_logger = logging.getLogger()
    root_logger.handlers = [_LoguruHandler()]
    root_logger.setLevel(logging.INFO)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in SOMEIPY_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)


_configure_logging()

manifest = load_manifest(MANIFEST_PATH)
codec = Codec(manifest.structs)
clients = [ServiceClient(service, codec) for service in manifest.services]

sio = AsyncServer(
    async_mode="asgi",
    logger=logging.getLogger("socketio"),
    engineio_logger=logging.getLogger("engineio"),
    # Socket.IO only serves event values. Commands and the recorder go over HTTP, which refuse_foreign_origins guards.
    cors_allowed_origins="*",
)
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)
asgi_app = ASGIApp(sio, other_asgi_app=app)


def _register_routes(client: ServiceClient) -> None:
    for method in client.spec.methods:
        app.add_api_route(
            f"/{client.spec.slug}/{method.slug}",
            _method_handler(client, method),
            methods=["POST"],
            tags=[client.spec.slug],
            name=f"{client.spec.slug}_{method.slug}",
        )


def _method_handler(client: ServiceClient, method: MethodSpec) -> Callable[[Request], Awaitable[Any]]:
    where = f"{client.spec.name}.{method.name}"

    async def handle(request: Request) -> Any:
        if not _declares_json(request):
            logger.warning("Rejected {} {}: Content-Type is not {}", request.method, request.url.path, JSON_MEDIA_TYPE)
            return error_response(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"the body must be sent as {JSON_MEDIA_TYPE}")
        try:
            value = parse_argument(method, await _json_body(request))
        except InputError as error:
            logger.warning("Rejected {} {}: {}", request.method, request.url.path, error)
            return error_response(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error))
        try:
            method_result = await client.call(method, value)
            return method_result_response(method_result, client.codec, method.out_type, where)
        except EcuOfflineError as error:
            return ecu_offline_response(error)
        except TimeoutError as error:
            return no_reply_response(error, where)
        except Exception as error:
            logger.exception("Error in {} handler", request.url.path)
            return error_response(status.HTTP_500_INTERNAL_SERVER_ERROR, str(error))

    return handle


def _declares_json(request: Request) -> bool:
    # A browser sends a text/plain, form or multipart POST to another origin without asking it first (no CORS
    # preflight), so any web page open on the operator's machine could fire a valve or the parachute. A JSON
    # request needs the preflight, which CORSMiddleware refuses for an origin not in CORS_ALLOWED_ORIGINS.
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    return media_type == JSON_MEDIA_TYPE


async def _json_body(request: Request) -> object:
    try:
        return parse_json((await request.body()).decode())
    except ValueError as error:
        raise InputError(f"the body is not valid JSON: {error}") from error


def _register_socketio(client: ServiceClient) -> None:
    namespace = f"/{client.spec.slug}"

    async def connect(sid: str, environ: dict[str, Any], auth: Any = None) -> None:
        await sio.emit("connected", {"message": f"Connected to {client.spec.slug} namespace"}, to=sid, namespace=namespace)

    async def disconnect(sid: str, *reason: Any) -> None:
        logger.info("Client {} disconnected from {} namespace", sid, client.spec.slug)

    sio.on("connect", namespace=namespace)(connect)
    sio.on("disconnect", namespace=namespace)(disconnect)
    for event in client.spec.events:
        sio.on(event.slug, namespace=namespace)(_event_handler(client, event.slug, namespace))


def _event_handler(client: ServiceClient, event_slug: str, namespace: str) -> Callable[..., Awaitable[None]]:
    async def handle(sid: str, *data: Any) -> None:
        try:
            response = {"event_name": event_slug, "response": client.value(event_slug)}
            await sio.emit(event_slug, response, to=sid, namespace=namespace)
        except Exception as error:
            logger.exception("Error handling event {} in {}", event_slug, namespace)
            await sio.emit("event_error", {"error": str(error)}, to=sid, namespace=namespace)

    return handle


app.include_router(save_router)
set_columns(
    [(csv_column(client.spec.name, event.name), partial(client.value, event.slug)) for client in clients for event in client.spec.events]
)
for service_client in clients:
    _register_routes(service_client)
    _register_socketio(service_client)


@app.middleware("http")
async def refuse_foreign_origins(request: Request, call_next: Callable[[Request], Awaitable[Any]]) -> Any:
    # CORS only tells the browser what a page may read; the request itself still arrives. A text/plain POST to
    # /save/reset needs no preflight, and DNS rebinding makes a page on evil.example same-origin with this port,
    # so a page in the operator's browser could delete the recording or, with JSON, send a command.
    origin = request.headers.get("origin")
    if request.method in READ_ONLY_METHODS or origin is None or _allowed_origin(origin, request.headers.get("host", "")):
        return await call_next(request)
    logger.warning("Rejected {} {}: Origin {} is not allowed", request.method, request.url.path, origin)
    return error_response(status.HTTP_403_FORBIDDEN, f"requests from {origin} are not allowed")


def _allowed_origin(origin: str, host: str) -> bool:
    # A page served from this host and port (the UI behind nginx, which forwards the Host the browser sent) is
    # same-origin. Under DNS rebinding Origin and Host name the attacker's domain too, so only an IP address or
    # localhost, which no outside DNS can rebind, counts as same-origin; a host name must be in CORS_ALLOWED_ORIGINS.
    if origin in CORS_ALLOWED_ORIGINS:
        return True
    url = urlsplit(origin)
    return url.netloc == host and _is_address(url.hostname)


def _is_address(hostname: str | None) -> bool:
    if hostname == LOCALHOST:
        return True
    try:
        ipaddress.ip_address(hostname or "")
    except ValueError:
        return False
    return True


@app.middleware("http")
async def log_requests(request: Request, call_next: Callable[[Request], Awaitable[Any]]) -> Any:
    start = perf_counter()
    response = await call_next(request)
    logger.info("{} {} -> {} in {:.2f} ms", request.method, request.url.path, response.status_code, (perf_counter() - start) * 1000)
    return response


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    service_discovery = await construct_service_discovery(MULTICAST_GROUP, SD_PORT, INTERFACE_IP)
    set_someipy_log_level(logging.INFO)
    tasks = [asyncio.create_task(client.run(service_discovery), name=client.spec.name) for client in clients]
    try:
        yield
    finally:
        await _shutdown(service_discovery, tasks)


async def _shutdown(service_discovery: Any, tasks: list[asyncio.Task[None]]) -> None:
    try:
        await stop_collecting()
    except Exception:
        logger.exception("Error stopping CSV data collection during shutdown")
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Service task {} raised during shutdown", task.get_name())
    try:
        service_discovery.close()
    except Exception:
        logger.exception("Error closing service discovery instance during shutdown")
    with suppress(Exception):
        await logger.complete()


app.router.lifespan_context = lifespan


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(asgi_app, host=SERVER_HOST, port=SERVER_PORT, log_level="debug", loop="asyncio")
