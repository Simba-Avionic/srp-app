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
from tests.manifest_helpers import typed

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
GENERATED_MANIFEST = Path("generated/system.json")

METHODS_ONLY_SERVICE = "MethodsOnlyService"
METHODS_ONLY_SERVICE_ID = 0x0FA1
STRUCT_PROOF_SERVICE = "StructProofService"
STRUCT_PROOF_SERVICE_ID = 0x0FA2
STRUCT_PROOF_TYPE = "ProofTelemetryStruct"
STRUCT_PROOF_METHOD = "ReadSnapshot"
STRUCT_PROOF_EVENT = "snapshotEvent"
STRUCT_EVENT_INPUT: dict[str, Any] = {
    "signed_delta": -42,
    "counter": 51234,
    "ratio": 12.375,
    "healthy": True,
}
STRUCT_EVENT_EXPECTED: list[Any] = [-42, 51234, 12.375, True]
STRUCT_METHOD_EXPECTED: list[Any] = [0, 0, 0.0, False]

ARRAY_PROOF_SERVICE = "ArrayProofService"
ARRAY_PROOF_SERVICE_ID = 0x0FA3
ARRAY_PROOF_EVENT = "blobEvent"
ARRAY_EVENT_INPUT: dict[str, Any] = {"length": 2, "data": [9, 8, 0, 0]}
ARRAY_EVENT_EXPECTED: list[Any] = [2, [9, 8, 0, 0]]
# Types any definition may drop: a bool and a plain integer, tested here on a service of their own.
TYPES_PROOF_SERVICE = "TypesProofService"
TYPES_PROOF_SERVICE_ID = 0x0FA4
TYPES_PROOF_EVENTS: dict[str, tuple[str, Any]] = {
    "flagOnEvent": ("bool", True),
    "flagOffEvent": ("bool", False),
    "countEvent": ("uint16", 0),
    "offsetEvent": ("int16", -300),
}
TYPES_PROOF_CELLS = {"flagOnEvent": "True", "flagOffEvent": "False", "countEvent": "0", "offsetEvent": "-300"}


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


def make_methods_only_service_definition() -> dict[str, Any]:
    return {
        "include": [],
        "package": "srp.apps",
        "someip": {
            METHODS_ONLY_SERVICE: {
                "service_id": METHODS_ONLY_SERVICE_ID,
                "major_version": 1,
                "minor_version": 0,
                "methods": {
                    "SetSignedOffset": {
                        "id": 1,
                        "data_structure": {"in": {"type": "int32"}, "out": {"type": "int32"}},
                    },
                    "SetGain": {
                        "id": 2,
                        "data_structure": {"in": {"type": "float64"}, "out": {"type": "float64"}},
                    },
                    "SetEnabled": {
                        "id": 3,
                        "data_structure": {"in": {"type": "bool"}, "out": {"type": "bool"}},
                    },
                    "Ping": {
                        "id": 4,
                        "data_structure": {"in": {"type": "void"}, "out": {"type": "void"}},
                    },
                },
                "events": {},
            }
        },
    }


def make_struct_proof_service_definition() -> dict[str, Any]:
    return {
        "include": [],
        "package": "srp.apps",
        "data_structure": {
            STRUCT_PROOF_TYPE: {
                "signed_delta": "int8",
                "counter": "uint16",
                "ratio": "float32",
                "healthy": "bool",
            }
        },
        "someip": {
            STRUCT_PROOF_SERVICE: {
                "service_id": STRUCT_PROOF_SERVICE_ID,
                "major_version": 1,
                "minor_version": 0,
                "methods": {
                    STRUCT_PROOF_METHOD: {
                        "id": 1,
                        "data_structure": {"in": {"type": "void"}, "out": {"type": STRUCT_PROOF_TYPE}},
                    }
                },
                "events": {
                    STRUCT_PROOF_EVENT: {
                        "id": 0x8001,
                        "data_structure": {"out": {"type": STRUCT_PROOF_TYPE}},
                    }
                },
            }
        },
    }


def make_array_proof_service_definition() -> dict[str, Any]:
    """Shaped like system_definition PRs 27 and 28: a struct input, a fixed-length array, a struct result."""
    return {
        "include": [],
        "package": "srp.mw",
        "data_structure": {
            "ProofRequest": {"tank_id": "uint8", "target_value": "uint16"},
            "ProofConfigEntry": {"key": "uint16", "value": ["uint8", 4]},
            "ProofConfigResponse": {"status": "uint8", "value": ["uint8", 4]},
            "ProofBlob": {"length": "uint8", "data": ["uint8", 4]},
        },
        "someip": {
            ARRAY_PROOF_SERVICE: {
                "service_id": ARRAY_PROOF_SERVICE_ID,
                "major_version": 1,
                "minor_version": 0,
                "methods": {
                    "StartRefueling": {"id": 1, "data_structure": {"in": {"type": "ProofRequest"}, "out": {"type": "bool"}}},
                    "SetConfig": {"id": 2, "data_structure": {"in": {"type": "ProofConfigEntry"}, "out": {"type": "ProofConfigResponse"}}},
                },
                "events": {ARRAY_PROOF_EVENT: {"id": 0x8001, "data_structure": {"out": {"type": "ProofBlob"}}}},
            }
        },
    }


def make_types_proof_service_definition() -> dict[str, Any]:
    return {
        "include": [],
        "package": "srp.apps",
        "someip": {
            TYPES_PROOF_SERVICE: {
                "service_id": TYPES_PROOF_SERVICE_ID,
                "major_version": 1,
                "minor_version": 0,
                "methods": {},
                "events": {
                    name: {"id": 0x8001 + index, "data_structure": {"out": {"type": type_name}}}
                    for index, (name, (type_name, _value)) in enumerate(TYPES_PROOF_EVENTS.items())
                },
            }
        },
    }


def make_regenerated_copy(
    repo_root: Path,
    system_definition_dir: Path,
    work_dir: Path,
    extra_definitions: dict[str, dict[str, Any]] | None = None,
) -> tuple[Path, Path]:
    """Return (app_root, definition_root) of a regenerated copy with additional service definitions."""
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
    definitions_to_add = extra_definitions or {"proof_service/service.json": make_proof_service_definition()}
    for rel_path, document in definitions_to_add.items():
        service_file = definition_root / "someip" / rel_path
        service_file.parent.mkdir(parents=True, exist_ok=True)
        service_file.write_text(json.dumps(document, indent=4), encoding="utf-8")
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


async def record_csv_cells(base_url: str, columns: list[str]) -> dict[str, str] | None:
    """Record CSV rows until the last row has a value in every column; that row's cells, or None on timeout."""
    async with httpx.AsyncClient(base_url=base_url, timeout=TELEMETRY_TIMEOUT_S) as client:
        await client.post("/save/reset")
        await client.post("/save/start")
        try:
            deadline = time.monotonic() + TELEMETRY_TIMEOUT_S
            while time.monotonic() < deadline:
                await asyncio.sleep(POLL_INTERVAL_S)
                header, *rows = (await client.get("/save/data")).json()["rows"] or [[]]
                if rows and all(column in header for column in columns):
                    cells = {column: rows[-1][header.index(column)] for column in columns}
                    if all(cells.values()):
                        return cells
            return None
        finally:
            await client.post("/save/stop")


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


async def test_should_serve_methods_only_service_over_rest_when_definition_declares_no_events(
    repo_root: Path,
    system_definition_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    # given
    app_root, definition_root = make_regenerated_copy(
        repo_root,
        system_definition_dir,
        tmp_path,
        extra_definitions={"methods_only_service/service.json": make_methods_only_service_definition()},
    )
    monkeypatch.setenv("SRP_USE_BUILTIN_SIMULATOR", "1")
    monkeypatch.setenv("SYSTEM_DEFINITION_DIR", str(definition_root))
    sim = sim_factory(scenario={})
    backend = backend_factory(app_root=app_root)
    service_slug = METHODS_ONLY_SERVICE.lower()
    manifest = json.loads((app_root / GENERATED_MANIFEST).read_text(encoding="utf-8"))
    service_manifest = next(svc for svc in manifest["services"] if svc["name"] == METHODS_ONLY_SERVICE)
    expected = {
        "eventgroup_id": None,
        "events": [],
        "int32_reply": (httpx.codes.OK, {"result": 0}),
        "int32_ecu": f"{METHODS_ONLY_SERVICE}.SetSignedOffset(-123456)",
        "float64_reply": (httpx.codes.OK, {"result": 0.0}),
        "float64_ecu": f"{METHODS_ONLY_SERVICE}.SetGain(3.1415926535)",
        "bool_reply": (httpx.codes.OK, {"result": True}),
        "bool_ecu": f"{METHODS_ONLY_SERVICE}.SetEnabled(True)",
        "void_reply": (httpx.codes.OK, {"result": None}),
        "void_ecu": f"{METHODS_ONLY_SERVICE}.Ping()",
    }

    # when
    offset_int32 = sim.log_offset()
    int32_reply = await call_method_over_rest(backend.base_url, f"/{service_slug}/setsignedoffset", {"setsignedoffset": -123456})
    int32_ecu = await find_ecu_call(sim, offset_int32, re.compile(rf"{METHODS_ONLY_SERVICE}\.SetSignedOffset\(-?\d+\)"))

    offset_float64 = sim.log_offset()
    float64_reply = await call_method_over_rest(backend.base_url, f"/{service_slug}/setgain", {"setgain": 3.1415926535})
    float64_ecu = await find_ecu_call(sim, offset_float64, re.compile(rf"{METHODS_ONLY_SERVICE}\.SetGain\([^)]+\)"))

    offset_bool = sim.log_offset()
    bool_reply = await call_method_over_rest(backend.base_url, f"/{service_slug}/setenabled", {"setenabled": True})
    bool_ecu = await find_ecu_call(sim, offset_bool, re.compile(rf"{METHODS_ONLY_SERVICE}\.SetEnabled\((?:True|False)\)"))

    offset_void = sim.log_offset()
    void_reply = await call_method_over_rest(backend.base_url, f"/{service_slug}/ping", {})
    void_ecu = await find_ecu_call(sim, offset_void, re.compile(rf"{METHODS_ONLY_SERVICE}\.Ping\(\)"))

    observed = {
        "eventgroup_id": service_manifest["eventgroup_id"],
        "events": service_manifest["events"],
        "int32_reply": int32_reply,
        "int32_ecu": int32_ecu,
        "float64_reply": float64_reply,
        "float64_ecu": float64_ecu,
        "bool_reply": bool_reply,
        "bool_ecu": bool_ecu,
        "void_reply": void_reply,
        "void_ecu": void_ecu,
    }

    # then
    assert observed == expected


async def test_should_serve_custom_struct_event_and_method_output_when_only_definition_declares_it(
    repo_root: Path,
    system_definition_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    # given
    app_root, definition_root = make_regenerated_copy(
        repo_root,
        system_definition_dir,
        tmp_path,
        extra_definitions={"struct_proof_service/service.json": make_struct_proof_service_definition()},
    )
    monkeypatch.setenv("SRP_USE_BUILTIN_SIMULATOR", "1")
    monkeypatch.setenv("SYSTEM_DEFINITION_DIR", str(definition_root))
    scenario = {STRUCT_PROOF_SERVICE: [{"event": STRUCT_PROOF_EVENT, "value": STRUCT_EVENT_INPUT, "seconds_after_start": EVENT_DELAY_S}]}
    sim = sim_factory(scenario=scenario)
    backend = backend_factory(app_root=app_root)
    service_slug = STRUCT_PROOF_SERVICE.lower()
    method_slug = STRUCT_PROOF_METHOD.lower()
    event_slug = STRUCT_PROOF_EVENT.lower()
    expected = {
        "socketio_value": typed(STRUCT_EVENT_EXPECTED),
        "rest_reply": (httpx.codes.OK, typed({"result": STRUCT_METHOD_EXPECTED})),
        "ecu_call": f"{STRUCT_PROOF_SERVICE}.{STRUCT_PROOF_METHOD}()",
        "csv_value": str(STRUCT_EVENT_EXPECTED),
    }

    # when
    socketio_value = await read_event_over_socketio(backend.base_url, f"/{service_slug}", event_slug)
    log_offset = sim.log_offset()
    rest_reply = await call_method_over_rest(backend.base_url, f"/{service_slug}/{method_slug}", {})
    ecu_call = await find_ecu_call(sim, log_offset, re.compile(rf"{STRUCT_PROOF_SERVICE}\.{STRUCT_PROOF_METHOD}\(\)"))
    csv_value = await record_csv_value(backend.base_url, f"{service_slug}_{event_slug}")
    observed = {
        "socketio_value": typed(socketio_value),
        "rest_reply": (rest_reply[0], typed(rest_reply[1])),
        "ecu_call": ecu_call,
        "csv_value": csv_value,
    }

    # then
    assert observed == expected


async def test_should_send_struct_inputs_and_stream_arrays_when_only_the_definition_declares_them(
    repo_root: Path,
    system_definition_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    # given
    app_root, definition_root = make_regenerated_copy(
        repo_root,
        system_definition_dir,
        tmp_path,
        extra_definitions={"array_proof_service/service.json": make_array_proof_service_definition()},
    )
    monkeypatch.setenv("SRP_USE_BUILTIN_SIMULATOR", "1")
    monkeypatch.setenv("SYSTEM_DEFINITION_DIR", str(definition_root))
    scenario = {ARRAY_PROOF_SERVICE: [{"event": ARRAY_PROOF_EVENT, "value": ARRAY_EVENT_INPUT, "seconds_after_start": EVENT_DELAY_S}]}
    sim = sim_factory(scenario=scenario)
    backend = backend_factory(app_root=app_root)
    service_slug = ARRAY_PROOF_SERVICE.lower()
    payload_pattern = re.compile(r"(?:StartRefueling|SetConfig) payload [0-9a-f]*$", re.MULTILINE)
    expected = {
        "refuel_reply": (httpx.codes.OK, {"result": True}),
        "refuel_wire": "StartRefueling payload 01f401",
        "config_reply": (httpx.codes.OK, {"result": [0, [0, 0, 0, 0]]}),
        "config_wire": "SetConfig payload 0700aabbcc00",
        "bad_config_reply": (
            httpx.codes.UNPROCESSABLE_ENTITY,
            {"error": "setconfig.value: a uint8[4] must be a list of exactly 4 values, got a list of 3 values"},
        ),
        "socketio_value": ARRAY_EVENT_EXPECTED,
        "csv_value": str(ARRAY_EVENT_EXPECTED),
    }

    # when
    offset = sim.log_offset()
    refuel_reply = await call_method_over_rest(
        backend.base_url, f"/{service_slug}/startrefueling", {"startrefueling": {"tank_id": 1, "target_value": 500}}
    )
    refuel_wire = await find_ecu_call(sim, offset, payload_pattern)
    offset = sim.log_offset()
    config_reply = await call_method_over_rest(
        backend.base_url, f"/{service_slug}/setconfig", {"setconfig": {"key": "7", "value": ["170", 187, 204, 0]}}
    )
    config_wire = await find_ecu_call(sim, offset, payload_pattern)
    bad_config_reply = await call_method_over_rest(
        backend.base_url, f"/{service_slug}/setconfig", {"setconfig": {"key": 7, "value": [1, 2, 3]}}
    )
    socketio_value = await read_event_over_socketio(backend.base_url, f"/{service_slug}", ARRAY_PROOF_EVENT.lower())
    csv_value = await record_csv_value(backend.base_url, f"{service_slug}_{ARRAY_PROOF_EVENT.lower()}")
    observed = {
        "refuel_reply": refuel_reply,
        "refuel_wire": refuel_wire,
        "config_reply": config_reply,
        "config_wire": config_wire,
        "bad_config_reply": bad_config_reply,
        "socketio_value": socketio_value,
        "csv_value": csv_value,
    }

    # then
    assert observed == expected


async def test_should_serve_bools_and_plain_integers_with_their_exact_type_and_cell_text_when_only_the_definition_declares_them(
    repo_root: Path,
    system_definition_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_factory: Callable[..., SrpSimulatorProcess],
    backend_factory: Callable[..., SrpBackendProcess],
) -> None:
    # given
    app_root, definition_root = make_regenerated_copy(
        repo_root,
        system_definition_dir,
        tmp_path,
        extra_definitions={"types_proof_service/service.json": make_types_proof_service_definition()},
    )
    monkeypatch.setenv("SRP_USE_BUILTIN_SIMULATOR", "1")
    monkeypatch.setenv("SYSTEM_DEFINITION_DIR", str(definition_root))
    scenario = {
        TYPES_PROOF_SERVICE: [
            {"event": name, "value": value, "seconds_after_start": EVENT_DELAY_S} for name, (_type, value) in TYPES_PROOF_EVENTS.items()
        ]
    }
    sim_factory(scenario=scenario)
    backend = backend_factory(app_root=app_root)
    service_slug = TYPES_PROOF_SERVICE.lower()
    expected = (
        {name: typed(value) for name, (_type, value) in TYPES_PROOF_EVENTS.items()},
        {f"{service_slug}_{name.lower()}": cell for name, cell in TYPES_PROOF_CELLS.items()},
    )

    # when
    served = {
        name: typed(await read_event_over_socketio(backend.base_url, f"/{service_slug}", name.lower())) for name in TYPES_PROOF_EVENTS
    }
    cells = await record_csv_cells(backend.base_url, [f"{service_slug}_{name.lower()}" for name in TYPES_PROOF_EVENTS])

    # then
    assert (served, cells) == expected
