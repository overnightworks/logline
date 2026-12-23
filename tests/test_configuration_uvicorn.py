import json
from collections.abc import Callable

import httpx
import pytest
import uvicorn
from websockets.asyncio.client import connect

from logline import configure
from logline.lifespan import LIFESPAN_LOGGER_NAME
from logline.standard import BASE_KEYS
from logline.testing import LogStream, parse_lines
from tests.support.apps import WEBSOCKET_GREETING, build_app
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs
from tests.support.serving import serve

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_WEBSOCKET_QUERY_SECRET = "websocket-query-secret"
_WEBSOCKET_COOKIE_SECRET = "websocket-cookie-secret"


async def _get_items(base_url: str) -> None:
    async with httpx.AsyncClient(base_url=base_url) as client:
        await client.get("/items/1")
        await client.get("/library-line")


def _uvicorn_default_config() -> uvicorn.Config:
    return uvicorn.Config(build_app())


def test_uvicorn_and_library_lines_are_the_same_json(captured_logs: CapturedLogs) -> None:
    configure("uvicorn-service")

    serve(uvicorn.Config(build_app(), log_config=None), _get_items)

    logs = captured_logs()
    startup = logs.events("app_startup.completed", logger=LIFESPAN_LOGGER_NAME)
    library = logs.of_logger("some_library")
    assert startup
    assert [line["event"] for line in library] == ["library says hello"]
    for line in [*startup, *library]:
        assert BASE_KEYS <= line.keys()
        assert line["service"] == "uvicorn-service"


@pytest.mark.parametrize(
    "make_config",
    [
        pytest.param(lambda: uvicorn.Config(build_app(), log_config=None), id="log_config=None"),
        pytest.param(_uvicorn_default_config, id="default config after configure"),
    ],
)
def test_uvicorns_access_log_stays_silent(
    capsys: pytest.CaptureFixture[str], make_config: Callable[[], uvicorn.Config]
) -> None:
    """SERVER-1."""
    configure("uvicorn-service")

    serve(make_config(), _get_items)

    captured = capsys.readouterr()
    assert "HTTP/1.1" not in captured.out + captured.err


@pytest.mark.parametrize(
    "make_config",
    [
        pytest.param(lambda: uvicorn.Config(build_app(), log_config=None), id="log_config=None"),
        pytest.param(_uvicorn_default_config, id="default config"),
    ],
)
def test_the_access_log_stays_silent_when_configure_runs_after_uvicorns_config(
    capsys: pytest.CaptureFixture[str], make_config: Callable[[], uvicorn.Config]
) -> None:
    """SERVER-1."""
    config = make_config()
    configure("uvicorn-service")

    serve(config, _get_items)

    captured = capsys.readouterr()
    assert "HTTP/1.1" not in captured.out + captured.err
    lines = parse_lines(captured.out)
    loggers = {line["logger"] for line in lines}
    assert {UVICORN_ERROR_LOGGER, "some_library", "logline.request"} <= loggers


def test_log_level_silences_uvicorn_lines_after_its_default_config(
    monkeypatch: pytest.MonkeyPatch, captured_logs: CapturedLogs
) -> None:
    """SERVER-4."""
    monkeypatch.setenv("LOG_LEVEL", "warning")
    config = _uvicorn_default_config()
    configure("uvicorn-service")

    serve(config, _get_items)

    assert captured_logs().of_logger(UVICORN_ERROR_LOGGER) == []


@pytest.mark.parametrize("websocket_implementation", ["websockets", "websockets-sansio"])
@pytest.mark.parametrize("level", [None, "debug"])
def test_no_websocket_path_query_header_or_frame_reaches_any_line(
    monkeypatch: pytest.MonkeyPatch,
    captured_logs: CapturedLogs,
    websocket_implementation: str,
    level: str | None,
) -> None:
    """RECORD-7, CONFIGURE-6."""
    if level is not None:
        monkeypatch.setenv("LOG_LEVEL", level)
    configure("uvicorn-service")

    async def exercise(base_url: str) -> None:
        url = base_url.replace("http", "ws") + f"/ws?token={_WEBSOCKET_QUERY_SECRET}"
        headers = {"Cookie": f"session={_WEBSOCKET_COOKIE_SECRET}"}
        async with connect(url, additional_headers=headers) as websocket:
            assert await websocket.recv() == WEBSOCKET_GREETING

    config = uvicorn.Config(build_app(), log_config=None, ws=websocket_implementation)
    serve(config, exercise)

    logs = captured_logs()
    assert logs.of_logger(UVICORN_ERROR_LOGGER)
    assert not logs.events("uvicorn.unknown_record")
    # The test's client logs under its own name; the server's are the subject.
    output = "\n".join(
        json.dumps(line) for line in logs.all() if not str(line["logger"]).startswith("websockets")
    )
    for forbidden in (
        "WebSocket",
        "/ws",
        _WEBSOCKET_QUERY_SECRET,
        _WEBSOCKET_COOKIE_SECRET,
        WEBSOCKET_GREETING,
    ):
        assert forbidden not in output


def test_a_real_httpx_call_logs_no_line_with_its_url(capsys: pytest.CaptureFixture[str]) -> None:
    """RECORD-7."""
    configure("clients")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient() as client:
            await client.get(f"{base_url}/items/1?query=client-query-secret")

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    output = capsys.readouterr().out
    assert "client-query-secret" not in output
    assert not LogStream(output).of_logger("httpx")
