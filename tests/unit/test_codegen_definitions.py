from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codegen.definitions import MAX_JSON_DEPTH, DefinitionError, load_definitions, parse_json
from tests.manifest_helpers import NESTING_DEEPER_THAN_PYTHON_RECURSES

pytestmark = pytest.mark.unit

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


def make_definitions(tmp_path: Path, files: dict[str, dict[str, Any] | str]) -> Path:
    root = tmp_path / "someip"
    for name, document in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    return root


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
    expected = ["Main"]

    # when
    definitions = load_definitions(root, ["someip.Main.NewHBStatus"])

    # then
    assert [service.name for service in definitions.services] == expected


def test_should_order_methods_and_events_by_id_when_the_file_lists_them_otherwise(tmp_path: Path):
    # given
    service = make_service(
        methods={"Late": make_method(7), "Early": make_method(2)},
        events={"newLate": make_event(0x8009), "newEarly": make_event(0x8003)},
    )
    root = make_definitions(tmp_path, {"a.json": make_file({"S": service})})
    expected = (["Early", "Late"], ["newEarly", "newLate"])

    # when
    loaded = load_definitions(root).services[0]

    # then
    assert ([method.name for method in loaded.methods], [event.name for event in loaded.events]) == expected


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
            "someip/b.json: someip.B and someip/a.json: someip.A share the service_id 600",
            id="duplicate-service-id",
        ),
        pytest.param(
            {"a.json": make_file({"Wind": make_service(600), "WIND": make_service(601)})},
            [],
            "someip/a.json: someip.WIND and someip/a.json: someip.Wind share the lowercase name 'wind'",
            id="duplicate-service-slug",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"Go": make_method(1)}, events={"go": make_event(0x8001)})})},
            [],
            "someip/a.json: someip.S.events.go and someip.S.methods.Go share the lowercase name 'go'",
            id="duplicate-member-slug",
        ),
        pytest.param(
            {"a.json": make_file({"Save": make_service()})},
            [],
            "someip/a.json: someip.Save: the path /save is reserved by srp-app",
            id="reserved-slug",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"set-mode": make_method(1)})})},
            [],
            "someip/a.json: someip.S.methods.set-mode: name must match [A-Za-z][A-Za-z0-9_]*",
            id="bad-name",
        ),
        pytest.param(
            {"a.json": make_file(structs={"Outer": {"inner": "Inner"}, "Inner": {"x": "uint8"}})},
            [],
            "someip/a.json: data_structure.Outer.inner: type 'Inner' is not a primitive",
            id="nested-struct",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"M": make_method(1, in_type="Nope")})})},
            [],
            "someip/a.json: someip.S.methods.M.data_structure.in: unknown type 'Nope'",
            id="unknown-type",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(events={"E": make_event(0x8001, None)})})},
            [],
            "someip/a.json: someip.S.events.E.data_structure.out: unknown or void type 'void'",
            id="void-event",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service()}, endian="big")},
            [],
            "someip/a.json: endian 'big' is not supported (only 'little')",
            id="big-endian",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"A": make_method(1), "B": make_method(1)})})},
            [],
            "someip/a.json: someip.S.methods.B and someip.S.methods.A share the method id 1",
            id="duplicate-method-id",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(events={"a": make_event(0x8001), "b": make_event(0x8001)})})},
            [],
            "someip/a.json: someip.S.events.b and someip.S.events.a share the event id 32769",
            id="duplicate-event-id",
        ),
        pytest.param(
            {"a.json": make_file(structs={"Empty": {}})},
            [],
            "someip/a.json: data_structure.Empty has no fields",
            id="empty-struct",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(0)})},
            [],
            "someip/a.json: someip.S.service_id must be an integer from 1 to 65534, got 0",
            id="service-id-zero",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(0xFFFF)})},
            [],
            "someip/a.json: someip.S.service_id must be an integer from 1 to 65534, got 65535",
            id="service-id-reserved",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"M": make_method(True)})})},
            [],
            "someip/a.json: someip.S.methods.M.id must be an integer from 0 to 32767, got True",
            id="bool-id",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(600)}), "b.json": make_file({"S": make_service(601)})},
            [],
            "someip/b.json: someip.S is already defined in someip/a.json",
            id="service-in-two-files",
        ),
        pytest.param(
            {"a.json": make_file({"Admin": make_service()})},
            [],
            "someip/a.json: someip.Admin: the path /admin is reserved by srp-app",
            id="reserved-admin-slug",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(events={"Connect": make_event(0x8001)})})},
            [],
            "someip/a.json: someip.S.events.Connect: the Socket.IO event 'connect' is reserved",
            id="reserved-event-slug",
        ),
        pytest.param(
            {
                "a.json": make_file(
                    {
                        "a_b": make_service(600, events={"e": make_event(0x8001)}),
                        "a": make_service(601, events={"b_e": make_event(0x8001)}),
                    }
                )
            },
            [],
            "someip/a.json: someip.a.events.b_e and someip/a.json: someip.a_b.events.e share the CSV column 'a_b_e'",
            id="csv-column-collision",
        ),
        pytest.param(
            {"a.json": '{"someip": {"S": {"service_id": 600, "methods": {"M": {"id": 1}, "M": {"id": 2}}}}}'},
            [],
            "someip/a.json: cannot read: duplicate key 'M'",
            id="duplicate-json-key",
        ),
        pytest.param(
            {"a.json": '{"someip": {"S": {"service_id": NaN}}}'},
            [],
            "someip/a.json: cannot read: NaN is not a number",
            id="nan",
        ),
        pytest.param(
            {"a.json": '{"someip": {"S": {"service_id": 1e400}}}'},
            [],
            "someip/a.json: cannot read: 1e400 is not a finite number",
            id="infinite-number",
        ),
        pytest.param(
            {"a.json": "[" * NESTING_DEEPER_THAN_PYTHON_RECURSES + "]" * NESTING_DEEPER_THAN_PYTHON_RECURSES},
            [],
            "someip/a.json: cannot read: the JSON nests too deeply",
            id="deep-nesting",
        ),
        pytest.param(
            {"a.json": make_file(structs={"uint8": {"x": "float32"}})},
            [],
            "someip/a.json: data_structure.uint8: name must match [A-Za-z][A-Za-z0-9_]* and not be a primitive or void",
            id="struct-named-like-a-primitive",
        ),
        pytest.param(
            {"a.json": make_file(structs={"void": {"x": "uint8"}})},
            [],
            "someip/a.json: data_structure.void: name must match [A-Za-z][A-Za-z0-9_]* and not be a primitive or void",
            id="struct-named-void",
        ),
        pytest.param(
            {"a.json": make_file(structs={"a b": {"x": "uint8"}})},
            [],
            "someip/a.json: data_structure.a b: name must match [A-Za-z][A-Za-z0-9_]* and not be a primitive or void",
            id="bad-struct-name",
        ),
        pytest.param(
            {"a.json": make_file(structs={"Point": {"x$": "uint8"}})},
            [],
            "someip/a.json: data_structure.Point.x$: name must match [A-Za-z][A-Za-z0-9_]*",
            id="bad-field-name",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(methods={"M": {**make_method(1), "desc": ["not", "text"]}})})},
            [],
            "someip/a.json: someip.S.methods.M.desc must be a string, got ['not', 'text']",
            id="desc-not-text",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(major_version=256)})},
            [],
            "someip/a.json: someip.S.major_version must be an integer from 0 to 255, got 256",
            id="major-version-too-large",
        ),
        pytest.param(
            {"a.json": make_file({"S": make_service(minor_version=-1)})},
            [],
            "someip/a.json: someip.S.minor_version must be an integer from 0 to 4294967295, got -1",
            id="negative-minor-version",
        ),
    ],
)
def test_should_name_the_file_or_path_when_the_definition_breaks_a_rule(
    tmp_path: Path, files: dict[str, dict[str, Any] | str], known_defects: list[str], expected: str
):
    # given
    root = make_definitions(tmp_path, files)

    # when
    with pytest.raises(DefinitionError) as error:
        load_definitions(root, known_defects)

    # then
    assert str(error.value) == expected


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1), id="just-over-limit"),
        pytest.param("[" * 50_000 + "]" * 50_000, id="50k-nested-lists"),
        pytest.param('{"a":' * 40_000 + "1" + "}" * 40_000, id="40k-nested-objects"),
    ],
)
def test_should_reject_json_when_nesting_exceeds_the_depth_limit(raw: str):
    # given
    expected = "the JSON nests too deeply"

    # when
    with pytest.raises(ValueError) as error:
        parse_json(raw)

    # then
    assert str(error.value) == expected


def test_should_ignore_brackets_inside_strings_when_checking_json_depth():
    # given
    payload = "[" * (MAX_JSON_DEPTH + 20) + '"' + "{" * (MAX_JSON_DEPTH + 20)
    raw = json.dumps({"msg": payload})
    expected = {"msg": payload}

    # when
    parsed = parse_json(raw)

    # then
    assert parsed == expected


@pytest.mark.timeout(1)
def test_should_fail_fast_when_a_long_string_is_never_closed():
    # given
    raw = '"\\' * 16_000
    expected = "Unterminated string starting at: line 1 column 1 (char 0)"

    # when
    with pytest.raises(ValueError) as error:
        parse_json(raw)

    # then
    assert str(error.value) == expected


def test_should_spell_an_array_field_as_element_and_length_when_a_struct_has_one(tmp_path: Path):
    # given
    structs = {"EepromConfigEntry": {"key": "uint16", "value": ["uint8", 768], "gains": ["srp.apps.float32", 2]}}
    root = make_definitions(tmp_path, {"a.json": make_file(structs=structs)})
    expected = {"EepromConfigEntry": (("key", "uint16"), ("value", "uint8[768]"), ("gains", "float32[2]"))}

    # when
    definitions = load_definitions(root)

    # then
    assert definitions.structs == expected


@pytest.mark.parametrize(
    ("field_type", "expected"),
    [
        pytest.param(["Point", 2], "data_structure.S.f[0]: array element type 'Point' is not a primitive", id="array-of-struct"),
        pytest.param([["uint8", 2], 2], "data_structure.S.f[0] must be a non-empty string, got ['uint8', 2]", id="array-of-array"),
        pytest.param(["uint8", 0], "data_structure.S.f[1] must be an integer from 1 to 65535, got 0", id="zero-length"),
        pytest.param(["uint8", -1], "data_structure.S.f[1] must be an integer from 1 to 65535, got -1", id="negative-length"),
        pytest.param(["uint8", 65536], "data_structure.S.f[1] must be an integer from 1 to 65535, got 65536", id="length-too-large"),
        pytest.param(["uint8", 2.0], "data_structure.S.f[1] must be an integer from 1 to 65535, got 2.0", id="float-length"),
        pytest.param(["uint8", "2"], "data_structure.S.f[1] must be an integer from 1 to 65535, got '2'", id="text-length"),
        pytest.param(["uint8", True], "data_structure.S.f[1] must be an integer from 1 to 65535, got True", id="bool-length"),
        pytest.param(["uint8", 2, 2], "data_structure.S.f must be [element type, length], got ['uint8', 2, 2]", id="too-many-items"),
        pytest.param(["uint8"], "data_structure.S.f must be [element type, length], got ['uint8']", id="no-length"),
    ],
)
def test_should_name_the_file_and_path_when_an_array_field_is_malformed(tmp_path: Path, field_type: Any, expected: str):
    # given
    structs = {"Point": {"x": "float32"}, "S": {"f": field_type}}
    root = make_definitions(tmp_path, {"a.json": make_file(structs=structs)})
    expected_message = f"someip/a.json: {expected}"

    # when
    with pytest.raises(DefinitionError) as error:
        load_definitions(root)

    # then
    assert str(error.value) == expected_message
