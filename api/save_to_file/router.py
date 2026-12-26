import asyncio
import csv
import io
import json
import os
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response, StreamingResponse
from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CSV_FILE_NAME = "data.csv"
ROTATED_NAME_FORMAT = "data_%Y%m%d_%H%M%S_%f.csv"
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
TIMESTAMP_COLUMN = "timestamp"
CSV_LINE_END = b"\r\n"
SAMPLE_INTERVAL_S = 0.1
LOG_EVERY_ROWS = 100
STOP_TIMEOUT_S = 5.0
DOWNLOAD_CHUNK_BYTES = 64 * 1024

csv_dir = Path(os.environ.get("SRP_CSV_DATA_DIR") or PROJECT_ROOT / "desktop" / "data" / "csv")
csv_path = csv_dir / CSV_FILE_NAME

csv_dir.mkdir(parents=True, exist_ok=True)

csv_lock = asyncio.Lock()
# Start, stop and reset take turns, so a start cannot revive a writer that a stop is still waiting for.
lifecycle_lock = asyncio.Lock()

save_task = None
collect_data_flag = False

_data_columns: list[tuple[str, Callable[[], object]]] = []
header = [TIMESTAMP_COLUMN]


def set_columns(columns: list[tuple[str, Callable[[], object]]]) -> None:
    global _data_columns, header
    _data_columns = columns
    header = [TIMESTAMP_COLUMN] + [name for name, _ in columns]
    logger.info("CSV file will be saved to: {} with {} columns", csv_path, len(header))


def _format_value(value) -> str:
    if value is None:
        return ""
    return str(value)


def _collect_row() -> list[str]:
    row = [datetime.now().strftime(TIMESTAMP_FORMAT)]
    for name, getter in _data_columns:
        try:
            row.append(_format_value(getter()))
        except Exception as error:
            logger.exception("Error reading CSV column {}: {}", name, error)
            row.append("")
    return row


async def write_row_to_csv(row: list[str]) -> None:
    try:
        async with csv_lock:
            await _run_to_completion(_append_row, row)
    except Exception as error:
        logger.exception("Error writing to CSV file '{}': {}", csv_path, error)
        raise


async def _run_to_completion(function: Callable[..., None], *args: object) -> None:
    # A thread cannot be cancelled. If the task is, even more than once, keep csv_lock until the file write
    # really ends, or a reset or a new recording would race a write that is still going.
    write = asyncio.ensure_future(asyncio.to_thread(function, *args))
    cancelled = False
    while not write.done():
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled and write.exception() is None:
        raise asyncio.CancelledError
    write.result()


def _append_row(row: list[str]) -> None:
    with csv_path.open(mode="a", newline="", encoding="utf-8") as file:
        csv.writer(file).writerow(row)
        file.flush()
        os.fsync(file.fileno())


async def save_to_csv(data_generator):
    global collect_data_flag
    row_count = 0

    try:
        logger.info("Starting to save data to CSV file: {}", csv_path)
        async with csv_lock:
            await _run_to_completion(_start_file)

        async for row in data_generator:
            if not collect_data_flag:
                logger.info("collect_data_flag is False, stopping save loop")
                break
            await write_row_to_csv(row)
            row_count += 1
            if row_count % LOG_EVERY_ROWS == 0:
                non_empty = sum(1 for cell in row[1:] if cell != "")
                logger.info("Saved {} rows (last row non-empty fields: {})", row_count, non_empty)

        logger.info("Finished saving. Total rows saved: {}", row_count)
    except Exception as error:
        logger.exception("Error in save_to_csv: {}", error)
    finally:
        collect_data_flag = False
        logger.info("Save task finished, collect_data_flag reset to False")


def _start_file() -> None:
    if csv_path.exists() and csv_path.stat().st_size > 0:
        if _existing_header() == header:
            _end_last_line()
            return
        rotated = csv_dir / datetime.now().strftime(ROTATED_NAME_FORMAT)
        csv_path.replace(rotated)
        logger.warning("CSV columns changed or the header is unreadable, moved the old file to {}", rotated)
    _append_row(header)


def _existing_header() -> list[str] | None:
    try:
        with csv_path.open(newline="", encoding="utf-8") as file:
            return next(csv.reader(file), [])
    except (UnicodeDecodeError, csv.Error):
        return None


def _end_last_line() -> None:
    # A run that died mid-row leaves no line ending; without one the next row would join the broken one.
    with csv_path.open("rb+") as file:
        file.seek(-1, os.SEEK_END)
        if file.read(1) != b"\n":
            file.write(CSV_LINE_END)


async def sample_rows():
    logger.info("Starting data collection loop")
    row_count = 0
    while collect_data_flag:
        row = _collect_row()
        row_count += 1
        if row_count % LOG_EVERY_ROWS == 0:
            non_empty = sum(1 for cell in row[1:] if cell != "")
            logger.debug("Collected {} rows (non-empty fields: {})", row_count, non_empty)
        yield row
        await asyncio.sleep(SAMPLE_INTERVAL_S)

    logger.info("Stopped data collection. Total rows collected: {}", row_count)


save_router = APIRouter(prefix="/save", tags=["save"])


@save_router.post("/start")
async def start_collecting():
    global collect_data_flag, save_task

    async with lifecycle_lock:
        if collect_data_flag and save_task and not save_task.done():
            return {"status": "Already collecting data", "file": str(csv_path)}

        collect_data_flag = True
        save_task = asyncio.create_task(save_to_csv(sample_rows()))
    logger.info("Started collecting data to file: {}", csv_path)
    return {"status": "Started collecting data", "file": str(csv_path)}


@save_router.post("/stop")
async def stop_collecting():
    global collect_data_flag, save_task

    async with lifecycle_lock:
        collect_data_flag = False
        if save_task and not save_task.done():
            try:
                # wait_for cancels the task on timeout and waits for it to end, and the task finishes its
                # in-flight write before it ends, so no writer outlives the stop.
                await asyncio.wait_for(save_task, timeout=STOP_TIMEOUT_S)
            except TimeoutError:
                logger.warning("Timeout waiting for save task to finish")
            except Exception as error:
                logger.exception("Error stopping save task: {}", error)
        save_task = None
    logger.info("Stopped collecting data")
    return {"status": "Stopped collecting data"}


@save_router.post("/reset")
async def reset_csv_file():
    async with lifecycle_lock:
        if collect_data_flag:
            return {"status": "error", "message": "Stop collecting before reset"}
        async with csv_lock:
            await asyncio.to_thread(csv_path.unlink, missing_ok=True)

    logger.info("CSV file reset: {}", csv_path)
    return {"status": "CSV file reset", "file": str(csv_path)}


@save_router.get("/data")
async def get_csv_data() -> Response:
    # Only the snapshot needs the lock; parsing and encoding a long recording happen off the event loop
    # and outside the lock, so commands, Socket.IO and the recorder keep running meanwhile.
    async with csv_lock:
        snapshot = await asyncio.to_thread(_open_snapshot)
    body = await asyncio.to_thread(_rows_json, snapshot)
    return Response(content=body, media_type="application/json")


def _open_snapshot() -> tuple[io.BufferedReader, int] | None:
    try:
        file = csv_path.open("rb")
    except FileNotFoundError:
        return None
    return file, os.fstat(file.fileno()).st_size


def _rows_json(snapshot: tuple[io.BufferedReader, int] | None) -> bytes:
    encoded_rows: list[str] = []
    if snapshot is not None:
        file, size = snapshot
        with file:
            text = file.read(size).decode("utf-8")
        # One row per step, not one big C call, so this thread gives the event loop the GIL between rows.
        for row in csv.reader(io.StringIO(text, newline="")):
            encoded_rows.append(json.dumps(row))
    return ('{"rows":[' + ",".join(encoded_rows) + "]}").encode("utf-8")


@save_router.get("/download")
async def download_csv() -> StreamingResponse:
    # Serve exactly the bytes present now: the recorder keeps appending, and a body longer than the
    # declared Content-Length makes the server drop the connection mid-download.
    async with csv_lock:
        snapshot = await asyncio.to_thread(_open_snapshot)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="CSV file not found")
    file, size = snapshot
    return StreamingResponse(
        _stream_prefix(file, size),
        media_type="text/csv",
        headers={"Content-Length": str(size), "Content-Disposition": f'attachment; filename="{CSV_FILE_NAME}"'},
    )


async def _stream_prefix(file: io.BufferedReader, size: int) -> AsyncIterator[bytes]:
    try:
        remaining = size
        while remaining > 0:
            chunk = await asyncio.to_thread(file.read, min(DOWNLOAD_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        file.close()


@save_router.get("/status")
async def get_save_status():
    async with csv_lock:
        exists, size_bytes, row_count = await asyncio.to_thread(_file_stats)
    return {
        "collecting": collect_data_flag,
        "file": str(csv_path),
        "exists": exists,
        "size_bytes": size_bytes,
        "row_count": row_count,
        "task_running": save_task is not None and not save_task.done(),
    }


def _file_stats() -> tuple[bool, int, int]:
    if not csv_path.exists():
        return False, 0, 0
    with csv_path.open("rb") as file:
        line_count = sum(1 for _ in file)
    return True, csv_path.stat().st_size, max(0, line_count - 1)
