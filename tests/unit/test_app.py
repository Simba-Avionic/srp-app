from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator
from types import ModuleType

import pytest
from fastapi.testclient import TestClient
from loguru import logger

pytestmark = pytest.mark.unit

DEEP_NESTING = 40_000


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
    response = TestClient(app_module.asgi_app).post(f"/{client.spec.slug}/{method.slug}", content=body)

    # then
    assert (response.status_code, response.json()) == expected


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
