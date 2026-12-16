from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

import httpx
import socketio

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from codegen.definitions import split_field_type  # noqa: E402
from tests.conftest import LiveSomeIpStack, start_live_someip_stack  # noqa: E402
from tests.harness import find_system_definition_dir  # noqa: E402
from tests.manifest_helpers import form_sample, raw_payload_type, read_raw_definition  # noqa: E402

_LOG = logging.getLogger(__name__)

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
AREAS: tuple[str, ...] = ("rest", "socketio", "save", "offline")

BUILTIN_SIMULATOR_ENV = "SRP_USE_BUILTIN_SIMULATOR"
SAVE_PREFIX = "/save"
UNKNOWN_ROUTE = "/contractprobe/doesnotexist"
UNKNOWN_EVENT = "contract_unknown_event"
POLL_REQUEST_PAYLOAD = "Requesting event data"
MALFORMED_VALUE = "not-a-number"
VOID_MALFORMED_FIELD = "unexpected"
OFFLINE_ONLY_SERVICE = "EnvApp"
SCENARIO_START_S = 0.2
FLOAT_DECIMALS = 6

HTTP_TIMEOUT_S = 10.0
RPC_LOG_WAIT_S = 1.5
LOG_POLL_S = 0.05
CONNECT_WAIT_S = 5.0
EVENT_POLL_TIMEOUT_S = 12.0
EVENT_POLL_INTERVAL_S = 0.3
UNKNOWN_EVENT_WAIT_S = 1.5
CSV_ROW_WAIT_S = 10.0
OFFLINE_FAIL_FAST_S = 5.0

WORK_DIR_PLACEHOLDER = "<WORK_DIR>"
POSITIVE_INT_PLACEHOLDER = "<positive int>"
NON_DETERMINISTIC_SAVE_FIELDS = frozenset({"size_bytes", "row_count"})

RPC_LOG_RE = re.compile(r"called from |: bad request ")
LOGURU_LINE_RE = re.compile(r"^\S+ \S+(?: [+-]\d{2}:\d{2})? \| (?P<level>\w+)\s*\| [^ ]+ - (?P<message>.*)$")

METHOD_ARGUMENTS: dict[str, Any] = {
    "bool": True,
    "uint8": 1,
    "uint16": 1,
    "uint32": 1,
    "uint64": 1,
    "int8": 1,
    "int16": 1,
    "int32": 1,
    "int64": 1,
    "float32": 1.5,
    "float64": 1.5,
}
# One value per type, and the 64-bit values do not fit in 32 bits: the golden records values, not
# types, so a retyped event (uint32 -> uint64 changes the payload from 4 to 8 bytes) must change them.
EVENT_BASE_VALUES: dict[str, Any] = {
    "bool": True,
    "uint8": 3,
    "uint16": 300,
    "uint32": 70000,
    "uint64": 5_000_000_000,
    "int8": -5,
    "int16": -123,
    "int32": -70000,
    "int64": -5_000_000_000,
    "float32": 1.5,
    "float64": 2.25,
}
FLOAT_FIELD_STEP = 1.25
FLOAT_EVENT_STEP = 10.0

INTROSPECT_SOCKETIO_SCRIPT = (
    "import json, api.app as app; print(json.dumps({ns: sorted(handlers) for ns, handlers in app.sio.handlers.items()}))"
)
SOCKETIO_LIFECYCLE_EVENTS = frozenset({"connect", "disconnect"})


def record_all() -> dict[str, Any]:
    with patch.dict(os.environ, {BUILTIN_SIMULATOR_ENV: "1"}):
        system_definition_dir = find_system_definition_dir()
        if system_definition_dir is None:
            raise FileNotFoundError("system_definition not found; set SYSTEM_DEFINITION_DIR")
        definition = _load_system_definition(system_definition_dir)
        scenario = _build_scenario(definition)
        handlers = _introspect_socketio_handlers()

        recording: dict[str, Any] = {}
        with _stack(scenario=scenario) as (stack, work_dir):
            recording["rest"] = asyncio.run(_record_rest(stack, definition))
            recording["socketio"] = asyncio.run(_record_socketio(stack, definition, handlers, scenario))
            recording["save"] = asyncio.run(_record_save(stack))
            recording = _normalise(recording, work_dir)

        rpc_routes = [entry["path"] for entry in recording["rest"]["calls"] if entry["kind"] == "valid"]
        offline_services = [OFFLINE_ONLY_SERVICE]
        with _stack(scenario={}, services=offline_services) as (stack, work_dir):
            offline = asyncio.run(_record_offline(stack, definition, rpc_routes))
            recording["offline"] = _normalise(offline, work_dir)
        return recording


def render(area_recording: Any) -> str:
    return json.dumps(area_recording, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def golden_path(area: str) -> Path:
    return GOLDEN_DIR / f"{area}.json"


def write_golden(recording: dict[str, Any]) -> list[Path]:
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for area in AREAS:
        path = golden_path(area)
        path.write_text(render(recording[area]), encoding="utf-8")
        written.append(path)
    return written


def _load_system_definition(root: Path) -> dict[str, Any]:
    services, structs = read_raw_definition(root / "someip" if (root / "someip").is_dir() else root)
    return {"services": services, "structs": structs}


def _build_scenario(definition: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    scenario: dict[str, list[dict[str, Any]]] = {}
    for service_name, body in sorted(definition["services"].items()):
        entries = [
            {
                "event": event_name,
                "value": event_value(raw_payload_type(event, "out"), definition["structs"], event_index),
                "seconds_after_start": SCENARIO_START_S,
            }
            for event_index, (event_name, event) in enumerate(sorted(body.get("events", {}).items()))
        ]
        if entries:
            scenario[service_name] = entries
    return scenario


def event_value(type_name: str, structs: dict[str, tuple[tuple[str, str], ...]], event_index: int) -> Any:
    fields = structs.get(type_name)
    if fields is None:
        return _sample_value(type_name, event_index, 0)
    return {field: _sample_value(field_type, event_index, field_index) for field_index, (field, field_type) in enumerate(fields)}


def _sample_value(type_name: str, event_index: int, field_index: int) -> Any:
    element, length = split_field_type(type_name)
    if length is not None:
        return [_sample_value(element, event_index, field_index)] * length
    base = EVENT_BASE_VALUES[type_name]
    if isinstance(base, bool):
        return (event_index + field_index) % 2 == 0
    if isinstance(base, float):
        return base + event_index * FLOAT_EVENT_STEP + field_index * FLOAT_FIELD_STEP
    return base + event_index + field_index


def _introspect_socketio_handlers() -> dict[str, list[str]]:
    with tempfile.TemporaryDirectory(prefix="srp_contract_introspect_") as scratch:
        env = os.environ.copy()
        env.update({"SRP_LOGS_DIR": scratch, "SRP_CSV_DATA_DIR": scratch, "PYTHONPATH": str(REPO_ROOT)})
        completed = subprocess.run(
            [sys.executable, "-c", INTROSPECT_SOCKETIO_SCRIPT],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
    handlers: dict[str, list[str]] = json.loads(completed.stdout.strip().splitlines()[-1])
    return {
        namespace: [event for event in events if event not in SOCKETIO_LIFECYCLE_EVENTS]
        for namespace, events in sorted(handlers.items())
        if namespace != "/"
    }


@contextmanager
def _stack(*, scenario: dict[str, Any], services: list[str] | None = None) -> Iterator[tuple[LiveSomeIpStack, Path]]:
    with tempfile.TemporaryDirectory(prefix="srp_contract_") as scratch:
        work_dir = Path(scratch)
        with start_live_someip_stack(scenario=scenario, services=services, loop=True, work_dir=work_dir) as stack:
            yield stack, work_dir


async def _record_rest(stack: LiveSomeIpStack, definition: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=stack.base_url, timeout=HTTP_TIMEOUT_S) as client:
        openapi = (await client.get("/openapi.json")).json()
        routes = {path: sorted(methods) for path, methods in sorted(openapi["paths"].items())}
        rpc_paths = [path for path, methods in routes.items() if "post" in methods and not path.startswith(SAVE_PREFIX)]
        methods_by_path = _sd_methods_by_path(definition)

        calls: list[dict[str, Any]] = []
        for path in rpc_paths:
            sd_method = methods_by_path.get(path)
            in_type = sd_method["in_type"] if sd_method else "void"
            field = path.rsplit("/", 1)[-1]
            valid_body = {} if in_type == "void" else {field: method_argument(in_type)}
            malformed_body = {VOID_MALFORMED_FIELD if in_type == "void" else field: MALFORMED_VALUE}
            for kind, body in (("valid", valid_body), ("malformed", malformed_body)):
                call = await _post_and_capture(client, stack, path, body)
                calls.append({"kind": kind, "sd_method": sd_method, **call})
        calls.append({"kind": "unknown_route", "sd_method": None, **await _post_and_capture(client, stack, UNKNOWN_ROUTE, {})})

    return {
        "routes": routes,
        "calls": calls,
        "sd_methods_without_route": sorted(set(methods_by_path) - set(rpc_paths)),
        "routes_without_sd_method": sorted(set(rpc_paths) - set(methods_by_path)),
    }


def method_argument(in_type: str) -> Any:
    return METHOD_ARGUMENTS[in_type] if in_type in METHOD_ARGUMENTS else form_sample(in_type)[0]


def _sd_methods_by_path(definition: dict[str, Any]) -> dict[str, dict[str, str]]:
    methods: dict[str, dict[str, str]] = {}
    for service_name, body in definition["services"].items():
        for method_name, entry in body.get("methods", {}).items():
            path = f"/{service_name.lower()}/{method_name.lower()}"
            methods[path] = {
                "service": service_name,
                "method": method_name,
                "in_type": raw_payload_type(entry, "in"),
                "out_type": raw_payload_type(entry, "out"),
            }
    return methods


async def _post_and_capture(client: httpx.AsyncClient, stack: LiveSomeIpStack, path: str, body: dict[str, Any]) -> dict[str, Any]:
    offset = stack.sim.log_offset()
    response = await client.post(path, json=body)
    return {
        "path": path,
        "request": body,
        "status": response.status_code,
        "response": _response_body(response),
        "simulator_log": await _await_rpc_log(stack, offset),
    }


def _response_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except json.JSONDecodeError:
        return {"non_json_body": response.text}


async def _await_rpc_log(stack: LiveSomeIpStack, offset: int) -> list[str]:
    deadline = time.monotonic() + RPC_LOG_WAIT_S
    lines: list[str] = []
    while time.monotonic() < deadline and not lines:
        await asyncio.sleep(LOG_POLL_S)
        lines = [_strip_log_prefix(line) for line in stack.sim.read_logs(start_offset=offset).splitlines() if RPC_LOG_RE.search(line)]
    return lines


def _strip_log_prefix(line: str) -> str:
    match = LOGURU_LINE_RE.match(line.strip())
    return f"{match['level']} {match['message']}" if match else line.strip()


async def _record_socketio(
    stack: LiveSomeIpStack,
    definition: dict[str, Any],
    handlers: dict[str, list[str]],
    scenario: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    namespaces = await asyncio.gather(*(_record_namespace(stack.base_url, namespace, events) for namespace, events in handlers.items()))
    sd_events = {
        f"/{service_name.lower()}": sorted(event.lower() for event in body.get("events", {}))
        for service_name, body in definition["services"].items()
    }
    return {
        "emitted_by_simulator": scenario,
        "namespaces": dict(zip(handlers, namespaces)),
        "sd_events_without_handler": {
            namespace: missing
            for namespace, events in sorted(sd_events.items())
            if (missing := sorted(set(events) - set(handlers.get(namespace, []))))
        },
        "handlers_without_sd_event": {
            namespace: extra
            for namespace, events in sorted(handlers.items())
            if (extra := sorted(set(events) - set(sd_events.get(namespace, []))))
        },
    }


async def _record_namespace(base_url: str, namespace: str, events: list[str]) -> dict[str, Any]:
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    received: dict[str, list[Any]] = {}
    arrived = asyncio.Event()

    async def _on_any(event: str, *payload: Any) -> None:
        received.setdefault(event, []).append(payload[0] if len(payload) == 1 else list(payload))
        arrived.set()

    client.on("*", _on_any, namespace=namespace)
    try:
        await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        connected = await _await_received(received, arrived, "connected", CONNECT_WAIT_S)
        replies = {event: await _poll_event(client, namespace, event, received, arrived) for event in events}
        before_unknown = {event: len(payloads) for event, payloads in received.items()}
        await client.emit(UNKNOWN_EVENT, POLL_REQUEST_PAYLOAD, namespace=namespace)
        await asyncio.sleep(UNKNOWN_EVENT_WAIT_S)
        unknown_replies = {
            event: payloads[before_unknown.get(event, 0) :]
            for event, payloads in sorted(received.items())
            if len(payloads) > before_unknown.get(event, 0)
        }
    finally:
        if client.connected:
            await client.disconnect()
    return {
        "connect": connected,
        "events": replies,
        "unknown_event": {"emitted": UNKNOWN_EVENT, "replies": unknown_replies},
        "event_errors": received.get("event_error", []),
    }


async def _await_received(received: dict[str, list[Any]], arrived: asyncio.Event, event: str, timeout: float) -> Any:
    deadline = time.monotonic() + timeout
    while event not in received and time.monotonic() < deadline:
        arrived.clear()
        try:
            await asyncio.wait_for(arrived.wait(), timeout=max(0.0, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
    payloads = received.get(event)
    return payloads[0] if payloads else None


async def _poll_event(
    client: socketio.AsyncClient,
    namespace: str,
    event: str,
    received: dict[str, list[Any]],
    arrived: asyncio.Event,
) -> dict[str, Any]:
    deadline = time.monotonic() + EVENT_POLL_TIMEOUT_S
    last_reply: Any = None
    while time.monotonic() < deadline:
        received.pop(event, None)
        arrived.clear()
        await client.emit(event, POLL_REQUEST_PAYLOAD, namespace=namespace)
        last_reply = await _await_received(received, arrived, event, EVENT_POLL_INTERVAL_S * 3)
        if isinstance(last_reply, dict) and last_reply.get("response") is not None:
            return {"reply": last_reply, "populated": True}
        await asyncio.sleep(EVENT_POLL_INTERVAL_S)
    return {"reply": last_reply, "populated": False}


async def _record_save(stack: LiveSomeIpStack) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=stack.base_url, timeout=HTTP_TIMEOUT_S) as client:
        status_before = await _get_json(client, "get", "/save/status")
        start = await _get_json(client, "post", "/save/start")
        start_again = await _get_json(client, "post", "/save/start")
        await _await_csv_rows(client)
        data_response = await client.get("/save/data")
        rows = data_response.json()["rows"]
        header = rows[0] if rows else []
        status_collecting = await _get_json(client, "get", "/save/status")
        stop = await _get_json(client, "post", "/save/stop")
        status_after = await _get_json(client, "get", "/save/status")
        download = await client.get("/save/download")

    return {
        "status_before_start": status_before,
        "start": start,
        "start_while_collecting": start_again,
        "status_while_collecting": status_collecting,
        "data": {
            "status": data_response.status_code,
            "response_keys": sorted(data_response.json()),
            "header": header,
            "column_count": len(header),
            "data_rows_match_header_width": all(len(row) == len(header) for row in rows[1:]),
        },
        "stop": stop,
        "status_after_stop": status_after,
        "download": {
            "status": download.status_code,
            "content_type": download.headers.get("content-type"),
            "content_disposition": download.headers.get("content-disposition"),
            "header_line": download.text.splitlines()[0] if download.text else None,
        },
    }


async def _get_json(client: httpx.AsyncClient, method: str, path: str) -> dict[str, Any]:
    response = await client.request(method.upper(), path)
    return {"status": response.status_code, "response": _mask_save_counters(_response_body(response))}


def _mask_save_counters(body: Any) -> Any:
    if not isinstance(body, dict):
        return body
    return {
        key: POSITIVE_INT_PLACEHOLDER if key in NON_DETERMINISTIC_SAVE_FIELDS and isinstance(value, int) and value > 0 else value
        for key, value in body.items()
    }


async def _await_csv_rows(client: httpx.AsyncClient) -> None:
    deadline = time.monotonic() + CSV_ROW_WAIT_S
    while time.monotonic() < deadline:
        if (await client.get("/save/status")).json().get("row_count", 0) > 0:
            return
        await asyncio.sleep(EVENT_POLL_INTERVAL_S)
    raise TimeoutError(f"No CSV data rows written within {CSV_ROW_WAIT_S}s")


async def _record_offline(stack: LiveSomeIpStack, definition: dict[str, Any], rpc_routes: list[str]) -> dict[str, Any]:
    methods_by_path = _sd_methods_by_path(definition)
    offline_routes = [path for path in rpc_routes if methods_by_path.get(path, {}).get("service") != OFFLINE_ONLY_SERVICE]
    path = offline_routes[0]
    in_type = methods_by_path[path]["in_type"] if path in methods_by_path else "void"
    body = {} if in_type == "void" else {path.rsplit("/", 1)[-1]: method_argument(in_type)}
    async with httpx.AsyncClient(base_url=stack.base_url, timeout=HTTP_TIMEOUT_S) as client:
        started = time.monotonic()
        call = await _post_and_capture(client, stack, path, body)
        elapsed = time.monotonic() - started
    return {
        "running_services": [OFFLINE_ONLY_SERVICE],
        "call": call,
        f"failed_within_{OFFLINE_FAIL_FAST_S:g}s": elapsed < OFFLINE_FAIL_FAST_S + RPC_LOG_WAIT_S,
    }


def _normalise(value: Any, work_dir: Path) -> Any:
    if isinstance(value, dict):
        return {key: _normalise(item, work_dir) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalise(item, work_dir) for item in value]
    if isinstance(value, float):
        return round(value, FLOAT_DECIMALS)
    if isinstance(value, str):
        return value.replace(str(work_dir.resolve()), WORK_DIR_PLACEHOLDER).replace(str(work_dir), WORK_DIR_PLACEHOLDER)
    return value


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    started = time.monotonic()
    for path in write_golden(record_all()):
        _LOG.info("wrote %s", path.relative_to(REPO_ROOT))
    _LOG.info("recording took %.1fs", time.monotonic() - started)


if __name__ == "__main__":
    main()
