from __future__ import annotations

import argparse
import difflib
import logging
import subprocess
import sys
from pathlib import Path

from codegen.definitions import InputError, load_definitions
from codegen.emit import render_dart
from codegen.model import MANIFEST_RELATIVE_PATH, REPO_ROOT, ManifestError, build_manifest, dump_manifest
from codegen.overlay import load_overlay

_LOG = logging.getLogger("codegen")
DEFAULT_DEFINITIONS = REPO_ROOT / "system_definition" / "someip"
DEFAULT_OVERLAY = REPO_ROOT / "srp_app.json"
DART_PATH = Path("desktop/lib/generated/system.g.dart")
UNVERSIONED = "unversioned"
DIRTY_SUFFIX = "-dirty"
OUTPUT_ENCODING = "utf-8"
EXIT_OK = 0
EXIT_STALE = 1
EXIT_INVALID = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m codegen", description="Generate srp-app from the system definition.")
    parser.add_argument("--definitions", type=Path, default=DEFAULT_DEFINITIONS, help="the someip/ folder of system_definition")
    parser.add_argument("--overlay", type=Path, default=DEFAULT_OVERLAY, help="srp_app.json")
    parser.add_argument("--out", type=Path, default=REPO_ROOT, help="repository root to write into")
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 if any output is out of date")
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(levelname)s %(message)s", level=logging.INFO)
    try:
        outputs = generate(args.definitions, args.overlay, args.out)
        return _check(outputs) if args.check else _write(outputs)
    except (InputError, ManifestError, OSError) as error:
        _LOG.error("%s", error)
        return EXIT_INVALID


def generate(definitions_root: Path, overlay_path: Path, out: Path) -> dict[Path, bytes]:
    overlay = load_overlay(overlay_path)
    definitions = load_definitions(definitions_root, overlay.known_definition_defects)
    manifest = build_manifest(definitions, overlay, _commit(definitions_root))
    return {
        out / MANIFEST_RELATIVE_PATH: dump_manifest(manifest).encode(OUTPUT_ENCODING),
        out / DART_PATH: render_dart(manifest).encode(OUTPUT_ENCODING),
    }


def _commit(definitions_root: Path) -> str:
    repository = definitions_root.resolve().parent
    try:
        head = _git(repository, "rev-parse", "--show-toplevel", "HEAD")
        status = _git(repository, "status", "--porcelain")
    except FileNotFoundError:
        return UNVERSIONED
    lines = head.stdout.splitlines()
    # Only a checkout of system_definition itself has a meaningful commit; a copy inside another repo does not.
    if head.returncode != 0 or len(lines) != 2 or Path(lines[0]).resolve() != repository:
        return UNVERSIONED
    return lines[1] + (DIRTY_SUFFIX if status.stdout.strip() else "")


def _git(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repository), *arguments], capture_output=True, text=True, check=False)


def _write(outputs: dict[Path, bytes]) -> int:
    for path, data in outputs.items():
        if path.exists() and path.read_bytes() == data:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        _LOG.info("wrote %s", path)
    return EXIT_OK


def _check(outputs: dict[Path, bytes]) -> int:
    stale = 0
    for path, data in outputs.items():
        current = path.read_bytes() if path.exists() else b""
        if current != data:
            stale += 1
            _print_diff(path, current, data)
    if stale:
        _LOG.error("%d generated file(s) are out of date; run `make generate` and commit the result", stale)
        return EXIT_STALE
    _LOG.info("generated files are up to date")
    return EXIT_OK


def _print_diff(path: Path, current: bytes, regenerated: bytes) -> None:
    before = current.decode(OUTPUT_ENCODING, errors="replace").splitlines(True)
    after = regenerated.decode(OUTPUT_ENCODING).splitlines(True)
    sys.stdout.writelines(difflib.unified_diff(before, after, str(path), "regenerated"))


if __name__ == "__main__":
    sys.exit(main())
