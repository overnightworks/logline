import asyncio
import json
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from types import TracebackType

import httpx
import pytest
import uvicorn
from websockets.asyncio.client import connect

from logline import configure
from logline.testing import LogLine, LogStream
from tests.support.apps import WEBSOCKET_DENIED_PATH, build_app
from tests.support.loggers import CapturedLogs, session_lines
from tests.support.span_routes import TURN_LOGGER, TURNS_PATH

HTTP_IMPLEMENTATIONS = ["h11", "httptools"]
# The implementations a test means by name, never by uvicorn's default `ws="auto"`, which
# resolves to the legacy `websockets` one at uvicorn's declared floor.
WEBSOCKET_IMPLEMENTATIONS = ["websockets-sansio", "wsproto"]


async def _no_requests(_base_url: str) -> None:
    return None


def serve(
    config: uvicorn.Config,
    exercise: Callable[[str], Awaitable[None]] = _no_requests,
) -> None:
    """Serve `config` with a real uvicorn server while `exercise` runs, then stop it.

    When `exercise` is omitted, the server starts and stops without sending any request.
    `exercise` gets the server's base URL. The listening socket exists before the server runs,
    so a request made at once waits in its backlog and nothing needs polling. A config that leaves
    `http` on "auto" runs h11, so an installed httptools never changes which parser a test means,
    and `ws` on "auto" runs websockets-sansio, so a uvicorn whose "auto" imports the deprecated
    `websockets.legacy` never writes its import-time warning into the first request that serves.
    """

    async def exercise_url(base_url: str, _server: uvicorn.Server) -> None:
        await exercise(base_url)

    serve_with_server(config, exercise_url)


def serve_with_server(
    config: uvicorn.Config, exercise: Callable[[str, uvicorn.Server], Awaitable[None]]
) -> None:
    """Serve like `serve`, and hand `exercise` the server too, for a test that stops it itself."""
    if config.http == "auto":
        config.http = "h11"
    if config.ws == "auto":
        config.ws = "websockets-sansio"

    async def run() -> None:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await exercise(base_url, server)
        finally:
            server.should_exit = True
            await serving
            listener.close()

    asyncio.run(run())


class WrittenEvents(logging.Handler):
    """Tells a test that the named logger wrote an event, after its filters ran.

    A test that must act once the server has logged something waits on `seen`, so it never sleeps.
    """

    def __init__(self, logger_name: str) -> None:
        super().__init__()
        self._logger = logging.getLogger(logger_name)
        self._seen: dict[tuple[str, str | None], asyncio.Event] = {}

    def seen(self, event: str, reason: str | None = None) -> asyncio.Event:
        return self._seen.setdefault((event, reason), asyncio.Event())

    def emit(self, record: logging.LogRecord) -> None:
        self.seen(str(record.msg), record.__dict__.get("reason")).set()

    def __enter__(self) -> WrittenEvents:
        self._logger.addHandler(self)
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._logger.removeHandler(self)


@dataclass(frozen=True)
class Call:
    path: str
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict[str, str])
    content: bytes = b""


def get(path: str, **headers: str) -> Call:
    return Call(path, headers=headers)


def serve_requests_answered(
    capsys: pytest.CaptureFixture[str],
    calls: list[Call],
    *,
    config: uvicorn.Config | None = None,
) -> tuple[str, LogStream, list[httpx.Response]]:
    """Serve the app, make `calls` one after another, return stdout, its lines and the answers."""
    configure("request-service")
    answers: list[httpx.Response] = []

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            for call in calls:
                answers.append(
                    await client.request(
                        call.method, call.path, headers=call.headers, content=call.content
                    )
                )

    serve(config or uvicorn.Config(build_app(), log_config=None), exercise)
    output = capsys.readouterr().out
    return output, LogStream(output), answers


def serve_requests(
    capsys: pytest.CaptureFixture[str],
    calls: list[Call],
    *,
    config: uvicorn.Config | None = None,
) -> tuple[str, LogStream]:
    """Serve the app, make `calls` one after another, return stdout and its parsed lines."""
    output, logs, _ = serve_requests_answered(capsys, calls, config=config)
    return output, logs


async def send_a_raw_request(
    base_url: str, request_for_host: Callable[[str], str]
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Send the request text `request_for_host` builds over a bare socket, which stays open."""
    host, port = base_url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(request_for_host(host).encode())
    await writer.drain()
    return reader, writer


async def send_a_raw_request_answered_with_400(
    base_url: str, request_for_host: Callable[[str], str]
) -> None:
    """Send the request text `request_for_host` builds over a bare socket and expect a 400."""
    reader, writer = await send_a_raw_request(base_url, request_for_host)
    assert (await reader.readline()).startswith(b"HTTP/1.1 400")
    writer.close()


def send_a_malformed_websocket_upgrade(implementation: str) -> None:
    """Serve the app and send an upgrade it refuses before any app task runs."""

    async def exercise(base_url: str) -> None:
        # An upgrade without its `Sec-WebSocket-Key`, which websockets answers before any app task.
        await send_a_raw_request_answered_with_400(
            base_url,
            lambda host: (
                f"GET {WEBSOCKET_DENIED_PATH} HTTP/1.1\r\nHost: {host}\r\nConnection: Upgrade\r\n"
                "Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ),
        )

    serve(uvicorn.Config(build_app(), log_config=None, ws=implementation), exercise)


type TurnFrame = dict[str, str | bool | None]


def turn(
    traceparent: str | None = None, action: str = "log", *, failure: str | None = None
) -> dict[str, str | None]:
    """A message for the turn route: what to do in the turn, under which incoming traceparent."""
    return {"do": action, "traceparent": traceparent, "failure": failure}


@dataclass(frozen=True)
class PlayedTurns:
    """What the turn route answered and every line the played turns wrote."""

    frames: list[tuple[TurnFrame, TurnFrame]]
    logs: LogStream

    @property
    def turn_lines(self) -> list[LogLine]:
        """The lines the turns logged themselves."""
        return self.logs.of_logger(TURN_LOGGER)

    @property
    def session_line(self) -> LogLine:
        """The line of the one session the turns were sent over."""
        (line,) = session_lines(self.logs)
        return line


def play_turns(
    captured_logs: CapturedLogs, implementation: str, turns: list[dict[str, str | None]]
) -> PlayedTurns:
    """Send each turn to the served socket; return its two frames each and every line written."""
    configure("turn-service")
    frames: list[tuple[TurnFrame, TurnFrame]] = []

    async def exercise(base_url: str) -> None:
        async with connect(base_url.replace("http", "ws") + TURNS_PATH) as websocket:
            for message in turns:
                await websocket.send(json.dumps(message))
                inside = json.loads(await websocket.recv())
                after = json.loads(await websocket.recv())
                frames.append((inside, after))

    serve(uvicorn.Config(build_app(), log_config=None, ws=implementation), exercise)
    return PlayedTurns(frames, captured_logs())
