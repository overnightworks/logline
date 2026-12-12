import logging
from collections.abc import Callable

from logline.configuration import CAPPED_LOGGER_LEVELS
from logline.request import REQUEST_LOGGER_NAME, WEBSOCKET_EVENT
from logline.testing import LogLine, LogStream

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


def logger_settings() -> dict[str, tuple[int, bool, tuple[object, ...], tuple[object, ...]]]:
    """Level, propagation, handlers and filters of every logger that differs from a new one.

    A logger at a new logger's settings is left out, so one that exists only because something
    asked for it by name equals one that was never created.
    """
    settings = {
        logger.name: (logger.level, logger.propagate, tuple(logger.handlers), tuple(logger.filters))
        for logger in all_loggers()
    }
    new_logger = (logging.NOTSET, True, (), ())
    return {name: setting for name, setting in settings.items() if setting != new_logger}


# The loggers `configure` caps, read from their owner so one added to its table is tested.
CAPPED_LOGGER_NAMES = list(CAPPED_LOGGER_LEVELS)


def cap_of(logger_name: str) -> int:
    """The level a test expects `logger_name` capped at: WARNING, ERROR for piper and piper_tts."""
    return logging.ERROR if logger_name in {"piper", "piper_tts"} else logging.WARNING
