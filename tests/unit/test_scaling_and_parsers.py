"""Unit tests for raw sensor scaling, settings/config utilities, process_method_result, harness invariants, and codegen parsers."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import struct
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse
from someipy import MessageType, ReturnCode

from api.common import process_method_result
from proxy.app import settings as app_settings
from proxy.app import utils as app_utils
from proxy.app.dataclasses.engineservice_dataclass import SetModeOut
from proxy.app.dataclasses.envapp_dataclass import NewTempEvent_1Out
from proxy.app.pressure import pressure_from_raw
from proxy.app.services.engineservice import EngineServiceManager
from proxy.app.services.envapp import EnvAppManager
from proxy.app.temperature import temperature_from_raw
from proxy.parsers import gen_api, json_to_dataclass, json_to_service_class
from tests.harness import backend as backend_harness
from tests.harness import simulator as simulator_harness
from tests.harness.web_proxy import parse_nginx_api_regex

pytestmark = pytest.mark.unit


def _load_module_from_path(module_name: str, file_path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Sensor scaling (pressure_from_raw, temperature_from_raw)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, 0.0),
        (1, 0.01),
        (100, 1.0),
        (4523, 45.23),
        (-1, -0.01),
        (-500, -5.0),
        (-32768, -327.68),
        (32767, 327.67),
    ],
)
def test_pressure_from_raw(raw: int, expected: float):
    result = pressure_from_raw(raw)
    assert isinstance(result, float)
    assert result == pytest.approx(expected)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, 0.0),
        (1, 0.1),
        (250, 25.0),
        (-1, -0.1),
        (-1965, -196.5),
        (-32768, -3276.8),
        (32767, 3276.7),
    ],
)
def test_temperature_from_raw(raw: int, expected: float):
    result = temperature_from_raw(raw)
    assert isinstance(result, float)
    assert result == pytest.approx(expected)


# ---------------------------------------------------------------------------
# proxy/app/settings.py & proxy/app/utils.py
# ---------------------------------------------------------------------------


def test_settings_env_overrides_and_config_fallback(monkeypatch: pytest.MonkeyPatch):
    # Verify _get reads env override with cast before falling back to _defaults
    monkeypatch.setenv("INTERFACE_IP", "127.0.0.99")
    monkeypatch.setenv("SD_PORT", "31999")
    monkeypatch.setenv("NEXT_PORT", "20456")

    assert app_settings._get("INTERFACE_IP") == "127.0.0.99"
    assert app_settings._get("SD_PORT", int) == 31999
    assert app_settings._get("NEXT_PORT", int) == 20456

    # Reload module to verify module-level constants reflect env vars
    reloaded = importlib.reload(app_settings)
    try:
        assert reloaded.INTERFACE_IP == "127.0.0.99"
        assert reloaded.SD_PORT == 31999
        assert reloaded.NEXT_PORT == 20456

        # Remove env vars -> falls back to config.json defaults
        monkeypatch.delenv("INTERFACE_IP", raising=False)
        monkeypatch.delenv("SD_PORT", raising=False)
        monkeypatch.delenv("NEXT_PORT", raising=False)

        assert reloaded._get("INTERFACE_IP") == reloaded._defaults["INTERFACE_IP"]
        assert reloaded._get("SD_PORT", int) == reloaded._defaults["SD_PORT"]

        with pytest.raises(KeyError, match="NON_EXISTENT_KEY_XYZ"):
            reloaded._get("NON_EXISTENT_KEY_XYZ")
    finally:
        monkeypatch.delenv("INTERFACE_IP", raising=False)
        monkeypatch.delenv("SD_PORT", raising=False)
        monkeypatch.delenv("NEXT_PORT", raising=False)
        importlib.reload(app_settings)


def test_settings_invalid_and_empty_env_vars_characterization(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("SD_PORT", "not_a_number")
    with pytest.raises(ValueError):
        app_settings._get("SD_PORT", int)

    monkeypatch.setenv("SD_PORT", "")
    with pytest.raises(ValueError):
        app_settings._get("SD_PORT", int)

    monkeypatch.setenv("INTERFACE_IP", "")
    assert app_settings._get("INTERFACE_IP") == ""


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN BUG: proxy/app/settings.py _get() crashes on empty-string env vars (e.g. SD_PORT='') instead of falling back to defaults",
)
def test_settings_empty_env_vars_should_fallback_to_defaults(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("SD_PORT", "")
    monkeypatch.setenv("INTERFACE_IP", "")
    assert app_settings._get("SD_PORT", int) == app_settings._defaults["SD_PORT"]
    assert app_settings._get("INTERFACE_IP") == app_settings._defaults["INTERFACE_IP"]


def test_increment_port_uses_temp_config_without_touching_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo_config = Path(app_utils.get_config_path())
    original_repo_content = repo_config.read_text(encoding="utf-8")

    temp_config = tmp_path / "config.json"
    temp_config.write_text(
        json.dumps(
            {
                "MULTICAST_GROUP": "224.224.224.245",
                "INTERFACE_IP": "127.0.0.1",
                "INTERFACE_IP_FINAL": "10.101.0.1",
                "SD_PORT": 30490,
                "NEXT_PORT": 15000,
            },
            indent=4,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(app_utils, "get_config_path", lambda: str(temp_config))
    monkeypatch.setattr(app_settings, "NEXT_PORT", 15000)

    app_utils.increment_port()
    assert app_settings.NEXT_PORT == 15001
    assert json.loads(temp_config.read_text(encoding="utf-8"))["NEXT_PORT"] == 15001

    app_utils.increment_port()
    assert app_settings.NEXT_PORT == 15002
    assert json.loads(temp_config.read_text(encoding="utf-8"))["NEXT_PORT"] == 15002

    # Ensure repository config.json was never modified
    assert repo_config.read_text(encoding="utf-8") == original_repo_content


# ---------------------------------------------------------------------------
# api/common.py:process_method_result
# ---------------------------------------------------------------------------


def test_process_method_result_response_ok_raw_payload():
    mr = SimpleNamespace(
        message_type=MessageType.RESPONSE,
        return_code=ReturnCode.E_OK,
        payload=b"\x01",
    )
    res = process_method_result(mr)
    assert res == {"result": b"\x01"}


@pytest.mark.parametrize(("wire", "expected"), [(b"\x01", True), (b"\x00", False)])
def test_process_method_result_response_ok_deserialized(wire: bytes, expected: bool):
    mr = SimpleNamespace(
        message_type=MessageType.RESPONSE,
        return_code=ReturnCode.E_OK,
        payload=wire,
    )
    res = process_method_result(mr, deserialization_class=SetModeOut)
    assert res == {"result": expected}


def test_process_method_result_response_ok_falls_back_when_no_value_attr():
    class PlainWrapper:
        def __init__(self):
            self.data = "plain-string-data"

        def deserialize(self, payload: bytes):
            self.payload = payload
            return self

    mr = SimpleNamespace(
        message_type=MessageType.RESPONSE,
        return_code=ReturnCode.E_OK,
        payload=b"\xaa",
    )
    res = process_method_result(mr, deserialization_class=PlainWrapper)
    assert isinstance(res["result"], PlainWrapper)
    assert res["result"].payload == b"\xaa"


@pytest.mark.parametrize(
    "return_code",
    [ReturnCode.E_NOT_OK, ReturnCode.E_MALFORMED_MESSAGE, ReturnCode.E_UNKNOWN_METHOD],
)
def test_process_method_result_response_non_ok_returns_400(return_code: ReturnCode):
    mr = SimpleNamespace(
        message_type=MessageType.RESPONSE,
        return_code=return_code,
        payload=b"",
    )
    res = process_method_result(mr, deserialization_class=SetModeOut)
    assert isinstance(res, JSONResponse)
    assert res.status_code == 400
    assert json.loads(res.body) == {
        "error": "Error in method call",
        "code": return_code.name,
    }


def test_process_method_result_error_message_type_returns_500():
    mr = SimpleNamespace(
        message_type=MessageType.ERROR,
        return_code=ReturnCode.E_NOT_OK,
        payload=b"",
    )
    res = process_method_result(mr, deserialization_class=SetModeOut)
    assert isinstance(res, JSONResponse)
    assert res.status_code == 500
    assert json.loads(res.body) == {"error": "Server error occurred"}


def test_process_method_result_deserialization_exception_returns_500():
    mr = SimpleNamespace(
        message_type=MessageType.RESPONSE,
        return_code=ReturnCode.E_OK,
        payload=b"\x01",  # Too short for Sint16 (needs 2 bytes)
    )
    res = process_method_result(mr, deserialization_class=NewTempEvent_1Out)
    assert isinstance(res, JSONResponse)
    assert res.status_code == 500
    body = json.loads(res.body)
    assert "error" in body and body["error"]


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN BUG: process_method_result() returns None when message_type is neither RESPONSE nor ERROR",
)
def test_process_method_result_unexpected_message_type_should_not_return_none():
    mr = SimpleNamespace(
        message_type=MessageType.NOTIFICATION,
        return_code=ReturnCode.E_OK,
        payload=b"\x00",
    )
    res = process_method_result(mr, deserialization_class=SetModeOut)
    assert isinstance(res, JSONResponse)
    assert res.status_code >= 400


# ---------------------------------------------------------------------------
# proxy/parsers/* (tested cleanly & dynamically imported/executed in tmp_path)
# ---------------------------------------------------------------------------


def _write_synthetic_definitions(def_dir: Path) -> None:
    svc_dir = def_dir / "demo_service"
    svc_dir.mkdir(parents=True, exist_ok=True)

    (svc_dir / "demo_data_type.json").write_text(
        json.dumps(
            {
                "data_structure": {
                    "DemoTelemetry": {
                        "count": "uint16",
                        "temperature": "float32",
                        "flags": "uint8",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    (svc_dir / "service.json").write_text(
        json.dumps(
            {
                "someip": {
                    "DemoService": {
                        "service_id": 600,
                        "major_version": 1,
                        "minor_version": 0,
                        "methods": {
                            "SetTarget": {
                                "id": 1,
                                "data_structure": {
                                    "in": {"type": "uint8"},
                                    "out": {"type": "bool"},
                                },
                            },
                            "setMode": {
                                "id": 3,
                                "data_structure": {
                                    "in": {"type": "uint8"},
                                    "out": {"type": "bool"},
                                },
                            },
                            "Trigger": {
                                "id": 2,
                                "data_structure": {
                                    "in": {"type": "void"},
                                    "out": {"type": "bool"},
                                },
                            },
                        },
                        "events": {
                            "telemetryEvent": {
                                "id": 32769,
                                "data_structure": {
                                    "out": {"type": "demo.DemoTelemetry"},
                                },
                            },
                            "rawTempEvent": {
                                "id": 32770,
                                "data_structure": {
                                    "out": {"type": "int16"},
                                },
                            },
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def test_json_to_dataclass_parser_compiles_imports_and_executes_in_tmp_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    def_dir = tmp_path / "defs"
    out_dir = tmp_path / "out_dataclasses"
    _write_synthetic_definitions(def_dir)

    monkeypatch.setattr(json_to_dataclass, "BASE_OUTPUT_DIR", out_dir)
    monkeypatch.setattr(json_to_dataclass, "STRUCT_REGISTRY", {})

    json_to_dataclass.process_directory(def_dir)

    assert json_to_dataclass.parse_type("demo.DemoTelemetry") == "DemoTelemetry"
    assert json_to_dataclass.parse_type("int16") == "Sint16"
    assert json_to_dataclass.parse_type("void") == "bytes"
    assert json_to_dataclass.get_cast_function_name("Float32") == "float"
    assert json_to_dataclass.get_type_size("DemoTelemetry") == 7

    structs_file = out_dir / "structs.py"
    svc_file = out_dir / "demoservice_dataclass.py"
    assert structs_file.is_file()
    assert svc_file.is_file()

    structs_src = structs_file.read_text(encoding="utf-8")
    svc_src = svc_file.read_text(encoding="utf-8")
    ast.parse(structs_src)
    ast.parse(svc_src)

    # Compile, import, and execute the generated dataclass package in isolation
    pkg_name = "_tmp_gen_dataclasses"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(out_dir)]
    monkeypatch.setitem(sys.modules, pkg_name, pkg)
    try:
        structs_mod = _load_module_from_path(f"{pkg_name}.structs", structs_file)
        svc_dc_mod = _load_module_from_path(f"{pkg_name}.demoservice_dataclass", svc_file)

        # Primitive method In/Out including lowercase-defined setMode -> SetModeIn
        set_mode_in = svc_dc_mod.SetModeIn()
        set_mode_in.from_json(64)
        assert set_mode_in.serialize() == b"\x40"
        assert svc_dc_mod.SetModeIn().deserialize(b"\x40").data.value == 64

        set_target_out = svc_dc_mod.SetTargetOut()
        set_target_out.from_json(True)
        assert set_target_out.serialize() == b"\x01"
        assert svc_dc_mod.SetTargetOut().deserialize(b"\x01").data.value is True

        # Void input payload
        assert svc_dc_mod.TriggerIn().data == b""

        # Struct event wrapper roundtrip
        wire = struct.pack("<HfB", 0x1234, -12.5, 0xA5)
        ev_out = svc_dc_mod.TelemetryEventOut().deserialize(wire)
        assert isinstance(ev_out.data, structs_mod.DemoTelemetry)
        assert ev_out.data.count.value == 0x1234
        assert ev_out.data.temperature.value == pytest.approx(-12.5)
        assert ev_out.data.flags.value == 0xA5

        # Sint16 event wrapper roundtrip
        raw_temp_wire = struct.pack("<h", -1965)
        temp_out = svc_dc_mod.RawTempEventOut().deserialize(raw_temp_wire)
        assert temp_out.data.value == -1965
    finally:
        for key in (f"{pkg_name}.demoservice_dataclass", f"{pkg_name}.structs", pkg_name):
            sys.modules.pop(key, None)


def test_json_to_service_class_parser_compiles_imports_and_executes_in_tmp_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    def_dir = tmp_path / "defs"
    dc_out_dir = tmp_path / "out_dataclasses"
    svc_out_dir = tmp_path / "out_services"
    _write_synthetic_definitions(def_dir)

    # First generate matching dataclasses in tmp_path
    monkeypatch.setattr(json_to_dataclass, "BASE_OUTPUT_DIR", dc_out_dir)
    monkeypatch.setattr(json_to_dataclass, "STRUCT_REGISTRY", {})
    json_to_dataclass.process_directory(def_dir)

    port_counter = {"next": 19000}

    def _fake_increment_port():
        port_counter["next"] += 1
        app_settings.NEXT_PORT = port_counter["next"]

    monkeypatch.setattr(json_to_service_class, "BASE_OUTPUT_DIR", svc_out_dir)
    monkeypatch.setattr(json_to_service_class, "STRUCT_REGISTRY", {})
    monkeypatch.setattr(json_to_service_class, "increment_port", _fake_increment_port)
    monkeypatch.setattr(app_settings, "NEXT_PORT", 19000)

    json_to_service_class.process_directory(def_dir)

    assert json_to_service_class.parse_type_name("pkg/sub.DemoTelemetry") == "DemoTelemetry"
    assert port_counter["next"] == 19001

    svc_file = svc_out_dir / "demoservice.py"
    assert svc_file.is_file()
    svc_src = svc_file.read_text(encoding="utf-8")
    ast.parse(svc_src)

    assert "class DemoServiceManager:" in svc_src
    assert ".with_service_id(600)" in svc_src
    assert "EventGroup(\n            id=32769, event_ids=[32769, 32770]" in svc_src
    assert "async def SetMode(self, setmode):" in svc_src
    assert "setmode_msg = SetModeIn()" in svc_src
    assert "async def Trigger(self):" in svc_src

    # Import generated dataclasses under proxy.app.dataclasses.demoservice_dataclass temporarily
    pkg_name = "_tmp_gen_dc_for_svc"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(dc_out_dir)]
    monkeypatch.setitem(sys.modules, pkg_name, pkg)
    try:
        _load_module_from_path(f"{pkg_name}.structs", dc_out_dir / "structs.py")
        dc_mod = _load_module_from_path(
            f"{pkg_name}.demoservice_dataclass",
            dc_out_dir / "demoservice_dataclass.py",
        )
        monkeypatch.setitem(
            sys.modules, "proxy.app.dataclasses.demoservice_dataclass", dc_mod
        )

        svc_mod = _load_module_from_path("_tmp_gen_demoservice", svc_file)
        mgr = svc_mod.DemoServiceManager()

        # Dispatch real struct payload and primitive payload through event_callback()
        telemetry_msg = SimpleNamespace(
            header=SimpleNamespace(method_id=32769),
            payload=struct.pack("<HfB", 512, 42.25, 7),
        )
        mgr.event_callback(telemetry_msg)
        telem_val = mgr.get_telemetryevent()
        assert telem_val[0] == 512
        assert telem_val[1] == pytest.approx(42.25)
        assert telem_val[2] == 7

        temp_msg = SimpleNamespace(
            header=SimpleNamespace(method_id=32770),
            payload=struct.pack("<h", -1234),
        )
        mgr.event_callback(temp_msg)
        assert mgr.get_rawtempevent() == -1234
    finally:
        for key in (
            "_tmp_gen_demoservice",
            f"{pkg_name}.demoservice_dataclass",
            f"{pkg_name}.structs",
            pkg_name,
        ):
            sys.modules.pop(key, None)


def test_gen_api_parser_compiles_and_imports_in_tmp_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    out_api_dir = tmp_path / "api"
    monkeypatch.setattr(gen_api, "API_BASE_DIR", str(out_api_dir))

    # Service with methods + events (EngineServiceManager)
    gen_api.generate_service_code(EngineServiceManager())
    engine_dir = out_api_dir / "engineservice"
    assert (engine_dir / "__init__.py").is_file()
    router_file = engine_dir / "router.py"
    sio_file = engine_dir / "socketio.py"
    router_src = router_file.read_text(encoding="utf-8")
    sio_src = sio_file.read_text(encoding="utf-8")
    ast.parse(router_src)
    ast.parse(sio_src)

    # Service with events only, no methods (EnvAppManager) -> empty router.py
    gen_api.generate_service_code(EnvAppManager())
    env_dir = out_api_dir / "envapp"
    assert (env_dir / "__init__.py").is_file()
    assert (env_dir / "router.py").read_text(encoding="utf-8") == ""
    env_sio_file = env_dir / "socketio.py"
    ast.parse(env_sio_file.read_text(encoding="utf-8"))

    # Dynamically import generated router and socketio modules and inspect runtime objects
    try:
        gen_router_mod = _load_module_from_path("_tmp_gen_engine_router", router_file)
        assert gen_router_mod.router.prefix == "/engineservice"
        route_paths = {r.path for r in gen_router_mod.router.routes}
        assert "/engineservice/setmode" in route_paths

        gen_sio_mod = _load_module_from_path("_tmp_gen_engine_sio", sio_file)
        assert gen_sio_mod.namespace == "/engineservice"
        assert callable(gen_sio_mod.register_engineservice_socketio)

        gen_env_sio_mod = _load_module_from_path("_tmp_gen_env_sio", env_sio_file)
        assert gen_env_sio_mod.namespace == "/envapp"
        assert callable(gen_env_sio_mod.register_envapp_socketio)
    finally:
        for key in ("_tmp_gen_engine_router", "_tmp_gen_engine_sio", "_tmp_gen_env_sio"):
            sys.modules.pop(key, None)


# ---------------------------------------------------------------------------
# Harness invariants (pure unit checks — no live sockets or subprocesses)
# ---------------------------------------------------------------------------


def test_harness_default_python_uses_sys_executable():
    assert simulator_harness._default_python() == sys.executable
    assert backend_harness._default_python() == sys.executable


def test_simulator_is_ready_avoids_substring_collisions(tmp_path: Path):
    fake_sim_dir = tmp_path / "sim"
    (fake_sim_dir / "app").mkdir(parents=True)
    (fake_sim_dir / "app" / "main.py").write_text("", encoding="utf-8")

    sim = simulator_harness.SrpSimulatorProcess(
        services=["EnvApp", "FileLoggerApp"],
        log_dir=tmp_path / "logs",
        sim_dir=fake_sim_dir,
    )
    # SecEnvApp, EnvAppFc, and FcFileLoggerApp MUST NOT satisfy EnvApp or FileLoggerApp
    colliding_logs = (
        "2026-01-01 | INFO | SD on 127.0.0.2:30490, multicast 224.224.224.245\n"
        "2026-01-01 | INFO | SecEnvApp (id 526) offered at 127.0.0.2:30508\n"
        "2026-01-01 | INFO | EnvAppFc (id 529) offered at 127.0.0.2:30509\n"
        "2026-01-01 | INFO | FcFileLoggerApp (id 531) offered at 127.0.0.2:30510\n"
    )
    assert sim._is_ready(colliding_logs, expected_offers=2) is False

    exact_logs = (
        colliding_logs
        + "2026-01-01 | INFO | EnvApp (id 514) offered at 127.0.0.2:30502\n"
        + "2026-01-01 | INFO | FileLoggerApp (id 517) offered at 127.0.0.2:30505\n"
    )
    assert sim._is_ready(exact_logs, expected_offers=2) is True


def test_backend_defers_port_allocation_until_start(tmp_path: Path):
    backend = backend_harness.SrpBackendProcess(
        port=None,
        csv_dir=tmp_path / "csv",
        log_dir=tmp_path / "logs",
    )
    assert backend.port is None
    with pytest.raises(RuntimeError, match="no assigned port yet"):
        _ = backend.base_url
    # Calling stop() before start() must be a safe no-op
    backend.stop()


def test_parse_nginx_api_regex_fails_explicitly_on_missing_or_invalid_template(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        parse_nginx_api_regex(tmp_path / "does_not_exist.template")

    bad_template = tmp_path / "broken.template"
    bad_template.write_text("server { location / { return 200; } }", encoding="utf-8")
    with pytest.raises(ValueError, match="Could not parse API"):
        parse_nginx_api_regex(bad_template)


def test_harness_log_offset_and_cursor_tailing(tmp_path: Path):
    fake_sim_dir = tmp_path / "sim"
    (fake_sim_dir / "app").mkdir(parents=True)
    (fake_sim_dir / "app" / "main.py").write_text("", encoding="utf-8")

    sim = simulator_harness.SrpSimulatorProcess(
        services=["EngineService"],
        log_dir=tmp_path / "logs",
        sim_dir=fake_sim_dir,
    )
    sim.log_path.write_text("first EngineService.SetMode(1)\n", encoding="utf-8")
    offset = sim.log_offset()
    assert offset > 0

    # New log line appended after cursor
    with open(sim.log_path, "ab") as fh:
        fh.write(b"second EngineService.SetMode(64)\n")

    assert "SetMode(1)" not in sim.read_logs(start_offset=offset)
    matched = sim.wait_for_log("EngineService.SetMode(64)", timeout=0.5, start_offset=offset)
    assert "EngineService.SetMode(64)" in matched

    # When not running and pattern absent after offset, fail fast with RuntimeError (do not spin)
    with pytest.raises(RuntimeError, match="not running"):
        sim.wait_for_log("EngineService.SetMode(1)", timeout=2.0, start_offset=offset)


@pytest.mark.asyncio
async def test_proxy_testing_scripts_handlers_and_cleanup():
    from proxy.app.dataclasses.engineservice_dataclass import CurrentModeOut
    from proxy.app.dataclasses.envapp_dataclass import NewTempEvent_1Out
    from proxy.app.testing import engine_tests, env_test

    # Valid 1-byte SetMode payload updates current mode and returns Bool(True)
    ok_res = await engine_tests.set_mode_method_handler(b"\x40", ("127.0.0.1", 50000))
    assert ok_res.return_code == ReturnCode.E_OK
    assert ok_res.payload == b"\x01"
    assert engine_tests.create_engine_message(CurrentModeOut()).data.value == 64

    # Empty or oversized SetMode payload must return E_MALFORMED_MESSAGE
    for bad_payload in (b"", b"\x01\x02"):
        bad_res = await engine_tests.set_mode_method_handler(bad_payload, ("127.0.0.1", 50000))
        assert bad_res.return_code == ReturnCode.E_MALFORMED_MESSAGE

    # env_test produces valid Sint16 payloads across all 9 EnvApp events
    assert len(env_test.ENV_EVENT_TYPES) == 9
    msg = env_test.create_env_message(NewTempEvent_1Out())
    assert -32768 <= msg.data.value <= 32767
    assert len(msg.serialize()) == 2

    # Cleanup always closes service_discovery and endpoint even if stop_offer raises CancelledError
    closed = {"sd": False, "detached": False, "endpoint": False}

    class _FakeEndpoint:
        def shutdown(self):
            closed["endpoint"] = True

    class _FakeServiceInstance:
        _someip_endpoint = _FakeEndpoint()

        async def stop_offer(self):
            raise asyncio.CancelledError()

    class _FakeSD:
        def detach(self, _inst):
            closed["detached"] = True

        def close(self):
            closed["sd"] = True

    import asyncio

    await engine_tests._cleanup(_FakeServiceInstance(), _FakeSD())
    assert closed == {"sd": True, "detached": True, "endpoint": True}
