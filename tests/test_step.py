import contextlib
import logging
import time
from collections.abc import Callable
from enum import Enum, auto
from operator import methodcaller

import pytest

from logline.step import FailedRuns, Outcome, StepTimer

_LOGGER = "scenario.steps"
_EVENT = "gateway_call.ended"
_AGENT_ID = "agent-7"
_LATER_AGENT_ID = "agent-8"
_OK_REASON = "silence"
_REFUSAL_REASON = "overloaded"
_FAILURE_REASON = "rate_limited"
_FAILURE_MESSAGE = "failure message that stays out of the line"
_COUNT = 42
_SECONDS_BEFORE_FIRST_OUTPUT = 1
_SECONDS_AFTER_FIRST_OUTPUT = 2
_EARLIER_START_SECONDS = 5

_INFO, _WARNING, _ERROR = logging.INFO, logging.WARNING, logging.ERROR

type _Call = Callable[[StepTimer], None]


class _Ending(Enum):
    """How the scenario's calls meet the timer's end."""

    BLOCK = auto()
    RAISING_BLOCK = auto()
    NO_BLOCK = auto()


class _Clock:
    """A clock that moves only when the test advances it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def read(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Give the test the clock every timer reads its durations on."""
    manual = _Clock()
    monkeypatch.setattr(time, "perf_counter", manual.read)
    return manual


@pytest.fixture
def step_records(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    return caplog


def _ms(seconds: int) -> int:
    return seconds * 1000


def _timer(*, started_at: float | None = None) -> StepTimer:
    return StepTimer(_EVENT, logging.getLogger(_LOGGER), started_at=started_at, agent_id=_AGENT_ID)


def _only_line(records: pytest.LogCaptureFixture) -> logging.LogRecord:
    (record,) = records.records
    return record


def _expected_to_raise(ending: _Ending) -> contextlib.AbstractContextManager[object]:
    if ending is _Ending.RAISING_BLOCK:
        return pytest.raises(ValueError)
    return contextlib.nullcontext()


def _run(timer: StepTimer, calls: list[_Call], ending: _Ending, failure: Exception) -> None:
    if ending is _Ending.NO_BLOCK:
        for call in calls:
            call(timer)
        return
    with timer:
        for call in calls:
            call(timer)
        if ending is _Ending.RAISING_BLOCK:
            raise failure


_degraded = methodcaller("degraded")
_handled = methodcaller("handled")
_ok_reason = methodcaller("reason", _OK_REASON)
_refuse = methodcaller("refuse", _REFUSAL_REASON)
_fail = methodcaller("fail", _FAILURE_REASON)
_end = methodcaller("end")
_end_cancelled = methodcaller("end_cancelled")
_end_failed = methodcaller("end_failed", ValueError(_FAILURE_MESSAGE))
_count_output = methodcaller("add", output_tokens=_COUNT)


def test_a_step_line_is_written_through_the_logger_the_caller_names_without_configure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reads the logger directly through caplog, not through uvicorn and stdout.

    A host that never calls `configure` is the case under test, and `configure` would replace
    the host's own logging setup.
    """
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        with StepTimer(_EVENT, logging.getLogger(_LOGGER), agent_id=_AGENT_ID):
            pass

    (record,) = caplog.records
    assert (record.name, record.getMessage(), record.levelno) == (
        _LOGGER,
        _EVENT,
        logging.INFO,
    )
    assert vars(record)["outcome"] == Outcome.OK.value
    assert vars(record)["agent_id"] == _AGENT_ID


@pytest.mark.parametrize("field", ["name", "module", "process", "args", "message", "asctime"])
def test_a_field_named_like_a_log_record_attribute_is_refused_when_the_timer_is_built(
    field: str,
) -> None:
    with pytest.raises(ValueError, match=field):
        StepTimer(_EVENT, logging.getLogger(_LOGGER), **{field: 1})


_FAILED_BY_EXCEPTION = {"error_type": "ValueError"}


@pytest.mark.parametrize(
    ("calls", "ending", "level", "outcome", "extra"),
    [
        pytest.param([], _Ending.BLOCK, _INFO, Outcome.OK, {}, id="succeeds"),
        pytest.param(
            [], _Ending.RAISING_BLOCK, _ERROR, Outcome.FAILED, _FAILED_BY_EXCEPTION, id="fails"
        ),
        pytest.param(
            [_handled],
            _Ending.RAISING_BLOCK,
            _WARNING,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="fails-and-its-unit-goes-on",
        ),
        pytest.param([_degraded], _Ending.BLOCK, _WARNING, Outcome.OK, {}, id="degraded"),
        pytest.param(
            [_refuse],
            _Ending.BLOCK,
            _INFO,
            Outcome.REFUSED,
            {"reason": _REFUSAL_REASON},
            id="refused",
        ),
        pytest.param(
            [_degraded, _refuse],
            _Ending.BLOCK,
            _WARNING,
            Outcome.REFUSED,
            {"reason": _REFUSAL_REASON},
            id="refused-and-degraded",
        ),
        pytest.param(
            [_fail],
            _Ending.BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="fail-without-an-exception",
        ),
        pytest.param(
            [_handled, _fail],
            _Ending.BLOCK,
            _WARNING,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="fail-without-an-exception-and-its-unit-goes-on",
        ),
        pytest.param(
            [_ok_reason],
            _Ending.BLOCK,
            _INFO,
            Outcome.OK,
            {"reason": _OK_REASON},
            id="ok-with-a-reason",
        ),
        pytest.param(
            [_ok_reason, _refuse],
            _Ending.BLOCK,
            _INFO,
            Outcome.REFUSED,
            {"reason": _REFUSAL_REASON},
            id="refuse-after-reason-replaces-it",
        ),
        pytest.param(
            [_ok_reason, _fail],
            _Ending.BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="fail-after-reason-replaces-it",
        ),
        pytest.param(
            [_ok_reason],
            _Ending.RAISING_BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="exception-after-reason-fails-without-it",
        ),
        pytest.param(
            [_ok_reason, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="cancellation-after-reason-carries-none",
        ),
        pytest.param(
            [_fail, _refuse],
            _Ending.BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="refuse-after-fail-changes-nothing",
        ),
        pytest.param(
            [_refuse, _fail],
            _Ending.BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="fail-after-refuse-fails-the-step",
        ),
        pytest.param(
            [_degraded, _fail],
            _Ending.BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="a-degraded-step-that-fails-stays-at-error",
        ),
        pytest.param(
            [_refuse],
            _Ending.RAISING_BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="exception-after-refuse-fails-without-the-refusal-reason",
        ),
        pytest.param(
            [_fail],
            _Ending.RAISING_BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON, "error_type": "ValueError"},
            id="exception-after-fail-carries-both",
        ),
        pytest.param(
            [
                methodcaller("add", input_tokens=1, output_tokens=_COUNT, duration_ms=-1),
                methodcaller("add", input_tokens=_COUNT, agent_id=_LATER_AGENT_ID),
                methodcaller("add", reason="caller", error_type="Caller", started_at=5),
            ],
            _Ending.BLOCK,
            _INFO,
            Outcome.OK,
            {"input_tokens": _COUNT, "output_tokens": _COUNT, "agent_id": _LATER_AGENT_ID},
            id="add-puts-counts-on-the-line-and-a-later-value-wins",
        ),
        pytest.param(
            [_count_output, _end],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.OK,
            {"output_tokens": _COUNT},
            id="end-writes-the-line-of-a-step-without-a-block",
        ),
        pytest.param(
            [_fail, _end],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON},
            id="end-after-fail-writes-the-failure",
        ),
        pytest.param(
            [_refuse, _end],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.REFUSED,
            {"reason": _REFUSAL_REASON},
            id="end-after-refuse-writes-the-refusal",
        ),
        pytest.param(
            [_end, _end], _Ending.NO_BLOCK, _INFO, Outcome.OK, {}, id="a-second-end-writes-none"
        ),
        pytest.param(
            [_end], _Ending.BLOCK, _INFO, Outcome.OK, {}, id="the-exit-after-end-writes-none"
        ),
        pytest.param(
            [_end],
            _Ending.RAISING_BLOCK,
            _INFO,
            Outcome.OK,
            {},
            id="an-exception-after-end-writes-no-second-line",
        ),
        pytest.param(
            [_count_output, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {"output_tokens": _COUNT},
            id="end-cancelled-writes-the-line-of-a-step-without-a-block",
        ),
        pytest.param(
            [_fail, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="end-cancelled-after-fail-carries-no-reason",
        ),
        pytest.param(
            [_refuse, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="end-cancelled-after-refuse-carries-no-reason",
        ),
        pytest.param(
            [_handled, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="end-cancelled-after-handled-stays-at-info",
        ),
        pytest.param(
            [_degraded, _end_cancelled],
            _Ending.NO_BLOCK,
            _WARNING,
            Outcome.CANCELLED,
            {},
            id="end-cancelled-after-degraded-is-a-warning",
        ),
        pytest.param(
            [_end_cancelled],
            _Ending.RAISING_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="an-exception-after-end-cancelled-writes-no-second-line",
        ),
        pytest.param(
            [_end_cancelled, _end],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="end-after-end-cancelled-writes-none",
        ),
        pytest.param(
            [_end, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.OK,
            {},
            id="end-cancelled-after-end-writes-none",
        ),
        pytest.param(
            [_end_cancelled, _end_cancelled],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="a-second-end-cancelled-writes-none",
        ),
        pytest.param(
            [_end_cancelled],
            _Ending.BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="the-exit-after-end-cancelled-writes-none",
        ),
        pytest.param(
            [_count_output, _end_failed],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"output_tokens": _COUNT, "error_type": "ValueError"},
            id="end-failed-writes-the-failure-of-a-step-without-a-block",
        ),
        pytest.param(
            [_fail, _end_failed],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            {"reason": _FAILURE_REASON, "error_type": "ValueError"},
            id="end-failed-after-fail-carries-both",
        ),
        pytest.param(
            [_handled, _end_failed],
            _Ending.NO_BLOCK,
            _WARNING,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="end-failed-after-handled-is-a-warning",
        ),
        pytest.param(
            [_degraded, _end_failed],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="end-failed-after-degraded-stays-an-error",
        ),
        pytest.param(
            [_end_failed, _end],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="end-after-end-failed-writes-none",
        ),
        pytest.param(
            [_end, _end_failed],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.OK,
            {},
            id="end-failed-after-end-writes-none",
        ),
        pytest.param(
            [_end_failed, _end_cancelled],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="end-cancelled-after-end-failed-writes-none",
        ),
        pytest.param(
            [_end_cancelled, _end_failed],
            _Ending.NO_BLOCK,
            _INFO,
            Outcome.CANCELLED,
            {},
            id="end-failed-after-end-cancelled-writes-none",
        ),
        pytest.param(
            [_end_failed, _end_failed],
            _Ending.NO_BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="a-second-end-failed-writes-none",
        ),
        pytest.param(
            [_end_failed],
            _Ending.BLOCK,
            _ERROR,
            Outcome.FAILED,
            _FAILED_BY_EXCEPTION,
            id="the-exit-after-end-failed-writes-none",
        ),
    ],
)
def test_a_step_writes_exactly_one_line_with_its_outcome_and_level(
    step_records: pytest.LogCaptureFixture,
    calls: list[_Call],
    ending: _Ending,
    level: int,
    outcome: Outcome,
    extra: dict[str, str | int],
) -> None:
    failure = ValueError(_FAILURE_MESSAGE)

    with _expected_to_raise(ending):
        _run(_timer(), calls, ending, failure)

    record = _only_line(step_records)
    line = vars(record)
    assert record.getMessage() == _EVENT
    assert line["agent_id"] == extra.get("agent_id", _AGENT_ID)
    assert (record.levelno, line["outcome"]) == (level, outcome.value)
    assert isinstance(line["duration_ms"], float)
    assert line["duration_ms"] >= 0
    assert {key: line[key] for key in extra} == extra
    assert "first_output_ms" not in line
    assert ("error_type" in line) == ("error_type" in extra)
    assert ("reason" in line) == ("reason" in extra)
    assert "started_at" not in line


@pytest.mark.parametrize(
    "calls",
    [
        pytest.param([], id="failed"),
        pytest.param([_handled], id="failed-and-handled"),
        pytest.param([_fail], id="fail-then-raise"),
        pytest.param([_refuse], id="refuse-then-raise"),
        pytest.param([_end], id="end-then-raise"),
        pytest.param([_end_cancelled], id="end-cancelled-then-raise"),
    ],
)
def test_a_steps_exception_leaves_the_block_as_the_same_object(calls: list[_Call]) -> None:
    failure = ValueError(_FAILURE_MESSAGE)
    timer = _timer()

    with pytest.raises(ValueError) as left:
        _run(timer, calls, _Ending.RAISING_BLOCK, failure)

    assert left.value is failure


@pytest.mark.parametrize(
    ("calls", "ending"),
    [
        pytest.param([], _Ending.RAISING_BLOCK, id="failed"),
        pytest.param([_handled], _Ending.RAISING_BLOCK, id="failed-and-handled"),
        pytest.param([_fail], _Ending.RAISING_BLOCK, id="fail-then-raise"),
        pytest.param([_refuse], _Ending.RAISING_BLOCK, id="refuse-then-raise"),
        pytest.param([_end_failed], _Ending.NO_BLOCK, id="end-failed"),
    ],
)
def test_a_failed_steps_line_carries_neither_the_message_nor_a_traceback(
    step_records: pytest.LogCaptureFixture, calls: list[_Call], ending: _Ending
) -> None:

    with _expected_to_raise(ending):
        _run(_timer(), calls, ending, ValueError(_FAILURE_MESSAGE))

    record = _only_line(step_records)
    assert record.exc_info is None
    assert _FAILURE_MESSAGE not in str(vars(record))
    assert "Traceback" not in str(vars(record))


def test_a_field_named_like_a_key_the_timer_owns_never_reaches_the_line(
    step_records: pytest.LogCaptureFixture, clock: _Clock
) -> None:
    with StepTimer(
        _EVENT,
        logging.getLogger(_LOGGER),
        duration_ms=-1,
        outcome="failed",
        reason="caller",
        first_output_ms=-1,
        error_type="Caller",
    ):
        pass

    line = vars(_only_line(step_records))
    assert line["outcome"] == Outcome.OK.value
    assert line["duration_ms"] == 0
    assert not {"reason", "first_output_ms", "error_type"} & line.keys()


def test_a_field_added_under_a_log_record_attribute_name_raises_out_of_the_block(
    step_records: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(ValueError, match="module"), _timer() as step:
        step.add(module="value")

    line = vars(_only_line(step_records))
    assert (line["outcome"], line["error_type"]) == (Outcome.FAILED.value, "ValueError")


def test_a_step_counts_from_its_construction_not_from_the_block(
    step_records: pytest.LogCaptureFixture, clock: _Clock
) -> None:
    step = _timer()
    clock.advance(_SECONDS_BEFORE_FIRST_OUTPUT)
    step.first_output()
    clock.advance(_SECONDS_AFTER_FIRST_OUTPUT)

    with step:
        pass

    line = vars(_only_line(step_records))
    assert line["first_output_ms"] == _ms(_SECONDS_BEFORE_FIRST_OUTPUT)
    assert line["duration_ms"] == _ms(_SECONDS_BEFORE_FIRST_OUTPUT + _SECONDS_AFTER_FIRST_OUTPUT)


def test_the_first_output_mark_keeps_only_the_first_call(
    step_records: pytest.LogCaptureFixture, clock: _Clock
) -> None:
    with _timer() as step:
        clock.advance(_SECONDS_BEFORE_FIRST_OUTPUT)
        step.first_output()
        clock.advance(_SECONDS_AFTER_FIRST_OUTPUT)
        step.first_output()

    line = vars(_only_line(step_records))
    assert line["first_output_ms"] == _ms(_SECONDS_BEFORE_FIRST_OUTPUT)
    assert line["duration_ms"] == _ms(_SECONDS_BEFORE_FIRST_OUTPUT + _SECONDS_AFTER_FIRST_OUTPUT)


def test_a_step_given_a_past_start_counts_its_durations_from_it(
    step_records: pytest.LogCaptureFixture, clock: _Clock
) -> None:
    step = _timer(started_at=clock.now - _EARLIER_START_SECONDS)
    step.first_output()
    clock.advance(_SECONDS_AFTER_FIRST_OUTPUT)
    step.end()

    line = vars(_only_line(step_records))
    assert line["first_output_ms"] == _ms(_EARLIER_START_SECONDS)
    assert line["duration_ms"] == _ms(_EARLIER_START_SECONDS + _SECONDS_AFTER_FIRST_OUTPUT)
    assert "started_at" not in line


def test_a_step_given_a_start_in_the_future_raises_and_writes_no_line(
    step_records: pytest.LogCaptureFixture, clock: _Clock
) -> None:
    with pytest.raises(ValueError, match="started_at"):
        _timer(started_at=clock.now + _EARLIER_START_SECONDS)

    assert step_records.records == []


def _run_of_a_repeating_background_job(failed_runs: FailedRuns, *, fails: bool) -> None:
    step = _timer()
    if fails:
        if failed_runs.fail(step, "store_unavailable"):
            step.end()
    elif failed_runs.recover(step):
        step.end()


def test_a_failing_repeating_run_writes_its_first_failure_as_a_warning_with_its_reason(
    step_records: pytest.LogCaptureFixture,
) -> None:
    failed_runs = FailedRuns()

    _run_of_a_repeating_background_job(failed_runs, fails=True)

    record = _only_line(step_records)
    line = vars(record)
    assert record.levelno == logging.WARNING
    assert (line["outcome"], line["reason"]) == (Outcome.FAILED.value, "store_unavailable")
    assert "failed_run_count" not in line
    assert failed_runs.failing


def test_the_runs_after_the_first_failure_of_a_streak_write_no_line(
    step_records: pytest.LogCaptureFixture,
) -> None:
    failed_runs = FailedRuns()
    _run_of_a_repeating_background_job(failed_runs, fails=True)
    step_records.clear()

    _run_of_a_repeating_background_job(failed_runs, fails=True)
    _run_of_a_repeating_background_job(failed_runs, fails=True)

    assert step_records.records == []


def test_the_recovery_writes_an_info_line_counting_the_failed_runs_of_the_streak(
    step_records: pytest.LogCaptureFixture,
) -> None:
    failed_runs = FailedRuns()
    for _ in range(3):
        _run_of_a_repeating_background_job(failed_runs, fails=True)
    step_records.clear()

    _run_of_a_repeating_background_job(failed_runs, fails=False)

    record = _only_line(step_records)
    assert record.levelno == logging.INFO
    assert vars(record)["failed_run_count"] == 3
    assert not failed_runs.failing


def test_a_run_that_never_failed_writes_no_line_and_carries_no_count(
    step_records: pytest.LogCaptureFixture,
) -> None:
    failed_runs = FailedRuns()
    step = _timer()

    assert not failed_runs.recover(step)
    step.end()

    assert "failed_run_count" not in vars(_only_line(step_records))


def test_a_second_streak_counts_from_one_again(
    step_records: pytest.LogCaptureFixture,
) -> None:
    failed_runs = FailedRuns()
    for fails in (True, True, False, True, False):
        _run_of_a_repeating_background_job(failed_runs, fails=fails)

    counts = [vars(record).get("failed_run_count") for record in step_records.records]
    assert counts == [None, 2, None, 1]
