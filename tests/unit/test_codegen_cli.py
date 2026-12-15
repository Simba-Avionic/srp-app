from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from codegen.__main__ import EXIT_INVALID, EXIT_OK, EXIT_STALE, main
from codegen.model import DART_RELATIVE_PATH, MANIFEST_RELATIVE_PATH, load_manifest
from tests.manifest_helpers import NESTING_DEEPER_THAN_PYTHON_RECURSES, SUBMODULE_SOMEIP

pytestmark = pytest.mark.unit

WIND_SERVICE = {
    "package": "srp.apps",
    "data_structure": {"WindData": {"speed": "float32", "direction": "uint16"}},
    "someip": {
        "WindService": {
            "service_id": 600,
            "methods": {"SetFan": {"id": 1, "data_structure": {"in": {"type": "uint8"}, "out": {"type": "bool"}}}},
            "events": {"newWindEvent": {"id": 0x8001, "data_structure": {"out": {"type": "srp.apps.WindData"}}}},
        }
    },
}
GIT_IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.com")


def make_definitions_copy(tmp_path: Path) -> Path:
    root = tmp_path / "someip"
    shutil.copytree(SUBMODULE_SOMEIP, root)
    return root


def make_generated_output(tmp_path: Path, definitions: Path) -> Path:
    out = tmp_path / "out"
    main(["--definitions", str(definitions), "--out", str(out)])
    return out


def make_wind_definition(parent: Path) -> Path:
    repository = parent / "system_definition"
    (repository / "someip").mkdir(parents=True)
    (repository / "someip" / "wind.json").write_text(json.dumps(WIND_SERVICE), encoding="utf-8")
    return repository


def make_commit(repository: Path) -> str:
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
    subprocess.run(["git", *GIT_IDENTITY, "-C", str(repository), "commit", "-q", "-m", "wind"], check=True)
    return subprocess.run(["git", "-C", str(repository), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


def make_clean_checkout_under_a_path_with_a_space(tmp_path: Path) -> tuple[Path, str]:
    repository = make_wind_definition(tmp_path / "with space")
    return repository / "someip", make_commit(repository)


def make_checkout_with_an_untracked_file(tmp_path: Path) -> tuple[Path, str]:
    repository = make_wind_definition(tmp_path)
    head = make_commit(repository)
    (repository / "someip" / "notes.json").write_text('{"package": "srp.apps"}', encoding="utf-8")
    return repository / "someip", f"{head}-dirty"


def make_copy_inside_another_repository(tmp_path: Path) -> tuple[Path, str]:
    outer = tmp_path / "outer"
    repository = make_wind_definition(outer)
    make_commit(outer)
    return repository / "someip", "unversioned"


def make_empty_overlay(tmp_path: Path) -> Path:
    overlay = tmp_path / "srp_app.json"
    overlay.write_text("{}", encoding="utf-8")
    return overlay


def test_should_exit_ok_when_the_outputs_were_just_generated(tmp_path: Path):
    # given
    definitions = make_definitions_copy(tmp_path)
    out = make_generated_output(tmp_path, definitions)
    expected = EXIT_OK

    # when
    code = main(["--check", "--definitions", str(definitions), "--out", str(out)])

    # then
    assert code == expected


def test_should_exit_stale_and_print_a_diff_when_an_output_was_edited(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # given
    definitions = make_definitions_copy(tmp_path)
    out = make_generated_output(tmp_path, definitions)
    manifest_path = out / MANIFEST_RELATIVE_PATH
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace('"client_port": 10319,', '"client_port": 1,'), encoding="utf-8"
    )
    capsys.readouterr()
    expected = (EXIT_STALE, True)

    # when
    code = main(["--check", "--definitions", str(definitions), "--out", str(out)])

    # then
    assert (code, '-      "client_port": 1,\n' in capsys.readouterr().out) == expected


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda data: data.replace(b"\n", b"\r\n"), id="crlf-line-endings"),
        pytest.param(lambda data: data + b"\xff", id="not-utf8"),
    ],
)
def test_should_exit_stale_when_an_output_differs_only_in_its_bytes(tmp_path: Path, edit: Callable[[bytes], bytes]):
    # given
    definitions = make_definitions_copy(tmp_path)
    out = make_generated_output(tmp_path, definitions)
    manifest_path = out / MANIFEST_RELATIVE_PATH
    manifest_path.write_bytes(edit(manifest_path.read_bytes()))
    expected = EXIT_STALE

    # when
    code = main(["--check", "--definitions", str(definitions), "--out", str(out)])

    # then
    assert code == expected


@pytest.mark.parametrize(
    "overlay_text",
    [
        pytest.param('{"colour": "red"}', id="unknown-key"),
        pytest.param(
            '{"known_definition_defects": ["someip.MainService.NewHBStatus"], '
            '"services": {"EnvApp": {"events": {"newTempEvent_1": {"unit": "\\ud800"}}}}}',
            id="lone-surrogate",
        ),
        pytest.param("[" * NESTING_DEEPER_THAN_PYTHON_RECURSES + "]" * NESTING_DEEPER_THAN_PYTHON_RECURSES, id="deep-nesting"),
    ],
)
def test_should_exit_invalid_and_write_nothing_when_the_overlay_is_unusable(tmp_path: Path, overlay_text: str):
    # given
    definitions = make_definitions_copy(tmp_path)
    overlay = tmp_path / "srp_app.json"
    overlay.write_text(overlay_text, encoding="utf-8")
    out = tmp_path / "out"
    expected = (EXIT_INVALID, False)

    # when
    code = main(["--definitions", str(definitions), "--overlay", str(overlay), "--out", str(out)])

    # then
    assert (code, out.exists()) == expected


def test_should_generate_the_new_service_when_only_the_definition_changes(tmp_path: Path):
    # given
    definitions = make_definitions_copy(tmp_path)
    (definitions / "wind_service").mkdir()
    (definitions / "wind_service" / "service.json").write_text(json.dumps(WIND_SERVICE), encoding="utf-8")
    out = tmp_path / "out"
    expected = {
        "manifest": (600, "windservice", ["setfan"], [("newwindevent", "WindData")], (("speed", "float32"), ("direction", "uint16"))),
        "dart": True,
    }

    # when
    main(["--definitions", str(definitions), "--out", str(out)])
    manifest = load_manifest(out / MANIFEST_RELATIVE_PATH)
    wind = next(service for service in manifest.services if service.name == "WindService")
    dart = (out / DART_RELATIVE_PATH).read_text(encoding="utf-8")
    generated = {
        "manifest": (
            wind.id,
            wind.slug,
            [method.slug for method in wind.methods],
            [(event.slug, event.type) for event in wind.events],
            manifest.structs["WindData"],
        ),
        "dart": 'name: "WindService",\n    slug: "windservice",\n    id: 600,' in dart and 'fields: ["speed", "direction"]' in dart,
    }

    # then
    assert generated == expected


@pytest.mark.parametrize(
    "make_checkout",
    [
        pytest.param(make_clean_checkout_under_a_path_with_a_space, id="clean-path-with-space"),
        pytest.param(make_checkout_with_an_untracked_file, id="dirty"),
        pytest.param(make_copy_inside_another_repository, id="copy-inside-another-repository"),
    ],
)
def test_should_record_the_commit_of_the_definition_checkout_when_generating(
    tmp_path: Path, make_checkout: Callable[[Path], tuple[Path, str]]
):
    # given
    someip, expected = make_checkout(tmp_path)
    overlay = make_empty_overlay(tmp_path)
    out = tmp_path / "out"

    # when
    main(["--definitions", str(someip), "--overlay", str(overlay), "--out", str(out)])
    commit = load_manifest(out / MANIFEST_RELATIVE_PATH).system_definition_commit

    # then
    assert commit == expected


def test_should_record_an_unversioned_commit_when_git_is_not_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # given
    repository = make_wind_definition(tmp_path)
    make_commit(repository)
    overlay = make_empty_overlay(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "no-binaries"))
    out = tmp_path / "out"
    expected = (EXIT_OK, "unversioned")

    # when
    code = main(["--definitions", str(repository / "someip"), "--overlay", str(overlay), "--out", str(out)])
    commit = load_manifest(out / MANIFEST_RELATIVE_PATH).system_definition_commit

    # then
    assert (code, commit) == expected
