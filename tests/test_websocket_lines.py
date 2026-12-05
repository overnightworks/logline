import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidHandshake

from logline import Outcome, RequestLineMiddleware, configure
from logline.asgi import Message, Receive, Scope, Send
from logline.standard import BASE_KEYS, CLOSING_LINE_KEYS
from logline.testing import LogLine, LogStream
from tests.support.apps import (
    HOST_CLIENT_IP,
    HOST_ROUTE,
    SESSION_EVENT_IN_APP,
    SESSION_LOGGER,
    SUB,
    WEBSOCKET_CANCELLED_PATH,
    WEBSOCKET_CLIENT_CLOSES_PATH,
    WEBSOCKET_CLOSED_PATH,
    WEBSOCKET_DENIED_PATH,
    WEBSOCKET_DENIED_STATUS,
    WEBSOCKET_RAISES_PATH,
    WEBSOCKET_SERVER_CLOSES_PATH,
    WEBSOCKET_SILENT_PATH,
    build_app,
)
from tests.support.serving import serve
from tests.support.standard import assert_carried_only_under_person_fields

_CLIENT_CLOSE_CODE = 4001
_UVICORN_LOGGER = "uvicorn.error"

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
        "close_code": _CLIENT_CLOSE_CODE,
    },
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
_NOT_ANSWERED = Session(
    WEBSOCKET_SILENT_PATH,
    _try_the_upgrade,
    {"outcome": Outcome.FAILED, "status": 500, "close_code": None},
)

_SESSIONS = [
    pytest.param(_OK_BY_SERVER, id="accepted, closed by the server"),
    pytest.param(_OK_BY_CLIENT, id="accepted, closed by the client"),
    pytest.param(_RAISED, id="accepted, the app raised"),
    pytest.param(_CANCELLED, id="accepted, the app was cancelled"),
    pytest.param(_DENIED, id="refused by a denial response"),
    pytest.param(_CLOSED_BEFORE_ACCEPT, id="refused by a close before accept"),
    pytest.param(_NOT_ANSWERED, id="the app returned without answering"),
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
    capsys: pytest.CaptureFixture[str],
    session: Session,
    implementation: str,
    absent_events: set[str],
) -> None:
    configure("socket-service")

    _serve_sessions([session], implementation, concurrently=False)

    logs = LogStream(capsys.readouterr().out)
    (line,) = logs.session_lines()
    assert session.expected.items() <= line.items()
    allowed = {
        *BASE_KEYS,
        *CLOSING_LINE_KEYS,
        *session.expected,
        "duration_ms",
        "route",
        "sub",
        "ip",
    }
    assert CLOSING_LINE_KEYS <= line.keys() <= allowed
    assert isinstance(line["duration_ms"], int | float)
    assert not [line for line in logs.all() if str(line["event"]).startswith("request.")]
    server_events = {line["event"] for line in logs.of_logger(_UVICORN_LOGGER)}
    assert not absent_events & {str(event) for event in server_events}


def test_a_websocket_session_line_carries_the_sub_and_the_client_address_only_under_person_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("socket-service")

    _serve_sessions([_OK_BY_SERVER], _SINGLE_IMPLEMENTATION, concurrently=False)

    (line,) = LogStream(capsys.readouterr().out).session_lines()
    assert_carried_only_under_person_fields(line, SUB, HOST_CLIENT_IP)


@pytest.mark.parametrize("implementation", _IMPLEMENTATION_NAMES)
@pytest.mark.parametrize("session", _SESSIONS)
def test_every_line_of_a_websocket_session_carries_the_sessions_trace_id(
    capsys: pytest.CaptureFixture[str], session: Session, implementation: str
) -> None:
    configure("socket-service")

    _serve_sessions([session], implementation, concurrently=False)

    logs = LogStream(capsys.readouterr().out)
    (session_line,) = logs.session_lines()
    (app_line,) = logs.of_logger(SESSION_LOGGER)
    assert app_line["event"] == SESSION_EVENT_IN_APP
    assert isinstance(session_line["trace_id"], str)
    assert session_line["trace_id"] == app_line["trace_id"]
    failures = [line for line in logs.of_logger(_UVICORN_LOGGER) if line["level"] == "error"]
    assert [line["trace_id"] for line in failures] == (
        [session_line["trace_id"]] if session.app_failure_logged else []
    )


def test_concurrent_sessions_each_write_their_own_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("socket-service")

    _serve_sessions(
        [_DENIED, _NOT_ANSWERED, _OK_BY_SERVER] * 2, _SINGLE_IMPLEMENTATION, concurrently=True
    )

    logs = LogStream(capsys.readouterr().out)
    assert Counter((line["outcome"], line.get("status")) for line in logs.session_lines()) == {
        (Outcome.REFUSED, WEBSOCKET_DENIED_STATUS): 2,
        (Outcome.FAILED, 500): 2,
        (Outcome.OK, None): 2,
    }
    assert not [
        line
        for line in logs.of_logger(_UVICORN_LOGGER)
        if str(line["event"]) in {"websocket_handshake.failed", _REFUSAL_EVENT}
    ]


async def _next_loop_turn() -> None:
    done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(done.set_result, None)
    await done


@pytest.mark.parametrize(
    ("mode", "raises"),
    [
        pytest.param("accepted", False, id="accepted"),
        pytest.param("raised-after-accept", True, id="raised after accept"),
        pytest.param("denied", False, id="denied"),
        pytest.param("silent", False, id="silent"),
        pytest.param("raised-before-accept", True, id="raised before accept"),
    ],
)
def test_session_ownership_resets_after_a_session_ends_or_raises(
    capsys: pytest.CaptureFixture[str], mode: str, raises: bool
) -> None:
    configure("socket-service")

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if mode in {"accepted", "raised-after-accept"}:
            await send({"type": "websocket.accept"})
            if mode == "raised-after-accept":
                raise RuntimeError("session boom")
            await send({"type": "websocket.close"})
        elif mode == "denied":
            await send({"type": "websocket.http.response.start", "status": 401, "headers": []})
            await send({"type": "websocket.http.response.body", "body": b""})
        elif mode == "raised-before-accept":
            raise RuntimeError("upgrade boom")

    async def exercise() -> None:
        async def receive() -> Message:
            return {"type": "websocket.disconnect"}

        async def send(_message: Message) -> None:
            return None

        middleware = RequestLineMiddleware(app)
        scope: Scope = {"type": "websocket", "headers": []}
        if raises:
            with pytest.raises(RuntimeError):
                await middleware(scope, receive, send)
        else:
            await middleware(scope, receive, send)

        uvicorn_logger = logging.getLogger(_UVICORN_LOGGER)
        uvicorn_logger.info("connection rejected (%d %s)", 400, "Bad Request")
        await _next_loop_turn()
        uvicorn_logger.info("connection rejected (%d %s)", 500, "Internal Server Error")

    asyncio.run(exercise())

    refusals = [
        line
        for line in LogStream(capsys.readouterr().out).of_logger(_UVICORN_LOGGER)
        if line["event"] == _REFUSAL_EVENT
    ]
    assert [line["status"] for line in refusals] == [400, 500]
