from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import DefinitionError, Definitions, load_definitions

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBMODULE_SOMEIP = REPO_ROOT / "system_definition" / "someip"
SUBMODULE_DEFECTS = ["someip.MainService.NewHBStatus"]
SERVICE_ID = 600


def make_method(method_id: int, in_type: str = "void", out_type: str = "void") -> dict[str, Any]:
    return {"id": method_id, "data_structure": {"in": {"type": in_type}, "out": {"type": out_type}}}


def make_event(event_id: int, type_name: str | None = "uint8") -> dict[str, Any]:
    if type_name is None:
        return {"id": event_id}
    return {"id": event_id, "data_structure": {"out": {"type": type_name}}}


def make_service(
    service_id: int = SERVICE_ID, methods: dict[str, Any] | None = None, events: dict[str, Any] | None = None, **extra: Any
) -> dict[str, Any]:
    return {"service_id": service_id, "methods": methods or {}, "events": events or {}, **extra}


def make_file(services: dict[str, Any] | None = None, structs: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {"package": "srp.apps", "someip": services or {}, "data_structure": structs or {}, **extra}


def make_definitions(tmp_path: Path, files: dict[str, dict[str, Any]]) -> Path:
    root = tmp_path / "someip"
    for name, document in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document), encoding="utf-8")
    return root


def make_summary(definitions: Definitions) -> dict[str, Any]:
    return {
        "services": [service.name for service in definitions.services],
        "structs": sorted(definitions.structs),
        "event_types": {f"{service.name}.{event.name}": event.type for service in definitions.services for event in service.events},
    }


def test_should_load_every_service_with_structs_resolved_when_reading_the_submodule():
    # given
    expected = (
        17,
        [
            "BME280DataStructure",
            "FcSysStatType",
            "GPSDataStructure",
            "GPSRMCDataStructure",
            "GPSVTGDataStructure",
            "IMUDataStructure",
            "RadioDataType",
            "SysStatType",
        ],
        "SysStatType",
        "FcSysStatType",
        "RadioDataType",
    )

    # when
    definitions = load_definitions(SUBMODULE_SOMEIP, SUBMODULE_DEFECTS)

    # then
    summary = make_summary(definitions)
    assert (
        len(summary["services"]),
        summary["structs"],
        summary["event_types"]["SysStatService.NewSystemUsage"],
        summary["event_types"]["FcSysStatService.NewSystemUsage"],
        summary["event_types"]["FcRadioService.RadioStatusEvent"],
    ) == expected


def test_should_keep_one_struct_when_two_files_define_it_identically(tmp_path: Path):
    # given
    point = {"x": "float32", "y": "float32"}
    root = make_definitions(
        tmp_path,
        {
            "a/types.json": make_file(structs={"Point": point}),
            "b/types.json": make_file(structs={"Point": point}),
            "service.json": make_file({"Map": make_service(events={"newPoint": make_event(0x8001, "srp.apps.Point")})}),
        },
    )
    expected = {"Point": (("x", "float32"), ("y", "float32"))}

    # when
    definitions = load_definitions(root)

    # then
    assert definitions.structs == expected


def test_should_ignore_a_key_when_known_definition_defects_lists_its_path(tmp_path: Path):
    # given
    root = make_definitions(tmp_path, {"a.json": make_file({"Main": make_service(NewHBStatus={"id": 0x8002})})})
    expected = frozenset({"someip.Main.NewHBStatus"})

    # when
    definitions = load_definitions(root, ["someip.Main.NewHBStatus"])

    # then
    assert definitions.defects == expected


def test_should_allow_the_same_member_slug_when_the_services_differ(tmp_path: Path):
    # given
    root = make_definitions(
        tmp_path,
        {
            "a.json": make_file({"Logger": make_service(600, methods={"Start": make_method(1)})}),
            "b.json": make_file({"FcLogger": make_service(601, methods={"Start": make_method(1)})}),
        },
    )
    expected = [("Logger", ["Start"]), ("FcLogger", ["Start"])]

    # when
    definitions = load_definitions(root)

    # then
    assert [(service.name, [method.name for method in service.methods]) for service in definitions.services] == expected


@pytest.mark.parametrize(
    ("files", "known_defects", "expected"),
    [
        pytest.param(
            {
                "a.json": make_file(structs={"Point": {"x": "float32"}}),
                "b.json": make_file(structs={"Point": {"x": "int16"}}),
            },
            [],
            "someip/b.json: data_structure.Point differs from the definition in someip/a.json",
            id="conflicting-struct",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(extra=1)})},
            [],
            "someip/a.json: unknown key someip.S.extra (allowed: events, major_version, methods, minor_version, service_id)",
            id="unknown-key",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service()})},
            ["someip.S.Gone"],
            "known_definition_defects lists someip.S.Gone, but the definition no longer has it",
            id="stale-defect",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"M": make_method(0x8000)})})},
            [],
            "someip/a.json: someip.S.methods.M.id must be an integer from 0 to 32767, got 32768",
            id="method-id-in-event-range",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(events={"E": make_event(0x7FFF)})})},
            [],
            "someip/a.json: someip.S.events.E.id must be an integer from 32768 to 65534, got 32767",
            id="event-id-in-method-range",
        ),
        pytest.param(
            {"a.json": make_file({"A": make_service(600)}), "b.json": make_file({"B": make_service(600)})},
            [],
            "someip.B and someip.A share the service_id 600",
            id="duplicate-service-id",
        ),
        pytest.param(
            {"a.json": make_file({"Wind": make_service(600), "WIND": make_service(601)})},
            [],
            "someip.WIND and someip.Wind share the lowercase name 'wind'",
            id="duplicate-service-slug",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"Go": make_method(1)}, events={"go": make_event(0x8001)})})},
            [],
            "someip.S.events.go and someip.S.methods.Go share the lowercase name 'go'",
            id="duplicate-member-slug",
        ),
        pytest.param(
            {"a.json": make_file({"Save": make_service()})},
            [],
            "someip.Save: the path /save is reserved by srp-app",
            id="reserved-slug",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"set-mode": make_method(1)})})},
            [],
            "someip.S.methods.set-mode: name must match [A-Za-z][A-Za-z0-9_]*",
            id="bad-name",
        ),
        pytest.param(
            {"a.json": make_file(structs={"Outer": {"inner": "Inner"}, "Inner": {"x": "uint8"}})},
            [],
            "data_structure.Outer.inner: type 'Inner' is not a primitive",
            id="nested-struct",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"M": make_method(1, in_type="Nope")})})},
            [],
            "someip.S.methods.M.data_structure.in: unknown type 'Nope'",
            id="unknown-type",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(events={"E": make_event(0x8001, None)})})},
            [],
            "someip.S.events.E.data_structure.out: unknown or void type 'void'",
            id="void-event",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service()}, endian="big")},
            [],
            "someip/a.json: endian 'big' is not supported (only 'little')",
            id="big-endian",
        ),
    ],
)
def test_should_name_the_file_or_path_when_the_definition_breaks_a_rule(
    tmp_path: Path, files: dict[str, dict[str, Any]], known_defects: list[str], expected: str
):
    # given
    root = make_definitions(tmp_path, files)
    expected_message = expected.format(root=tmp_path)

    # when
    with pytest.raises(DefinitionError) as error:
        load_definitions(root, known_defects)

    # then
    assert str(error.value) == expected_message
