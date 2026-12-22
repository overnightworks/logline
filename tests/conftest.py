from __future__ import annotations

import importlib
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest
from opentelemetry.propagate import set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator

from logline.configuration import LoggerState, restoring_configuration
from logline.testing import LogStream

if TYPE_CHECKING:
    from tests.support.loggers import CapturedLogs

pytest.register_assert_rewrite("tests.support")

# Imported after the rewrite is registered, so the helpers' asserts are rewritten.
loggers = importlib.import_module("tests.support.loggers")
all_loggers = loggers.all_loggers
a_new_logger = loggers.a_new_logger
echo = importlib.import_module("tests.support.outgoing_clients").echo
clock = importlib.import_module("tests.support.clock").clock


@pytest.fixture
def isolated_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give a configuring test its logging and propagator as they were, no logline environment."""
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("SERVICE_VERSION", raising=False)
    monkeypatch.delenv("OTEL_PROPAGATORS", raising=False)
    saved = {logger.name: LoggerState.of(logger) for logger in all_loggers()}
    with restoring_configuration():
        yield
    for logger in all_loggers():
        (saved.get(logger.name) or a_new_logger(logger)).restore()


@pytest.fixture
def captured_logs(capsys: pytest.CaptureFixture[str]) -> CapturedLogs:
    """Give the test a call that returns the lines written to stdout since the last call."""
    return lambda: LogStream(capsys.readouterr().out)


@pytest.fixture
def host_with_otel_propagators_none(
    monkeypatch: pytest.MonkeyPatch, isolated_logging: None
) -> None:
    """Give the test the environment and propagator of a host that set `OTEL_PROPAGATORS=none`."""
    monkeypatch.setenv("OTEL_PROPAGATORS", "none")
    set_global_textmap(CompositePropagator([]))
