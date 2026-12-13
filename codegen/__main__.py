from __future__ import annotations

import argparse
import difflib
import logging
import subprocess
import sys
from pathlib import Path

from codegen.definitions import DefinitionError, load_definitions
from codegen.emit import EmitError, render_dart, render_nginx
from codegen.model import ManifestError, build_manifest, dump_manifest
from codegen.overlay import OverlayError, load_overlay

_LOG = logging.getLogger("codegen")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEFINITIONS = ROOT / "system_definition" / "someip"
DEFAULT_OVERLAY = ROOT / "srp_app.json"
MANIFEST_PATH = Path("generated/system.json")
DART_PATH = Path("desktop/lib/generated/system.g.dart")
NGINX_PATH = Path("desktop/nginx/nginx.conf.template")
UNVERSIONED = "unversioned"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m codegen", description="Generate srp-app from the system definition.")
    parser.add_argument("--definitions", type=Path, default=DEFAULT_DEFINITIONS, help="the someip/ folder of system_definition")
    parser.add_argument("--overlay", type=Path, default=DEFAULT_OVERLAY, help="srp_app.json")
    parser.add_argument("--out", type=Path, default=ROOT, help="repository root to write into")
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 if any output is out of date")
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(levelname)s %(message)s", level=logging.INFO)
    try:
        outputs = generate(args.definitions, args.overlay, args.out)
    except (DefinitionError, OverlayError, ManifestError, EmitError, OSError) as error:
        _LOG.error("%s", error)
        return 2
    return _check(outputs) if args.check else _write(outputs)


def generate(definitions_root: Path, overlay_path: Path, out: Path) -> dict[Path, str]:
    overlay = load_overlay(overlay_path)
    definitions = load_definitions(definitions_root, overlay.known_definition_defects)
    manifest = build_manifest(definitions, overlay, _commit(definitions_root))
    nginx_path = out / NGINX_PATH
    return {
        out / MANIFEST_PATH: dump_manifest(manifest),
        out / DART_PATH: render_dart(manifest),
        nginx_path: render_nginx(nginx_path.read_text(encoding="utf-8"), manifest),
    }


def _commit(definitions_root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(definitions_root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else UNVERSIONED


def _write(outputs: dict[Path, str]) -> int:
    for path, text in outputs.items():
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        _LOG.info("wrote %s", path)
    return 0


def _check(outputs: dict[Path, str]) -> int:
    stale = 0
    for path, text in outputs.items():
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        if current != text:
            stale += 1
            sys.stdout.writelines(difflib.unified_diff(current.splitlines(True), text.splitlines(True), str(path), "regenerated"))
    if stale:
        _LOG.error("%d generated file(s) are out of date; run `make generate` and commit the result", stale)
        return 1
    _LOG.info("generated files are up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
