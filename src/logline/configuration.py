"""`configure`: the one call that makes every log line of a process a JSON object on stdout."""

import logging
import os
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import structlog
from opentelemetry.environment_variables import OTEL_PROPAGATORS
from opentelemetry.propagate import get_global_textmap, set_global_textmap
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from structlog.processors import JSONRenderer
from structlog.stdlib import BoundLogger, LoggerFactory, ProcessorFormatter, filter_by_level

from logline.asyncio_records import ASYNCIO_LOGGER_NAME, AsyncioCoding, install_asyncio_records
from logline.outgoing_trace import TraceCarrying, install_trace_carriers
from logline.process_failures import ProcessFailureHooks, install_process_failure_hooks
from logline.record import record_shape
from logline.request import REQUEST_LOGGER_NAME
from logline.uvicorn_records import UVICORN_ERROR_RECORDS

__all__: list[str] = []


class _SupportsFilter(Protocol):
    def filter(self, record: logging.LogRecord, /) -> bool | logging.LogRecord: ...


type _LogFilter = (
    logging.Filter | Callable[[logging.LogRecord], bool | logging.LogRecord] | _SupportsFilter
)

_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}
_DEFAULT_LEVEL_NAME = "info"
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")
# Each carries content below its cap: a URL with its query, an MCP session id, a postgres
# server notice, the credentials file path botocore writes at INFO, and spoken text and
# phonemes, which piper writes at DEBUG and WARNING and, since 1.9.0, under the name `piper_tts`,
# and the malformed member of an incoming `tracestate` header, which OpenTelemetry logs at WARNING.
# urllib3 writes a request's path and query at WARNING when it retries, the URL and the origin's
# header text there when a response's headers do not parse, and both URLs of a redirect at INFO.
CAPPED_LOGGER_LEVELS = {
    "httpx": logging.WARNING,
    "httpx2": logging.WARNING,
    "httpcore": logging.WARNING,
    "httpcore2": logging.WARNING,
    "mcp": logging.WARNING,
    "botocore": logging.WARNING,
    "urllib3": logging.ERROR,
    "sqlalchemy.dialects.postgresql": logging.WARNING,
    "piper": logging.ERROR,
    "piper_tts": logging.ERROR,
    "opentelemetry.trace.span": logging.ERROR,
}
_ROOT_LOGGER_NAME = ""


_TOUCHED_LOGGER_NAMES = (
    _ROOT_LOGGER_NAME,
    REQUEST_LOGGER_NAME,
    *_UVICORN_LOGGERS,
    ASYNCIO_LOGGER_NAME,
    *CAPPED_LOGGER_LEVELS,
)


@dataclass(frozen=True, slots=True)
class LoggerState:
    """The handlers, filters, level and propagation of one logger."""

    logger: logging.Logger
    handlers: list[logging.Handler]
    filters: Sequence[_LogFilter]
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


@dataclass(frozen=True, slots=True)
class StructlogState:
    """Structlog's configuration, or its defaults when it had none, and the stdlib logger class."""

    configured: bool
    configuration: dict[str, Any]
    logger_class: type[logging.Logger]

    @classmethod
    def of(cls) -> StructlogState:
        return cls(structlog.is_configured(), structlog.get_config(), logging.getLoggerClass())

    def restore(self) -> None:
        # The logger factory `apply_configuration` sets installs its class on the stdlib.
        logging.setLoggerClass(self.logger_class)
        if self.configured:
            structlog.configure(**self.configuration)
        else:
            structlog.reset_defaults()


class _DropAll(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return False


# One instance: Logger.addFilter ignores an instance it already holds, so a second `configure`
# adds nothing.
_DROP_ALL = _DropAll()


class TextSink(Protocol):
    """Minimal writable text stream accepted by `apply_configuration`."""

    def write(self, text: str, /) -> int: ...

    def flush(self) -> None: ...


def _resolve_level(level: int | str | None) -> int:
    if isinstance(level, int):
        return level
    name = os.environ.get("LOG_LEVEL", _DEFAULT_LEVEL_NAME) if level is None else level
    try:
        return _LEVELS[name.lower()]
    except KeyError:
        accepted = ", ".join(_LEVELS)
        source = "LOG_LEVEL" if level is None else "level"
        raise ValueError(f"{source} is {name!r}; accepted names are {accepted}") from None


def _set_global_propagator() -> None:
    """Set the global propagator to W3C trace context alone, unless `OTEL_PROPAGATORS` is set.

    The global, not a propagator of logline's own, so that a library which only calls
    `opentelemetry.propagate.inject` sends the same headers as logline and no baggage is continued
    or forwarded anywhere in the process. A set variable is the operator's choice.
    """
    # OpenTelemetry's own loader reads the variable the same way: empty counts as unset.
    if not os.environ.get(OTEL_PROPAGATORS):
        set_global_textmap(TraceContextTextMapPropagator())


def _json_stdout_handler(
    processors: list[structlog.typing.Processor], stream: TextSink
) -> logging.Handler:
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        ProcessorFormatter(
            foreign_pre_chain=processors,
            processors=[ProcessorFormatter.remove_processors_meta, JSONRenderer()],
        )
    )
    return handler


def _route_uvicorn_through_root() -> None:
    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.setLevel(logging.NOTSET)
        uvicorn_logger.propagate = True
    # A later `dictConfig` removes handlers but never filters, so the access log, which carries
    # the raw path, stays silent in every start mode.
    logging.getLogger("uvicorn.access").addFilter(_DROP_ALL)
    uvicorn_error = logging.getLogger("uvicorn.error")
    # INFO whatever the root level: websockets' DEBUG frames, which carry content, never reach the
    # filter under a debug root; under a quieter root the filter drops what the root level drops.
    uvicorn_error.setLevel(logging.INFO)
    uvicorn_error.addFilter(UVICORN_ERROR_RECORDS)


def apply_configuration(
    service: str,
    *,
    stream: TextSink | None = None,
    level: int | str | None = None,
) -> None:
    """Install logline's configuration writing to `stream` (default `sys.stdout`) at `level`."""
    root_level = _resolve_level(level)
    processors = record_shape(service, os.environ.get("SERVICE_VERSION") or None)
    structlog.configure(
        processors=[filter_by_level, *processors, ProcessorFormatter.wrap_for_formatter],
        logger_factory=LoggerFactory(),
        wrapper_class=BoundLogger,
        cache_logger_on_first_use=False,
    )
    root = logging.getLogger()
    # Every root handler goes: one foreign stream handler would write lines that are not JSON.
    root.handlers.clear()
    root.addHandler(_json_stdout_handler(processors, sys.stdout if stream is None else stream))
    root.setLevel(root_level)
    # A quiet root must not hide the line that audits every request.
    logging.getLogger(REQUEST_LOGGER_NAME).setLevel(logging.INFO)
    for name, cap in CAPPED_LOGGER_LEVELS.items():
        logging.getLogger(name).setLevel(max(cap, root_level))
    _route_uvicorn_through_root()
    _set_global_propagator()
    install_trace_carriers()
    install_asyncio_records()
    install_process_failure_hooks()


@contextmanager
def restoring_configuration() -> Generator[None]:
    """Give back, on exit and whether the block raises, every global `apply_configuration` changes.

    Restored are the handlers, filters, level and propagation of every logger it touches,
    structlog's configuration and the stdlib logger class, OpenTelemetry's global propagator, the
    process failure hooks, and whether the trace carriers and asyncio's coding are on. The
    carriers, asyncio's wrap and the exit handler stay installed.
    """
    logger_states = [LoggerState.of(logging.getLogger(name)) for name in _TOUCHED_LOGGER_NAMES]
    structlog_state = StructlogState.of()
    propagator = get_global_textmap()
    hooks = ProcessFailureHooks.of()
    trace_carrying = TraceCarrying.of()
    asyncio_coding = AsyncioCoding.of()
    try:
        yield
    finally:
        hooks.restore()
        set_global_textmap(propagator)
        trace_carrying.restore()
        asyncio_coding.restore()
        structlog_state.restore()
        for state in logger_states:
            state.restore()


def configure(service: str) -> None:
    """Make every log line of this process one JSON object on stdout; call once at the entry point.

    `service` names the app or service. `SERVICE_VERSION` is read here and `LOG_LEVEL` sets the
    root level; a malformed `LOG_LEVEL` raises `ValueError` before anything changes. The root
    logger's handlers are replaced by one that writes to `sys.stdout`. It also writes
    an uncaught exception, a thread's uncaught exception, a Python warning, an unraisable exception
    and every failure asyncio reports (an exception nobody retrieved, in a callback or on a
    transport) as record lines; a host's own `loop.set_exception_handler` still wins over the last.

    While `OTEL_PROPAGATORS` is unset or empty it also sets OpenTelemetry's global propagator to
    W3C trace context alone, so no baggage is continued or forwarded by any library of the process;
    a set variable leaves the global as OpenTelemetry built it from it.

    It also hands the global propagator's headers, `traceparent` and `tracestate` under that
    default, to every outgoing HTTP request of the process that goes through `http.client`
    (`urllib.request`, urllib3, requests, botocore) or through httpx or httpx2 where installed, and
    to every opening handshake of a `websockets` client where installed, with no call-site code. A
    request that already carries `traceparent` keeps it and gets no propagator header, and
    `OTEL_PROPAGATORS=none` adds none. `outgoing_headers()` stays for
    transports these do not cover, such as aiohttp and `websockets.legacy`.

    Every work item submitted to a `concurrent.futures.ThreadPoolExecutor` also runs with the
    OpenTelemetry context its submitter had, so `Executor.map`, asyncio's `run_in_executor` and
    boto3's managed transfers carry the trace; a thread a host or library starts and the other
    executors do not.
    """
    apply_configuration(service)
