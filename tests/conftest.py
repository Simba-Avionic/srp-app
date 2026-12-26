"""Shared pytest fixtures for srp-app unit, integration, and E2E test suites."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import socketio

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.harness import (  # noqa: E402
    SrpBackendProcess,
    SrpSimulatorProcess,
    find_srp_simulations_dir,
    find_system_definition_dir,
)
from tests.manifest_helpers import ecu_calls, typed  # noqa: E402

logger = logging.getLogger(__name__)
_DEFAULT_SD_PORT = 30490
SYSTEM_DEFINITION_HINT = "run `git submodule update --init system_definition` (or set SYSTEM_DEFINITION_DIR)"


@dataclass
class LiveSomeIpStack:
    """Container holding a live loopback SOME/IP simulator + srp-app backend pair."""

    sim: SrpSimulatorProcess
    backend: SrpBackendProcess

    @property
    def base_url(self) -> str:
        return self.backend.base_url

    @property
    def csv_dir(self) -> Path:
        return self.backend.csv_dir

    @property
    def csv_path(self) -> Path:
        return self.backend.csv_path


@contextmanager
def start_live_someip_stack(
    *,
    scenario: dict[str, Any] | None = None,
    services: list[str] | None = None,
    loop: bool = True,
    work_dir: Path | None = None,
    sim_interface_ip: str = "127.0.0.2",
    backend_interface_ip: str = "127.0.0.1",
    sd_port: int = _DEFAULT_SD_PORT,
) -> Iterator[LiveSomeIpStack]:
    """Context manager launching a simulator + backend pair on loopback SOME/IP.

    Teardown order is strictly ``backend -> simulator`` so the backend stops cleanly
    before the simulator withdraws SOME/IP offers.
    """
    if sd_port != _DEFAULT_SD_PORT:
        raise ValueError(
            f"Non-default sd_port={sd_port} is not supported by srp-simulations "
            f"(fixed to {_DEFAULT_SD_PORT} in srp-simulations/config.json); refusing to "
            f"launch desynchronized simulator/backend stack."
        )

    sim_log_dir = (work_dir / "sim") if work_dir is not None else None
    backend_log_dir = (work_dir / "backend_logs") if work_dir is not None else None
    backend_csv_dir = (work_dir / "backend_csv") if work_dir is not None else None

    sim = SrpSimulatorProcess(
        scenario=scenario,
        services=services,
        interface_ip=sim_interface_ip,
        loop=loop,
        log_dir=sim_log_dir,
    )
    backend: SrpBackendProcess | None = None
    try:
        sim.start()
        backend = SrpBackendProcess(
            interface_ip=backend_interface_ip,
            sd_port=sd_port,
            csv_dir=backend_csv_dir,
            log_dir=backend_log_dir,
        )
        backend.start()
        yield LiveSomeIpStack(sim=sim, backend=backend)
    finally:
        errors: list[Exception] = []
        if backend is not None:
            try:
                backend.stop()
            except Exception as exc:
                logger.exception("Error stopping backend during stack teardown")
                errors.append(exc)
        try:
            sim.stop()
        except Exception as exc:
            logger.exception("Error stopping simulator during stack teardown")
            errors.append(exc)
        if errors:
            raise errors[0]


ECU_CALL_WAIT_S = 5.0
# How long to watch the simulator log for a call that must not come.
NO_CALL_WAIT_S = 0.5
ECU_LOG_POLL_S = 0.05
HTTP_TIMEOUT_S = 15.0


async def post_commands(
    stack: LiveSomeIpStack,
    posts: list[tuple[str, dict[str, Any] | bytes]],
    expected_calls: list[str],
    *,
    at_once: bool = True,
) -> tuple[list[tuple[int, Any]], list[str]]:
    """POST each (path, JSON body or raw bytes); return every (status, typed body) and the sorted calls the simulator logged.

    Waits until ``expected_calls`` are all logged (or ECU_CALL_WAIT_S passes), so an extra call shows up in the result.
    """
    offset = stack.sim.log_offset()
    async with httpx.AsyncClient(base_url=stack.base_url, timeout=HTTP_TIMEOUT_S) as client:
        if at_once:
            responses = list(await asyncio.gather(*(_post(client, path, body) for path, body in posts)))
        else:
            responses = [await _post(client, path, body) for path, body in posts]
    calls = await _logged_calls(stack, offset, expected_calls)
    return [(response.status_code, typed(response.json())) for response in responses], sorted(calls)


async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any] | bytes) -> httpx.Response:
    if isinstance(body, bytes):
        return await client.post(path, content=body, headers={"Content-Type": "application/json"})
    return await client.post(path, json=body)


async def _logged_calls(stack: LiveSomeIpStack, offset: int, expected_calls: list[str]) -> list[str]:
    wanted = sorted(expected_calls)
    deadline = time.monotonic() + (ECU_CALL_WAIT_S if wanted else NO_CALL_WAIT_S)
    while True:
        calls = ecu_calls(stack.sim.read_logs(start_offset=offset))
        if (wanted and len(calls) >= len(wanted)) or time.monotonic() > deadline:
            return calls
        await asyncio.sleep(ECU_LOG_POLL_S)


POLL_REQUEST = "Requesting event data"
POLL_REPLY_WAIT_S = 0.5
POLL_PAUSE_S = 0.15


def has_value(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("response") is not None


async def poll_events(
    base_url: str,
    events: Iterable[tuple[str, str]],
    *,
    accept: Callable[[tuple[str, str], Any], bool] = lambda _key, payload: has_value(payload),
    timeout: float = 12.0,
    stack: LiveSomeIpStack | None = None,
) -> dict[tuple[str, str], Any]:
    """Poll each (namespace, event slug) over one Socket.IO client until ``accept`` takes its reply; return the accepted replies."""
    wanted = list(dict.fromkeys(events))
    namespaces = sorted({namespace for namespace, _ in wanted})
    client = socketio.AsyncClient(reconnection=False, logger=False, engineio_logger=False)
    accepted: dict[tuple[str, str], Any] = {}
    latest: dict[tuple[str, str], Any] = {}
    server_errors: list[tuple[str, Any]] = []
    replied = asyncio.Event()

    def _on_reply(key: tuple[str, str]) -> Callable[[Any], None]:
        def _handler(payload: Any) -> None:
            latest[key] = payload
            if accept(key, payload):
                accepted[key] = payload
            replied.set()

        return _handler

    def _on_error(namespace: str) -> Callable[[Any], None]:
        def _handler(payload: Any) -> None:
            server_errors.append((namespace, payload))
            replied.set()

        return _handler

    for key in wanted:
        client.on(key[1], _on_reply(key), namespace=key[0])
    for namespace in namespaces:
        client.on("event_error", _on_error(namespace), namespace=namespace)

    try:
        await client.connect(base_url, namespaces=namespaces, transports=["websocket"])
        deadline = time.monotonic() + timeout
        while len(accepted) < len(wanted) and time.monotonic() < deadline:
            if stack is not None:
                _check_stack_alive(stack)
            if server_errors:
                raise RuntimeError(f"Server emitted event_error: {server_errors!r}")
            replied.clear()
            for namespace, event_slug in wanted:
                if (namespace, event_slug) not in accepted:
                    await client.emit(event_slug, POLL_REQUEST, namespace=namespace)
            with suppress(TimeoutError):
                await asyncio.wait_for(replied.wait(), timeout=POLL_REPLY_WAIT_S)
            await asyncio.sleep(POLL_PAUSE_S)
        if server_errors:
            raise RuntimeError(f"Server emitted event_error: {server_errors!r}")
        missing = {key: latest.get(key) for key in wanted if key not in accepted}
        if missing:
            raise TimeoutError(f"Timed out after {timeout:.1f}s polling Socket.IO; not accepted (last reply): {missing!r}")
        return accepted
    finally:
        if client.connected:
            await client.disconnect()


def _check_stack_alive(stack: LiveSomeIpStack) -> None:
    if not stack.sim.is_running:
        raise RuntimeError(f"The simulator exited unexpectedly.\nRecent simulator logs:\n{stack.sim.read_logs()[-2000:]}")
    if not stack.backend.is_running:
        raise RuntimeError(f"The backend exited unexpectedly.\nRecent backend logs:\n{stack.backend.read_logs()[-2000:]}")


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def srp_simulations_dir() -> Path | None:
    """Return modern srp-simulations dir if available, or None to use the built-in simulator.

    Fails loudly when ``CI=true`` if neither a modern ``srp-simulations`` checkout
    nor ``system_definition`` is available (never silently skips in CI).
    """
    path = find_srp_simulations_dir()
    sys_def = find_system_definition_dir()
    if path is None and sys_def is None:
        msg = f"system_definition not found and no srp-simulations checkout given; {SYSTEM_DEFINITION_HINT}"
        if os.environ.get("CI", "").strip().lower() == "true":
            pytest.fail(msg)
        pytest.skip(msg)
    return path


@pytest.fixture(scope="session")
def system_definition_dir() -> Path:
    path = find_system_definition_dir()
    if path is None:
        msg = f"system_definition not found; {SYSTEM_DEFINITION_HINT}"
        if os.environ.get("CI") == "true":
            pytest.fail(f"{msg} (CI=true forbids skipping contract checks)")
        pytest.skip(msg)
    return path


@pytest.fixture
def _harness_teardown_registry() -> Iterator[dict[str, list[Any]]]:
    """Ensure spawned harness resources tear down strictly in order: backend -> simulator."""
    registry: dict[str, list[Any]] = {
        "backend": [],
        "simulator": [],
    }
    try:
        yield registry
    finally:
        errors: list[Exception] = []
        for bucket in ("backend", "simulator"):
            for inst in reversed(registry[bucket]):
                try:
                    inst.stop()
                except Exception as exc:
                    logger.exception(
                        "Error stopping %s harness resource %r during teardown",
                        bucket,
                        inst,
                    )
                    errors.append(exc)
        if errors:
            raise errors[0]


@pytest.fixture
def sim_factory(
    tmp_path: Path,
    srp_simulations_dir: Path,
    _harness_teardown_registry: dict[str, list[Any]],
) -> Iterator[Callable[..., SrpSimulatorProcess]]:
    """Factory fixture spawning SrpSimulatorProcess instances cleaned up on teardown."""
    spawned: list[SrpSimulatorProcess] = []

    def _create(
        *,
        scenario: dict[str, Any] | None = None,
        services: list[str] | None = None,
        interface_ip: str = "127.0.0.2",
        loop: bool = True,
        start: bool = True,
        **kwargs: Any,
    ) -> SrpSimulatorProcess:
        idx = len(spawned)
        log_dir = kwargs.pop("log_dir", tmp_path / f"sim_{idx}")
        sim = SrpSimulatorProcess(
            scenario=scenario,
            services=services,
            interface_ip=interface_ip,
            loop=loop,
            log_dir=log_dir,
            sim_dir=srp_simulations_dir,
            **kwargs,
        )
        spawned.append(sim)
        _harness_teardown_registry["simulator"].append(sim)
        if start:
            sim.start()
        return sim

    yield _create


@pytest.fixture
def backend_factory(
    tmp_path: Path,
    _harness_teardown_registry: dict[str, list[Any]],
) -> Iterator[Callable[..., SrpBackendProcess]]:
    """Factory fixture spawning SrpBackendProcess instances cleaned up on teardown."""
    spawned: list[SrpBackendProcess] = []

    def _create(
        *,
        port: int | None = None,
        interface_ip: str = "127.0.0.1",
        multicast_group: str = "224.224.224.245",
        sd_port: int = _DEFAULT_SD_PORT,
        start: bool = True,
        **kwargs: Any,
    ) -> SrpBackendProcess:
        idx = len(spawned)
        csv_dir = kwargs.pop("csv_dir", tmp_path / f"backend_{idx}_csv")
        log_dir = kwargs.pop("log_dir", tmp_path / f"backend_{idx}_logs")
        backend = SrpBackendProcess(
            port=port,
            interface_ip=interface_ip,
            multicast_group=multicast_group,
            sd_port=sd_port,
            csv_dir=csv_dir,
            log_dir=log_dir,
            **kwargs,
        )
        spawned.append(backend)
        _harness_teardown_registry["backend"].append(backend)
        if start:
            backend.start()
        return backend

    yield _create


@pytest.fixture(scope="module")
def live_someip_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Path,
) -> Iterator[LiveSomeIpStack]:
    """Module-scoped loopback SOME/IP stack (every simulated service + backend)."""
    work_dir = tmp_path_factory.mktemp("live_someip_stack")
    with start_live_someip_stack(work_dir=work_dir) as stack:
        yield stack
