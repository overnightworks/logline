import logging

import pytest

from logline import Outcome, StepTimer, configure
from logline.testing import LogLine, LogStream
from logline.trace import current_trace_id
from tests.support.incoming_trace import INCOMING_TRACE_ID, INCOMING_TRACEPARENT
from tests.support.loggers import CapturedLogs
from tests.support.serving import get, serve_requests, serve_requests_answered
from tests.support.step_routes import (
    STEP_AGENT_ID,
    STEP_EVENT,
    STEP_FAILURE_MESSAGE,
    STEP_LOGGER,
)

pytestmark = pytest.mark.integration

_INFO, _ERROR = "info", "error"


def _step_line(lines: LogStream) -> LogLine:
    (line,) = lines.of_logger(STEP_LOGGER)
    return line


@pytest.mark.parametrize(
    ("path", "level", "outcome", "extra"),
    [
        pytest.param("/step/sync-end", _INFO, Outcome.OK, {}, id="end-in-a-sync-endpoint"),
        pytest.param(
            "/step/sync-end-cancelled",
            _INFO,
            Outcome.CANCELLED,
            {},
            id="end-cancelled-in-a-sync-endpoint",
        ),
        pytest.param(
            "/step/sync-end-failed",
            _ERROR,
            Outcome.FAILED,
            {"error_type": "ValueError"},
            id="end-failed-in-a-sync-endpoint",
        ),
        pytest.param(
            "/step/fail-then-cancel", _INFO, Outcome.CANCELLED, {}, id="cancellation-after-fail"
        ),
        pytest.param("/step/cancelled", _INFO, Outcome.CANCELLED, {}, id="cancelled"),
        pytest.param("/step/generator-closed", _INFO, Outcome.CANCELLED, {}, id="generator-closed"),
        pytest.param("/step/generator-finished", _INFO, Outcome.OK, {}, id="generator-finished"),
        pytest.param("/step/thread", _INFO, Outcome.OK, {}, id="sync-form-on-a-worker-thread"),
        pytest.param(
            "/step/thread-failed",
            _ERROR,
            Outcome.FAILED,
            {"error_type": "ValueError"},
            id="sync-form-failing-on-a-worker-thread",
        ),
        pytest.param(
            "/step/sync-endpoint", _INFO, Outcome.OK, {}, id="sync-form-in-a-sync-endpoint"
        ),
    ],
)
def test_a_step_writes_exactly_one_line_with_its_outcome_and_level(
    capsys: pytest.CaptureFixture[str],
    path: str,
    level: str,
    outcome: Outcome,
    extra: dict[str, str],
) -> None:
    _, lines = serve_requests(capsys, [get(path)])

    line = _step_line(lines)
    assert line["event"] == STEP_EVENT
    assert line["agent_id"] == STEP_AGENT_ID
    assert (line["level"], line["outcome"]) == (level, outcome.value)
    assert isinstance(line["duration_ms"], float)
    assert line["duration_ms"] >= 0
    assert {key: line[key] for key in extra} == extra
    assert "first_output_ms" not in line
    assert ("error_type" in line) == ("error_type" in extra)
    assert ("reason" in line) == ("reason" in extra)
    assert "started_at" not in line


@pytest.mark.parametrize("path", ["/step/failed-escaping", "/step/thread-failed"])
def test_a_failed_steps_line_carries_neither_the_message_nor_a_traceback(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    _, lines = serve_requests(capsys, [get(path)])

    line = _step_line(lines)
    assert "exception" not in line
    assert STEP_FAILURE_MESSAGE not in str(line)
    assert "Traceback" not in str(line)


def test_a_failed_steps_exception_on_a_worker_thread_reaches_the_caller_as_the_same_object(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, _, (answer,) = serve_requests_answered(capsys, [get("/step/thread-failed")])

    assert answer.json() == {"same": True}


def test_a_cancelled_step_lets_the_cancellation_propagate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, _, (answer,) = serve_requests_answered(capsys, [get("/step/cancelled")])

    assert answer.json()["cancelled"] is True


@pytest.mark.parametrize("path", ["/step/failed-escaping", "/step/add-reserved-escaping"])
def test_an_exception_that_leaves_the_step_unhandled_fails_the_request_with_one_step_line(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    _, lines = serve_requests(capsys, [get(path)])

    assert _step_line(lines)["outcome"] == Outcome.FAILED.value
    (request,) = lines.request_lines()
    assert (request["status"], request["outcome"]) == (500, Outcome.FAILED.value)


@pytest.mark.parametrize(
    "path",
    [
        "/step/ok",
        "/step/thread",
        "/step/thread-failed",
        "/step/sync-endpoint",
        "/step/end",
        "/step/sync-end",
        "/step/end-cancelled",
        "/step/sync-end-cancelled",
        "/step/end-failed",
        "/step/sync-end-failed",
    ],
)
def test_a_step_line_carries_the_trace_of_the_request_it_ran_in(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    _, lines = serve_requests(capsys, [get(path, traceparent=INCOMING_TRACEPARENT)])

    assert _step_line(lines)["trace_id"] == INCOMING_TRACE_ID
    (request,) = lines.request_lines()
    assert request["trace_id"] == INCOMING_TRACE_ID


@pytest.mark.parametrize("enters_a_block", [True, False], ids=["block", "end"])
def test_a_step_outside_any_trace_writes_null_span_ids_and_starts_no_trace(
    captured_logs: CapturedLogs, enters_a_block: bool
) -> None:
    configure("step-service")
    step = StepTimer(STEP_EVENT, logging.getLogger(STEP_LOGGER))

    if enters_a_block:
        with step:
            assert current_trace_id() is None
    else:
        step.end()

    (line,) = captured_logs().all()
    assert (line["span_id"], line["parent_span_id"], line["trace_id"]) == (None, None, None)
    assert current_trace_id() is None
