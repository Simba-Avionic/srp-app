from __future__ import annotations

import asyncio
import csv
import io
import json
import threading
import time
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
GATE_TIMEOUT_S = 2.0
STALL_S = 0.4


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


async def test_should_let_the_recorder_write_while_the_csv_is_being_read_when_the_preview_is_requested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    make_csv_dir(monkeypatch, tmp_path, HEADER_TEXT + OLD_ROW_TEXT)
    written = threading.Event()
    real_reader = router.csv.reader

    def reader_that_waits_for_a_write(*args: object, **kwargs: object):
        written.wait(timeout=GATE_TIMEOUT_S)
        return real_reader(*args, **kwargs)

    monkeypatch.setattr(router.csv, "reader", reader_that_waits_for_a_write)
    expected = ({"rows": [HEADER, ["2025-12-31 23:59:59.000000", "1"]]}, True)

    # when
    reading = asyncio.create_task(router.get_csv_data())
    await asyncio.sleep(0.05)
    await asyncio.wait_for(router.write_row_to_csv(ROW), timeout=GATE_TIMEOUT_S / 2)
    written.set()
    response = await reading
    written_before_read_ended = (tmp_path / "data.csv").read_bytes().endswith(ROW_TEXT)

    # then
    assert (json.loads(response.body), written_before_read_ended) == expected


async def test_should_send_exactly_the_declared_bytes_when_rows_are_appended_during_a_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    make_csv_dir(monkeypatch, tmp_path, HEADER_TEXT + OLD_ROW_TEXT)
    expected_body = HEADER_TEXT + OLD_ROW_TEXT
    expected = (str(len(expected_body)), expected_body)

    # when
    response = await router.download_csv()
    await router.write_row_to_csv(ROW)
    body = b"".join([chunk async for chunk in response.body_iterator])

    # then
    assert (response.headers["content-length"], body) == expected


async def test_should_finish_the_write_in_flight_before_stop_returns_when_a_write_outlasts_the_stop_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    make_csv_dir(monkeypatch, tmp_path, None)
    monkeypatch.setattr(router, "collect_data_flag", False)
    monkeypatch.setattr(router, "STOP_TIMEOUT_S", STALL_S / 4)
    stalling = threading.Event()
    real_append_row = router._append_row

    def append_row_that_stalls(row: list[str]) -> None:
        if row != HEADER:
            stalling.set()
            time.sleep(STALL_S)
        real_append_row(row)

    monkeypatch.setattr(router, "_append_row", append_row_that_stalls)
    await router.start_collecting()
    await asyncio.to_thread(stalling.wait, GATE_TIMEOUT_S)
    expected = False

    # when
    await router.stop_collecting()
    await router.reset_csv_file()
    await asyncio.sleep(STALL_S)

    # then
    assert (tmp_path / "data.csv").exists() == expected


async def test_should_keep_the_csv_lock_until_the_write_ends_when_the_writer_is_cancelled_twice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    make_csv_dir(monkeypatch, tmp_path, None)
    stalling = threading.Event()
    written = threading.Event()

    def append_row_that_stalls(row: list[str]) -> None:
        stalling.set()
        time.sleep(STALL_S)
        written.set()

    monkeypatch.setattr(router, "_append_row", append_row_that_stalls)
    writer = asyncio.create_task(router.write_row_to_csv(ROW))
    await asyncio.to_thread(stalling.wait, GATE_TIMEOUT_S)
    expected = True

    # when
    writer.cancel()
    await asyncio.sleep(0)
    writer.cancel()
    async with router.csv_lock:
        written_before_lock = written.is_set()

    # then
    assert written_before_lock == expected


async def test_should_write_a_struct_with_an_array_as_one_quoted_cell_when_an_event_carries_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # given
    make_csv_dir(monkeypatch, tmp_path, None)
    value = [2, [9, 8, 0]]
    monkeypatch.setattr(router, "_data_columns", [("eepromservice_blob", lambda: value)])
    monkeypatch.setattr(router, "header", ["timestamp", "eepromservice_blob"])
    expected = [["timestamp", "eepromservice_blob"], "[2, [9, 8, 0]]"]

    # when
    first_row = await anext(router.sample_rows())

    async def one_row() -> AsyncIterator[list[str]]:
        yield first_row

    await router.save_to_csv(one_row())
    rows = list(csv.reader(io.StringIO((tmp_path / "data.csv").read_text(encoding="utf-8"))))

    # then
    assert [rows[0], rows[1][1]] == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "0"),
        (0.0, "0.0"),
        (-300, "-300"),
        (2.5, "2.5"),
        (True, "True"),
        (False, "False"),
        (None, ""),
        ([-5, True, 0.25], "[-5, True, 0.25]"),
    ],
)
async def test_should_write_the_exact_cell_text_when_a_column_holds_a_value(monkeypatch: pytest.MonkeyPatch, value: object, expected: str):
    # given
    monkeypatch.setattr(router, "header", router.header)
    monkeypatch.setattr(router, "_data_columns", router._data_columns)
    monkeypatch.setattr(router, "collect_data_flag", True)
    router.set_columns([("first", lambda: value), ("second", lambda: value)])

    # when
    rows = router.sample_rows()
    row = await anext(rows)
    await rows.aclose()

    # then
    assert row[1:] == [expected, expected]
