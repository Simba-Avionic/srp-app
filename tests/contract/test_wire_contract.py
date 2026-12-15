from __future__ import annotations

import difflib
import logging
from pathlib import Path
from typing import Any

import pytest

from tests.contract.record import AREAS, golden_path, record_all, render

_LOG = logging.getLogger(__name__)

RECORDING_TIMEOUT_S = 300
REGENERATE_COMMAND = "python -m tests.contract.record"

pytestmark = [pytest.mark.contract, pytest.mark.timeout(RECORDING_TIMEOUT_S)]


@pytest.fixture(scope="module")
def fresh_recording(system_definition_dir: Path) -> dict[str, Any]:
    _LOG.info("recording wire contract against system definition %s", system_definition_dir)
    return record_all()


@pytest.mark.parametrize("area", AREAS)
def test_current_wire_behaviour_matches_the_golden_recording(area: str, fresh_recording: dict[str, Any]) -> None:
    golden = golden_path(area)
    if not golden.is_file():
        pytest.fail(f"Missing golden file {golden}; generate it with `{REGENERATE_COMMAND}`")
    expected = golden.read_text(encoding="utf-8")
    actual = render(fresh_recording[area])
    if actual != expected:
        diff = "".join(
            difflib.unified_diff(
                expected.splitlines(keepends=True),
                actual.splitlines(keepends=True),
                fromfile=f"golden/{area}.json",
                tofile=f"recorded/{area}.json",
            )
        )
        pytest.fail(
            f"Wire contract for '{area}' differs from {golden}.\n"
            f"If the change is intended, regenerate with `{REGENERATE_COMMAND}`.\n\n{diff}",
            pytrace=False,
        )
