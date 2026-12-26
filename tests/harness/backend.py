"""Process harness for launching the srp-app FastAPI + Socket.IO + SOME/IP backend."""

from __future__ import annotations

import asyncio
import atexit
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
_LOG_TAIL_LIMIT = 8192
_LIVE_PROCS: set[subprocess.Popen[bytes]] = set()
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    # loguru colours its output when it detects CI (CI + GITHUB_ACTIONS); the readiness
    # and log-pattern checks must see plain text.
    return _ANSI_ESCAPE_RE.sub("", text)


def _default_python() -> str:
    return sys.executable


def find_free_port(host: str = "127.0.0.1") -> int:
    """Find and return an available TCP port on ``host``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _terminate_process_group(proc: subprocess.Popen[bytes], timeout: float = 5.0) -> None:
    """Terminate a subprocess and its process group cleanly (SIGTERM -> SIGKILL)."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass

    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass


def _cleanup_live_procs() -> None:
    for proc in list(_LIVE_PROCS):
        try:
            _terminate_process_group(proc, timeout=2.0)
        except Exception:
            pass
        _LIVE_PROCS.discard(proc)


atexit.register(_cleanup_live_procs)


def _tail_snippet(text: str, max_chars: int = _LOG_TAIL_LIMIT) -> str:
    if len(text) <= max_chars:
        return text
    return f"... [truncated {len(text) - max_chars} chars] ...\n{text[-max_chars:]}"


def _match_log_chunk(
    chunk: str, pattern: str | re.Pattern[str], *, regex: bool
) -> str | None:
    if isinstance(pattern, re.Pattern):
        match = pattern.search(chunk)
        return match.group(0) if match is not None else None
    if regex:
        match = re.search(pattern, chunk)
        return match.group(0) if match is not None else None
    idx = chunk.find(pattern)
    if idx == -1:
        return None
    line_start = chunk.rfind("\n", 0, idx) + 1
    line_end = chunk.find("\n", idx + len(pattern))
    if line_end == -1:
        line_end = len(chunk)
    return chunk[line_start:line_end]


class SrpBackendProcess:
    """Manage a live ``uvicorn api.app:asgi_app`` subprocess with isolated CSV and logs.

    IMPORTANT: Subprocess stdout/stderr is always redirected to a log file on disk
    (never ``subprocess.PIPE``) to prevent pipe-buffer deadlocks from verbose
    ``someipy`` logging. ``SRP_CSV_DATA_DIR`` and ``SRP_LOGS_DIR`` are always pointed
    at isolated directories so tests never pollute ``desktop/data/csv/data.csv`` or
    ``logs/``.
    """

    def __init__(
        self,
        port: int | None = None,
        host: str = "127.0.0.1",
        interface_ip: str = "127.0.0.1",
        multicast_group: str = "224.224.224.245",
        sd_port: int = 30490,
        csv_dir: Path | None = None,
        log_dir: Path | None = None,
        python_executable: str | Path | None = None,
        extra_env: dict[str, str] | None = None,
        startup_timeout: float = 20.0,
        app_root: Path | None = None,
    ) -> None:
        self.host = host
        # The backend imports api/, proxy/ and codegen/ and reads generated/system.json from this folder.
        self.app_root = Path(app_root) if app_root is not None else REPO_ROOT
        self._explicit_port = port
        self.port: int | None = port
        self.interface_ip = interface_ip
        self.multicast_group = multicast_group
        self.sd_port = sd_port
        self.extra_env = dict(extra_env) if extra_env else {}
        self.startup_timeout = startup_timeout
        self.python_executable = str(python_executable) if python_executable else _default_python()

        self._explicit_csv_dir = Path(csv_dir) if csv_dir is not None else None
        self._explicit_log_dir = Path(log_dir) if log_dir is not None else None
        self._owns_temp_dir = csv_dir is None or log_dir is None
        self._temp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
        self._init_dirs()

        self._proc: subprocess.Popen[bytes] | None = None
        self._last_logs: str = ""
        self._last_app_logs: str = ""

    def _init_dirs(self) -> None:
        base_temp: Path | None = None
        if self._owns_temp_dir:
            if self._temp_dir_obj is None:
                self._temp_dir_obj = tempfile.TemporaryDirectory(prefix="srp_backend_")
            base_temp = Path(self._temp_dir_obj.name)

        if self._explicit_csv_dir is not None:
            self.csv_dir = self._explicit_csv_dir
        else:
            assert base_temp is not None
            self.csv_dir = base_temp / "csv"
        self.csv_dir.mkdir(parents=True, exist_ok=True)

        if self._explicit_log_dir is not None:
            self.log_dir = self._explicit_log_dir
        else:
            assert base_temp is not None
            self.log_dir = base_temp / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)

        self.log_path = self.log_dir / "backend.log"

    @property
    def base_url(self) -> str:
        if self.port is None:
            raise RuntimeError(
                "SrpBackendProcess has no assigned port yet; call start() or pass port=..."
            )
        return f"http://{self.host}:{self.port}"

    @property
    def csv_path(self) -> Path:
        return self.csv_dir / "data.csv"

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def log_offset(self) -> int:
        """Return the current byte offset of the backend log file."""
        if self.log_path.is_file():
            return self.log_path.stat().st_size
        return len(self._last_logs.encode("utf-8"))

    def read_logs(self, start_offset: int = 0) -> str:
        return _strip_ansi(self._read_raw_logs(start_offset))

    def _read_raw_logs(self, start_offset: int = 0) -> str:
        """Return captured uvicorn stdout/stderr logs starting at byte ``start_offset``."""
        if self.log_path.is_file():
            if start_offset <= 0:
                text = self.log_path.read_text(encoding="utf-8", errors="replace")
                self._last_logs = text
                return text
            with open(self.log_path, "rb") as fh:
                fh.seek(start_offset)
                return fh.read().decode("utf-8", errors="replace")
        if start_offset <= 0:
            return self._last_logs
        return self._last_logs.encode("utf-8")[start_offset:].decode("utf-8", errors="replace")

    def read_app_logs(self) -> str:
        """Return concatenated loguru application logs from ``SRP_LOGS_DIR/app_*.log``."""
        if self.log_dir.is_dir():
            app_files = sorted(self.log_dir.glob("app_*.log"))
            if app_files:
                parts = [
                    path.read_text(encoding="utf-8", errors="replace")
                    for path in app_files
                    if path.is_file()
                ]
                text = "\n".join(parts)
                self._last_app_logs = text
                return text
        return self._last_app_logs

    def wait_for_log(
        self,
        pattern: str | re.Pattern[str],
        timeout: float = 5.0,
        *,
        start_offset: int = 0,
        regex: bool = False,
        poll_interval: float = 0.05,
    ) -> str:
        """Block until ``pattern`` matches the backend log (at or after ``start_offset``)."""
        compiled: str | re.Pattern[str] = (
            re.compile(pattern) if (regex and isinstance(pattern, str)) else pattern
        )
        pat_desc = compiled.pattern if isinstance(compiled, re.Pattern) else compiled
        deadline = time.monotonic() + timeout
        while True:
            chunk = self.read_logs(start_offset=start_offset)
            matched = _match_log_chunk(chunk, compiled, regex=regex)
            if matched is not None:
                return matched
            if self._proc is None:
                raise RuntimeError(
                    f"srp-app backend is not running while waiting for log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            if self._proc.poll() is not None:
                final_chunk = self.read_logs(start_offset=start_offset)
                final_match = _match_log_chunk(final_chunk, compiled, regex=regex)
                if final_match is not None:
                    return final_match
                raise RuntimeError(
                    f"srp-app backend exited (code {self._proc.returncode}) while waiting "
                    f"for log pattern {pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(final_chunk)}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out after {timeout:.1f}s waiting for backend log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            time.sleep(poll_interval)

    async def await_log(
        self,
        pattern: str | re.Pattern[str],
        timeout: float = 5.0,
        *,
        start_offset: int = 0,
        regex: bool = False,
        poll_interval: float = 0.05,
    ) -> str:
        """Async version of :meth:`wait_for_log`."""
        compiled: str | re.Pattern[str] = (
            re.compile(pattern) if (regex and isinstance(pattern, str)) else pattern
        )
        pat_desc = compiled.pattern if isinstance(compiled, re.Pattern) else compiled
        deadline = time.monotonic() + timeout
        while True:
            chunk = self.read_logs(start_offset=start_offset)
            matched = _match_log_chunk(chunk, compiled, regex=regex)
            if matched is not None:
                return matched
            if self._proc is None:
                raise RuntimeError(
                    f"srp-app backend is not running while waiting for log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            if self._proc.poll() is not None:
                final_chunk = self.read_logs(start_offset=start_offset)
                final_match = _match_log_chunk(final_chunk, compiled, regex=regex)
                if final_match is not None:
                    return final_match
                raise RuntimeError(
                    f"srp-app backend exited (code {self._proc.returncode}) while waiting "
                    f"for log pattern {pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(final_chunk)}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out after {timeout:.1f}s waiting for backend log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            await asyncio.sleep(poll_interval)

    def _probe_health(self) -> bool:
        url = f"{self.base_url}/save/status"
        try:
            with _NO_PROXY_OPENER.open(url, timeout=1.0) as resp:
                return resp.status == 200
        except (urllib.error.URLError, TimeoutError, OSError):
            return False

    def _spawn(self) -> None:
        if self.is_running:
            return

        if self._owns_temp_dir and self._temp_dir_obj is None:
            self._init_dirs()
        else:
            self.csv_dir.mkdir(parents=True, exist_ok=True)
            self.log_dir.mkdir(parents=True, exist_ok=True)

        if self._explicit_port is None:
            self.port = find_free_port(self.host)
        else:
            self.port = self._explicit_port

        env = os.environ.copy()
        env.update(
            {
                "INTERFACE_IP": self.interface_ip,
                "MULTICAST_GROUP": self.multicast_group,
                "SD_PORT": str(self.sd_port),
                "SRP_CSV_DATA_DIR": str(self.csv_dir),
                "SRP_LOGS_DIR": str(self.log_dir),
                "PYTHONUNBUFFERED": "1",
            }
        )
        env.update(self.extra_env)

        cmd = [
            self.python_executable,
            "-m",
            "uvicorn",
            "api.app:asgi_app",
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--loop",
            "asyncio",
            "--timeout-graceful-shutdown",
            "1",
        ]
        log_fh = open(self.log_path, "wb")
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(self.app_root),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            _LIVE_PROCS.add(self._proc)
        finally:
            log_fh.close()

    def start(self) -> SrpBackendProcess:
        """Start the backend and block until ``GET /save/status`` returns 200."""
        try:
            self._spawn()
            deadline = time.monotonic() + self.startup_timeout
            while True:
                if self._proc is not None and self._proc.poll() is not None:
                    raise RuntimeError(
                        f"srp-app backend exited early with code {self._proc.returncode} "
                        f"(log_path={self.log_path}).\nLog tail:\n{_tail_snippet(self.read_logs())}"
                    )
                if self._probe_health() and self._proc is not None and self._proc.poll() is None:
                    return self
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"srp-app backend at {self.base_url} did not return 200 on /save/status "
                        f"within {self.startup_timeout:.1f}s (log_path={self.log_path}).\n"
                        f"Log tail:\n{_tail_snippet(self.read_logs())}"
                    )
                time.sleep(0.1)
        except BaseException:
            self.stop()
            raise

    async def astart(self) -> SrpBackendProcess:
        """Async start that polls readiness without blocking the event loop."""
        try:
            self._spawn()
            deadline = time.monotonic() + self.startup_timeout
            while True:
                if self._proc is not None and self._proc.poll() is not None:
                    raise RuntimeError(
                        f"srp-app backend exited early with code {self._proc.returncode} "
                        f"(log_path={self.log_path}).\nLog tail:\n{_tail_snippet(self.read_logs())}"
                    )
                healthy = await asyncio.to_thread(self._probe_health)
                if healthy and self._proc is not None and self._proc.poll() is None:
                    return self
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"srp-app backend at {self.base_url} did not return 200 on /save/status "
                        f"within {self.startup_timeout:.1f}s (log_path={self.log_path}).\n"
                        f"Log tail:\n{_tail_snippet(self.read_logs())}"
                    )
                await asyncio.sleep(0.1)
        except BaseException:
            # Synchronous stop cannot be interrupted mid-cleanup by CancelledError.
            self.stop()
            raise

    def stop(self) -> None:
        """Stop the backend cleanly (SIGTERM -> SIGKILL) and clean owned temp dirs."""
        proc = self._proc
        self._proc = None
        try:
            if proc is not None:
                try:
                    _terminate_process_group(proc, timeout=5.0)
                finally:
                    _LIVE_PROCS.discard(proc)
        finally:
            if self.log_path.is_file():
                try:
                    self._last_logs = self.log_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass

            if self.log_dir.is_dir():
                try:
                    self.read_app_logs()
                except OSError:
                    pass

            if self._temp_dir_obj is not None:
                try:
                    self._temp_dir_obj.cleanup()
                finally:
                    self._temp_dir_obj = None

    async def astop(self) -> None:
        """Async wrapper around :meth:`stop`."""
        await asyncio.to_thread(self.stop)

    def __enter__(self) -> SrpBackendProcess:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    async def __aenter__(self) -> SrpBackendProcess:
        return await self.astart()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.astop()
