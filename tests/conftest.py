"""Shared pytest fixtures for srp-app unit, integration, and E2E test suites."""

from __future__ import annotations

import logging
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.harness import (  # noqa: E402
    SrpBackendProcess,
    SrpSimulatorProcess,
    SrpWebProxyServer,
    find_free_port,
    find_srp_simulations_dir,
    find_system_definition_dir,
)

logger = logging.getLogger(__name__)
_DEFAULT_SD_PORT = 30490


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
        msg = (
            "Neither srp-simulations nor system_definition repository was found "
            "(set SRP_SIMULATIONS_DIR / SYSTEM_DEFINITION_DIR or clone sibling repos)."
        )
        if os.environ.get("CI", "").strip().lower() == "true":
            pytest.fail(msg)
        pytest.skip(msg)
    return path


@pytest.fixture(scope="session")
def system_definition_dir() -> Path:
    path = find_system_definition_dir()
    if path is None:
        msg = (
            "system_definition repository not found "
            "(set SYSTEM_DEFINITION_DIR or clone sibling repo)"
        )
        if os.environ.get("CI") == "true":
            pytest.fail(f"{msg} (CI=true forbids skipping contract checks)")
        pytest.skip(msg)
    return path


@pytest.fixture
def free_port() -> int:
    return find_free_port()


@pytest.fixture
def _harness_teardown_registry() -> Iterator[dict[str, list[Any]]]:
    """Ensure spawned harness resources tear down strictly in order: web_proxy -> backend -> simulator."""
    registry: dict[str, list[Any]] = {
        "web_proxy": [],
        "backend": [],
        "simulator": [],
    }
    try:
        yield registry
    finally:
        errors: list[Exception] = []
        for bucket in ("web_proxy", "backend", "simulator"):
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


@pytest.fixture
def web_proxy_factory(
    _harness_teardown_registry: dict[str, list[Any]],
) -> Iterator[Callable[..., SrpWebProxyServer]]:
    """Factory fixture spawning threaded SrpWebProxyServer instances cleaned up on teardown."""
    spawned: list[SrpWebProxyServer] = []

    def _create(
        backend_base_url: str,
        *,
        admin_password: str = "srp-admin",
        static_dir: Path | None = None,
        start: bool = True,
        **kwargs: Any,
    ) -> SrpWebProxyServer:
        proxy = SrpWebProxyServer(
            backend_base_url=backend_base_url,
            static_dir=static_dir,
            admin_password=admin_password,
            **kwargs,
        )
        spawned.append(proxy)
        _harness_teardown_registry["web_proxy"].append(proxy)
        if start:
            proxy.start()
        return proxy

    yield _create


@pytest.fixture(scope="module")
def live_someip_stack(
    tmp_path_factory: pytest.TempPathFactory,
    srp_simulations_dir: Path,
) -> Iterator[LiveSomeIpStack]:
    """Module-scoped loopback SOME/IP stack (all 17 simulated services + backend)."""
    work_dir = tmp_path_factory.mktemp("live_someip_stack")
    with start_live_someip_stack(work_dir=work_dir) as stack:
        yield stack
