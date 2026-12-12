"""Contract tests verifying srp-app wire IDs, dataclasses, AST bindings, routes, Socket.IO, nginx, and Flutter config against system_definition/someip."""

from __future__ import annotations

import ast
import importlib
import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from someipy.serialization import SomeIpPayload

from proxy.app.dataclasses import structs as structs_mod
from tests.harness.simulator import find_system_definition_dir
from tests.harness.web_proxy import parse_nginx_api_regex

REPO_ROOT = Path(__file__).resolve().parents[2]
SYSTEM_DEF_DIR = find_system_definition_dir()
IS_CI = os.environ.get("CI") == "true"

SD_TYPE_TO_SOMEIPY = {
    "void": "bytes",
    "bool": "Bool",
    "uint8": "Uint8",
    "uint16": "Uint16",
    "uint32": "Uint32",
    "uint64": "Uint64",
    "int8": "Sint8",
    "int16": "Sint16",
    "int32": "Sint32",
    "int64": "Sint64",
    "float32": "Float32",
    "float64": "Float64",
}

SOMEIPY_TYPE_SIZES = {
    "Bool": 1,
    "Uint8": 1,
    "Sint8": 1,
    "Uint16": 2,
    "Sint16": 2,
    "Uint32": 4,
    "Sint32": 4,
    "Float32": 4,
    "Uint64": 8,
    "Sint64": 8,
    "Float64": 8,
}


def _load_system_definition() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    if SYSTEM_DEF_DIR is None:
        return {}, {}
    someip_root = (
        SYSTEM_DEF_DIR / "someip"
        if (SYSTEM_DEF_DIR / "someip").is_dir()
        else SYSTEM_DEF_DIR
    )
    services: dict[str, dict[str, Any]] = {}
    structs: dict[str, dict[str, str]] = {}
    for path in sorted(someip_root.rglob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        for struct_name, fields in doc.get("data_structure", {}).items():
            structs[struct_name] = fields
        for svc_name, svc_cfg in doc.get("someip", {}).items():
            services[svc_name] = svc_cfg
    return services, structs


SD_SERVICES, SD_STRUCTS = _load_system_definition()


def _require_system_definition(
    system_def_dir: Path | None, services: dict[str, Any], *, is_ci: bool
) -> None:
    if system_def_dir is None or not services:
        msg = "system_definition/someip JSON definitions not available"
        if is_ci:
            raise AssertionError(f"{msg} (CI=true forbids skipping contract tests)")
        pytest.skip(msg)


# In CI (CI=true), NEVER silently skip if system_definition is missing — fail loudly instead!
if IS_CI:
    pytestmark = [pytest.mark.unit]
else:
    pytestmark = [
        pytest.mark.unit,
        pytest.mark.skipif(
            SYSTEM_DEF_DIR is None or not SD_SERVICES,
            reason="system_definition/someip JSON definitions not available",
        ),
    ]


def _service_param(service_name: str, *, xfail_on: dict[str, str] | None = None):
    marks = []
    if xfail_on and service_name in xfail_on:
        marks.append(pytest.mark.xfail(strict=True, reason=xfail_on[service_name]))
    return pytest.param(service_name, SD_SERVICES[service_name], id=service_name, marks=marks)


def _struct_param(struct_name: str, *, xfail_on: dict[str, str] | None = None):
    marks = []
    if xfail_on and struct_name in xfail_on:
        marks.append(pytest.mark.xfail(strict=True, reason=xfail_on[struct_name]))
    return pytest.param(struct_name, SD_STRUCTS[struct_name], id=struct_name, marks=marks)


FCRADIO_METHODS_DRIFT = {
    "FcRadioService": (
        "KNOWN CONTRACT DRIFT: FcRadioService (545) in system_definition defines "
        "2 GSE methods (SetGSEOxidizerFillValve, SetGSEPFSFillValve), "
        "whereas srp-app currently implements 0 methods and no router"
    )
}

FCRADIO_EVENTS_DRIFT = {
    "FcRadioService": (
        "KNOWN CONTRACT DRIFT: FcRadioService (545) in system_definition defines "
        "3 additional GSE events (32770..32772) beyond RadioStatusEvent (32769), "
        "which are not yet generated in srp-app"
    )
}

SERVOSERVICE_EVENT_NAME_DRIFT = {
    "ServoService": (
        "KNOWN CONTRACT DRIFT: ServoService drops 'Valve' suffix from "
        "newPressureFeedMainValveEvent (32772 -> newPressureFeedMainEvent) and "
        "newPressureFeedVentValveEvent (32773 -> newPressureFeedVentEvent)"
    )
}

SYSSTAT_TYPE_DRIFT = {
    "SysStatType": (
        "KNOWN CONTRACT DRIFT: SysStatType in system_definition uses float32 (12B), "
        "whereas proxy/app/dataclasses/structs.py was hand-patched to Uint8 (3B)"
    )
}

# Exact known-drifted event name pairs in ServoService (event_id -> actual srp-app name)
_SERVOSERVICE_KNOWN_EVENT_ALIASES: dict[int, str] = {
    32772: "newPressureFeedMainEvent",
    32773: "newPressureFeedVentEvent",
}


def _expected_someipy_type(raw_type: str) -> str:
    clean = raw_type.rsplit(".", 1)[-1].rsplit("/", 1)[-1]
    if clean in SD_TYPE_TO_SOMEIPY:
        return SD_TYPE_TO_SOMEIPY[clean]
    if clean in SD_STRUCTS:
        return clean
    raise AssertionError(f"Unmapped system_definition type: {raw_type!r}")


def _pascal_cap(name: str) -> str:
    return name[0].upper() + name[1:]


def _parse_service_module(slug: str) -> dict[str, Any]:
    path = REPO_ROOT / "proxy" / "app" / "services" / f"{slug}.py"
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))

    service_id_m = re.search(r"\.with_service_id\((\d+)\)", src)
    major_ver_m = re.search(r"\.with_major_version\((\d+)\)", src)
    eg_m = re.search(r"EventGroup\(\s*id=(\d+),\s*event_ids=\[([^\]]*)\]", src)

    eg_id = int(eg_m.group(1)) if eg_m else None
    eg_event_ids = (
        [int(x.strip()) for x in eg_m.group(2).split(",") if x.strip()]
        if eg_m
        else []
    )

    udp_port: int | None = None
    instance_id: int | None = None
    methods: dict[str, int] = {}
    getters: dict[str, str] = {}
    callback_bindings: dict[int, tuple[str | None, str | None]] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "construct_client_service_instance"
            ):
                for kw in node.keywords:
                    if kw.arg == "endpoint" and isinstance(kw.value, ast.Tuple) and len(kw.value.elts) == 2:
                        port_node = kw.value.elts[1]
                        if isinstance(port_node, ast.Constant) and isinstance(port_node.value, int):
                            udp_port = port_node.value
                    elif kw.arg == "instance_id" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
                        instance_id = kw.value.value

        if isinstance(node, ast.AsyncFunctionDef) and node.name[0].isupper():
            fn_src = ast.get_source_segment(src, node) or ""
            call_m = re.search(r"call_method\(\s*(\d+)", fn_src)
            if call_m:
                methods[node.name.lower()] = int(call_m.group(1))

        elif isinstance(node, ast.FunctionDef) and node.name == "event_callback":
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.match_case) and isinstance(stmt.pattern, ast.MatchValue):
                    pat_val = stmt.pattern.value
                    if not (isinstance(pat_val, ast.Constant) and isinstance(pat_val.value, int)):
                        continue
                    ev_id = pat_val.value
                    dc_cls: str | None = None
                    attr_name: str | None = None
                    for sub in ast.walk(stmt):
                        if (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == "deserialize"
                            and isinstance(sub.func.value, ast.Call)
                            and isinstance(sub.func.value.func, ast.Name)
                        ):
                            dc_cls = sub.func.value.func.id
                        if isinstance(sub, ast.Assign):
                            for target in sub.targets:
                                if (
                                    isinstance(target, ast.Attribute)
                                    and isinstance(target.value, ast.Name)
                                    and target.value.id == "self"
                                ):
                                    attr_name = target.attr
                    callback_bindings[ev_id] = (dc_cls, attr_name)

        elif isinstance(node, ast.FunctionDef) and node.name.startswith("get_"):
            returned_attr: str | None = None
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Return)
                    and isinstance(sub.value, ast.Attribute)
                    and isinstance(sub.value.value, ast.Name)
                    and sub.value.value.id == "self"
                ):
                    returned_attr = sub.value.attr
            if returned_attr is not None:
                getters[node.name] = returned_attr

    return {
        "path": path,
        "service_id": int(service_id_m.group(1)) if service_id_m else None,
        "major_version": int(major_ver_m.group(1)) if major_ver_m else None,
        "instance_id": instance_id,
        "udp_port": udp_port,
        "eventgroup_id": eg_id,
        "eventgroup_event_ids": eg_event_ids,
        "callback_event_ids": list(callback_bindings.keys()),
        "callback_bindings": callback_bindings,
        "methods": methods,
        "getters": getters,
    }


def _parse_router_module(slug: str) -> dict[str, Any]:
    path = REPO_ROOT / "api" / slug / "router.py"
    if not path.is_file():
        return {"exists": False, "prefix": None, "post_routes": [], "deserialization_classes": {}}
    src = path.read_text(encoding="utf-8")
    if not src.strip():
        return {"exists": True, "prefix": None, "post_routes": [], "deserialization_classes": {}}

    tree = ast.parse(src, filename=str(path))
    prefix: str | None = None
    post_routes: list[str] = []
    deserialization_classes: dict[str, str] = {}

    for node in tree.body:
        if isinstance(node, ast.Assign):
            if (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "APIRouter"
            ):
                for kw in node.value.keywords:
                    if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        prefix = kw.value.value
        elif isinstance(node, ast.AsyncFunctionDef):
            route_path: str | None = None
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and isinstance(dec.func.value, ast.Name)
                    and dec.func.value.id == "router"
                    and dec.func.attr == "post"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and isinstance(dec.args[0].value, str)
                ):
                    route_path = dec.args[0].value.lstrip("/")
            if route_path is not None:
                post_routes.append(route_path)
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Name)
                        and sub.func.id == "process_method_result"
                    ):
                        for kw in sub.keywords:
                            if kw.arg == "deserialization_class" and isinstance(kw.value, ast.Name):
                                deserialization_classes[route_path] = kw.value.id

    return {
        "exists": True,
        "prefix": prefix,
        "post_routes": post_routes,
        "deserialization_classes": deserialization_classes,
    }


def _parse_socketio_module(slug: str) -> dict[str, Any]:
    path = REPO_ROOT / "api" / slug / "socketio.py"
    src = path.read_text(encoding="utf-8")
    ns_m = re.search(r"namespace\s*=\s*['\"]([^'\"]+)['\"]", src)
    events = [
        e
        for e in re.findall(r"@sio\.on\(\s*['\"]([^'\"]+)['\"]", src)
        if e not in ("connect", "disconnect")
    ]
    return {
        "namespace": ns_m.group(1) if ns_m else None,
        "events": events,
    }


def _parse_dart_services_config() -> list[dict[str, Any]]:
    dart_path = REPO_ROOT / "desktop" / "lib" / "data" / "services_config.dart"
    src = dart_path.read_text(encoding="utf-8")
    body = src.split("=", 1)[1].strip().rstrip(";")
    body = re.sub(r",(\s*[\]}])", r"\1", body)
    return json.loads(body)


def _parse_api_app_ast() -> dict[str, Any]:
    app_path = REPO_ROOT / "api" / "app.py"
    src = app_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(app_path))

    included_routers: set[str] = set()
    registered_socketio: set[str] = set()
    run_wrappers: dict[str, str] = {}
    lifespan_tasks: dict[str, str] = {}
    lifespan_all_tasks: set[str] = set()

    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            if (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "app"
                and call.func.attr == "include_router"
                and call.args
                and isinstance(call.args[0], ast.Name)
            ):
                included_routers.add(call.args[0].id)
            elif isinstance(call.func, ast.Name) and call.func.id.startswith("register_"):
                if call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == "sio":
                    registered_socketio.add(call.func.id)
        elif isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan":
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    target_name = stmt.targets[0].id
                    # task_var = asyncio.create_task(run_<slug>(sd_instance))
                    if (
                        isinstance(stmt.value, ast.Call)
                        and isinstance(stmt.value.func, ast.Attribute)
                        and stmt.value.func.attr == "create_task"
                        and stmt.value.args
                        and isinstance(stmt.value.args[0], ast.Call)
                        and isinstance(stmt.value.args[0].func, ast.Name)
                    ):
                        lifespan_tasks[stmt.value.args[0].func.id] = target_name
                    # all_tasks = (engine_task, ...)
                    elif target_name == "all_tasks" and isinstance(stmt.value, (ast.Tuple, ast.List)):
                        for elt in stmt.value.elts:
                            if isinstance(elt, ast.Name):
                                lifespan_all_tasks.add(elt.id)
        elif isinstance(node, ast.AsyncFunctionDef) and node.name.startswith("run_"):
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Await)
                    and isinstance(sub.value, ast.Call)
                    and isinstance(sub.value.func, ast.Name)
                ):
                    run_wrappers[node.name] = sub.value.func.id

    return {
        "included_routers": included_routers,
        "registered_socketio": registered_socketio,
        "run_wrappers": run_wrappers,
        "lifespan_tasks": lifespan_tasks,
        "lifespan_all_tasks": lifespan_all_tasks,
    }


def _parse_struct_deserialize_slices(struct_name: str) -> list[tuple[str, int, int]]:
    structs_path = REPO_ROOT / "proxy" / "app" / "dataclasses" / "structs.py"
    tree = ast.parse(structs_path.read_text(encoding="utf-8"), filename=str(structs_path))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == struct_name:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "deserialize":
                    slices: list[tuple[str, int, int]] = []
                    for stmt in item.body:
                        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
                            continue
                        call = stmt.value
                        if not (
                            isinstance(call.func, ast.Attribute)
                            and call.func.attr == "deserialize"
                            and isinstance(call.func.value, ast.Attribute)
                            and isinstance(call.func.value.value, ast.Name)
                            and call.func.value.value.id == "self"
                        ):
                            continue
                        field_name = call.func.value.attr
                        if (
                            call.args
                            and isinstance(call.args[0], ast.Subscript)
                            and isinstance(call.args[0].slice, ast.Slice)
                            and isinstance(call.args[0].slice.lower, ast.Constant)
                            and isinstance(call.args[0].slice.upper, ast.Constant)
                        ):
                            slices.append(
                                (
                                    field_name,
                                    int(call.args[0].slice.lower.value),
                                    int(call.args[0].slice.upper.value),
                                )
                            )
                    return slices
    raise AssertionError(f"Could not find deserialize() on {struct_name} in structs.py")


# ---------------------------------------------------------------------------
# System definition presence & CI guard
# ---------------------------------------------------------------------------


def test_system_definition_has_17_services_and_8_structs():
    _require_system_definition(SYSTEM_DEF_DIR, SD_SERVICES, is_ci=IS_CI)
    assert len(SD_SERVICES) == 17
    assert len(SD_STRUCTS) == 8


def test_ci_mode_fails_loudly_when_system_definition_missing():
    with pytest.raises(AssertionError, match="CI=true forbids skipping"):
        _require_system_definition(None, {}, is_ci=True)


# ---------------------------------------------------------------------------
# Service IDs, versions, EventGroups, and local UDP port uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name) for name in sorted(SD_SERVICES)],
)
def test_service_id_version_and_eventgroup_id_match(
    service_name: str, sd_cfg: dict[str, Any]
):
    slug = service_name.lower()
    svc = _parse_service_module(slug)

    assert svc["service_id"] == sd_cfg["service_id"]
    assert svc["major_version"] == sd_cfg.get("major_version", 1)
    assert svc["instance_id"] == 1

    sd_event_ids = [ev["id"] for ev in sd_cfg.get("events", {}).values()]
    if sd_event_ids:
        assert svc["eventgroup_id"] == min(sd_event_ids)


def test_all_17_services_have_unique_local_udp_ports():
    _require_system_definition(SYSTEM_DEF_DIR, SD_SERVICES, is_ci=IS_CI)
    ports: dict[str, int] = {}
    for service_name in sorted(SD_SERVICES):
        slug = service_name.lower()
        svc = _parse_service_module(slug)
        port = svc["udp_port"]
        assert isinstance(port, int), f"{service_name} missing integer UDP endpoint port"
        assert 1024 <= port <= 65535, f"{service_name} has out-of-range UDP port {port}"
        ports[service_name] = port

    assert len(ports) == 17
    seen: dict[int, str] = {}
    duplicates: list[tuple[int, str, str]] = []
    for svc_name, port in ports.items():
        if port in seen:
            duplicates.append((port, seen[port], svc_name))
        else:
            seen[port] = svc_name
    assert duplicates == [], f"Duplicate local UDP ports across services: {duplicates}"


# ---------------------------------------------------------------------------
# Methods, Events, AST event_callback bindings & *_dataclass.py wire types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name, xfail_on=FCRADIO_METHODS_DRIFT) for name in sorted(SD_SERVICES)],
)
def test_service_methods_match_system_definition(
    service_name: str, sd_cfg: dict[str, Any]
):
    slug = service_name.lower()
    svc = _parse_service_module(slug)
    sd_methods = {m.lower(): cfg["id"] for m, cfg in sd_cfg.get("methods", {}).items()}
    assert svc["methods"] == sd_methods


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name, xfail_on=FCRADIO_EVENTS_DRIFT) for name in sorted(SD_SERVICES)],
)
def test_service_event_ids_match_system_definition(
    service_name: str, sd_cfg: dict[str, Any]
):
    slug = service_name.lower()
    svc = _parse_service_module(slug)
    sd_event_ids = sorted(ev["id"] for ev in sd_cfg.get("events", {}).values())
    assert sorted(svc["eventgroup_event_ids"]) == sd_event_ids
    assert sorted(svc["callback_event_ids"]) == sd_event_ids
    assert len(svc["getters"]) == len(sd_event_ids)


def test_fcradioservice_working_radiostatusevent_remains_intact():
    """Guard FcRadioService's working RadioStatusEvent (32769) against regressions masked by xfail."""
    _require_system_definition(SYSTEM_DEF_DIR, SD_SERVICES, is_ci=IS_CI)
    svc = _parse_service_module("fcradioservice")
    assert 32769 in svc["eventgroup_event_ids"]
    assert svc["callback_bindings"][32769] == ("RadioStatusEventOut", "radiostatusevent")
    assert svc["getters"]["get_radiostatusevent"] == "radiostatusevent"

    dc_mod = importlib.import_module("proxy.app.dataclasses.fcradioservice_dataclass")
    cls = getattr(dc_mod, "RadioStatusEventOut")
    assert issubclass(cls, SomeIpPayload)
    assert type(cls().data).__name__ == "RadioDataType"


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name) for name in sorted(SD_SERVICES)],
)
def test_event_callback_ast_bindings_and_wire_types_match_system_definition(
    service_name: str, sd_cfg: dict[str, Any]
):
    """AST-verify exact (event_id -> dataclass -> self.<attr> -> getter) and wire type for all 17 services."""
    slug = service_name.lower()
    svc = _parse_service_module(slug)
    dc_mod = importlib.import_module(f"proxy.app.dataclasses.{slug}_dataclass")

    sd_events_by_id = {
        ev_cfg["id"]: (ev_name, ev_cfg["data_structure"]["out"]["type"])
        for ev_name, ev_cfg in sd_cfg.get("events", {}).items()
    }

    assert svc["callback_bindings"], f"{service_name} has no event_callback match cases"

    for ev_id, (dc_cls_name, attr_name) in svc["callback_bindings"].items():
        assert ev_id in sd_events_by_id, f"{service_name} handles unknown event_id {ev_id}"
        sd_ev_name, sd_raw_type = sd_events_by_id[ev_id]
        expected_wire_type = _expected_someipy_type(sd_raw_type)

        assert dc_cls_name is not None, f"{service_name} case {ev_id} missing dataclass deserialize()"
        assert attr_name is not None, f"{service_name} case {ev_id} missing self.<attr> assignment"

        # Verify getter binding: def get_<attr>(self): return self.<attr>
        expected_getter = f"get_{attr_name}"
        assert expected_getter in svc["getters"], (
            f"{service_name} missing getter {expected_getter} for event {ev_id}"
        )
        assert svc["getters"][expected_getter] == attr_name

        # Verify dataclass exists and its wire type matches system_definition
        assert hasattr(dc_mod, dc_cls_name), (
            f"{service_name}_dataclass missing {dc_cls_name} referenced in event_callback"
        )
        dc_cls = getattr(dc_mod, dc_cls_name)
        assert issubclass(dc_cls, SomeIpPayload)
        actual_wire_type = type(dc_cls().data).__name__
        assert actual_wire_type == expected_wire_type, (
            f"{service_name} event {ev_id} ({sd_ev_name}): expected {expected_wire_type}, "
            f"got {actual_wire_type}"
        )

        # Verify exact event name -> dataclass class & attribute name match
        expected_ev_name = (
            _SERVOSERVICE_KNOWN_EVENT_ALIASES[ev_id]
            if service_name == "ServoService" and ev_id in _SERVOSERVICE_KNOWN_EVENT_ALIASES
            else sd_ev_name
        )
        assert dc_cls_name == f"{_pascal_cap(expected_ev_name)}Out", (
            f"{service_name} event {ev_id} bound to {dc_cls_name}, expected {_pascal_cap(expected_ev_name)}Out"
        )
        assert attr_name == expected_ev_name.lower(), (
            f"{service_name} event {ev_id} stored on self.{attr_name}, expected self.{expected_ev_name.lower()}"
        )


@pytest.mark.xfail(strict=True, reason=SERVOSERVICE_EVENT_NAME_DRIFT["ServoService"])
def test_servoservice_pressure_feed_event_names_match_system_definition():
    """Track ServoService's dropped 'Valve' suffix on events 32772 and 32773."""
    _require_system_definition(SYSTEM_DEF_DIR, SD_SERVICES, is_ci=IS_CI)
    svc = _parse_service_module("servoservice")
    sd_events = SD_SERVICES["ServoService"]["events"]
    for sd_ev_name, ev_cfg in sd_events.items():
        ev_id = ev_cfg["id"]
        dc_cls_name, attr_name = svc["callback_bindings"][ev_id]
        assert dc_cls_name == f"{_pascal_cap(sd_ev_name)}Out"
        assert attr_name == sd_ev_name.lower()


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name, xfail_on=FCRADIO_METHODS_DRIFT) for name in sorted(SD_SERVICES)],
)
def test_service_dataclass_method_wire_types_match_system_definition(
    service_name: str, sd_cfg: dict[str, Any]
):
    """Validate every service's *_dataclass.py method In/Out payload wire types against system_definition."""
    slug = service_name.lower()
    dc_mod = importlib.import_module(f"proxy.app.dataclasses.{slug}_dataclass")

    for method_name, method_cfg in sd_cfg.get("methods", {}).items():
        ds = method_cfg["data_structure"]
        for direction in ("in", "out"):
            if direction not in ds:
                continue
            cls_name = f"{_pascal_cap(method_name)}{direction.capitalize()}"
            assert hasattr(dc_mod, cls_name), f"{slug}_dataclass.py missing {cls_name}"
            cls = getattr(dc_mod, cls_name)
            assert issubclass(cls, SomeIpPayload)
            actual_wire = type(cls().data).__name__
            expected_wire = _expected_someipy_type(ds[direction]["type"])
            assert actual_wire == expected_wire, (
                f"{service_name}.{method_name} ({direction}): expected {expected_wire}, got {actual_wire}"
            )


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [
        _service_param(
            name,
            xfail_on={**FCRADIO_EVENTS_DRIFT, **SERVOSERVICE_EVENT_NAME_DRIFT},
        )
        for name in sorted(SD_SERVICES)
    ],
)
def test_service_dataclass_event_wire_types_match_system_definition(
    service_name: str, sd_cfg: dict[str, Any]
):
    """Validate every service's *_dataclass.py event Out payload wire types against system_definition."""
    slug = service_name.lower()
    dc_mod = importlib.import_module(f"proxy.app.dataclasses.{slug}_dataclass")

    for ev_name, ev_cfg in sd_cfg.get("events", {}).items():
        cls_name = f"{_pascal_cap(ev_name)}Out"
        assert hasattr(dc_mod, cls_name), f"{slug}_dataclass.py missing {cls_name}"
        cls = getattr(dc_mod, cls_name)
        assert issubclass(cls, SomeIpPayload)
        actual_wire = type(cls().data).__name__
        expected_wire = _expected_someipy_type(ev_cfg["data_structure"]["out"]["type"])
        assert actual_wire == expected_wire, (
            f"{service_name}.{ev_name}: expected {expected_wire}, got {actual_wire}"
        )


# ---------------------------------------------------------------------------
# API routers, Socket.IO, and AST-verified api/app.py lifespan wiring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name, xfail_on=FCRADIO_METHODS_DRIFT) for name in sorted(SD_SERVICES)],
)
def test_api_router_matches_service_methods_and_deserialization_classes(
    service_name: str, sd_cfg: dict[str, Any]
):
    slug = service_name.lower()
    router = _parse_router_module(slug)
    sd_methods = sd_cfg.get("methods", {})
    sd_method_routes = sorted(m.lower() for m in sd_methods)

    if sd_method_routes:
        assert router["exists"]
        assert router["prefix"] == f"/{slug}"
        assert sorted(router["post_routes"]) == sd_method_routes
        for method_name in sd_methods:
            route = method_name.lower()
            expected_out = f"{_pascal_cap(method_name)}Out"
            assert router["deserialization_classes"].get(route) == expected_out, (
                f"{slug}/router.py route /{route} should deserialize with {expected_out}"
            )
    else:
        assert router["post_routes"] == []


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name) for name in sorted(SD_SERVICES)],
)
def test_api_socketio_handlers_match_service_manager_getters(
    service_name: str, sd_cfg: dict[str, Any]
):
    slug = service_name.lower()
    svc = _parse_service_module(slug)
    sio = _parse_socketio_module(slug)

    assert sio["namespace"] == f"/{slug}"
    getter_event_names = sorted(g.removeprefix("get_") for g in svc["getters"])
    assert sorted(sio["events"]) == getter_event_names


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name) for name in sorted(SD_SERVICES)],
)
def test_api_app_ast_wires_all_17_services_in_lifespan_and_socketio(
    service_name: str, sd_cfg: dict[str, Any]
):
    """AST-verify every service (including FcRadioService) is wired in api/app.py lifespan and Socket.IO."""
    slug = service_name.lower()
    app_ast = _parse_api_app_ast()

    assert f"register_{slug}_socketio" in app_ast["registered_socketio"], (
        f"api/app.py missing register_{slug}_socketio(sio) call"
    )

    run_fn = f"run_{slug}"
    assert run_fn in app_ast["run_wrappers"], f"api/app.py missing async def {run_fn}(sd)"
    assert app_ast["run_wrappers"][run_fn] == f"initialize_{slug}", (
        f"api/app.py {run_fn} does not await initialize_{slug}(sd)"
    )

    assert run_fn in app_ast["lifespan_tasks"], (
        f"api/app.py lifespan() missing asyncio.create_task({run_fn}(sd_instance))"
    )
    task_var = app_ast["lifespan_tasks"][run_fn]
    assert task_var in app_ast["lifespan_all_tasks"], (
        f"api/app.py lifespan() task {task_var} is not included in all_tasks shutdown tuple"
    )


@pytest.mark.parametrize(
    ("service_name", "sd_cfg"),
    [_service_param(name, xfail_on=FCRADIO_METHODS_DRIFT) for name in sorted(SD_SERVICES)],
)
def test_api_app_ast_includes_routers_for_rpc_services(
    service_name: str, sd_cfg: dict[str, Any]
):
    slug = service_name.lower()
    app_ast = _parse_api_app_ast()
    if sd_cfg.get("methods"):
        assert f"{slug}_router" in app_ast["included_routers"], (
            f"api/app.py missing app.include_router({slug}_router)"
        )


# ---------------------------------------------------------------------------
# Nginx template & Flutter services_config.dart
# ---------------------------------------------------------------------------


def test_nginx_template_proxies_all_17_services_save_and_socketio():
    _require_system_definition(SYSTEM_DEF_DIR, SD_SERVICES, is_ci=IS_CI)
    nginx_path = REPO_ROOT / "desktop" / "nginx" / "nginx.conf.template"
    nginx_src = nginx_path.read_text(encoding="utf-8")
    api_regex = parse_nginx_api_regex(nginx_path)

    for service_name in SD_SERVICES:
        slug = service_name.lower()
        assert api_regex.match(f"/{slug}"), f"nginx missing prefix /{slug}"
        assert api_regex.match(f"/{slug}/test"), f"nginx missing subpath /{slug}/test"

    assert api_regex.match("/save")
    assert api_regex.match("/save/status")
    assert "location /socket.io/" in nginx_src
    assert not api_regex.match("/config.json")
    assert not api_regex.match("/index.html")


def test_flutter_services_config_matches_system_definition_and_backend():
    _require_system_definition(SYSTEM_DEF_DIR, SD_SERVICES, is_ci=IS_CI)
    dart_services = _parse_dart_services_config()
    assert len(dart_services) == 8

    for entry in dart_services:
        sname = entry["serviceName"]
        slug = sname.lower()
        assert sname in SD_SERVICES, f"Unknown service in services_config.dart: {sname}"
        sd_cfg = SD_SERVICES[sname]

        # Wire service ID matches system_definition
        assert entry["serviceId"] == sd_cfg["service_id"]

        # Methods match system_definition (name, id, in_type) and backend router
        sd_methods = sd_cfg.get("methods", {})
        dart_methods = entry.get("methods", [])
        assert {m["name"] for m in dart_methods} == set(sd_methods.keys())
        for m in dart_methods:
            sd_m = sd_methods[m["name"]]
            assert m["id"] == sd_m["id"]
            assert m["in_type"] == sd_m["data_structure"]["in"]["type"]

        router = _parse_router_module(slug)
        assert sorted(m["name"].lower() for m in dart_methods) == sorted(
            router["post_routes"]
        )

        # Event wire IDs match system_definition
        sd_event_ids = sorted(ev["id"] for ev in sd_cfg.get("events", {}).values())
        dart_events = entry.get("events", [])
        assert sorted(ev["id"] for ev in dart_events) == sd_event_ids

        # Event names match backend Socket.IO handlers and service getters
        sio = _parse_socketio_module(slug)
        svc = _parse_service_module(slug)
        dart_event_names = sorted(ev["name"].lower() for ev in dart_events)
        assert dart_event_names == sorted(sio["events"])
        assert dart_event_names == sorted(g.removeprefix("get_") for g in svc["getters"])


# ---------------------------------------------------------------------------
# Struct field order, deserialize() byte-slice offsets & wire types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("struct_name", "sd_fields"),
    [_struct_param(name) for name in sorted(SD_STRUCTS)],
)
def test_structs_field_order_and_deserialize_slice_offsets(
    struct_name: str, sd_fields: dict[str, str]
):
    """Verify all 8 structs (including SysStatType) match exact field order and contiguous byte slices."""
    assert hasattr(structs_mod, struct_name), f"Missing struct {struct_name} in structs.py"
    struct_cls = getattr(structs_mod, struct_name)
    inst = struct_cls()

    actual_field_names = list(inst.__dataclass_fields__.keys())
    expected_field_names = list(sd_fields.keys())
    assert actual_field_names == expected_field_names, (
        f"{struct_name} field order mismatch: {actual_field_names} != {expected_field_names}"
    )

    slices = _parse_struct_deserialize_slices(struct_name)
    assert [name for name, _, _ in slices] == actual_field_names, (
        f"{struct_name}.deserialize() field order mismatch: {slices}"
    )

    offset = 0
    for field_name, start, end in slices:
        field_type_name = type(getattr(inst, field_name)).__name__
        expected_size = SOMEIPY_TYPE_SIZES[field_type_name]
        assert start == offset, (
            f"{struct_name}.{field_name} slice start {start} != expected {offset}"
        )
        assert end == offset + expected_size, (
            f"{struct_name}.{field_name} slice end {end} != expected {offset + expected_size}"
        )
        offset = end


@pytest.mark.parametrize(
    ("struct_name", "sd_fields"),
    [_struct_param(name, xfail_on=SYSSTAT_TYPE_DRIFT) for name in sorted(SD_STRUCTS)],
)
def test_structs_wire_types_and_order_match_system_definition(
    struct_name: str, sd_fields: dict[str, str]
):
    assert hasattr(structs_mod, struct_name), f"Missing struct {struct_name} in structs.py"
    struct_cls = getattr(structs_mod, struct_name)
    inst = struct_cls()

    actual_fields = [
        (field_name, type(getattr(inst, field_name)).__name__)
        for field_name in inst.__dataclass_fields__
    ]
    expected_fields = [
        (field_name, SD_TYPE_TO_SOMEIPY[raw_type.rsplit(".", 1)[-1]])
        for field_name, raw_type in sd_fields.items()
    ]
    assert actual_fields == expected_fields
