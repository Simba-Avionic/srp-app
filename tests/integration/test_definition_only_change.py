"""A new service added only to the system definition works through the whole backend after regenerating.

The test copies the runtime tree (codegen, api, proxy, the overlay and the generated files) and the
system definition into a temporary folder, adds a service to the copied definition, regenerates
there with `python -m codegen`, and runs the definition-driven built-in simulator and the backend
from the copy. No hand-written code knows the new service.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import socketio

from tests.harness import SrpBackendProcess, SrpSimulatorProcess

pytestmark = [pytest.mark.integration, pytest.mark.someip, pytest.mark.timeout(180)]

RUNTIME_TREE = ("codegen", "api", "proxy", "generated", "srp_app.json")
PROOF_SERVICE = "ProofService"
PROOF_SERVICE_ID = 0x0FA0
PROOF_METHOD = "SetLevel"
PROOF_METHOD_ID = 1
PROOF_EVENT = "levelEvent"
PROOF_EVENT_ID = 0x8001
PROOF_LEVEL = 7
PROOF_EVENT_VALUE = 1234
EVENT_DELAY_S = 0.2
TELEMETRY_TIMEOUT_S = 15.0
POLL_INTERVAL_S = 0.2
ECU_LOG_TIMEOUT_S = 5.0
GENERATED_DART = Path("desktop/lib/generated/system.g.dart")


def make_proof_service_definition() -> dict[str, Any]:
    return {
        "include": [],
        "package": "srp.apps",
        "someip": {
            PROOF_SERVICE: {
                "service_id": PROOF_SERVICE_ID,
                "major_version": 1,
                "minor_version": 0,
                "methods": {
                    PROOF_METHOD: {
                        "id": PROOF_METHOD_ID,
                        "data_structure": {"in": {"type": "uint8"}, "out": {"type": "bool"}},
                    }
                },
                "events": {
                    PROOF_EVENT: {
                        "id": PROOF_EVENT_ID,
                        "data_structure": {"out": {"type": "uint16"}},
                    }
                },
            }
        },
    }


def make_regenerated_copy(repo_root: Path, system_definition_dir: Path, work_dir: Path) -> tuple[Path, Path]:
    """Return (app_root, definition_root) of a regenerated copy whose definition also declares the new service."""
    app_root = work_dir / "app"
    ignore = shutil.ignore_patterns("__pycache__")
    for name in RUNTIME_TREE:
        source = repo_root / name
        if source.is_dir():
            shutil.copytree(source, app_root / name, ignore=ignore)
        else:
            app_root.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, app_root / name)
    definition_root = work_dir / "system_definition"
    shutil.copytree(system_definition_dir / "someip", definition_root / "someip", ignore=ignore)
    service_file = definition_root / "someip" / "proof_service" / "service.json"
    service_file.parent.mkdir(parents=True)
    service_file.write_text(json.dumps(make_proof_service_definition(), indent=4), encoding="utf-8")
    subprocess.run(
        [sys.executable, "-m", "codegen", "--definitions", str(definition_root / "someip"), "--out", str(app_root)],
        cwd=app_root,
        check=True,
        capture_output=True,
    )
    return app_root, definition_root


def make_scenario() -> dict[str, list[dict[str, Any]]]:
    return {PROOF_SERVICE: [{"event": PROOF_EVENT, "value": PROOF_EVENT_VALUE, "seconds_after_start": EVENT_DELAY_S}]}


async def read_event_over_socketio(base_url: str, namespace: str, event_slug: str) -> Any:
    """Poll the event until it carries a value; None if the namespace or value never appears."""
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    received: dict[str, Any] = {}
    client.on(event_slug, lambda payload: received.update(payload=payload), namespace=namespace)
    try:
        await client.connect(base_url, namespaces=[namespace], transports=["websocket"])
        deadline = time.monotonic() + TELEMETRY_TIMEOUT_S
        while time.monotonic() < deadline:
            await client.emit(event_slug, "Requesting event data", namespace=namespace)
            await asyncio.sleep(POLL_INTERVAL_S)
            payload = received.get("payload")
            if isinstance(payload, dict) and payload.get("response") is not None:
                return payload["response"]
        return None
    except socketio.exceptions.ConnectionError:
        return None
    finally:
        if client.connected:
            await client.disconnect()


async def call_method_over_rest(base_url: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    async with httpx.AsyncClient(base_url=base_url, timeout=ECU_LOG_TIMEOUT_S * 3) as client:
        response = await client.post(path, json=body)
    return response.status_code, response.json()


async def find_ecu_call(sim: SrpSimulatorProcess, log_offset: int, pattern: re.Pattern[str]) -> str | None:
    deadline = time.monotonic() + ECU_LOG_TIMEOUT_S
    while time.monotonic() < deadline:
        match = pattern.search(sim.read_logs(start_offset=log_offset))
        if match is not None:
            return match.group(0)
        await asyncio.sleep(POLL_INTERVAL_S)
    return None


async def record_csv_value(base_url: str, column: str) -> str | None:
    """Record CSV rows until one has a value in `column`; None if the column never appears."""
    async with httpx.AsyncClient(base_url=base_url, timeout=TELEMETRY_TIMEOUT_S) as client:
        await client.post("/save/reset")
        await client.post("/save/start")
        try:
            deadline = time.monotonic() + TELEMETRY_TIMEOUT_S
            while time.monotonic() < deadline:
                await asyncio.sleep(POLL_INTERVAL_S)
                header, *rows = (await client.get("/save/data")).json()["rows"] or [[]]
                if column not in header:
                    continue
                index = header.index(column)
                values = [row[index] for row in rows if row[index]]
                if values:
                    return values[-1]
            return None
        finally:
            await client.post("/save/stop")


async def test_should_call_stream_and_record_a_new_service_when_only_the_system_definition_declares_it(
    repo_root: Path,
    system_definition_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    # given
    app_root, definition_root = make_regenerated_copy(repo_root, system_definition_dir, tmp_path)
    monkeypatch.setenv("SRP_USE_BUILTIN_SIMULATOR", "1")
    monkeypatch.setenv("SYSTEM_DEFINITION_DIR", str(definition_root))
    sim = sim_factory(scenario=make_scenario())
    backend = backend_factory(app_root=app_root)
    service_slug = PROOF_SERVICE.lower()
    method_slug = PROOF_METHOD.lower()
    event_slug = PROOF_EVENT.lower()
    ecu_call_pattern = re.compile(rf"{PROOF_SERVICE}\.{PROOF_METHOD}\(\d+\)")
    expected = {
        "dart declares the service": True,
        "socketio value": PROOF_EVENT_VALUE,
        "rest reply": (httpx.codes.OK, {"result": True}),
        "ecu call": f"{PROOF_SERVICE}.{PROOF_METHOD}({PROOF_LEVEL})",
        "csv value": str(PROOF_EVENT_VALUE),
    }

    # when
    dart = (app_root / GENERATED_DART).read_text(encoding="utf-8")
    socketio_value = await read_event_over_socketio(backend.base_url, f"/{service_slug}", event_slug)
    log_offset = sim.log_offset()
    rest_reply = await call_method_over_rest(backend.base_url, f"/{service_slug}/{method_slug}", {method_slug: PROOF_LEVEL})
    ecu_call = await find_ecu_call(sim, log_offset, ecu_call_pattern)
    csv_value = await record_csv_value(backend.base_url, f"{service_slug}_{event_slug}")
    observed = {
        "dart declares the service": f'ServiceDef(\n    name: "{PROOF_SERVICE}",' in dart,
        "socketio value": socketio_value,
        "rest reply": rest_reply,
        "ecu call": ecu_call,
        "csv value": csv_value,
    }

    # then
    assert observed == expected
