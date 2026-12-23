import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal

import pytest
import uvicorn
from fastapi import FastAPI
from starlette.types import Receive, Scope, Send

from logline import RequestLineMiddleware, configure
from logline.lifespan import LIFESPAN_LOGGER_NAME
from logline.standard import BASE_KEYS
from logline.testing import LogStream
from tests.support.apps import build_app
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs
from tests.support.serving import send_a_malformed_websocket_upgrade, serve

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_FAILURE_MESSAGE = "lifespan failure message"

type App = Callable[[Scope, Receive, Send], Awaitable[None]]


def _starlette_app(*, fail_at_startup: bool) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        if fail_at_startup:
            raise RuntimeError(_FAILURE_MESSAGE)
        yield
        raise RuntimeError(_FAILURE_MESSAGE)

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(RequestLineMiddleware)
    return app


async def _reports_startup_failure_outside_an_exception(
    scope: Scope, receive: Receive, send: Send
) -> None:
    await receive()
    await send({"type": "lifespan.startup.failed", "message": _FAILURE_MESSAGE})


async def _reports_shutdown_failure_outside_an_exception(
    scope: Scope, receive: Receive, send: Send
) -> None:
    await receive()
    await send({"type": "lifespan.startup.complete"})
    await receive()
    await send({"type": "lifespan.shutdown.failed", "message": _FAILURE_MESSAGE})


async def _raises_after_receiving_startup(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    raise RuntimeError(_FAILURE_MESSAGE)


async def _raises_after_receiving_shutdown(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    await send({"type": "lifespan.startup.complete"})
    await receive()
    raise RuntimeError(_FAILURE_MESSAGE)


async def _answers_the_lifespan(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    await send({"type": "lifespan.startup.complete"})
    await receive()
    await send({"type": "lifespan.shutdown.complete"})


async def _raises_after_completing_startup(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    await send({"type": "lifespan.startup.complete"})
    raise RuntimeError(_FAILURE_MESSAGE)


async def _raises_before_receiving_startup(scope: Scope, receive: Receive, send: Send) -> None:
    raise RuntimeError(_FAILURE_MESSAGE)


def _behind_the_middleware(app: App) -> RequestLineMiddleware:
    return RequestLineMiddleware(app)


def _serve_lifespan(app: App, lifespan: Literal["on", "auto"]) -> None:
    # A failed startup exits the process in recent uvicorn; older releases return from `serve`.
    with contextlib.suppress(SystemExit):
        serve(uvicorn.Config(app, log_config=None, lifespan=lifespan))


def _events(logs: LogStream, logger: str) -> list[object]:
    return [line["event"] for line in logs.of_logger(logger)]


@pytest.mark.parametrize(
    ("app", "events"),
    [
        pytest.param(
            _starlette_app(fail_at_startup=True),
            ["app_startup.failed"],
            id="startup failed by message",
        ),
        pytest.param(
            _starlette_app(fail_at_startup=False),
            ["app_startup.completed", "app_shutdown.failed"],
            id="shutdown failed by message",
        ),
        pytest.param(
            _behind_the_middleware(_raises_after_receiving_startup),
            ["app_startup.failed"],
            id="raised after startup was received",
        ),
        pytest.param(
            _behind_the_middleware(_raises_after_receiving_shutdown),
            ["app_startup.completed", "app_shutdown.failed"],
            id="raised after shutdown was received",
        ),
    ],
)
def test_a_failed_lifespan_phase_is_one_error_line_with_its_traceback(
    captured_logs: CapturedLogs, app: App, events: list[str]
) -> None:
    """SERVER-2, SERVER-6."""
    configure("lifespan-service")

    _serve_lifespan(app, "on")

    logs = captured_logs()
    assert _events(logs, LIFESPAN_LOGGER_NAME) == events
    finished = "server_process.finished" in _events(logs, UVICORN_ERROR_LOGGER)
    assert finished is ("app_startup.failed" not in events)
    failed = logs.of_logger(LIFESPAN_LOGGER_NAME)[-1]
    assert failed["level"] == "error"
    assert failed["error_type"] == "RuntimeError"
    assert str(failed["exception"]).startswith("Traceback (most recent call last):")
    assert failed.keys() <= {*BASE_KEYS, "error_type", "exception"}
    assert "uvicorn.unknown_record" not in _events(logs, UVICORN_ERROR_LOGGER)


@pytest.mark.parametrize(
    ("app", "event"),
    [
        pytest.param(
            _reports_startup_failure_outside_an_exception, "app_startup.failed", id="startup"
        ),
        pytest.param(
            _reports_shutdown_failure_outside_an_exception, "app_shutdown.failed", id="shutdown"
        ),
    ],
)
def test_a_failure_reported_outside_an_exception_has_neither_error_type_nor_traceback(
    captured_logs: CapturedLogs, app: App, event: str
) -> None:
    """SERVER-7."""
    configure("lifespan-service")

    _serve_lifespan(_behind_the_middleware(app), "on")

    logs = captured_logs()
    failed = logs.of_logger(LIFESPAN_LOGGER_NAME)[-1]
    assert failed["event"] == event
    assert failed["level"] == "error"
    assert failed.keys() == BASE_KEYS
    assert "uvicorn.unknown_record" not in _events(logs, UVICORN_ERROR_LOGGER)


def test_an_exception_after_a_phase_was_answered_writes_no_failed_line(
    captured_logs: CapturedLogs,
) -> None:
    """SERVER-6."""
    configure("lifespan-service")

    _serve_lifespan(_behind_the_middleware(_raises_after_completing_startup), "on")

    assert _events(captured_logs(), LIFESPAN_LOGGER_NAME) == ["app_startup.completed"]


def test_an_exception_before_startup_was_received_writes_no_lifespan_line(
    captured_logs: CapturedLogs,
) -> None:
    """SERVER-9."""
    configure("lifespan-service")

    _serve_lifespan(_behind_the_middleware(_raises_before_receiving_startup), "auto")

    assert captured_logs().of_logger(LIFESPAN_LOGGER_NAME) == []


@pytest.mark.parametrize(
    ("logger", "drive"),
    [
        pytest.param(
            LIFESPAN_LOGGER_NAME,
            lambda: _serve_lifespan(build_app(), "on"),
            id=LIFESPAN_LOGGER_NAME,
        ),
        pytest.param(
            UVICORN_ERROR_LOGGER,
            lambda: send_a_malformed_websocket_upgrade("websockets-sansio"),
            id=UVICORN_ERROR_LOGGER,
        ),
    ],
)
def test_below_the_root_level_a_logger_writes_no_line(
    captured_logs: CapturedLogs,
    monkeypatch: pytest.MonkeyPatch,
    logger: str,
    drive: Callable[[], None],
) -> None:
    """SERVER-4, SERVER-11."""
    monkeypatch.setenv("LOG_LEVEL", "warning")
    configure("lifespan-service")

    drive()

    assert captured_logs().of_logger(logger) == []


def test_a_completed_lifespan_is_one_info_line_for_each_phase(
    captured_logs: CapturedLogs,
) -> None:
    """SERVER-6."""
    configure("lifespan-service")

    _serve_lifespan(build_app(), "on")

    lines = captured_logs().of_logger(LIFESPAN_LOGGER_NAME)
    assert [(line["level"], line["event"]) for line in lines] == [
        ("info", "app_startup.completed"),
        ("info", "app_shutdown.completed"),
    ]
    assert all(line.keys() == BASE_KEYS for line in lines)


@pytest.mark.parametrize(
    ("app", "events"),
    [
        pytest.param(
            _answers_the_lifespan,
            ["server_process.started", "server_shutdown.started", "server_process.finished"],
            id="completed",
        ),
        pytest.param(
            _raises_after_receiving_startup,
            ["server_process.started"],
            id="startup failed",
        ),
        pytest.param(
            _raises_after_receiving_shutdown,
            ["server_process.started", "server_shutdown.started", "server_process.finished"],
            id="shutdown failed",
        ),
    ],
)
def test_an_app_without_the_middleware_writes_no_lifespan_line(
    captured_logs: CapturedLogs, app: App, events: list[str]
) -> None:
    """SERVER-10."""
    configure("lifespan-service")

    _serve_lifespan(app, "on")

    logs = captured_logs()
    assert not [line for line in logs.all() if str(line["event"]).startswith("app_")]
    assert _events(logs, UVICORN_ERROR_LOGGER) == events
