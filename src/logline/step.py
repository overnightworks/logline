"""The outcome vocabulary, the clock a duration is read on, and the timer of one step.

A step is one finished piece of a unit of work: an outbound call, a wait, a compute stage. Its
`.ended` line is written by `StepTimer` through the standard-library logger the caller names, so a
host that never called `configure` gets an ordinary record under its own logging setup. The line is
also the step's span: it names itself and the span that started it.
"""

import logging
import time
from collections.abc import Callable
from enum import StrEnum
from types import TracebackType
from typing import NamedTuple

from opentelemetry.context import Context, get_current

from logline.standard import CLOSING_LINE_KEYS
from logline.trace import closing_line, enter_span, leave_span, open_step_span

__all__: list[str] = []

type Scalar = str | int | float | bool | None

_TIMER_KEYS = (
    frozenset({"duration_ms", "outcome", "reason", "first_output_ms", "error_type", "started_at"})
    | CLOSING_LINE_KEYS
)
# Logger.makeRecord raises KeyError on an extra key that names one of these record attributes.
_RECORD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class _BlockSpan(NamedTuple):
    """The span a block opened and the context it replaced."""

    span: Context
    previous: Context


class Outcome(StrEnum):
    """How a step or request ended: the one owner of the `outcome` values."""

    OK = "ok"
    REFUSED = "refused"
    FAILED = "failed"
    CANCELLED = "cancelled"


def outcome_of_raised(exception_type: type[BaseException]) -> Outcome:
    """What an exception that left a unit makes of it: an `Exception` failed it, anything else
    cancelled it."""
    return Outcome.FAILED if issubclass(exception_type, Exception) else Outcome.CANCELLED


class Stopwatch:
    """The monotonic clock and rounding of every `duration_ms` and `first_output_ms`."""

    def __init__(
        self, started_at: float | None = None, clock: Callable[[], float] = time.perf_counter
    ) -> None:
        self._clock = clock
        now = clock()
        if started_at is not None and started_at > now:
            raise ValueError("started_at is later than time.perf_counter()")
        self._started = now if started_at is None else started_at

    def elapsed_ms(self) -> float:
        return round((self._clock() - self._started) * 1000, 3)


def _step_fields(fields: dict[str, Scalar]) -> dict[str, Scalar]:
    """The fields a step line may carry: a record attribute name raises, a timer key is dropped."""
    reserved = sorted(fields.keys() & _RECORD_ATTRIBUTES)
    if reserved:
        raise ValueError(f"step fields named like logging.LogRecord attributes: {reserved}")
    return {key: value for key, value in fields.items() if key not in _TIMER_KEYS}


class StepTimer:
    """Time one step and write its single `.ended` line when the block ends, whatever happened.

    Works as `with` and as `async with`; the line is written once, in the thread or task the block
    runs in, so a `with` block on a worker thread (`asyncio.to_thread`, a sync endpoint,
    `run_in_executor`) carries the request's `trace_id` too. The timer starts when it is
    constructed, not when the block is entered, or at `started_at` when the caller names it. A step
    that no block surrounds is ended by `end`, `end_cancelled` or `end_failed`.

    - Entering the block opens the step's span under the current one, and it stays current until
      the block ends: a nested step, `outgoing_headers()` and `current_traceparent()` name it. The
      line carries `span_id`, the step's, and `parent_span_id`, the span it ran under, as 16 hex
      digits, and the `trace_id` of the trace it was opened in, wherever it is written: a dropped
      generator's finaliser or a later turn that closes the step writes the same three. A step no
      block surrounds takes a fresh span when `end`, `end_cancelled` or `end_failed` writes its
      line, under the then current span. Outside a trace a step has no span: both ids are `null`,
      and the step starts no trace. A step whose line is already written, by `end`, `end_cancelled`
      or `end_failed`, opens no span when it is entered as a block: what runs inside names the span
      it ran under. When the block ends the previous span is current again, unless the block ends
      in another context than it began in, which is left as it is.
    - A step inside an async generator keeps its span current between two `yield`s, so a call the
      generator makes names the step. The consumer pays for it: its steps between two `yield`s
      name the generator's step as their parent, and after a `break` without `aclosing` the dropped
      step stays the parent of the consumer's later steps until the unit ends, its line written at
      garbage collection. Wrap such a generator in `contextlib.aclosing`, so the line is written
      where the generator is used.
    - `event` is the literal `<noun>.ended` name and `fields` are the step's id fields. The timer
      owns `duration_ms`, `outcome`, `reason`, `first_output_ms`, `error_type`, `span_id` and
      `parent_span_id`: a field of one of these names is dropped, and the line carries them only as
      the timer sets them. A field named like an attribute of `logging.LogRecord` (`name`,
      `module`, `process`, `args`, ...) raises `ValueError`, at construction and in `add`, which
      sets more fields before the line is written; a later value for the same key replaces the
      earlier one.
    - `started_at` is a keyword-only `time.perf_counter()` value, for a step that began before the
      timer can be constructed: `duration_ms` and `first_output_ms` count from it. One later than
      `time.perf_counter()` raises `ValueError` at construction. It is no step field name: `add`
      drops a field of that name, and the line never carries it.
    - A block that ends normally is `ok`, with `reason` when `reason` named one, or `refused`
      after `refuse`, or `failed` with `reason` after `fail`; the reason of `refuse` or `fail`
      replaces one given to `reason`, and `fail` wins over `refuse` in either order. An
      `Exception` makes it `failed` with `error_type` (the class name; never the message or a
      traceback), beside the `reason` when `fail` named one, and propagates unchanged. Any other
      `BaseException`, a cancellation or `GeneratorExit`, makes it `cancelled`, without
      `error_type` and `reason`; the exception propagates too.
    - `end` writes the line now, as a block that ends normally would; `end_cancelled` writes it
      now, as a block that a cancellation leaves would: `cancelled`, without `error_type` and
      `reason`, such as from the done callback of a task cancelled before a block surrounds it;
      `end_failed` writes it now, as a block that the `Exception` it is given leaves would, such as
      for a stream's run summary, and neither raises nor keeps the error. The line is written
      once: after any of them or the block's exit, a later one writes nothing.
    - The line is at INFO. `degraded` makes it WARNING. A failed step is at ERROR, or WARNING when
      `handled` says its unit goes on; one that is degraded and failed unhandled stays at ERROR.
    """

    def __init__(
        self,
        event: str,
        logger: logging.Logger,
        /,
        *,
        started_at: float | None = None,
        **fields: Scalar,
    ) -> None:
        self._event = event
        self._logger = logger
        self._fields = _step_fields(fields)
        self._stopwatch = Stopwatch(started_at, self._read_clock)
        self._degraded = False
        self._handled = False
        self._ok_reason: str | None = None
        self._refusal_reason: str | None = None
        self._failure_reason: str | None = None
        self._first_output_ms: float | None = None
        self._written = False
        self._entered = False
        self._block_span: _BlockSpan | None = None
        self._entry_context: Context | None = None

    def _read_clock(self) -> float:
        """The one place a step reads the clock: `time.perf_counter()` is looked up at call time,
        while the `Stopwatch` default binds it at definition time, so a patched clock takes effect
        only through here."""
        return time.perf_counter()

    def add(self, **fields: Scalar) -> None:
        """Add id or count fields known only before the step ends; a later value replaces."""
        self._fields.update(_step_fields(fields))

    def degraded(self) -> None:
        """The step worked but not as designed, such as a call the unit retried."""
        self._degraded = True

    def handled(self) -> None:
        """If the step fails, its unit goes on: the failed line is a warning, not an error."""
        self._handled = True

    def reason(self, reason: str) -> None:
        """Give an `ok` end its `reason`, a code from the caller's closed set, such as `silence`."""
        self._ok_reason = reason

    def refuse(self, reason: str) -> None:
        """End the step as `refused` for `reason`, a code from the caller's closed set."""
        self._refusal_reason = reason

    def fail(self, reason: str) -> None:
        """End the step as `failed` for `reason`, a code from the caller's closed set."""
        self._failure_reason = reason

    def end(self) -> None:
        """Write the line now, for a step no block surrounds; later calls and exits write none."""
        self._write_line(None)

    def end_cancelled(self) -> None:
        """Write the line now as `cancelled`, for a step without a block; later ones write none."""
        self._write_line(None, cancelled=True)

    def end_failed(self, error: Exception) -> None:
        """Write the line now as a block that `error` leaves would, for a step without a block.

        `failed` with `error_type`, the class name; `error` is neither raised nor kept, and later
        endings write none.
        """
        self._write_line(error)

    def first_output(self) -> None:
        """Mark the first output of a streaming step; only the first call counts."""
        if self._first_output_ms is None:
            self._first_output_ms = self._stopwatch.elapsed_ms()

    def __enter__(self) -> StepTimer:
        self._enter_span()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._end_block(exc)

    async def __aenter__(self) -> StepTimer:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._end_block(exc)

    def _enter_span(self) -> None:
        self._entered = True
        self._entry_context = get_current()
        # A step whose line is written has no line left to carry a span, so it opens none.
        span = None if self._written else open_step_span()
        if span is not None:
            self._block_span = _BlockSpan(span, enter_span(span))

    def _end_block(self, exc: BaseException | None) -> None:
        try:
            self._write_line(exc)
        finally:
            if self._block_span is not None:
                leave_span(*self._block_span)

    def _write_line(self, exc: BaseException | None, *, cancelled: bool = False) -> None:
        if self._written:
            return
        self._written = True
        outcome = self._outcome(exc, cancelled)
        if self._entered:
            span = None if self._block_span is None else self._block_span.span
        else:
            span = open_step_span()
        fields: dict[str, Scalar] = {
            **self._fields,
            "duration_ms": self._stopwatch.elapsed_ms(),
            "outcome": outcome,
        }
        if self._first_output_ms is not None:
            fields["first_output_ms"] = self._first_output_ms
        if outcome is Outcome.OK and self._ok_reason is not None:
            fields["reason"] = self._ok_reason
        if outcome is Outcome.REFUSED:
            fields["reason"] = self._refusal_reason
        if outcome is Outcome.FAILED:
            fields.update(self._failure_fields(exc))
        # A step entered outside a trace logs in the context it was entered in, not the closing one.
        with closing_line(span, self._entry_context) as span_ids:
            self._logger.log(self._level(outcome), self._event, extra={**fields, **span_ids})

    def _failure_fields(self, exc: BaseException | None) -> dict[str, Scalar]:
        fields: dict[str, Scalar] = {}
        if exc is not None:
            fields["error_type"] = type(exc).__name__
        if self._failure_reason is not None:
            fields["reason"] = self._failure_reason
        return fields

    def _outcome(self, exc: BaseException | None, cancelled: bool) -> Outcome:
        if cancelled:
            return Outcome.CANCELLED
        if exc is None:
            return self._outcome_of_a_normal_end()
        return outcome_of_raised(type(exc))

    def _outcome_of_a_normal_end(self) -> Outcome:
        if self._failure_reason is not None:
            return Outcome.FAILED
        return Outcome.OK if self._refusal_reason is None else Outcome.REFUSED

    def _level(self, outcome: Outcome) -> int:
        if outcome is Outcome.FAILED and not self._handled:
            return logging.ERROR
        if self._degraded or outcome is Outcome.FAILED:
            return logging.WARNING
        return logging.INFO


class FailedRuns:
    """The failed runs just before now of one repeating background run.

    The background-run row: a failing repeating run writes its first failure (a warning with its
    `reason`) and its recovery (an info line with `failed_run_count`, the length of the streak), and
    no line in between. It writes no line itself: the host's `StepTimer` does, so the event name
    stays the host's.
    """

    def __init__(self) -> None:
        self._count = 0

    @property
    def failing(self) -> bool:
        """Whether a streak of failed runs is open."""
        return self._count > 0

    def fail(self, step: StepTimer, reason: str) -> bool:
        """Count a failed run; True only for the first of its streak.

        `step` is then marked failed with `reason`, a code from the host's closed set, and handled,
        so its line is a warning. For a later run of the streak it is left alone: write no line.
        """
        self._count += 1
        if self._count > 1:
            return False
        step.handled()
        step.fail(reason)
        return True

    def recover(self, step: StepTimer) -> bool:
        """End the streak after a run that worked; True only when one was open.

        `step` then carries `failed_run_count`, the streak's length, and the count starts over.
        """
        if not self._count:
            return False
        step.add(failed_run_count=self._count)
        self._count = 0
        return True
