import ast
import asyncio
import contextlib
import http.client
import logging
import sys
import threading
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import httpx
import httpx2
import pytest
import structlog
from opentelemetry.propagate import get_global_textmap, set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

import logline.testing as testing_module
from logline import REQUEST_EVENT, RequestLine, configure
from logline.request import REQUEST_LOGGER_NAME
from logline.testing import LogLine, LogStream, captured, configured, parse_lines
from logline.trace import current_trace_id
from tests.support.failing_process import forget_a_failing_task
from tests.support.incoming_trace import INCOMING_TRACE_ID
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs, logger_settings
from tests.support.outgoing_clients import CLIENTS, TRACEPARENT, EchoServer, inside_a_request

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]


@dataclass(frozen=True)
class _Seen:
    """What a host can observe of the process's logging."""

    loggers: dict[str, tuple[int, bool, tuple[object, ...], tuple[object, ...]]]
    structlog_is_configured: bool
    structlog_processors: list[object]


def _seen() -> _Seen:
    return _Seen(
        loggers=logger_settings(),
        structlog_is_configured=structlog.is_configured(),
        structlog_processors=list(structlog.get_config()["processors"]),
    )


def _leave_logging_in_a_host_state() -> None:
    uvicorn_error = logging.getLogger(UVICORN_ERROR_LOGGER)
    uvicorn_error.addHandler(logging.NullHandler())
    uvicorn_error.addFilter(lambda record: True)
    uvicorn_error.setLevel(logging.ERROR)
    uvicorn_error.propagate = False
    logging.getLogger("httpx").setLevel(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)


def test_lines_inside_the_block_are_json(captured_logs: CapturedLogs) -> None:
    with configured("inside"):
        logging.getLogger("some_library").warning("a line")

    (line,) = captured_logs().all()
    assert (line["service"], line["event"]) == ("inside", "a line")


@pytest.mark.parametrize("structlog_configured_before", [False, True])
def test_leaving_the_block_restores_the_logging_the_host_had(
    structlog_configured_before: bool,
) -> None:
    _leave_logging_in_a_host_state()
    if structlog_configured_before:
        structlog.configure(processors=[structlog.processors.add_log_level])
    before = _seen()

    with configured("restoring"):
        assert _seen() != before

    assert _seen() == before


def test_leaving_the_block_restores_the_logger_class_the_host_had() -> None:
    class HostLogger(logging.Logger):
        pass

    original_class = logging.getLoggerClass()
    logging.setLoggerClass(HostLogger)
    try:
        with configured("logger-class"):
            pass

        assert logging.getLoggerClass() is HostLogger
    finally:
        logging.setLoggerClass(original_class)


def test_a_failing_block_still_restores_the_logging() -> None:
    before = _seen()

    with pytest.raises(ZeroDivisionError), configured("failing"):
        raise ZeroDivisionError

    assert _seen() == before


def test_blocks_in_a_row_each_restore_and_no_handler_accumulates(
    captured_logs: CapturedLogs,
) -> None:
    before = _seen()

    with configured("first"):
        logging.getLogger("some_library").warning("in the first")
    with configured("second"):
        logging.getLogger("some_library").warning("in the second")

    assert _seen() == before
    assert [line["event"] for line in captured_logs().all()] == [
        "in the first",
        "in the second",
    ]


def test_a_block_inside_a_process_configured_earlier_restores_that_configuration(
    captured_logs: CapturedLogs,
) -> None:
    configure("outer")
    with configured("inner"):
        logging.getLogger("some_library").warning("inner line")
    logging.getLogger("some_library").warning("outer line")

    services = {line["event"]: line["service"] for line in captured_logs().all()}
    assert services == {"inner line": "inner", "outer line": "outer"}


@pytest.mark.parametrize("block_raises", [False, True], ids=["returns", "raises"])
def test_leaving_the_block_restores_the_global_propagator_the_host_had(block_raises: bool) -> None:
    host_propagator = CompositePropagator([])
    set_global_textmap(host_propagator)

    with contextlib.suppress(RuntimeError), configured("propagator"):
        assert isinstance(get_global_textmap(), TraceContextTextMapPropagator)
        if block_raises:
            raise RuntimeError

    assert get_global_textmap() is host_propagator


@pytest.mark.parametrize("block_raises", [False, True], ids=["returns", "raises"])
def test_leaving_the_block_restores_every_piece_of_state_the_host_had(
    block_raises: bool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    class HostLogger(logging.Logger):
        pass

    def host_hook(*_: object) -> None:
        return None

    host_hooks = (host_hook,) * 4
    host_propagator = CompositePropagator([])
    logging.setLoggerClass(HostLogger)
    set_global_textmap(host_propagator)
    monkeypatch.setattr(sys, "excepthook", host_hooks[0])
    monkeypatch.setattr(threading, "excepthook", host_hooks[1])
    monkeypatch.setattr(warnings, "showwarning", host_hooks[2])
    monkeypatch.setattr(sys, "unraisablehook", host_hooks[3])
    _leave_logging_in_a_host_state()
    logging.getLogger("asyncio").addFilter(lambda record: True)
    before = _seen()

    with contextlib.suppress(RuntimeError), configured("everything"):
        if block_raises:
            raise RuntimeError

    assert _seen() == before
    assert logging.getLoggerClass() is HostLogger
    assert get_global_textmap() is host_propagator
    hooks_after = (sys.excepthook, threading.excepthook, warnings.showwarning, sys.unraisablehook)
    assert hooks_after == host_hooks
    with ThreadPoolExecutor(max_workers=1) as pool, inside_a_request():
        assert pool.submit(current_trace_id).result() is None
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        asyncio.run(forget_a_failing_task())
    assert [r.getMessage() for r in caplog.records if r.name == "asyncio"][0].startswith(
        "Task exception was never retrieved"
    )


@pytest.mark.parametrize("call", CLIENTS.values(), ids=CLIENTS.keys())
def test_leaving_the_block_stops_the_trace_reaching_outgoing_calls(
    echo: EchoServer, call: Callable[[str, dict[str, str]], None]
) -> None:
    with configured("outgoing"), inside_a_request():
        call(echo.url, {})
    carried_inside = TRACEPARENT in echo.last

    with inside_a_request():
        call(echo.url, {})

    assert (carried_inside, TRACEPARENT in echo.last) == (True, False)


def test_leaving_the_block_stops_a_thread_pool_item_seeing_the_submitters_trace() -> None:
    with configured("pool"), ThreadPoolExecutor(max_workers=1) as pool, inside_a_request():
        seen_inside = pool.submit(current_trace_id).result()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(int).result()
        with inside_a_request():
            seen_after = pool.submit(current_trace_id).result()

    assert (seen_inside, seen_after) == (INCOMING_TRACE_ID, None)


@pytest.mark.parametrize(
    ("client_class", "method", "call"),
    [
        pytest.param(
            http.client.HTTPConnection, "endheaders", CLIENTS["http.client"], id="http.client"
        ),
        pytest.param(httpx.Client, "send", CLIENTS["httpx"], id="httpx"),
        pytest.param(httpx.AsyncClient, "send", CLIENTS["httpx-async"], id="httpx-async"),
        pytest.param(httpx2.Client, "send", CLIENTS["httpx2"], id="httpx2"),
        pytest.param(httpx2.AsyncClient, "send", CLIENTS["httpx2-async"], id="httpx2-async"),
        pytest.param(
            ThreadPoolExecutor, "submit", CLIENTS["thread-pool-submit"], id="thread-pool-submit"
        ),
    ],
)
def test_a_wrapper_put_on_a_patched_method_after_configure_survives_the_block(
    monkeypatch: pytest.MonkeyPatch,
    echo: EchoServer,
    client_class: type,
    method: str,
    call: Callable[[str, dict[str, str]], None],
) -> None:
    wrapped_calls: list[object] = []
    with configured("wrapped"):
        patched = getattr(client_class, method)

        def wrapper(*args: object, **kwargs: object) -> object:
            wrapped_calls.append(args[0])
            return patched(*args, **kwargs)

        monkeypatch.setattr(client_class, method, wrapper)

    with inside_a_request():
        call(echo.url, {})

    assert getattr(client_class, method) is wrapper
    assert (len(wrapped_calls), TRACEPARENT in echo.last) == (1, False)


def test_a_host_configuring_logging_itself_writes_its_lines_into_a_log_stream() -> None:
    def configure_logging(service: str) -> None:
        configure(service)
        logging.getLogger().handlers[0].addFilter(lambda record: record.getMessage() != "hidden")

    logs = LogStream()
    with configured("restored"), contextlib.redirect_stdout(logs):
        configure_logging("host")
        logging.getLogger("some_library").warning("shown")
        logging.getLogger("some_library").warning("hidden")

    (line,) = logs.all()
    assert (line["service"], line["event"]) == ("host", "shown")


def test_testing_module_imports_no_test_framework() -> None:
    assert testing_module.__file__ is not None
    module = Path(testing_module.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(module)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])
    allowed = (set(sys.stdlib_module_names) - {"unittest"}) | {
        "logline",
        "structlog",
        "opentelemetry",
    }
    assert imported <= allowed


def test_parse_lines_skips_blank_lines_and_preserves_order() -> None:
    text = '\n  \n{"event": "first", "n": 1}\n\n{"event": "second", "n": 2}\n   \n'
    parsed: list[LogLine] = parse_lines(text)
    assert parsed == [{"event": "first", "n": 1}, {"event": "second", "n": 2}]
    assert parse_lines("") == []


@pytest.mark.parametrize(
    "bad_text",
    [
        pytest.param("not json\n", id="plain-text"),
        pytest.param('{"event": "unclosed"\n', id="broken-json"),
        pytest.param("[1, 2, 3]\n", id="json-array"),
        pytest.param("42\n", id="json-number"),
        pytest.param('"hello"\n', id="json-string"),
        pytest.param("null\n", id="json-null"),
    ],
)
def test_parse_lines_strict_raises_on_invalid_or_non_object_line(bad_text: str) -> None:
    with pytest.raises(ValueError):
        parse_lines(bad_text)


def test_parse_lines_non_strict_filters_mixed_output_and_still_rejects_broken_json() -> None:
    mixed = (
        "Traceback (most recent call last):\n"
        '  File "app.py", line 1, in <module>\n'
        '{"event": "job.started", "logger": "app"}\n'
        "RuntimeError: boom\n"
        '{"event": "job.failed", "logger": "app"}\n'
    )
    assert parse_lines(mixed, strict=False) == [
        {"event": "job.started", "logger": "app"},
        {"event": "job.failed", "logger": "app"},
    ]
    with pytest.raises(ValueError):
        parse_lines('plain line\n{"broken": \n', strict=False)


@pytest.fixture
def mixed_output() -> str:
    return (
        "starting up\n"
        '{"event": "app.started", "logger": "app"}\n'
        "Traceback (most recent call last):\n"
        '{"event": "app.started", "logger": "other"}\n'
    )


def test_a_non_strict_stream_selects_events_from_mixed_output_and_a_strict_one_raises(
    mixed_output: str,
) -> None:
    assert LogStream(mixed_output, strict=False).events("app.started", logger="app") == [
        {"event": "app.started", "logger": "app"}
    ]
    strict_stream = LogStream(mixed_output)
    with pytest.raises(ValueError):
        strict_stream.events("app.started")


def test_events_of_several_names_keep_the_written_order_and_the_logger_restricts_them() -> None:
    stream = LogStream(
        '{"event": "process.ready", "logger": "app", "n": 1}\n'
        '{"event": "request.ended", "logger": "app", "n": 2}\n'
        '{"event": "process.started", "logger": "worker", "n": 3}\n'
        '{"event": "process.started", "logger": "app", "n": 4}\n'
        '{"event": "process.ready", "logger": "worker", "n": 5}\n'
    )
    selected = stream.events("process.started", "process.ready")
    assert [line["n"] for line in selected] == [1, 3, 4, 5]
    of_app = stream.events("process.started", "process.ready", logger="app")
    assert [line["n"] for line in of_app] == [1, 4]


def _query_all(stream: LogStream) -> object:
    return stream.all()


def _query_of_logger(stream: LogStream) -> object:
    return stream.of_logger("app")


def _query_assert_no_secret(stream: LogStream) -> object:
    return stream.assert_no_secret("absent")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param(
            _query_all,
            [
                {"event": "app.started", "logger": "app"},
                {"event": "app.started", "logger": "other"},
            ],
            id="all",
        ),
        pytest.param(_query_of_logger, [{"event": "app.started", "logger": "app"}], id="of_logger"),
        pytest.param(_query_assert_no_secret, None, id="assert_no_secret"),
    ],
)
def test_a_non_strict_stream_skips_non_json_lines_in_every_parsing_query_and_a_strict_one_raises(
    query: Callable[[LogStream], object], expected: object, mixed_output: str
) -> None:
    assert query(LogStream(mixed_output, strict=False)) == expected
    strict_stream = LogStream(mixed_output)
    with pytest.raises(ValueError):
        query(strict_stream)


def test_captured_records_lines_without_touching_stdout_and_restores_state(
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = _seen()
    with captured("captured-service") as logs:
        logging.getLogger("app.worker").info("work.done")
        structlog.get_logger("app.api").warning("rate.limited", retries=2)
        logging.getLogger("app.worker").warning("rate.limited")

    assert _seen() == before
    assert capsys.readouterr().out == ""
    assert len(logs.text().splitlines()) == 3
    assert [line["event"] for line in logs.all()] == [
        "work.done",
        "rate.limited",
        "rate.limited",
    ]
    assert [line["logger"] for line in logs.events("rate.limited")] == ["app.api", "app.worker"]
    assert logs.events("rate.limited", logger="app.api")[0]["retries"] == 2
    assert [line["event"] for line in logs.of_logger("app.worker")] == [
        "work.done",
        "rate.limited",
    ]


def test_captured_level_overrides_env_and_validates_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "error")
    with captured("debug-service", level="debug") as debug_logs:
        logging.getLogger("app.debug").debug("detail.seen")
    assert [line["event"] for line in debug_logs.all()] == ["detail.seen"]

    with captured("error-service", level=logging.ERROR) as error_logs:
        logging.getLogger("app.quiet").warning("hidden.warning")
        logging.getLogger("httpx").warning("hidden.client")
        logging.getLogger("app.quiet").error("visible.error")
    assert [line["event"] for line in error_logs.all()] == ["visible.error"]

    before = _seen()
    with pytest.raises(ValueError, match="level is 'nope'"), captured("bad-level", level="nope"):
        pass
    assert _seen() == before


def test_captured_request_lines_are_those_of_the_request_logger() -> None:
    with captured("edge") as logs:
        with RequestLine("GET", [], ip="127.0.0.1") as request:
            request.set_status(200)
        logging.getLogger("app.other").info(REQUEST_EVENT)

    (http_line,) = logs.request_lines()
    assert (http_line["event"], http_line["logger"], http_line["status"]) == (
        REQUEST_EVENT,
        REQUEST_LOGGER_NAME,
        200,
    )


def test_wait_for_returns_immediately_wakes_on_thread_and_times_out() -> None:
    with captured("wait-sync") as logs:
        logging.getLogger("app.a").info("tick.logged")
        assert len(logs.wait_for("tick.logged", logger="app.a", count=1, timeout=1.0)) == 1

        def emit_later() -> None:
            logging.getLogger("app.a").info("tick.logged")

        thread = threading.Thread(target=emit_later)
        thread.start()
        matched = logs.wait_for("tick.logged", logger="app.a", count=2, timeout=2.0)
        thread.join()
        assert len(matched) == 2

        with pytest.raises(TimeoutError, match="never.arrives"):
            logs.wait_for("never.arrives", count=1, timeout=0.01)


def test_await_for_returns_immediately_wakes_from_thread_and_times_out() -> None:
    async def exercise() -> None:
        with captured("wait-async") as logs:
            logging.getLogger("app.b").info("async.tick")
            async with asyncio.timeout(1.0):
                assert len(await logs.await_for("async.tick", count=1)) == 1

            def emit_from_thread() -> None:
                logging.getLogger("app.b").info("async.tick")

            waiter = asyncio.create_task(logs.await_for("async.tick", logger="app.b", count=2))
            await asyncio.sleep(0)
            thread = threading.Thread(target=emit_from_thread)
            thread.start()
            async with asyncio.timeout(2.0):
                matched = await waiter
            thread.join()
            assert len(matched) == 2

            async def wait_past_deadline() -> None:
                async with asyncio.timeout(0.01):
                    await logs.await_for("missing.event", logger="app.b", count=1)

            with pytest.raises(TimeoutError):
                await wait_past_deadline()

    asyncio.run(exercise())


def test_all_with_logger_prefix_keeps_only_lines_of_loggers_under_it() -> None:
    with captured("prefix") as logs:
        structlog.get_logger("app.core").info("core.logged")
        structlog.get_logger("other.lib").info("other.logged")
        structlog.get_logger("app.web").info("web.logged")

    under_prefix = logs.all(logger_prefix="app.")
    assert [line["event"] for line in under_prefix] == ["core.logged", "web.logged"]
    assert len(logs.all()) == 3


def test_assert_no_secret_checks_prefix_and_fails_without_echoing_secret() -> None:
    secret = "s3cr3t-token-9988"
    with captured("secrets") as logs:
        structlog.get_logger("other.lib").info("other.logged", detail=secret)
        structlog.get_logger("app.core").info("safe.logged", item_id=7)

    logs.assert_no_secret(secret, logger_prefix="app.")
    with pytest.raises(AssertionError) as failure:
        logs.assert_no_secret(secret)
    message = str(failure.value)
    assert "other.lib" in message
    assert "other.logged" in message
    assert secret not in message

    empty = LogStream('{"event": "clean"}\n')
    empty.assert_no_secret(secret)


@pytest.mark.parametrize(
    ("secret", "near_miss"),
    [
        pytest.param("pässwört", "pässwort", id="non-ascii"),
        pytest.param('pa"ss', "pa'ss", id="double-quote"),
        pytest.param("pa\\ss", "pa/ss", id="backslash"),
        pytest.param("pa\tss", "pa ss", id="control-character"),
    ],
)
def test_assert_no_secret_finds_a_secret_that_the_line_escapes(secret: str, near_miss: str) -> None:
    with captured("secrets") as logs:
        structlog.get_logger("app.core").info("leak.logged", detail=secret)

    assert secret not in logs.text()
    with pytest.raises(AssertionError):
        logs.assert_no_secret(secret)
    logs.assert_no_secret(near_miss)
