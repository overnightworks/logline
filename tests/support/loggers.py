import logging
from collections.abc import Callable

from logline.configuration import CAPPED_LOGGER_LEVELS, LoggerState
from logline.request import REQUEST_LOGGER_NAME, WEBSOCKET_EVENT
from logline.testing import LogLine, LogStream

UVICORN_ERROR_LOGGER = "uvicorn.error"

# What a test calls to get the lines the code under test wrote to stdout since its last call.
type CapturedLogs = Callable[[], LogStream]


def session_lines(logs: LogStream) -> list[LogLine]:
    """The WebSocket session lines (`websocket.ended` on `logline.request`) `logs` captured."""
    return logs.events(WEBSOCKET_EVENT, logger=REQUEST_LOGGER_NAME)


def all_loggers() -> list[logging.Logger]:
    """The root logger and every logger the process has created so far."""
    created = [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    ]
    return [logging.getLogger(), *created]


def a_new_logger(logger: logging.Logger) -> LoggerState:
    """The state of `logger` as the logging module creates it: no handler or filter, propagating."""
    return LoggerState(logger, [], [], logging.NOTSET, True)


def logger_settings() -> dict[str, tuple[int, bool, tuple[object, ...], tuple[object, ...]]]:
    """Level, propagation, handlers and filters of every logger that differs from a new one.

    A logger at a new logger's settings is left out, so one that exists only because something
    asked for it by name equals one that was never created.
    """
    return {
        logger.name: _settings(state)
        for logger in all_loggers()
        if _settings(state := LoggerState.of(logger)) != _settings(a_new_logger(logger))
    }


def _settings(state: LoggerState) -> tuple[int, bool, tuple[object, ...], tuple[object, ...]]:
    return (state.level, state.propagate, tuple(state.handlers), tuple(state.filters))


# The loggers `configure` caps, read from their owner so one added to its table is tested.
CAPPED_LOGGER_NAMES = list(CAPPED_LOGGER_LEVELS)


def cap_of(logger_name: str) -> int:
    """The level a test expects `logger_name` capped at: WARNING, ERROR for those named below."""
    at_error = {"urllib3", "piper", "piper_tts", "opentelemetry.trace.span"}
    return logging.ERROR if logger_name in at_error else logging.WARNING
