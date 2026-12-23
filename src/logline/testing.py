"""For a host's tests: configure logline for a block, capture its JSON lines and query them.

Importing this module imports no test framework.
"""

import asyncio
import json
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

from logline.configuration import TextSink, apply_configuration, restoring_configuration
from logline.request import REQUEST_EVENT, REQUEST_LOGGER_NAME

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
        lines.append(cast(LogLine, parsed))
    return lines


class LogStream:
    """Thread-safe capture and query view over newline-delimited JSON log lines.

    `LogStream(result.stdout)` queries text captured elsewhere. `strict=False` makes every query
    skip non-JSON lines as `parse_lines` does, for process output that mixes log lines with other
    text.

    A `LogStream` is also a text sink, so a host whose entry point calls `configure` itself
    captures that call's lines with `logs = LogStream()` and
    `with configured("notes"), contextlib.redirect_stdout(logs): configure_logging()`;
    `configured` restores the logging afterwards.
    """

    def __init__(self, initial: str = "", *, strict: bool = True) -> None:
        self._strict = strict
        self._condition = threading.Condition()
        self._chunks: list[str] = [initial]
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    def write(self, text: str, /) -> int:
        """Append `text` as captured output, so a host's own configuration can write here."""
        with self._condition:
            self._chunks.append(text)
            self._condition.notify_all()
            for loop, arrived in self._waiters:
                loop.call_soon_threadsafe(arrived.set)
        return len(text)

    def flush(self) -> None:
        """Required by `logging.StreamHandler`; writes are captured immediately."""

    def _events_unlocked(self, *events: str, logger: str | None) -> list[LogLine]:
        return [
            line
            for line in parse_lines("".join(self._chunks), strict=self._strict)
            if line.get("event") in events and (logger is None or line.get("logger") == logger)
        ]

    def text(self) -> str:
        """Return all captured text so far."""
        with self._condition:
            return "".join(self._chunks)

    def all(self, *, logger_prefix: str = "") -> list[LogLine]:
        """Return every captured JSON log line whose `logger` starts with `logger_prefix`, in the
        order written.
        """
        return [
            line
            for line in parse_lines(self.text(), strict=self._strict)
            if str(line.get("logger", "")).startswith(logger_prefix)
        ]

    def events(self, event: str, *further_events: str, logger: str | None = None) -> list[LogLine]:
        """Return captured lines of any of the named events, in the order written.

        `logger` restricts the lines of every named event to that one logger.
        """
        with self._condition:
            return self._events_unlocked(event, *further_events, logger=logger)

    def of_logger(self, logger: str) -> list[LogLine]:
        """Return captured lines written by `logger`."""
        return [line for line in self.all() if line.get("logger") == logger]

    def request_lines(self) -> list[LogLine]:
        """Return captured HTTP request lines (`request.ended` on `logline.request`)."""
        return self.events(REQUEST_EVENT, logger=REQUEST_LOGGER_NAME)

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
    ) -> list[LogLine]:
        """Wait asynchronously until `count` matching lines arrive; bound with `asyncio.timeout`."""
        loop = asyncio.get_running_loop()
        arrived = asyncio.Event()
        waiter = (loop, arrived)
        with self._condition:
            self._waiters.add(waiter)
        try:
            while True:
                arrived.clear()
                matched = self.events(event, logger=logger)
                if len(matched) >= count:
                    return matched
                await arrived.wait()
        finally:
            with self._condition:
                self._waiters.discard(waiter)

    def assert_no_secret(self, secret: str, *, logger_prefix: str = "") -> None:
        """Raise `AssertionError` if any line whose `logger` starts with `logger_prefix` contains
        `secret`.

        Check a secret with this, never with `secret in logs.text()`: a line writes a non-ASCII
        character, a double quote, a backslash or a control character as a JSON escape, so the text
        does not contain such a secret, while this matches it as the line escapes it.
        """
        escaped_secret = json.dumps(secret)[1:-1]
        leaked = [
            line
            for line in self.all(logger_prefix=logger_prefix)
            if escaped_secret in json.dumps(line)
        ]
        if leaked:
            offenders = [(line.get("logger"), line.get("event")) for line in leaked]
            raise AssertionError(f"Secret appeared in {len(leaked)} log line(s): {offenders}")


@contextmanager
def _configured_with(
    service: str,
    *,
    stream: TextSink | None = None,
    level: int | str | None = None,
) -> Generator[None]:
    with restoring_configuration():
        apply_configuration(service, stream=stream, level=level)
        yield


@contextmanager
def configured(service: str) -> Generator[None]:
    """Call `configure(service)`, writing to `sys.stdout`, and on exit restore the logging state it
    changed.

    Inside the block a covered client's request and a thread pool's work item carry the current
    trace as `configure` says, so a test that asserts a request's exact headers sees the added ones.

    Restored are the handlers, filters, level and propagation of the root logger and of uvicorn's,
    `asyncio`'s, the HTTP clients', the request and the capped library loggers, structlog's
    configuration and the stdlib logger class structlog's factory installs, the process's and the
    threads' exception hooks, the unraisable-exception hook and the warning display, OpenTelemetry's
    global propagator, whether outgoing requests and thread pool work items carry the trace and
    whether asyncio's failures are coded, as they were on entry. The carriers stay installed on the
    HTTP clients and on `ThreadPoolExecutor.submit` and their methods are never reassigned, so a
    wrapper a host or a library put on one survives; asyncio's default exception handler stays
    wrapped and, once the block ends, writes asyncio's own record again.

    One `configured` or `captured` block is open at a time per process, apart from nested ones:
    overlapping blocks in two threads restore the logging out of order.
    """
    with _configured_with(service):
        yield


@contextmanager
def captured(service: str, *, level: int | str | None = None) -> Generator[LogStream]:
    """Run with logline configured for `service`, capturing its JSON lines in a `LogStream`.

    Restores every logging setting `configured` restores on exit. The root handler writes
    directly to the returned `LogStream` without touching `sys.stdout`, so capture works
    identically inside fixtures and nested blocks, and lines written from any thread inside the
    block are captured. Pass `level` (a logging integer or level name such as `"debug"`) to
    override `LOG_LEVEL` for the block.

    One `configured` or `captured` block is open at a time per process, apart from nested ones:
    overlapping blocks in two threads restore the logging out of order.
    """
    stream = LogStream()
    with _configured_with(service, stream=stream, level=level):
        yield stream
