"""Process harness for launching srp-simulations against loopback SOME/IP."""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
_LOG_TAIL_LIMIT = 8192
_LIVE_PROCS: set[subprocess.Popen[bytes]] = set()
_OFFERED_LINE_RE = re.compile(r"(?<!\w)[A-Za-z_]\w*\s+\(id\s+\d+\)\s+offered at\s+")


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    # loguru colours its output when it detects CI (CI + GITHUB_ACTIONS); the readiness
    # and log-pattern checks must see plain text.
    return _ANSI_ESCAPE_RE.sub("", text)


def _default_python() -> str:
    return sys.executable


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


def _match_log_chunk(chunk: str, pattern: str | re.Pattern[str], *, regex: bool) -> str | None:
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


def _has_someip_definitions(path: Path) -> bool:
    if not path.is_dir():
        return False
    someip_dir = path / "someip"
    if someip_dir.is_dir():
        return any(someip_dir.rglob("*.json"))
    return any(path.rglob("*.json"))


def is_modern_srp_simulations(sim_dir: Path | None) -> bool:
    """Return True when ``sim_dir`` contains the schema-driven ``app/boards.py`` CLI."""
    if sim_dir is None:
        return False
    return (sim_dir / "app" / "main.py").is_file() and (sim_dir / "app" / "boards.py").is_file()


def find_srp_simulations_dir() -> Path | None:
    """Locate the sibling srp-simulations repository.

    Checks ``SRP_SIMULATIONS_DIR`` env var first, then ``REPO_ROOT.parent / "srp-simulations"``.
    """
    env_dir = os.environ.get("SRP_SIMULATIONS_DIR")
    if env_dir:
        candidate = Path(env_dir).expanduser()
        if candidate.is_dir() and (candidate / "app" / "main.py").is_file():
            return candidate.resolve()

    sibling = REPO_ROOT.parent / "srp-simulations"
    if sibling.is_dir() and (sibling / "app" / "main.py").is_file():
        return sibling.resolve()

    return None


def find_system_definition_dir() -> Path | None:
    """Locate the system_definition repository containing ``someip/*.json``.

    Checks ``SYSTEM_DEFINITION_DIR`` env var, then ``REPO_ROOT / "system_definition"``
    (if non-empty), then ``REPO_ROOT.parent / "system_definition"``.
    """
    env_dir = os.environ.get("SYSTEM_DEFINITION_DIR")
    if env_dir:
        candidate = Path(env_dir).expanduser()
        if _has_someip_definitions(candidate):
            return candidate.resolve()

    submodule = REPO_ROOT / "system_definition"
    if _has_someip_definitions(submodule):
        return submodule.resolve()

    sibling = REPO_ROOT.parent / "system_definition"
    if _has_someip_definitions(sibling):
        return sibling.resolve()

    return None


def _find_array_field(system_def_dir: Path) -> str | None:
    # srp-simulations (checked at fa21a35) packs every struct field with one struct format
    # code and crashes on a fixed-length array field ([type, N]), so such a definition runs
    # on the built-in simulator, which reads it through codegen.definitions.
    someip_dir = system_def_dir / "someip"
    if not someip_dir.is_dir():
        return None
    for json_path in sorted(someip_dir.rglob("*.json")):
        try:
            doc = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        structs = doc.get("data_structure", {}) if isinstance(doc, dict) else {}
        for struct_name, fields in structs.items() if isinstance(structs, dict) else ():
            for field_name, type_ in fields.items() if isinstance(fields, dict) else ():
                if isinstance(type_, list):
                    return f"{json_path}: data_structure.{struct_name}.{field_name}"
    return None


def _count_defined_services(system_def_dir: Path | None) -> int:
    if system_def_dir is None:
        raise FileNotFoundError("Could not locate system_definition directory to determine expected SOME/IP services.")
    someip_dir = system_def_dir / "someip" if (system_def_dir / "someip").is_dir() else system_def_dir
    count = 0
    for json_path in sorted(someip_dir.rglob("*.json")):
        try:
            doc = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        count += len(doc.get("someip", {}))
    if count <= 0:
        raise ValueError(f"No SOME/IP services found under {someip_dir}")
    return count


class SrpSimulatorProcess:
    """Manage a live ``srp-simulations`` subprocess with file-backed logging.

    IMPORTANT: Subprocess stdout/stderr is always redirected to a log file on disk
    (never ``subprocess.PIPE``) to prevent 64KB pipe buffer deadlocks when ``someipy``
    emits high-volume warnings across every service.
    """

    def __init__(
        self,
        scenario: dict[str, Any] | None = None,
        services: list[str] | None = None,
        interface_ip: str = "127.0.0.2",
        loop: bool = True,
        log_dir: Path | None = None,
        sim_dir: Path | None = None,
        python_executable: str | Path | None = None,
        startup_timeout: float = 15.0,
        no_multicast: bool = False,
        extra_args: list[str] | None = None,
    ) -> None:
        self.scenario: dict[str, Any] = {} if scenario is None else scenario
        self.services = list(services) if services is not None else None
        self.interface_ip = interface_ip
        self.loop = loop
        self.startup_timeout = startup_timeout
        self.no_multicast = no_multicast
        self.extra_args = list(extra_args) if extra_args else []
        self.python_executable = str(python_executable) if python_executable else _default_python()

        resolved_sim_dir = Path(sim_dir) if sim_dir is not None else find_srp_simulations_dir()
        force_builtin = os.environ.get("SRP_USE_BUILTIN_SIMULATOR", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        srp_simulations_usable = resolved_sim_dir is not None and is_modern_srp_simulations(resolved_sim_dir)
        array_field = None
        if srp_simulations_usable and not force_builtin and resolved_sim_dir is not None:
            array_field = _find_array_field(resolved_sim_dir.parent / "system_definition")
        if array_field is not None:
            logger.warning(
                "srp-simulations at %s cannot load the fixed-length array field %s; using the built-in simulator",
                resolved_sim_dir,
                array_field,
            )
        self._use_builtin = force_builtin or not srp_simulations_usable or array_field is not None
        # The built-in simulator is our own reading of system_definition; in CI it would hide a mismatch with the real one.
        if not srp_simulations_usable and not force_builtin and os.environ.get("CI", "").strip().lower() == "true":
            raise RuntimeError(
                "CI=true needs the schema-driven srp-simulations (app/main.py and app/boards.py), "
                f"but got {resolved_sim_dir}. Point SRP_SIMULATIONS_DIR at a current checkout, "
                "or set SRP_USE_BUILTIN_SIMULATOR=1 to test against the built-in simulator."
            )
        if self._use_builtin:
            sys_def = find_system_definition_dir()
            if sys_def is None:
                raise FileNotFoundError(
                    "Could not locate schema-driven srp-simulations (app/boards.py) "
                    "nor system_definition for the built-in SOME/IP simulator. "
                    "Run `git submodule update --init system_definition`, or set SRP_SIMULATIONS_DIR or SYSTEM_DEFINITION_DIR."
                )
            self._system_def_dir: Path | None = sys_def
            self.sim_dir: Path | None = resolved_sim_dir
        else:
            self._system_def_dir = None
            self.sim_dir = resolved_sim_dir

        self._owns_temp_dir = log_dir is None
        self._explicit_log_dir = Path(log_dir) if log_dir is not None else None
        self._temp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
        self._init_work_dir()

        self._proc: subprocess.Popen[bytes] | None = None
        self._last_logs: str = ""

    def _init_work_dir(self) -> None:
        if self._explicit_log_dir is not None:
            self.work_dir = self._explicit_log_dir
            self.work_dir.mkdir(parents=True, exist_ok=True)
        else:
            if self._temp_dir_obj is None:
                self._temp_dir_obj = tempfile.TemporaryDirectory(prefix="srp_sim_")
            self.work_dir = Path(self._temp_dir_obj.name)

        self.log_path = self.work_dir / "simulator.log"
        self.scenario_path = self.work_dir / "scenario.json"

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def log_offset(self) -> int:
        """Return the current byte offset of the simulator log file."""
        if self.log_path.is_file():
            return self.log_path.stat().st_size
        return len(self._last_logs.encode("utf-8"))

    def read_logs(self, start_offset: int = 0) -> str:
        return _strip_ansi(self._read_raw_logs(start_offset))

    def _read_raw_logs(self, start_offset: int = 0) -> str:
        """Return captured stdout/stderr logs from the simulator starting at byte ``start_offset``."""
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

    def wait_for_log(
        self,
        pattern: str | re.Pattern[str],
        timeout: float = 5.0,
        *,
        start_offset: int = 0,
        regex: bool = False,
        poll_interval: float = 0.05,
    ) -> str:
        """Block until ``pattern`` matches the simulator log (at or after ``start_offset``)."""
        compiled: str | re.Pattern[str] = re.compile(pattern) if (regex and isinstance(pattern, str)) else pattern
        pat_desc = compiled.pattern if isinstance(compiled, re.Pattern) else compiled
        deadline = time.monotonic() + timeout
        while True:
            chunk = self.read_logs(start_offset=start_offset)
            matched = _match_log_chunk(chunk, compiled, regex=regex)
            if matched is not None:
                return matched
            if self._proc is None:
                raise RuntimeError(
                    f"srp-simulations is not running while waiting for log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            if self._proc.poll() is not None:
                final_chunk = self.read_logs(start_offset=start_offset)
                final_match = _match_log_chunk(final_chunk, compiled, regex=regex)
                if final_match is not None:
                    return final_match
                raise RuntimeError(
                    f"srp-simulations exited (code {self._proc.returncode}) while waiting "
                    f"for log pattern {pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(final_chunk)}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out after {timeout:.1f}s waiting for simulator log pattern "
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
        compiled: str | re.Pattern[str] = re.compile(pattern) if (regex and isinstance(pattern, str)) else pattern
        pat_desc = compiled.pattern if isinstance(compiled, re.Pattern) else compiled
        deadline = time.monotonic() + timeout
        while True:
            chunk = self.read_logs(start_offset=start_offset)
            matched = _match_log_chunk(chunk, compiled, regex=regex)
            if matched is not None:
                return matched
            if self._proc is None:
                raise RuntimeError(
                    f"srp-simulations is not running while waiting for log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            if self._proc.poll() is not None:
                final_chunk = self.read_logs(start_offset=start_offset)
                final_match = _match_log_chunk(final_chunk, compiled, regex=regex)
                if final_match is not None:
                    return final_match
                raise RuntimeError(
                    f"srp-simulations exited (code {self._proc.returncode}) while waiting "
                    f"for log pattern {pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(final_chunk)}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out after {timeout:.1f}s waiting for simulator log pattern "
                    f"{pat_desc!r} (log_path={self.log_path}).\n"
                    f"Log tail:\n{_tail_snippet(chunk)}"
                )
            await asyncio.sleep(poll_interval)

    def _build_command(self) -> list[str]:
        if self._use_builtin:
            sys_def = self._resolve_sim_system_definition_dir()
            assert sys_def is not None
            cmd = [
                self.python_executable,
                "-m",
                "tests.harness.builtin_simulator",
                "--system-definition-dir",
                str(sys_def),
                "--interface-ip",
                self.interface_ip,
                "--input",
                str(self.scenario_path),
            ]
        else:
            cmd = [
                self.python_executable,
                "-m",
                "app.main",
                "--interface-ip",
                self.interface_ip,
                "--input",
                str(self.scenario_path),
            ]
        if self.loop:
            cmd.append("--loop")
        if self.services:
            cmd.extend(["--services", *self.services])
        if self.no_multicast:
            cmd.append("--no-multicast")
        cmd.extend(self.extra_args)
        return cmd

    def _is_ready(self, logs: str, expected_offers: int) -> bool:
        if "SD on" not in logs:
            return False
        if self.services:
            return all(re.search(rf"(?<!\w){re.escape(svc)}\s+\(id\s+\d+\)\s+offered at\s+", logs) is not None for svc in self.services)
        return len(_OFFERED_LINE_RE.findall(logs)) >= expected_offers

    def _resolve_sim_system_definition_dir(self) -> Path | None:
        if self._system_def_dir is not None and _has_someip_definitions(self._system_def_dir):
            return self._system_def_dir
        if self.sim_dir is not None:
            sibling = self.sim_dir.parent / "system_definition"
            if _has_someip_definitions(sibling):
                return sibling.resolve()
        return find_system_definition_dir()

    def _spawn(self) -> int:
        if self.is_running:
            if self.services:
                return len(self.services)
            return _count_defined_services(self._resolve_sim_system_definition_dir())

        if self._owns_temp_dir and self._temp_dir_obj is None:
            self._init_work_dir()
        else:
            self.work_dir.mkdir(parents=True, exist_ok=True)

        expected_offers = len(self.services) if self.services else _count_defined_services(self._resolve_sim_system_definition_dir())

        self.scenario_path.write_text(json.dumps(self.scenario, indent=2), encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        existing_pythonpath = env.get("PYTHONPATH", "")
        py_root = str(REPO_ROOT) if self._use_builtin else str(self.sim_dir)
        env["PYTHONPATH"] = f"{py_root}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else py_root

        log_fh = open(self.log_path, "wb")
        try:
            self._proc = subprocess.Popen(
                self._build_command(),
                cwd=str(self.work_dir),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            _LIVE_PROCS.add(self._proc)
        finally:
            log_fh.close()

        return expected_offers

    def start(self) -> SrpSimulatorProcess:
        """Launch the simulator and block until SD and services are offered."""
        try:
            expected_offers = self._spawn()
            deadline = time.monotonic() + self.startup_timeout
            while True:
                logs = self.read_logs()
                if self._is_ready(logs, expected_offers):
                    return self
                if self._proc is not None and self._proc.poll() is not None:
                    final_logs = self.read_logs()
                    raise RuntimeError(
                        f"srp-simulations exited early with code {self._proc.returncode} "
                        f"(log_path={self.log_path}).\nLog tail:\n{_tail_snippet(final_logs)}"
                    )
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"srp-simulations did not become ready within {self.startup_timeout:.1f}s "
                        f"(expected {expected_offers} offered services, log_path={self.log_path}).\n"
                        f"Log tail:\n{_tail_snippet(logs)}"
                    )
                time.sleep(0.05)
        except BaseException:
            self.stop()
            raise

    async def astart(self) -> SrpSimulatorProcess:
        """Async launch that yields to the event loop while waiting for readiness."""
        try:
            expected_offers = self._spawn()
            deadline = time.monotonic() + self.startup_timeout
            while True:
                logs = self.read_logs()
                if self._is_ready(logs, expected_offers):
                    return self
                if self._proc is not None and self._proc.poll() is not None:
                    final_logs = self.read_logs()
                    raise RuntimeError(
                        f"srp-simulations exited early with code {self._proc.returncode} "
                        f"(log_path={self.log_path}).\nLog tail:\n{_tail_snippet(final_logs)}"
                    )
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"srp-simulations did not become ready within {self.startup_timeout:.1f}s "
                        f"(expected {expected_offers} offered services, log_path={self.log_path}).\n"
                        f"Log tail:\n{_tail_snippet(logs)}"
                    )
                await asyncio.sleep(0.05)
        except BaseException:
            # Synchronous stop cannot be interrupted mid-cleanup by CancelledError.
            self.stop()
            raise

    def stop(self) -> None:
        """Terminate the simulator (SIGTERM -> SIGKILL) and clean up temp files."""
        proc = self._proc
        self._proc = None
        try:
            if proc is not None:
                try:
                    _terminate_process_group(proc, timeout=5.0)
                finally:
                    _LIVE_PROCS.discard(proc)
        finally:
            # Cache final logs before removing temporary files
            if self.log_path.is_file():
                try:
                    self._last_logs = self.log_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass

            if self.scenario_path.is_file():
                try:
                    self.scenario_path.unlink()
                except OSError:
                    pass

            if self._owns_temp_dir and self._temp_dir_obj is not None:
                try:
                    self._temp_dir_obj.cleanup()
                finally:
                    self._temp_dir_obj = None

    async def astop(self) -> None:
        """Async wrapper around :meth:`stop`."""
        await asyncio.to_thread(self.stop)

    def __enter__(self) -> SrpSimulatorProcess:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    async def __aenter__(self) -> SrpSimulatorProcess:
        return await self.astart()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.astop()
