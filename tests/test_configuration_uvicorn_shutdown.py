import asyncio

import pytest
import uvicorn
from websockets.asyncio.client import connect

from logline import configure
from logline.standard import BASE_KEYS
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs
from tests.support.raw_app import HELD_PATH, HELD_SOCKET_PATH, RawApp
from tests.support.serving import HTTP_IMPLEMENTATIONS, WrittenEvents, serve_with_server

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_WAITING = "server_shutdown.waiting"


async def _start_held_request(base_url: str, app: RawApp) -> asyncio.StreamWriter:
    host, port = base_url.removeprefix("http://").split(":")
    _, writer = await asyncio.open_connection(host, int(port))
    writer.write(f"GET {HELD_PATH} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
    await writer.drain()
    await app.entered.wait()
    return writer


def _stop_with_work_left(
    http: str, *, open_websocket: bool, timeout_graceful_shutdown: int | None
) -> None:
    """Stop a server that still has a background task and, if asked, an open WebSocket."""

    app = RawApp()
    config = uvicorn.Config(
        app,
        log_config=None,
        lifespan="off",
        http=http,
        timeout_graceful_shutdown=timeout_graceful_shutdown,
    )

    async def exercise(base_url: str, server: uvicorn.Server) -> None:
        with WrittenEvents(UVICORN_ERROR_LOGGER) as written:
            try:
                await _hold_and_stop(server, app, written, base_url, open_websocket)
            finally:
                app.release.set()

    serve_with_server(config, exercise)


async def _hold_and_stop(
    server: uvicorn.Server,
    app: RawApp,
    written: WrittenEvents,
    base_url: str,
    open_websocket: bool,
) -> None:
    held_connection = await _start_held_request(base_url, app)
    if not open_websocket:
        held_connection.close()
        server.should_exit = True
        await written.seen("server_shutdown.timed_out").wait()
        return
    async with connect(base_url.replace("http", "ws") + HELD_SOCKET_PATH):
        server.should_exit = True
        await written.seen(_WAITING, "connections").wait()
        held_connection.close()
        await written.seen(_WAITING, "background_tasks").wait()


@pytest.mark.parametrize("http", HTTP_IMPLEMENTATIONS)
def test_a_graceful_stop_with_an_open_websocket_and_a_background_task_logs_only_literal_lines(
    captured_logs: CapturedLogs, http: str
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    _stop_with_work_left(http, open_websocket=True, timeout_graceful_shutdown=None)

    lines = captured_logs().of_logger(UVICORN_ERROR_LOGGER)
    assert [(line["level"], line["event"]) for line in lines if line["event"] == _WAITING] == [
        ("info", _WAITING),
        ("info", _WAITING),
    ]
    assert [line["reason"] for line in lines if line["event"] == _WAITING] == [
        "connections",
        "background_tasks",
    ]
    assert all(line.keys() <= {*BASE_KEYS, "reason"} for line in lines)
    assert {line["event"] for line in lines} == {
        "server_process.started",
        "server_shutdown.started",
        _WAITING,
        "server_process.finished",
    }


@pytest.mark.parametrize("http", HTTP_IMPLEMENTATIONS)
def test_a_stop_that_outlasts_the_graceful_timeout_logs_the_cancelled_task_count(
    captured_logs: CapturedLogs, http: str
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    _stop_with_work_left(http, open_websocket=False, timeout_graceful_shutdown=1)

    (line,) = [
        line
        for line in captured_logs().of_logger(UVICORN_ERROR_LOGGER)
        if line["event"] == "server_shutdown.timed_out"
    ]
    assert line["level"] == "error"
    assert line["task_count"] == 1
    assert line.keys() == {*BASE_KEYS, "task_count"}
