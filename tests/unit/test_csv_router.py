from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from api.save_to_file import router

pytestmark = pytest.mark.unit

HEADER = ["timestamp", "engineservice_currentmode"]
ROW = ["2026-01-01 00:00:00.000000", "3"]
HEADER_TEXT = "timestamp,engineservice_currentmode\r\n"
OLD_HEADER_TEXT = "timestamp,engineservice_oldmode\r\n"
ROW_TEXT = "2026-01-01 00:00:00.000000,3\r\n"
OLD_ROW_TEXT = "2025-12-31 23:59:59.000000,1\r\n"


async def make_rows() -> AsyncIterator[list[str]]:
    yield ROW


def make_csv_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing_text: str | None) -> Path:
    csv_path = tmp_path / "data.csv"
    if existing_text is not None:
        csv_path.write_text(existing_text, encoding="utf-8", newline="")
    monkeypatch.setattr(router, "csv_dir", str(tmp_path))
    monkeypatch.setattr(router, "csv_filename", str(csv_path))
    monkeypatch.setattr(router, "header", HEADER)
    monkeypatch.setattr(router, "collect_data_flag", True)
    return tmp_path


@pytest.mark.parametrize(
    ("existing_text", "expected"),
    [
        (None, [HEADER_TEXT + ROW_TEXT]),
        ("", [HEADER_TEXT + ROW_TEXT]),
        (HEADER_TEXT + OLD_ROW_TEXT, [HEADER_TEXT + OLD_ROW_TEXT + ROW_TEXT]),
        (HEADER_TEXT + "2025-12-31 23:59:59.000000,", [HEADER_TEXT + "2025-12-31 23:59:59.000000,\r\n" + ROW_TEXT]),
        (OLD_HEADER_TEXT + OLD_ROW_TEXT, [HEADER_TEXT + ROW_TEXT, OLD_HEADER_TEXT + OLD_ROW_TEXT]),
    ],
)
async def test_should_write_one_header_per_file_when_saving_starts_on_an_existing_csv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing_text: str | None, expected: list[str]
):
    # given
    csv_dir = make_csv_dir(monkeypatch, tmp_path, existing_text)

    # when
    await router.save_to_csv(make_rows())
    contents = sorted(path.read_bytes().decode("utf-8") for path in csv_dir.iterdir())

    # then
    assert contents == expected
