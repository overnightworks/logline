from __future__ import annotations

import importlib
import logging
import sys
import threading
import warnings
from collections.abc import Iterator
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
import structlog
from opentelemetry.propagate import get_global_textmap, set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator
from structlog.stdlib import ProcessorFormatter

from logline import asyncio_records
from logline.outgoing_trace import is_enabled, set_enabled
from logline.testing import LoggerState, LogStream

if TYPE_CHECKING:
    from tests.support.loggers import CapturedLogs

pytest.register_assert_rewrite("tests.support")

# Imported after the rewrite is registered, so the helpers' asserts are rewritten.
all_loggers = importlib.import_module("tests.support.loggers").all_loggers
echo = importlib.import_module("tests.support.outgoing_clients").echo


@pytest.fixture(autouse=True)
def isolated_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test the logging and propagator as they were, and no logline environment."""
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("SERVICE_VERSION", raising=False)
    monkeypatch.delenv("OTEL_PROPAGATORS", raising=False)
    propagator = get_global_textmap()
    carrying_trace = is_enabled()
    coding_asyncio = asyncio_records.is_enabled()
    hooks = (sys.excepthook, threading.excepthook, warnings.showwarning, sys.unraisablehook)
    saved = {logger.name: LoggerState.of(logger) for logger in all_loggers()}
    yield
    set_global_textmap(propagator)
    set_enabled(carrying_trace)
    asyncio_records.set_enabled(coding_asyncio)
    sys.excepthook, threading.excepthook, warnings.showwarning, sys.unraisablehook = hooks
    for logger in all_loggers():
        state = saved.get(logger.name) or LoggerState(logger, [], [], logging.NOTSET, True)
        if logger is logging.getLogger():
            # The root's handlers belong to pytest's capture, which swaps them between the phases of
            # a test, so restoring the snapshot would bring back the setup phase's; only the ones
            # `configure` added go.
            for handler in state.logger.handlers[:]:
                if isinstance(handler.formatter, ProcessorFormatter):
                    state.logger.removeHandler(handler)
            state = replace(state, handlers=state.logger.handlers[:])
        state.restore()
    structlog.reset_defaults()


@pytest.fixture
def captured_logs(capsys: pytest.CaptureFixture[str]) -> CapturedLogs:
    """Give the test a call that returns the lines written to stdout since the last call."""
    return lambda: LogStream(capsys.readouterr().out)


@pytest.fixture
def host_with_otel_propagators_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the test the environment and propagator of a host that set `OTEL_PROPAGATORS=none`."""
    monkeypatch.setenv("OTEL_PROPAGATORS", "none")
    set_global_textmap(CompositePropagator([]))
