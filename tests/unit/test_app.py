from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from loguru import logger

pytestmark = pytest.mark.unit

DEEP_NESTING = 40_000
SID = "browser"
REQUEST = "Requesting event data"
JSON_HEADERS = {"Content-Type": "application/json"}
PARACHUTE_ROUTE = "/recoveryservice/openreefedparachute"
FOREIGN_ORIGIN = "https://evil.example"


def make_tagged_value(service_slug: str) -> Any:
    return lambda event_slug: f"{service_slug}.{event_slug}"


@pytest.fixture(scope="module")
def app_module(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    root_logger = logging.getLogger()
    handlers, level = root_logger.handlers[:], root_logger.level
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("SRP_LOGS_DIR", str(tmp_path_factory.mktemp("logs")))
        yield importlib.import_module("api.app")
    root_logger.handlers, root_logger.level = handlers, level


@pytest.fixture
def logged() -> Iterator[list[tuple[str, type[BaseException] | None]]]:
    records: list[tuple[str, type[BaseException] | None]] = []
    sink_id = logger.add(
        lambda message: records.append((message.record["message"], message.record["exception"] and message.record["exception"].type))
    )
    yield records
    logger.remove(sink_id)


def test_should_answer_422_when_the_json_body_nests_far_too_deeply(app_module: ModuleType):
    # given
    client, method = next((client, method) for client in app_module.clients for method in client.spec.methods if method.in_type != "void")
    body = f'{{"{method.slug}": ' + '{"a": ' * DEEP_NESTING + "1" + "}" * DEEP_NESTING + "}"
    expected = (422, {"error": "the body is not valid JSON: the JSON nests too deeply"})

    # when
    response = TestClient(app_module.asgi_app).post(f"/{client.spec.slug}/{method.slug}", content=body, headers=JSON_HEADERS)

    # then
    assert (response.status_code, response.json()) == expected


async def test_should_answer_every_live_event_with_its_own_value_when_a_browser_polls_it(
    app_module: ModuleType, monkeypatch: pytest.MonkeyPatch
):
    # given
    emitted: list[tuple[str, str, Any]] = []

    async def capture_emit(event: str, data: Any, to: str, namespace: str) -> None:
        emitted.append((namespace, event, data))

    monkeypatch.setattr(app_module.sio, "emit", capture_emit)
    for client in app_module.clients:
        monkeypatch.setattr(client, "value", make_tagged_value(client.spec.slug))
    expected = [
        (f"/{client.spec.slug}", event.slug, {"event_name": event.slug, "response": f"{client.spec.slug}.{event.slug}"})
        for client in app_module.clients
        for event in client.spec.events
    ]

    # when
    for client in app_module.clients:
        for event in client.spec.events:
            await app_module.sio.handlers[f"/{client.spec.slug}"][event.slug](SID, REQUEST)

    # then
    assert emitted == expected


def test_should_answer_415_when_a_command_body_is_not_declared_as_json(app_module: ModuleType):
    # given
    expected = (415, {"error": "the body must be sent as application/json"})

    # when
    response = TestClient(app_module.asgi_app).post(
        PARACHUTE_ROUTE, content="{}", headers={"Content-Type": "text/plain", "Origin": FOREIGN_ORIGIN}
    )

    # then
    assert (response.status_code, response.json()) == expected


def test_should_refuse_the_cors_preflight_when_a_command_comes_from_a_foreign_origin(app_module: ModuleType):
    # given
    preflight_headers = {
        "Origin": FOREIGN_ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    expected = (400, None)

    # when
    response = TestClient(app_module.asgi_app).options(PARACHUTE_ROUTE, headers=preflight_headers)

    # then
    assert (response.status_code, response.headers.get("access-control-allow-origin")) == expected


def test_should_keep_the_traceback_when_a_stdlib_logger_logs_an_exception(
    app_module: ModuleType, logged: list[tuple[str, type[BaseException] | None]]
):
    # given
    expected = [("send failed", OSError)]

    # when
    try:
        raise OSError("socket closed")
    except OSError:
        logging.getLogger("someipy").exception("send failed")

    # then
    assert logged == expected
