from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest

from api.save_to_file import router

pytestmark = pytest.mark.unit

HEADER = ["timestamp", "engineservice_currentmode"]
ROW = ["2026-01-01 00:00:00.000000", "3"]
HEADER_TEXT = b"timestamp,engineservice_currentmode\r\n"
OLD_HEADER_TEXT = b"timestamp,engineservice_oldmode\r\n"
ROW_TEXT = b"2026-01-01 00:00:00.000000,3\r\n"
RECORDING_S = 0.25
OLD_ROW_TEXT = b"2025-12-31 23:59:59.000000,1\r\n"
NOT_UTF8_TEXT = b"\xff\xfe\x00garbage\r\n"


class WriterCount:
    def __init__(self) -> None:
        self.running = 0
        self.most = 0

    def wrap(
        self, save_to_csv: Callable[[AsyncIterator[list[str]]], Awaitable[None]]
    ) -> Callable[[AsyncIterator[list[str]]], Awaitable[None]]:
        async def counted(rows: AsyncIterator[list[str]]) -> None:
            self.running += 1
            self.most = max(self.most, self.running)
            try:
                await save_to_csv(rows)
            finally:
                self.running -= 1

        return counted


async def make_rows() -> AsyncIterator[list[str]]:
    yield ROW


def make_csv_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing_text: bytes | None) -> Path:
    csv_path = tmp_path / "data.csv"
    if existing_text is not None:
        csv_path.write_bytes(existing_text)
    monkeypatch.setattr(router, "csv_dir", tmp_path)
    monkeypatch.setattr(router, "csv_path", csv_path)
    monkeypatch.setattr(router, "header", HEADER)
    monkeypatch.setattr(router, "collect_data_flag", True)
    return tmp_path


@pytest.mark.parametrize(
    ("existing_text", "expected"),
    [
        (None, [HEADER_TEXT + ROW_TEXT]),
        (b"", [HEADER_TEXT + ROW_TEXT]),
        (HEADER_TEXT + OLD_ROW_TEXT, [HEADER_TEXT + OLD_ROW_TEXT + ROW_TEXT]),
        (HEADER_TEXT + b"2025-12-31 23:59:59.000000,", [HEADER_TEXT + b"2025-12-31 23:59:59.000000,\r\n" + ROW_TEXT]),
        (OLD_HEADER_TEXT + OLD_ROW_TEXT, [HEADER_TEXT + ROW_TEXT, OLD_HEADER_TEXT + OLD_ROW_TEXT]),
        (NOT_UTF8_TEXT + OLD_ROW_TEXT, [HEADER_TEXT + ROW_TEXT, NOT_UTF8_TEXT + OLD_ROW_TEXT]),
    ],
)
async def test_should_write_one_header_per_file_when_saving_starts_on_an_existing_csv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing_text: bytes | None, expected: list[bytes]
):
    # given
    csv_dir = make_csv_dir(monkeypatch, tmp_path, existing_text)

    # when
    await router.save_to_csv(make_rows())
    contents = sorted(path.read_bytes() for path in csv_dir.iterdir())

    # then
    assert contents == expected


async def test_should_keep_one_writer_when_recording_restarts_while_a_stop_is_still_waiting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    make_csv_dir(monkeypatch, tmp_path, None)
    monkeypatch.setattr(router, "collect_data_flag", False)
    writers = WriterCount()
    monkeypatch.setattr(router, "save_to_csv", writers.wrap(router.save_to_csv))
    await router.start_collecting()
    await asyncio.sleep(RECORDING_S)
    expected = 1

    # when
    stopping = asyncio.create_task(router.stop_collecting())
    await asyncio.sleep(0)
    await router.start_collecting()
    await asyncio.sleep(RECORDING_S)
    await stopping
    await router.stop_collecting()

    # then
    assert writers.most == expected
