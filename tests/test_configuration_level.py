import logging
import socket
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import structlog
import urllib3
import uvicorn

from logline import configure
from logline.configuration import CAPPED_LOGGER_LEVELS
from logline.testing import captured
from tests.support.apps import build_app
from tests.support.loggers import (
    CAPPED_LOGGER_NAMES,
    CapturedLogs,
    cap_of,
    documented_caps,
    logger_settings,
)
from tests.support.serving import serve
from tests.support.serving_in_a_thread import serving_in_a_thread

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_ALL_LEVELS = ("debug", "info", "warning", "error", "critical")


def _emit_every_level_from_a_library() -> None:
    library = logging.getLogger("some_library")
    for level in _ALL_LEVELS:
        library.log(logging.getLevelNamesMapping()[level.upper()], "line at %s", level)


@pytest.mark.parametrize(
    ("setting", "appearing"),
    [
        (None, ("info", "warning", "error", "critical")),
        ("debug", _ALL_LEVELS),
        ("INFO", ("info", "warning", "error", "critical")),
        ("Warning", ("warning", "error", "critical")),
        ("error", ("error", "critical")),
        ("CRITICAL", ("critical",)),
    ],
)
def test_log_level_sets_which_lines_appear(
    monkeypatch: pytest.MonkeyPatch,
    captured_logs: CapturedLogs,
    setting: str | None,
    appearing: tuple[str, ...],
) -> None:
    """CONFIGURE-1."""
    if setting is not None:
        monkeypatch.setenv("LOG_LEVEL", setting)
    configure("levels")

    _emit_every_level_from_a_library()
    structlog.get_logger("tests").debug("structlog debug")

    lines = captured_logs().all()
    library_levels = tuple(line["level"] for line in lines if line["logger"] == "some_library")
    assert library_levels == appearing
    assert ("structlog debug" in {line["event"] for line in lines}) is (setting == "debug")


@pytest.mark.parametrize("setting", ["", "10", "warn", "fatal", "verbose", " info"])
def test_a_malformed_log_level_raises_naming_the_value_and_the_accepted_names(
    monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    """CONFIGURE-2."""
    monkeypatch.setenv("LOG_LEVEL", setting)

    def process_logging() -> tuple[object, ...]:
        return (logger_settings(), structlog.is_configured(), sys.excepthook)

    before = process_logging()

    with pytest.raises(ValueError) as raised:
        configure("levels")

    assert process_logging() == before
    message = str(raised.value)
    assert repr(setting) in message
    for accepted in _ALL_LEVELS:
        assert accepted in message


def test_the_debug_level_writes_another_librarys_debug_message_as_it_stands(
    monkeypatch: pytest.MonkeyPatch, captured_logs: CapturedLogs
) -> None:
    """CONFIGURE-4."""
    monkeypatch.setenv("LOG_LEVEL", "debug")
    configure("levels")
    message = "GET /person/path-part?token=query-part Authorization: Bearer header-part"

    logging.getLogger("hpack").debug(message)

    (line,) = captured_logs().all()
    assert line["event"] == message


def test_the_host_contract_lists_the_caps_configure_sets() -> None:
    """CONFIGURE-5."""
    assert documented_caps() == CAPPED_LOGGER_LEVELS


def test_the_request_line_appears_at_the_error_level(
    monkeypatch: pytest.MonkeyPatch, captured_logs: CapturedLogs
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "error")
    configure("levels")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/items/1")

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    logs = captured_logs()
    assert [line["status"] for line in logs.request_lines()] == [200]
    assert {line["level"] for line in logs.all()} == {"info"}


_LEVELS = [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL]

# The child loggers each capped library writes through, which inherit the cap of their parent.
_CHILD_OF_CAPPED = {
    "httpcore": ("httpcore.http11",),
    "httpcore2": ("httpcore2.http11",),
    "sqlalchemy.dialects.postgresql": ("sqlalchemy.dialects.postgresql.psycopg",),
    "mcp": ("mcp.client.streamable_http",),
    "botocore": ("botocore.credentials",),
    "urllib3": (
        "urllib3.connection",
        "urllib3.connectionpool",
        "urllib3.contrib.pyopenssl",
        "urllib3.poolmanager",
        "urllib3.response",
        "urllib3.util.retry",
    ),
    "piper": ("piper.voice",),
    "piper_tts": ("piper_tts.voice", "piper_tts.phoneme_ids"),
}
_EMITTING_LOGGERS = [
    *((name, name) for name in CAPPED_LOGGER_NAMES),
    *((name, child) for name, children in _CHILD_OF_CAPPED.items() for child in children),
]


def _steps_from(cap: int, steps: int) -> int:
    return _LEVELS[_LEVELS.index(cap) + steps]


@pytest.mark.parametrize(
    ("capped", "emitting"),
    [pytest.param(*pair, id=f"{pair[1]} under the cap of {pair[0]}") for pair in _EMITTING_LOGGERS],
)
@pytest.mark.parametrize(
    ("setting_steps", "emitted_steps", "appears"),
    [
        pytest.param(1, 0, False, id="a root level above the cap silences a line at the cap"),
        pytest.param(1, 1, True, id="a root level above the cap lets a line at that level through"),
        pytest.param(None, -1, False, id="the debug root level leaves a line below the cap out"),
        pytest.param(None, 0, True, id="the debug root level lets a line at the cap through"),
        pytest.param(None, None, False, id="the debug root level leaves a debug line out"),
    ],
)
def test_a_logger_cap_only_raises_the_floor_of_the_log_level(
    capped: str,
    emitting: str,
    setting_steps: int | None,
    emitted_steps: int | None,
    appears: bool,
) -> None:
    """CONFIGURE-5."""
    cap = cap_of(capped)
    setting = logging.DEBUG if setting_steps is None else _steps_from(cap, setting_steps)
    emitted = logging.DEBUG if emitted_steps is None else _steps_from(cap, emitted_steps)

    with captured("levels", level=setting) as stream:
        logging.getLogger(emitting).log(emitted, "capped library line")

    assert ("capped library line" in {line["event"] for line in stream.all()}) is appears


def test_a_capped_logger_line_stays_off_the_request_path(
    monkeypatch: pytest.MonkeyPatch, captured_logs: CapturedLogs
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "info")
    configure("levels")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/items/1")
        logging.getLogger("httpx").log(logging.INFO, "capped library line")

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    logs = captured_logs()
    assert [line["status"] for line in logs.request_lines()] == [200]
    assert "capped library line" not in {line["event"] for line in logs.all()}


class _Origin(BaseHTTPRequestHandler):
    """Redirects `/moved/...`, answers `/garbled/...` with a header line that has no colon."""

    def do_GET(self) -> None:
        if self.path.startswith("/garbled/"):
            self.wfile.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n"
                b"no colon header-secret\r\nX-After-It: kept\r\n\r\n"
            )
            return
        if self.path.startswith("/moved/"):
            self.send_response(302)
            self.send_header("Location", "/there/location-secret")
        else:
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


@contextmanager
def _an_origin() -> Generator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Origin)
    with serving_in_a_thread(server):
        yield f"http://127.0.0.1:{server.server_port}"


# Each makes its request, proves that it went the way its name says and returns the request's
# texts that no line may carry.
def _a_retried_connection_failure(pool: urllib3.PoolManager) -> tuple[str, ...]:
    with socket.socket() as refusing:
        # Bound and never listening: the port refuses, and no other process can take it.
        refusing.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{refusing.getsockname()[1]}/person/path-secret?token=query-secret"
        with pytest.raises(urllib3.exceptions.MaxRetryError):
            pool.request("GET", url, retries=1)
    return ("path-secret", "query-secret")


def _a_redirect(pool: urllib3.PoolManager) -> tuple[str, ...]:
    with _an_origin() as origin:
        response = pool.request("GET", f"{origin}/moved/path-secret?token=query-secret")

    assert response.status == 200
    return ("path-secret", "query-secret", "location-secret")


def _an_answer_with_a_malformed_header(pool: urllib3.PoolManager) -> tuple[str, ...]:
    with _an_origin() as origin:
        response = pool.request("GET", f"{origin}/garbled/path-secret?token=query-secret")

    assert response.status == 200
    assert "X-After-It" not in response.headers
    return ("path-secret", "query-secret", "header-secret")


@pytest.mark.parametrize(
    "level",
    [pytest.param(None, id="at the default level"), pytest.param("debug", id="at the debug level")],
)
@pytest.mark.parametrize(
    "request_through",
    [
        pytest.param(_a_retried_connection_failure, id="a retried connection failure"),
        pytest.param(_a_redirect, id="a redirect"),
        pytest.param(_an_answer_with_a_malformed_header, id="an answer with a malformed header"),
    ],
)
def test_a_urllib3_request_leaves_no_line_with_its_path_query_or_header_text(
    monkeypatch: pytest.MonkeyPatch,
    captured_logs: CapturedLogs,
    request_through: Callable[[urllib3.PoolManager], tuple[str, ...]],
    level: str | None,
) -> None:
    if level is not None:
        monkeypatch.setenv("LOG_LEVEL", level)
    configure("clients")

    with urllib3.PoolManager() as pool:
        secrets = request_through(pool)

    logs = captured_logs()
    for secret in secrets:
        logs.assert_no_secret(secret)
