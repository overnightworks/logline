import asyncio
import contextlib
import json
import logging
import os
import socket
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from logline import configure
from logline.lifespan import LIFESPAN_LOGGER_NAME
from logline.standard import BASE_KEYS
from logline.testing import LogLine, LogStream
from tests.support.apps import (
    WEBSOCKET_CLIENT_CLOSES_PATH,
    WEBSOCKET_CLOSED_PATH,
    WEBSOCKET_DENIED_PATH,
    WEBSOCKET_DENIED_STATUS,
    build_app,
)
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs, session_lines
from tests.support.raw_app import (
    HELD_PATH,
    NO_COMPLETION_PATH,
    NO_START_PATH,
    RETURNS_VALUE_PATH,
    RawApp,
)
from tests.support.serving import (
    HTTP_IMPLEMENTATIONS,
    WrittenEvents,
    send_a_malformed_websocket_upgrade,
    send_a_raw_request_answered_with_400,
    serve,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_LOCAL_HOST = "127.0.0.1"
# TEST-NET-1 (RFC 5737): no local interface owns it, so binding fails without any network.
_UNOWNED_HOST = "203.0.113.1"
_REQUEST_SECRET = "request-secret"


def _content_of(line: LogLine) -> str:
    """The line without its timestamp and traceback, which no host, port or path should reach."""
    return json.dumps({key: value for key, value in line.items() if key not in {"ts", "exception"}})


def _serve_bind_failure(host: str, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(build_app(), host=host, port=port, log_config=None))
    serving = server.serve()
    with pytest.raises(SystemExit):
        asyncio.run(serving)


def _occupied_port_failure() -> tuple[str, ...]:
    with socket.socket() as occupant:
        occupant.bind((_LOCAL_HOST, 0))
        occupant.listen()
        port = occupant.getsockname()[1]
        _serve_bind_failure(_LOCAL_HOST, port)
    return (str(port),)


def _unowned_address_failure() -> tuple[str, ...]:
    _serve_bind_failure(_UNOWNED_HOST, 0)
    return ()


def _malformed_request() -> tuple[str, ...]:
    async def exercise(base_url: str) -> None:
        await send_a_raw_request_answered_with_400(
            base_url, lambda _host: f"not an http request {_REQUEST_SECRET}\r\n\r\n"
        )

    serve(uvicorn.Config(build_app(), log_config=None), exercise)
    return ()


def _unsupported_upgrade() -> tuple[str, ...]:
    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/items/1", headers={"Connection": "upgrade", "Upgrade": "h2c"})

    serve(uvicorn.Config(build_app(), log_config=None), exercise)
    return ()


def _http_app_exception() -> tuple[str, ...]:
    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            answer = await client.get("/boom", headers={"x-secret": _REQUEST_SECRET})
            assert answer.status_code == 500

    serve(uvicorn.Config(build_app(), log_config=None), exercise)
    return ()


def _websocket_app_exception(implementation: str) -> Callable[[], tuple[str, ...]]:
    def drive() -> tuple[str, ...]:
        async def exercise(base_url: str) -> None:
            async with connect(base_url.replace("http", "ws") + "/ws-boom") as websocket:
                with pytest.raises(ConnectionClosed):
                    await websocket.recv()

        serve(uvicorn.Config(build_app(), log_config=None, ws=implementation), exercise)
        return ()

    return drive


def _invalid_utf8_frame() -> tuple[str, ...]:
    async def exercise(base_url: str) -> None:
        url = base_url.replace("http", "ws") + WEBSOCKET_CLIENT_CLOSES_PATH
        async with connect(url) as websocket:
            await websocket.send(b"\xff\xfe", text=True)
            await websocket.wait_closed()

    serve(uvicorn.Config(build_app(), log_config=None, ws="websockets-sansio"), exercise)
    return ()


def _raw_app_request(http: str, path: str) -> Callable[[], tuple[str, ...]]:
    def drive() -> tuple[str, ...]:
        async def exercise(base_url: str) -> None:
            async with httpx.AsyncClient(base_url=base_url) as client:
                with contextlib.suppress(httpx.HTTPError):
                    await client.get(path)

        config = uvicorn.Config(RawApp(), log_config=None, lifespan="off", http=http)
        serve(config, exercise)
        return ()

    return drive


def _concurrency_refusal(http: str) -> Callable[[], tuple[str, ...]]:
    def drive() -> tuple[str, ...]:
        app = RawApp()

        async def exercise(base_url: str) -> None:
            async with httpx.AsyncClient(base_url=base_url) as client:
                held = asyncio.create_task(client.get(HELD_PATH))
                await app.entered.wait()
                assert (await client.get("/")).status_code == 503
                app.release.set()
                await held

        config = uvicorn.Config(
            app, log_config=None, lifespan="off", http=http, limit_concurrency=2
        )
        serve(config, exercise)
        return ()

    return drive


def _failure_cases(http: str) -> list[object]:
    return [
        pytest.param(
            _raw_app_request(http, NO_START_PATH),
            "error",
            {"event": "asgi_app.contract_broken", "reason": "response_not_started"},
            False,
            id=f"app returns without a response, {http}",
        ),
        pytest.param(
            _raw_app_request(http, NO_COMPLETION_PATH),
            "error",
            {"event": "asgi_app.contract_broken", "reason": "response_not_completed"},
            False,
            id=f"app returns before the response is complete, {http}",
        ),
        pytest.param(
            _raw_app_request(http, RETURNS_VALUE_PATH),
            "error",
            {"event": "asgi_app.contract_broken", "reason": "value_returned"},
            False,
            id=f"app returns a value, {http}",
        ),
        pytest.param(
            _concurrency_refusal(http),
            "warning",
            {"event": "http_request.refused", "reason": "concurrency_limit"},
            False,
            id=f"concurrency limit exceeded, {http}",
        ),
    ]


@pytest.mark.parametrize(
    ("drive", "level", "expected", "has_traceback"),
    [
        *[case for http in HTTP_IMPLEMENTATIONS for case in _failure_cases(http)],
        pytest.param(
            _occupied_port_failure,
            "error",
            {"event": "server_bind.failed", "reason": "port_taken", "error_type": "OSError"},
            False,
            id="occupied port",
        ),
        pytest.param(
            _unowned_address_failure,
            "error",
            {"event": "server_bind.failed", "reason": "os_error", "error_type": "OSError"},
            False,
            id="other bind error",
        ),
        pytest.param(
            _malformed_request,
            "warning",
            {"event": "http_request.refused", "reason": "invalid_request"},
            False,
            id="malformed request",
        ),
        pytest.param(
            _unsupported_upgrade,
            "warning",
            {"event": "http_request.refused", "reason": "unsupported_upgrade"},
            False,
            id="unsupported upgrade",
        ),
        pytest.param(
            _http_app_exception,
            "error",
            {"event": "asgi_app.failed", "error_type": "RuntimeError"},
            True,
            id="http app exception",
        ),
        pytest.param(
            _invalid_utf8_frame,
            "error",
            {"event": "websocket_frame.refused", "reason": "invalid_utf8"},
            False,
            id="text frame that is not UTF-8",
        ),
        pytest.param(
            _websocket_app_exception("websockets"),
            "error",
            {"event": "asgi_app.failed", "error_type": "RuntimeError"},
            True,
            id="websocket app exception, websockets",
        ),
        pytest.param(
            _websocket_app_exception("websockets-sansio"),
            "error",
            {"event": "asgi_app.failed", "error_type": "RuntimeError"},
            True,
            id="websocket app exception, websockets-sansio",
        ),
    ],
)
def test_a_uvicorn_failure_logs_one_literal_event_with_its_code(
    captured_logs: CapturedLogs,
    drive: Callable[[], tuple[str, ...]],
    level: str,
    expected: LogLine,
    has_traceback: bool,
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    forbidden_in_content = drive()

    logs = captured_logs()
    (line,) = logs.events(str(expected["event"]), logger=UVICORN_ERROR_LOGGER)
    assert (
        len([line for line in logs.of_logger(UVICORN_ERROR_LOGGER) if line["level"] == level]) == 1
    )
    assert line["level"] == level
    assert expected.items() <= line.items()
    assert line.keys() <= {*BASE_KEYS, "reason", "error_type", "exception"}
    assert ("exception" in line) == has_traceback
    if has_traceback:
        assert isinstance(line["exception"], str)
        assert line["exception"].startswith("Traceback (most recent call last):")
        assert "RuntimeError" in line["exception"]
    content = _content_of(line)
    for forbidden in (
        *forbidden_in_content,
        _LOCAL_HOST,
        _UNOWNED_HOST,
        "Errno",
        "address",
        "Invalid HTTP request",
        "Unsupported upgrade",
        "Application",
        "Exception in",
        _REQUEST_SECRET,
    ):
        assert forbidden not in content


@pytest.mark.parametrize(
    ("message", "arguments"),
    [
        pytest.param("Something else happened: %s", ("detail",), id="text"),
        pytest.param(ValueError("detail"), (), id="object"),
        pytest.param({"detail": "value"}, (), id="unhashable object"),
    ],
)
def test_an_unknown_uvicorn_record_becomes_one_coded_line_without_its_text(
    captured_logs: CapturedLogs, message: object, arguments: tuple[str, ...]
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    async def exercise(_base_url: str) -> None:
        logging.getLogger(UVICORN_ERROR_LOGGER).warning(message, *arguments)

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    (line,) = captured_logs().events("uvicorn.unknown_record", logger=UVICORN_ERROR_LOGGER)
    assert line["level"] == "warning"
    assert line.keys() == BASE_KEYS
    assert "detail" not in _content_of(line)


def _websocket_lines(logs: LogStream) -> list[tuple[str, str, object]]:
    """The `(level, event, status)` of each WebSocket line of the server, in the order written."""
    return [
        (str(line["level"]), str(line["event"]), line.get("status"))
        for line in logs.of_logger(UVICORN_ERROR_LOGGER)
        if str(line["event"]).startswith("websocket_")
    ]


_REFUSED = "websocket_upgrade.refused"
_MALFORMED_UPGRADE_STATUS = 400


def test_a_malformed_websocket_upgrade_logs_one_literal_refusal(
    captured_logs: CapturedLogs,
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    send_a_malformed_websocket_upgrade("websockets-sansio")

    logs = captured_logs()
    assert _websocket_lines(logs) == [("info", _REFUSED, _MALFORMED_UPGRADE_STATUS)]
    (line,) = logs.events(_REFUSED, logger=UVICORN_ERROR_LOGGER)
    assert line.keys() <= {*BASE_KEYS, "status"}
    assert "Bad Request" not in _content_of(line)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        pytest.param(WEBSOCKET_DENIED_PATH, WEBSOCKET_DENIED_STATUS, id="denial response"),
        pytest.param(WEBSOCKET_CLOSED_PATH, 403, id="close before accept"),
    ],
)
def test_a_refusal_under_uvicorns_older_websockets_implementation_is_logged_beside_its_session_line(
    captured_logs: CapturedLogs, path: str, status: int
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    async def exercise(base_url: str) -> None:
        refused_url = base_url.replace("http", "ws") + path
        with pytest.raises(InvalidHandshake):
            await connect(refused_url)

    serve(uvicorn.Config(build_app(), log_config=None, ws="websockets"), exercise)

    logs = captured_logs()
    assert _websocket_lines(logs) == [("info", _REFUSED, status)]
    assert len(session_lines(logs)) == 1


def _start_and_stop(config: uvicorn.Config) -> None:
    server = uvicorn.Server(config)
    # A server told to exit before it serves still starts up and shuts down.
    server.should_exit = True
    try:
        asyncio.run(server.serve())
    finally:
        if config.fd is not None:
            # uvicorn duplicates the descriptor it is given, so the original stays open.
            os.close(config.fd)


def _listening_on_a_port(_directory: Path) -> uvicorn.Config:
    return uvicorn.Config(build_app(), host=_LOCAL_HOST, port=0, log_config=None)


def _listening_on_a_unix_socket(directory: Path) -> uvicorn.Config:
    return uvicorn.Config(build_app(), uds=str(directory / "server.sock"), log_config=None)


def _listening_on_a_socket_descriptor(directory: Path) -> uvicorn.Config:
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(directory / "descriptor.sock"))
    listener.set_inheritable(True)
    return uvicorn.Config(build_app(), fd=listener.detach(), log_config=None)


def _listening_with_the_lifespan_off(_directory: Path) -> uvicorn.Config:
    return uvicorn.Config(build_app(), host=_LOCAL_HOST, port=0, lifespan="off", log_config=None)


_LIFECYCLE_EVENTS = [
    "server_process.started",
    "app_startup.completed",
    "server_listen.started",
    "server_shutdown.started",
    "app_shutdown.completed",
    "server_process.finished",
]
_LIFECYCLE_EVENTS_WITHOUT_THE_LIFESPAN = [
    event for event in _LIFECYCLE_EVENTS if not event.startswith("app_")
]


@pytest.mark.parametrize(
    ("config_for", "events"),
    [
        pytest.param(_listening_on_a_port, _LIFECYCLE_EVENTS, id="port"),
        pytest.param(_listening_on_a_unix_socket, _LIFECYCLE_EVENTS, id="unix socket"),
        pytest.param(_listening_on_a_socket_descriptor, _LIFECYCLE_EVENTS, id="socket descriptor"),
        pytest.param(
            _listening_with_the_lifespan_off,
            _LIFECYCLE_EVENTS_WITHOUT_THE_LIFESPAN,
            id="lifespan off",
        ),
    ],
)
def test_a_start_and_stop_logs_only_the_literal_lifecycle_events(
    captured_logs: CapturedLogs,
    tmp_path: Path,
    config_for: Callable[[Path], uvicorn.Config],
    events: list[str],
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    _start_and_stop(config_for(tmp_path))

    lines = [
        line
        for line in captured_logs().all()
        if line["logger"] in {UVICORN_ERROR_LOGGER, LIFESPAN_LOGGER_NAME}
    ]
    assert [(line["level"], line["event"]) for line in lines] == [
        ("info", event) for event in events
    ]
    for line in lines:
        assert line.keys() == BASE_KEYS


@pytest.mark.parametrize(
    "drive",
    [
        pytest.param(_occupied_port_failure, id="occupied port"),
        pytest.param(_unowned_address_failure, id="other bind error"),
    ],
)
def test_a_server_that_cannot_bind_writes_no_finished_line(
    captured_logs: CapturedLogs, drive: Callable[[], object]
) -> None:
    """SERVER-2."""
    configure("uvicorn-service")

    drive()

    logs = captured_logs()
    assert logs.events("server_bind.failed")
    assert not logs.events("server_process.finished")


def test_a_second_configure_leaves_the_uvicorn_lines_as_they_were(
    captured_logs: CapturedLogs,
) -> None:
    configure("uvicorn-service")
    configure("uvicorn-service")

    send_a_malformed_websocket_upgrade("websockets-sansio")

    lines = captured_logs().all()
    assert [(line["level"], line["event"]) for line in lines] == [
        ("info", "server_process.started"),
        ("info", "app_startup.completed"),
        ("info", _REFUSED),
        ("info", "server_shutdown.started"),
        ("info", "app_shutdown.completed"),
        ("info", "server_process.finished"),
    ]


def test_a_record_without_exc_info_and_with_odd_args_passes_the_filter(
    captured_logs: CapturedLogs,
) -> None:
    configure("uvicorn-service")
    uvicorn_logger = logging.getLogger(UVICORN_ERROR_LOGGER)

    for template in ("Exception in ASGI application\n", "connection rejected (%d %s)"):
        uvicorn_logger.handle(
            logging.LogRecord(UVICORN_ERROR_LOGGER, logging.ERROR, __file__, 0, template, (), None)
        )

    lines = captured_logs().of_logger(UVICORN_ERROR_LOGGER)
    assert [line["event"] for line in lines] == ["asgi_app.failed", "websocket_upgrade.refused"]
    assert not {"error_type", "status"} & {key for line in lines for key in line}


def test_a_websocket_under_the_debug_level_never_enables_uvicorn_debug_records(
    captured_logs: CapturedLogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CONFIGURE-6."""
    monkeypatch.setenv("LOG_LEVEL", "debug")
    configure("uvicorn-service")

    send_a_malformed_websocket_upgrade("websockets-sansio")
    logging.getLogger(UVICORN_ERROR_LOGGER).debug("> Cookie: session=header-part")

    logs = captured_logs()
    assert not logs.events("uvicorn.unknown_record")
    assert not logging.getLogger(UVICORN_ERROR_LOGGER).isEnabledFor(logging.DEBUG)
    (line,) = logs.events(_REFUSED, logger=UVICORN_ERROR_LOGGER)
    assert line["level"] == "info"


@pytest.mark.parametrize("http", HTTP_IMPLEMENTATIONS)
def test_an_upgrade_without_a_websocket_library_logs_both_refusals(
    captured_logs: CapturedLogs, http: str
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/", headers={"Connection": "upgrade", "Upgrade": "websocket"})

    serve(uvicorn.Config(RawApp(), log_config=None, lifespan="off", http=http, ws="none"), exercise)

    lines = [
        line
        for line in captured_logs().of_logger(UVICORN_ERROR_LOGGER)
        if str(line["event"]).startswith("http_request.")
    ]
    assert [(line["level"], line["event"], line["reason"]) for line in lines] == [
        ("warning", "http_request.refused", "unsupported_upgrade"),
        ("warning", "http_request.refused", "websocket_library_missing"),
    ]


def test_an_app_without_a_lifespan_logs_one_literal_line(
    captured_logs: CapturedLogs,
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    serve(uvicorn.Config(RawApp(), log_config=None))

    lines = captured_logs().of_logger(UVICORN_ERROR_LOGGER)
    (unsupported,) = [line for line in lines if line["event"] == "app_lifespan.unsupported"]
    assert unsupported["level"] == "info"
    assert unsupported.keys() == BASE_KEYS
    assert {line["event"] for line in lines} <= {
        "server_process.started",
        "app_lifespan.unsupported",
        "server_listen.started",
        "server_shutdown.started",
        "server_process.finished",
    }


@pytest.mark.parametrize("http", HTTP_IMPLEMENTATIONS)
def test_a_server_at_its_request_limit_logs_one_literal_line_before_it_stops(
    captured_logs: CapturedLogs, http: str
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")

    with WrittenEvents(UVICORN_ERROR_LOGGER) as written:

        async def exercise(base_url: str) -> None:
            async with httpx.AsyncClient(base_url=base_url) as client:
                await client.get("/")
            await written.seen("server_process.limit_reached").wait()

        config = uvicorn.Config(
            RawApp(), log_config=None, lifespan="off", http=http, limit_max_requests=1
        )
        serve(config, exercise)

    lines = captured_logs().of_logger(UVICORN_ERROR_LOGGER)
    assert [(line["level"], line["event"]) for line in lines] == [
        ("info", "server_process.started"),
        ("info", "server_process.limit_reached"),
        ("info", "server_shutdown.started"),
        ("info", "server_process.finished"),
    ]
    assert all(line.keys() == BASE_KEYS for line in lines)


@pytest.mark.parametrize(
    ("template", "arguments", "exc_info", "level", "expected"),
    [
        pytest.param(
            "Invalid HTTP/2 frame received: %s",
            ("frame detail",),
            None,
            logging.WARNING,
            {"event": "http_request.refused", "reason": "invalid_request"},
            id="invalid http/2 frame",
        ),
        pytest.param(
            PermissionError(13, "frame detail"),
            (),
            None,
            logging.ERROR,
            {"event": "server_bind.failed", "reason": "os_error", "error_type": "PermissionError"},
            id="bind refused by a subclass of OSError",
        ),
        pytest.param(
            "Something nobody named, for example %s",
            ("frame detail",),
            "traceback",
            logging.ERROR,
            {"event": "uvicorn.unknown_record"},
            id="unknown template with a traceback",
        ),
    ],
)
def test_a_record_of_a_template_the_real_servers_do_not_reach_in_range_is_coded_without_its_text(
    captured_logs: CapturedLogs,
    template: object,
    arguments: tuple[str, ...],
    exc_info: str | None,
    level: int,
    expected: LogLine,
) -> None:
    """SERVER-2, SERVER-3."""
    configure("uvicorn-service")
    error = ValueError("frame detail") if exc_info else None
    record_exc_info = (ValueError, error, error.__traceback__) if error else None

    logging.getLogger(UVICORN_ERROR_LOGGER).handle(
        logging.LogRecord(
            UVICORN_ERROR_LOGGER, level, __file__, 0, template, arguments, record_exc_info
        )
    )

    (line,) = captured_logs().of_logger(UVICORN_ERROR_LOGGER)
    assert line["level"] == logging.getLevelName(level).lower()
    assert expected.items() <= line.items()
    assert line.keys() <= {*BASE_KEYS, "reason", "error_type"}
    assert "frame detail" not in _content_of(line)
