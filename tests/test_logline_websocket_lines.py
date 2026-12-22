import asyncio
import contextlib
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest
import uvicorn
from fastapi import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidHandshake

from logline import Outcome, configure
from logline.request import REQUEST_LOGGER_NAME
from logline.standard import BASE_KEYS, CLOSING_LINE_KEYS
from logline.testing import LogLine
from tests.support.apps import (
    BACKGROUND_LOGGER,
    HOST_CLIENT_IP,
    HOST_ROUTE,
    LEAKED_TRACE_ID,
    SESSION_EVENT_IN_APP,
    SESSION_LOGGER,
    SUB,
    WEBSOCKET_BOTH_CLOSE_PATH,
    WEBSOCKET_CANCELLED_PATH,
    WEBSOCKET_CLIENT_CLOSES_PATH,
    WEBSOCKET_CLOSED_PATH,
    WEBSOCKET_CLOSED_THEN_RAISES_PATH,
    WEBSOCKET_DENIED_PATH,
    WEBSOCKET_DENIED_STATUS,
    WEBSOCKET_LATER_CLOSE_CODE,
    WEBSOCKET_LEAKS_CONTEXT_PATH,
    WEBSOCKET_RAISES_BEFORE_ACCEPT_PATH,
    WEBSOCKET_RAISES_PATH,
    WEBSOCKET_SERVER_CLOSES_PATH,
    WEBSOCKET_SILENT_PATH,
    build_app,
)
from tests.support.incoming_trace import INCOMING_TRACE_ID, INCOMING_TRACEPARENT
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs, session_lines
from tests.support.serving import WEBSOCKET_IMPLEMENTATIONS, serve
from tests.support.standard import assert_carried_only_under_person_fields

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_CLIENT_CLOSE_CODE = 4001

type Client = Callable[[str], Awaitable[None]]


async def _read_until_the_server_closes(url: str) -> None:
    async with connect(url) as websocket:
        await websocket.wait_closed()


async def _close_from_the_client(url: str) -> None:
    async with connect(url) as websocket:
        await websocket.close(_CLIENT_CLOSE_CODE)


async def _try_the_upgrade(url: str) -> None:
    # A refusal reaches the client as InvalidStatus, or as InvalidMessage where the server
    # writes the denial response with a duplicate Content-Length header.
    with pytest.raises(InvalidHandshake):
        await connect(url)


@dataclass(frozen=True)
class Session:
    path: str
    client: Client
    expected: LogLine
    app_failure_logged: bool = False


_OK_BY_SERVER = Session(
    WEBSOCKET_SERVER_CLOSES_PATH,
    _read_until_the_server_closes,
    {
        "outcome": Outcome.OK,
        "route": HOST_ROUTE,
        "sub": SUB,
        "ip": HOST_CLIENT_IP,
        "close_code": 1000,
    },
)
_OK_BY_CLIENT = Session(
    WEBSOCKET_CLIENT_CLOSES_PATH,
    _close_from_the_client,
    {
        "outcome": Outcome.OK,
        "route": WEBSOCKET_CLIENT_CLOSES_PATH,
        "sub": None,
        "ip": "127.0.0.1",
        "close_code": _CLIENT_CLOSE_CODE,
    },
)
_CLOSED_BY_BOTH = Session(
    WEBSOCKET_BOTH_CLOSE_PATH,
    _close_from_the_client,
    {"outcome": Outcome.OK, "close_code": WEBSOCKET_LATER_CLOSE_CODE},
)
_RAISED = Session(
    WEBSOCKET_RAISES_PATH,
    _read_until_the_server_closes,
    {"outcome": Outcome.FAILED, "close_code": None},
    app_failure_logged=True,
)
_CANCELLED = Session(
    WEBSOCKET_CANCELLED_PATH,
    _read_until_the_server_closes,
    {"outcome": Outcome.CANCELLED, "close_code": None},
    app_failure_logged=True,
)
_DENIED = Session(
    WEBSOCKET_DENIED_PATH,
    _try_the_upgrade,
    {"outcome": Outcome.REFUSED, "status": WEBSOCKET_DENIED_STATUS, "close_code": None},
)
_CLOSED_BEFORE_ACCEPT = Session(
    WEBSOCKET_CLOSED_PATH,
    _try_the_upgrade,
    {"outcome": Outcome.REFUSED, "status": 403, "close_code": None},
)
_RAISED_AFTER_REFUSING = Session(
    WEBSOCKET_CLOSED_THEN_RAISES_PATH,
    _try_the_upgrade,
    {"outcome": Outcome.FAILED, "status": 403, "close_code": None},
    app_failure_logged=True,
)
_RAISED_BEFORE_ANSWERING = Session(
    WEBSOCKET_RAISES_BEFORE_ACCEPT_PATH,
    _try_the_upgrade,
    {"outcome": Outcome.FAILED, "status": 500, "close_code": None},
    app_failure_logged=True,
)
_NOT_ANSWERED = Session(
    WEBSOCKET_SILENT_PATH,
    _try_the_upgrade,
    {"outcome": Outcome.FAILED, "status": 500, "close_code": None},
)

_SESSIONS = [
    pytest.param(_OK_BY_SERVER, id="accepted, closed by the server"),
    pytest.param(_OK_BY_CLIENT, id="accepted, closed by the client"),
    pytest.param(_CLOSED_BY_BOTH, id="accepted, closed by the client then by the app"),
    pytest.param(_RAISED, id="accepted, the app raised"),
    pytest.param(_CANCELLED, id="accepted, the app was cancelled"),
    pytest.param(_DENIED, id="refused by a denial response"),
    pytest.param(_CLOSED_BEFORE_ACCEPT, id="refused by a close before accept"),
    pytest.param(_RAISED_AFTER_REFUSING, id="the app raised after refusing"),
    pytest.param(_NOT_ANSWERED, id="the app returned without answering"),
    pytest.param(_RAISED_BEFORE_ANSWERING, id="the app raised before answering"),
]
# The legacy implementation runs the handshake outside the app task, so its own refusal line
# stays; the others run in the app task, where the session line replaces it.
_REFUSAL_EVENT = "websocket_upgrade.refused"
_UNCODED_EVENTS = {"connection open", "websocket_handshake.failed", "uvicorn.unknown_record"}
_SINGLE_IMPLEMENTATION = "websockets-sansio"
_IMPLEMENTATIONS = [
    pytest.param(
        _SINGLE_IMPLEMENTATION,
        {*_UNCODED_EVENTS, _REFUSAL_EVENT},
        id="sansio",
    ),
    pytest.param("wsproto", {*_UNCODED_EVENTS, _REFUSAL_EVENT}, id="wsproto"),
    pytest.param("websockets", _UNCODED_EVENTS, id="legacy"),
]


_IMPLEMENTATION_NAMES = [pytest.param(case.values[0], id=case.id) for case in _IMPLEMENTATIONS]


def _serve_sessions(sessions: list[Session], implementation: str, *, concurrently: bool) -> None:
    async def exercise(base_url: str) -> None:
        urls = [(base_url.replace("http", "ws") + session.path, session) for session in sessions]
        if concurrently:
            await asyncio.gather(*(session.client(url) for url, session in urls))
        else:
            for url, session in urls:
                await session.client(url)

    serve(uvicorn.Config(build_app(), log_config=None, ws=implementation), exercise)


@pytest.mark.parametrize(("implementation", "absent_events"), _IMPLEMENTATIONS)
@pytest.mark.parametrize("session", _SESSIONS)
def test_a_websocket_session_writes_one_line_when_it_ends(
    captured_logs: CapturedLogs,
    session: Session,
    implementation: str,
    absent_events: set[str],
) -> None:
    """EVENT-2, SOCKET-1, SOCKET-3, SOCKET-4, SOCKET-5, SOCKET-6, SOCKET-7, SOCKET-8."""
    configure("socket-service")

    _serve_sessions([session], implementation, concurrently=False)

    logs = captured_logs()
    (line,) = session_lines(logs)
    assert (line["event"], line["logger"]) == ("websocket.ended", "logline.request")
    assert session.expected.items() <= line.items()
    session_fields = {"outcome", "route", "duration_ms", "sub", "ip", "close_code"}
    status_field = {"status"} & session.expected.keys()
    assert line.keys() == BASE_KEYS | CLOSING_LINE_KEYS | session_fields | status_field
    assert isinstance(line["duration_ms"], int | float)
    assert not [line for line in logs.all() if str(line["event"]).startswith("request.")]
    server_events = {line["event"] for line in logs.of_logger(UVICORN_ERROR_LOGGER)}
    assert not absent_events & {str(event) for event in server_events}


# The legacy implementation answers a receive after the app's close with 1005, whatever the client sent.
@pytest.mark.parametrize("implementation", WEBSOCKET_IMPLEMENTATIONS)
def test_a_disconnect_received_after_the_apps_close_gives_the_close_code(
    captured_logs: CapturedLogs, implementation: str
) -> None:
    """SOCKET-7."""
    configure("socket-service")
    app = build_app()
    client_gone = asyncio.Event()

    @app.websocket("/ws-closes-late")
    async def closes_after_the_client_left(websocket: WebSocket) -> None:
        await websocket.accept()
        await client_gone.wait()
        # The client is gone: a server may refuse this close, the legacy one with RuntimeError.
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await websocket.close(WEBSOCKET_LATER_CLOSE_CODE)
        await websocket.receive()

    async def exercise(base_url: str) -> None:
        await _close_from_the_client(base_url.replace("http", "ws") + "/ws-closes-late")
        client_gone.set()

    serve(uvicorn.Config(app, log_config=None, ws=implementation), exercise)

    (line,) = session_lines(captured_logs())
    assert line["close_code"] == _CLIENT_CLOSE_CODE


def test_a_websocket_session_line_carries_the_sub_and_the_client_address_only_under_person_fields(
    captured_logs: CapturedLogs,
) -> None:
    configure("socket-service")

    _serve_sessions([_OK_BY_SERVER], _SINGLE_IMPLEMENTATION, concurrently=False)

    (line,) = session_lines(captured_logs())
    assert_carried_only_under_person_fields(line, SUB, HOST_CLIENT_IP)


def test_a_websocket_session_line_is_written_at_info_whatever_the_log_level(
    captured_logs: CapturedLogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SOCKET-3."""
    monkeypatch.setenv("LOG_LEVEL", "critical")
    configure("socket-service")

    _serve_sessions([_OK_BY_SERVER], _SINGLE_IMPLEMENTATION, concurrently=False)

    (line,) = session_lines(captured_logs())
    assert line["level"] == "info"


def test_a_websocket_session_line_is_written_when_the_app_ends_not_when_the_socket_closes(
    captured_logs: CapturedLogs,
) -> None:
    """SOCKET-3."""
    configure("socket-service")

    _serve_sessions([_OK_BY_SERVER], _SINGLE_IMPLEMENTATION, concurrently=False)

    of_the_session = {BACKGROUND_LOGGER, REQUEST_LOGGER_NAME}
    written = [line["logger"] for line in captured_logs().all() if line["logger"] in of_the_session]
    assert written == [BACKGROUND_LOGGER, REQUEST_LOGGER_NAME]


@pytest.mark.parametrize("implementation", _IMPLEMENTATION_NAMES)
@pytest.mark.parametrize("session", _SESSIONS)
def test_every_line_of_a_websocket_session_carries_the_sessions_trace_id(
    captured_logs: CapturedLogs, session: Session, implementation: str
) -> None:
    """SOCKET-2."""
    configure("socket-service")

    _serve_sessions([session], implementation, concurrently=False)

    logs = captured_logs()
    (session_line,) = session_lines(logs)
    (app_line,) = logs.of_logger(SESSION_LOGGER)
    assert app_line["event"] == SESSION_EVENT_IN_APP
    assert isinstance(session_line["trace_id"], str)
    assert session_line["trace_id"] == app_line["trace_id"]
    failures = [line for line in logs.of_logger(UVICORN_ERROR_LOGGER) if line["level"] == "error"]
    assert [line["trace_id"] for line in failures] == (
        [session_line["trace_id"]] if session.app_failure_logged else []
    )


def test_concurrent_sessions_each_write_their_own_line(
    captured_logs: CapturedLogs,
) -> None:
    configure("socket-service")

    _serve_sessions(
        [_DENIED, _NOT_ANSWERED, _OK_BY_SERVER] * 2, _SINGLE_IMPLEMENTATION, concurrently=True
    )

    logs = captured_logs()
    assert Counter((line["outcome"], line.get("status")) for line in session_lines(logs)) == {
        (Outcome.REFUSED, WEBSOCKET_DENIED_STATUS): 2,
        (Outcome.FAILED, 500): 2,
        (Outcome.OK, None): 2,
    }
    assert not [
        line
        for line in logs.of_logger(UVICORN_ERROR_LOGGER)
        if str(line["event"]) in {"websocket_handshake.failed", _REFUSAL_EVENT}
    ]


def test_a_websocket_session_line_keeps_the_sessions_trace_id_when_the_handler_leaks_a_context(
    captured_logs: CapturedLogs,
) -> None:
    """SOCKET-2."""
    configure("socket-service")

    async def exercise(base_url: str) -> None:
        url = base_url.replace("http", "ws") + WEBSOCKET_LEAKS_CONTEXT_PATH
        headers = {"traceparent": INCOMING_TRACEPARENT}
        async with connect(url, additional_headers=headers) as websocket:
            await websocket.wait_closed()

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    (line,) = session_lines(captured_logs())
    assert line["trace_id"] == INCOMING_TRACE_ID
    assert line["trace_id"] != LEAKED_TRACE_ID
