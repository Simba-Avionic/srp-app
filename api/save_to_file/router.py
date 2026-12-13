import asyncio
import csv
import os
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from loguru import logger

current_file_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(os.path.dirname(current_file_dir))
csv_dir = os.environ.get("SRP_CSV_DATA_DIR") or os.path.join(project_root, "desktop", "data", "csv")
csv_filename = os.path.join(csv_dir, "data.csv")
ROTATED_NAME_FORMAT = "data_%Y%m%d_%H%M%S_%f.csv"
CSV_LINE_END = b"\r\n"

os.makedirs(csv_dir, exist_ok=True)

csv_lock = asyncio.Lock()

save_task = None
collect_data_flag = False

_data_columns: list[tuple[str, Callable[[], object]]] = []
header = ["timestamp"]


def set_columns(columns: list[tuple[str, Callable[[], object]]]) -> None:
    global _data_columns, header
    _data_columns = columns
    header = ["timestamp"] + [name for name, _ in columns]
    logger.info("CSV file will be saved to: {} with {} columns", csv_filename, len(header))


def _format_value(value) -> str:
    if value is None:
        return ""
    return str(value)


def _collect_row() -> list[str]:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    row = [timestamp]
    for _, getter in _data_columns:
        try:
            row.append(_format_value(getter()))
        except Exception as e:
            logger.exception("Error reading value from {}: {}", getter, e)
            row.append("")
    return row


async def write_row_to_csv(row: list[str]) -> None:
    try:
        async with csv_lock:
            _append_row(row)
    except Exception as e:
        logger.exception("Error writing to CSV file '{}': {}", csv_filename, e)
        raise


def _append_row(row: list[str]) -> None:
    with open(csv_filename, mode="a", newline="", encoding="utf-8") as file:
        csv.writer(file).writerow(row)
        file.flush()
        os.fsync(file.fileno())


async def save_to_csv(data_generator):
    global collect_data_flag
    row_count = 0

    try:
        logger.info("Starting to save data to CSV file: {}", csv_filename)
        async with csv_lock:
            _start_file()

        async for row in data_generator:
            if not collect_data_flag:
                logger.info("collect_data_flag is False, stopping save loop")
                break
            await write_row_to_csv(row)
            row_count += 1
            if row_count % 100 == 0:
                non_empty = sum(1 for cell in row[1:] if cell != "")
                logger.info("Saved {} rows (last row non-empty fields: {})", row_count, non_empty)

        logger.info("Finished saving. Total rows saved: {}", row_count)
    except Exception as e:
        logger.exception("Error in save_to_csv: {}", e)
    finally:
        collect_data_flag = False
        logger.info("Save task finished, collect_data_flag reset to False")


def _start_file() -> None:
    if os.path.exists(csv_filename) and os.path.getsize(csv_filename) > 0:
        with open(csv_filename, newline="", encoding="utf-8") as file:
            existing_header = next(csv.reader(file), [])
        if existing_header == header:
            _end_last_line()
            return
        rotated = os.path.join(csv_dir, datetime.now().strftime(ROTATED_NAME_FORMAT))
        os.replace(csv_filename, rotated)
        logger.warning("CSV columns changed, moved the old file to {}", rotated)
    _append_row(header)


def _end_last_line() -> None:
    # A run that died mid-row leaves no line ending; without one the next row would join the broken one.
    with open(csv_filename, "rb+") as file:
        file.seek(-1, os.SEEK_END)
        if file.read(1) != b"\n":
            file.write(CSV_LINE_END)


async def collect_manager_data():
    logger.info("Starting data collection loop")
    row_count = 0
    while collect_data_flag:
        row = _collect_row()
        row_count += 1
        if row_count % 100 == 0:
            non_empty = sum(1 for cell in row[1:] if cell != "")
            logger.debug("Collected {} rows (non-empty fields: {})", row_count, non_empty)
        yield row
        await asyncio.sleep(0.1)

    logger.info("Stopped data collection. Total rows collected: {}", row_count)


save_router = APIRouter(prefix="/save", tags=["save"])


@save_router.post("/start")
async def start_collecting():
    global collect_data_flag, save_task

    if collect_data_flag and save_task and not save_task.done():
        return {"status": "Already collecting data", "file": csv_filename}

    if save_task and save_task.done():
        save_task = None

    collect_data_flag = True
    data_generator = collect_manager_data()
    save_task = asyncio.create_task(save_to_csv(data_generator))
    logger.info("Started collecting data to file: {}", csv_filename)
    return {"status": "Started collecting data", "file": csv_filename}


@save_router.post("/stop")
async def stop_collecting():
    global collect_data_flag, save_task

    collect_data_flag = False

    if save_task and not save_task.done():
        try:
            await asyncio.wait_for(save_task, timeout=5.0)
        except TimeoutError:
            logger.warning("Timeout waiting for save task to finish")
            save_task.cancel()
        except Exception as e:
            logger.exception("Error stopping save task: {}", e)

    save_task = None
    logger.info("Stopped collecting data")
    return {"status": "Stopped collecting data"}


@save_router.post("/reset")
async def reset_csv_file():
    if collect_data_flag:
        return {"status": "error", "message": "Stop collecting before reset"}

    if os.path.exists(csv_filename):
        os.remove(csv_filename)

    logger.info("CSV file reset: {}", csv_filename)
    return {"status": "CSV file reset", "file": csv_filename}


@save_router.get("/data")
async def get_csv_data():
    if not os.path.exists(csv_filename):
        return {"rows": []}

    with open(csv_filename, encoding="utf-8") as file:
        reader = csv.reader(file)
        return {"rows": list(reader)}


@save_router.get("/download")
async def download_csv():
    if not os.path.exists(csv_filename):
        raise HTTPException(status_code=404, detail="CSV file not found")

    return FileResponse(
        csv_filename,
        media_type="text/csv",
        filename="data.csv",
    )


@save_router.get("/status")
async def get_save_status():
    row_count = 0
    if os.path.exists(csv_filename):
        with open(csv_filename, encoding="utf-8") as file:
            row_count = max(0, sum(1 for _ in file) - 1)

    return {
        "collecting": collect_data_flag,
        "file": csv_filename,
        "exists": os.path.exists(csv_filename),
        "size_bytes": os.path.getsize(csv_filename) if os.path.exists(csv_filename) else 0,
        "row_count": row_count,
        "task_running": save_task is not None and not save_task.done(),
    }
