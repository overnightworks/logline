"""For a host's tests: configure logline for a block, capture its JSON lines and query them.

Importing this module imports no test framework.
"""

import asyncio
import json
import logging
import sys
import threading
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from opentelemetry.propagate import get_global_textmap, set_global_textmap

from logline import asyncio_records
from logline.configuration import TOUCHED_LOGGER_NAMES, TextSink, apply_configuration
from logline.outgoing_trace import is_enabled, set_enabled
from logline.request import REQUEST_EVENT, REQUEST_LOGGER_NAME, WEBSOCKET_EVENT

if TYPE_CHECKING:
    from logging import _FilterType

__all__ = ["LogLine", "LogStream", "captured", "configured", "parse_lines"]

type LogLine = dict[str, object]


def parse_lines(text: str, *, strict: bool = True) -> list[LogLine]:
    """Parse newline-delimited JSON objects from `text`, skipping blank lines.

    With `strict=True` (the default), every non-empty line must decode to a JSON object;
    malformed JSON or any other JSON value raises `ValueError`. With `strict=False`, lines
    that do not start with `{` are skipped so mixed output such as a traceback still yields
    its JSON lines.
    """
    lines: list[LogLine] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        if not strict and not raw.startswith("{"):
            continue
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected a JSON object log line, got {type(parsed).__name__}")
        lines.append(parsed)
    return lines


class LogStream:
    """Thread-safe capture and query view over newline-delimited JSON log lines."""

    def __init__(self, initial: str = "") -> None:
        self._condition = threading.Condition()
        self._chunks: list[str] = [initial]
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    def _append(self, chunk: str) -> None:
        with self._condition:
            self._chunks.append(chunk)
            self._condition.notify_all()
            for loop, arrived in self._waiters:
                loop.call_soon_threadsafe(arrived.set)

    def _events_unlocked(self, event: str, *, logger: str | None) -> list[LogLine]:
        return [
            line
            for line in parse_lines("".join(self._chunks))
            if line.get("event") == event and (logger is None or line.get("logger") == logger)
        ]

    def text(self) -> str:
        """Return all captured text so far."""
        with self._condition:
            return "".join(self._chunks)

    def all(self) -> list[LogLine]:
        """Return every captured JSON log line, in the order written."""
        return parse_lines(self.text())

    def events(self, event: str, *, logger: str | None = None) -> list[LogLine]:
        """Return captured lines for `event`, optionally restricted to one `logger`."""
        with self._condition:
            return self._events_unlocked(event, logger=logger)

    def of_logger(self, logger: str) -> list[LogLine]:
        """Return captured lines written by `logger`."""
        return [line for line in self.all() if line.get("logger") == logger]

    def request_lines(self) -> list[LogLine]:
        """Return captured HTTP request lines (`request.ended` on `logline.request`)."""
        return self.events(REQUEST_EVENT, logger=REQUEST_LOGGER_NAME)

    def session_lines(self) -> list[LogLine]:
        """Return captured WebSocket session lines (`websocket.ended` on `logline.request`)."""
        return self.events(WEBSOCKET_EVENT, logger=REQUEST_LOGGER_NAME)

    def wait_for(
        self,
        event: str,
        *,
        logger: str | None = None,
        count: int = 1,
        timeout: float = 5.0,
    ) -> list[LogLine]:
        """Block until at least `count` matching lines arrive, or raise `TimeoutError`."""
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                matched = self._events_unlocked(event, logger=logger)
                if len(matched) >= count:
                    return matched
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for {count} {event!r} line(s) "
                        f"(logger={logger!r}); saw {len(matched)}"
                    )
                self._condition.wait(remaining)

    async def await_for(
        self,
        event: str,
        *,
        logger: str | None = None,
        count: int = 1,
        timeout: float = 5.0,
    ) -> list[LogLine]:
        """Wait asynchronously until `count` matching lines arrive, or raise `TimeoutError`."""
        loop = asyncio.get_running_loop()
        arrived = asyncio.Event()
        waiter = (loop, arrived)
        with self._condition:
            self._waiters.add(waiter)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    arrived.clear()
                    matched = self.events(event, logger=logger)
                    if len(matched) >= count:
                        return matched
                    await arrived.wait()
        except TimeoutError:
            matched = self.events(event, logger=logger)
            raise TimeoutError(
                f"Timed out waiting for {count} {event!r} line(s) "
                f"(logger={logger!r}); saw {len(matched)}"
            ) from None
        finally:
            with self._condition:
                self._waiters.discard(waiter)

    def assert_no_secret(self, secret: str, *, logger_prefix: str = "") -> None:
        """Raise `AssertionError` if any line under `logger_prefix` contains `secret`."""
        leaked = [
            line
            for line in self.all()
            if str(line.get("logger", "")).startswith(logger_prefix) and secret in json.dumps(line)
        ]
        if leaked:
            offenders = [(line.get("logger"), line.get("event")) for line in leaked]
            raise AssertionError(f"Secret appeared in {len(leaked)} log line(s): {offenders}")


class _StreamSink:
    """Adapter handing `logging.StreamHandler` writes into a `LogStream`."""

    def __init__(self, stream: LogStream) -> None:
        self._stream = stream

    def write(self, text: str, /) -> int:
        self._stream._append(text)
        return len(text)

    def flush(self) -> None:
        pass


@dataclass(frozen=True, slots=True)
class LoggerState:
    logger: logging.Logger
    handlers: list[logging.Handler]
    filters: list[_FilterType]
    level: int
    propagate: bool

    @classmethod
    def of(cls, logger: logging.Logger) -> LoggerState:
        return cls(logger, logger.handlers[:], logger.filters[:], logger.level, logger.propagate)

    def restore(self) -> None:
        self.logger.handlers[:] = self.handlers
        self.logger.filters[:] = self.filters
        self.logger.setLevel(self.level)
        self.logger.propagate = self.propagate


@contextmanager
def _configured_with(
    service: str,
    *,
    stream: TextSink | None = None,
    level: int | str | None = None,
) -> Iterator[None]:
    logger_states = [LoggerState.of(logging.getLogger(name)) for name in TOUCHED_LOGGER_NAMES]
    logger_class = logging.getLoggerClass()
    structlog_was_configured = structlog.is_configured()
    structlog_configuration = structlog.get_config()
    process_hook = sys.excepthook
    thread_hook = threading.excepthook
    warning_hook = warnings.showwarning
    unraisable_hook = sys.unraisablehook
    propagator = get_global_textmap()
    carrying_trace = is_enabled()
    coding_asyncio = asyncio_records.is_enabled()
    try:
        apply_configuration(service, stream=stream, level=level)
        yield
    finally:
        sys.excepthook = process_hook
        threading.excepthook = thread_hook
        warnings.showwarning = warning_hook
        sys.unraisablehook = unraisable_hook
        set_global_textmap(propagator)
        set_enabled(carrying_trace)
        asyncio_records.set_enabled(coding_asyncio)
        logging.setLoggerClass(logger_class)
        for state in logger_states:
            state.restore()
        if structlog_was_configured:
            structlog.configure(**structlog_configuration)
        else:
            structlog.reset_defaults()


@contextmanager
def configured(service: str) -> Iterator[None]:
    """Call `configure(service)`, and on exit restore the logging state it changed.

    Restored are the handlers, filters, level and propagation of the root logger, uvicorn's, the
    HTTP clients', the request and the capped library loggers, structlog's configuration and the
    stdlib logger class structlog's factory installs, the process's and the threads' exception
    hooks, the unraisable-exception hook and the warning display, OpenTelemetry's global propagator,
    whether outgoing requests and thread pool work items carry the trace and whether asyncio's
    failures are coded, as they were on entry. The carriers stay installed on the HTTP clients and
    on `ThreadPoolExecutor.submit` and their methods are never reassigned, so a wrapper a host put
    on one survives; asyncio's default exception handler stays wrapped and, once the block ends,
    writes asyncio's own record again.
    """
    with _configured_with(service):
        yield


@contextmanager
def captured(service: str, *, level: int | str | None = None) -> Iterator[LogStream]:
    """Run with logline configured for `service`, capturing its JSON lines in a `LogStream`.

    Restores every logging setting `configured` restores on exit. The root handler writes
    directly to the returned `LogStream` without touching `sys.stdout`, so capture works
    identically inside fixtures, threads and nested blocks. Pass `level` (a logging integer or
    level name such as `"debug"`) to override `LOG_LEVEL` for the block.
    """
    stream = LogStream()
    with _configured_with(service, stream=_StreamSink(stream), level=level):
        yield stream
