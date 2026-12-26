from __future__ import annotations

import importlib
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fastapi.responses import JSONResponse
from someipy import MessageType, ReturnCode

from api.common import ecu_offline_response, method_result_response
from proxy.app import settings as app_settings
from proxy.app.codec import Codec
from proxy.app.service_client import ApplicationReturnCode, EcuOfflineError
from tests.harness import simulator as simulator_harness

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "proxy" / "app" / "config.json"
SETTINGS_ENV_VARS = ("INTERFACE_IP", "SD_PORT", "MULTICAST_GROUP")
LOG_LINE_OFFERED = "2026-01-01 | INFO | {name} (id {service_id}) offered at 127.0.0.2:{port}\n"
WHERE = "EngineService.SetMode"
# SOME/IP reserves 0x20-0x5E for errors specific to a service or method.
APPLICATION_RETURN_CODE = ApplicationReturnCode(0x20)
LOG_LINE_SD = "2026-01-01 | INFO | SD on 127.0.0.2:30490, multicast 224.224.224.245\n"
SCHEMA_DRIVEN_SIMULATOR_MODULES = ("main.py", "boards.py")


@pytest.fixture
def reload_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield app_settings
    monkeypatch.undo()
    importlib.reload(app_settings)


def make_method_result(message_type: MessageType, return_code: ReturnCode = ReturnCode.E_OK, payload: bytes = b"") -> SimpleNamespace:
    return SimpleNamespace(message_type=message_type, return_code=return_code, payload=payload)


def make_response_body(response: JSONResponse) -> tuple[int, dict[str, object]]:
    return response.status_code, json.loads(response.body)


def make_simulator(tmp_path: Path, services: list[str]) -> simulator_harness.SrpSimulatorProcess:
    sim_dir = tmp_path / "sim"
    (sim_dir / "app").mkdir(parents=True)
    for module in SCHEMA_DRIVEN_SIMULATOR_MODULES:
        (sim_dir / "app" / module).write_text("", encoding="utf-8")
    return simulator_harness.SrpSimulatorProcess(services=services, log_dir=tmp_path / "logs", sim_dir=sim_dir)


def test_should_prefer_env_vars_when_they_are_set(monkeypatch: pytest.MonkeyPatch, reload_settings: ModuleType):
    # given
    monkeypatch.setenv("INTERFACE_IP", "127.0.0.99")
    monkeypatch.setenv("SD_PORT", "31999")
    expected = ("127.0.0.99", 31999)

    # when
    settings = importlib.reload(reload_settings)
    loaded = (settings.INTERFACE_IP, settings.SD_PORT)

    # then
    assert loaded == expected


def test_should_drop_spaces_and_empty_entries_when_cors_origins_come_from_the_env(
    monkeypatch: pytest.MonkeyPatch, reload_settings: ModuleType
):
    # given
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://a, http://b,")
    expected = ["http://a", "http://b"]

    # when
    origins = importlib.reload(reload_settings).CORS_ALLOWED_ORIGINS

    # then
    assert origins == expected


def test_should_fall_back_to_config_json_when_no_env_var_is_set(reload_settings: ModuleType):
    # given
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    expected = (config["INTERFACE_IP"], config["SD_PORT"], config["MULTICAST_GROUP"])

    # when
    settings = importlib.reload(reload_settings)
    loaded = (settings.INTERFACE_IP, settings.SD_PORT, settings.MULTICAST_GROUP)

    # then
    assert loaded == expected


def test_should_fail_at_startup_when_sd_port_is_not_a_number(monkeypatch: pytest.MonkeyPatch, reload_settings: ModuleType):
    # given
    monkeypatch.setenv("SD_PORT", "not_a_number")
    expected = "invalid literal for int() with base 10: 'not_a_number'"

    # when
    with pytest.raises(ValueError) as error:
        importlib.reload(reload_settings)

    # then
    assert str(error.value) == expected


def test_should_fall_back_to_config_json_when_an_env_var_is_empty(monkeypatch: pytest.MonkeyPatch, reload_settings: ModuleType):
    # given
    monkeypatch.setenv("SD_PORT", "")
    expected = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))["SD_PORT"]

    # when
    sd_port = importlib.reload(reload_settings).SD_PORT

    # then
    assert sd_port == expected


def test_should_answer_the_decoded_value_when_the_ecu_replies_ok():
    # given
    method_result = make_method_result(MessageType.RESPONSE, payload=b"\x01")
    expected = {"result": True}

    # when
    response = method_result_response(method_result, Codec({}), "bool", WHERE)

    # then
    assert response == expected


@pytest.mark.parametrize("return_code", [ReturnCode.E_NOT_OK, ReturnCode.E_MALFORMED_MESSAGE, ReturnCode.E_UNKNOWN_METHOD])
def test_should_answer_400_with_the_code_name_when_the_ecu_replies_with_an_error_code(return_code: ReturnCode):
    # given
    method_result = make_method_result(MessageType.RESPONSE, return_code)
    expected = (400, {"error": "Error in method call", "code": return_code.name})

    # when
    response = method_result_response(method_result, Codec({}), "bool", WHERE)

    # then
    assert make_response_body(response) == expected


@pytest.mark.parametrize(
    ("message_type", "return_code", "payload", "expected"),
    [
        (MessageType.ERROR, ReturnCode.E_NOT_OK, b"", (502, {"error": "ECU answered with an error message", "return_code": "E_NOT_OK"})),
        (
            MessageType.NOTIFICATION,
            ReturnCode.E_OK,
            b"",
            (500, {"error": "ECU answered with message type NOTIFICATION, expected RESPONSE"}),
        ),
        (
            MessageType.RESPONSE,
            ReturnCode.E_OK,
            b"\x02",
            (502, {"error": "ECU confirmed, but its reply does not match bool", "sent": True, "payload": "02"}),
        ),
        (
            MessageType.RESPONSE,
            ReturnCode.E_OK,
            b"\x01\x00",
            (502, {"error": "ECU confirmed, but its reply does not match bool", "sent": True, "payload": "0100"}),
        ),
    ],
)
def test_should_answer_an_upstream_error_when_the_ecu_reply_is_not_a_readable_response(
    message_type: MessageType, return_code: ReturnCode, payload: bytes, expected: tuple[int, dict[str, object]]
):
    # given
    method_result = make_method_result(message_type, return_code, payload)

    # when
    response = method_result_response(method_result, Codec({}), "bool", WHERE)

    # then
    assert make_response_body(response) == expected


@pytest.mark.parametrize(
    ("message_type", "expected"),
    [
        (MessageType.ERROR, (502, {"error": "ECU answered with an error message", "return_code": "0x20"})),
        (MessageType.RESPONSE, (400, {"error": "Error in method call", "code": "0x20"})),
    ],
)
def test_should_answer_the_ecu_return_code_in_hex_when_it_is_an_application_return_code(
    message_type: MessageType, expected: tuple[int, dict[str, object]]
):
    # given
    method_result = make_method_result(message_type, APPLICATION_RETURN_CODE)

    # when
    response = method_result_response(method_result, Codec({}), "bool", WHERE)

    # then
    assert make_response_body(response) == expected


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (None, (503, {"error": "ServoService: offline", "sent": False})),
        ("client_not_started", (503, {"error": "ServoService: offline", "sent": False, "reason": "client_not_started"})),
    ],
)
def test_should_answer_503_not_sent_with_the_reason_when_the_command_could_not_be_sent(
    reason: str | None, expected: tuple[int, dict[str, object]]
):
    # given
    error = EcuOfflineError("ServoService: offline", reason)

    # when
    response = ecu_offline_response(error)

    # then
    assert make_response_body(response) == expected


def test_should_wait_for_exact_service_names_when_a_longer_name_contains_them(tmp_path: Path):
    # given
    simulator = make_simulator(tmp_path, ["EnvApp", "FileLoggerApp"])
    colliding = LOG_LINE_SD + "".join(
        LOG_LINE_OFFERED.format(name=name, service_id=service_id, port=port)
        for name, service_id, port in (("SecEnvApp", 526, 30508), ("EnvAppFc", 529, 30509), ("FcFileLoggerApp", 531, 30510))
    )
    exact = colliding + LOG_LINE_OFFERED.format(name="EnvApp", service_id=514, port=30502)
    exact += LOG_LINE_OFFERED.format(name="FileLoggerApp", service_id=517, port=30505)
    expected = (False, True)

    # when
    readiness = (simulator._is_ready(colliding, expected_offers=2), simulator._is_ready(exact, expected_offers=2))

    # then
    assert readiness == expected


def test_should_read_only_new_log_lines_when_given_an_offset(tmp_path: Path):
    # given
    simulator = make_simulator(tmp_path, ["EngineService"])
    simulator.log_path.write_text("first EngineService.SetMode(1)\n", encoding="utf-8")
    offset = simulator.log_offset()
    with open(simulator.log_path, "a", encoding="utf-8") as log:
        log.write("second EngineService.SetMode(64)\n")
    expected = "second EngineService.SetMode(64)\n"

    # when
    logs = simulator.read_logs(start_offset=offset)

    # then
    assert logs == expected


def test_should_refuse_the_builtin_simulator_when_ci_has_no_schema_driven_srp_simulations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # given
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("SRP_USE_BUILTIN_SIMULATOR", raising=False)
    outdated_sim_dir = tmp_path / "srp-simulations"
    (outdated_sim_dir / "app").mkdir(parents=True)
    (outdated_sim_dir / "app" / "main.py").write_text("", encoding="utf-8")
    expected = (
        f"CI=true needs the schema-driven srp-simulations (app/main.py and app/boards.py), but got {outdated_sim_dir}. "
        "Point SRP_SIMULATIONS_DIR at a current checkout, or set SRP_USE_BUILTIN_SIMULATOR=1 to test against the built-in simulator."
    )

    # when
    with pytest.raises(RuntimeError) as error:
        simulator_harness.SrpSimulatorProcess(log_dir=tmp_path / "logs", sim_dir=outdated_sim_dir)

    # then
    assert str(error.value) == expected


def make_srp_simulations_workspace(root: Path, value_type: object) -> Path:
    sim_dir = root / "srp-simulations"
    (sim_dir / "app").mkdir(parents=True)
    (sim_dir / "app" / "main.py").write_text("", encoding="utf-8")
    (sim_dir / "app" / "boards.py").write_text("", encoding="utf-8")
    someip_dir = root / "system_definition" / "someip"
    someip_dir.mkdir(parents=True)
    document = {"data_structure": {"EepromConfigEntry": {"key": "uint16", "value": value_type}}}
    (someip_dir / "eeprom.json").write_text(json.dumps(document), encoding="utf-8")
    return sim_dir


def test_should_use_the_builtin_simulator_and_name_the_field_when_srp_simulations_would_read_an_array_field(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    # given
    with_array = make_srp_simulations_workspace(tmp_path / "with_array", ["uint8", 768])
    without_array = make_srp_simulations_workspace(tmp_path / "without_array", "uint8")
    definition_path = tmp_path / "with_array" / "system_definition" / "someip" / "eeprom.json"
    expected = (
        True,
        False,
        [
            f"srp-simulations at {with_array} cannot load the fixed-length array field "
            f"{definition_path}: data_structure.EepromConfigEntry.value; using the built-in simulator"
        ],
    )

    # when
    with caplog.at_level(logging.WARNING, logger=simulator_harness.__name__):
        use_builtin = [
            simulator_harness.SrpSimulatorProcess(services=["EepromService"], log_dir=tmp_path / "logs", sim_dir=sim_dir)._use_builtin
            for sim_dir in (with_array, without_array)
        ]

    # then
    assert (*use_builtin, caplog.messages) == expected


def test_should_use_the_builtin_simulator_without_an_error_when_ci_runs_a_definition_with_an_array_field(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("SRP_USE_BUILTIN_SIMULATOR", raising=False)
    sim_dir = make_srp_simulations_workspace(tmp_path, ["uint8", 768])
    expected = True

    # when
    simulator = simulator_harness.SrpSimulatorProcess(services=["EepromService"], log_dir=tmp_path / "logs", sim_dir=sim_dir)

    # then
    assert simulator._use_builtin == expected
