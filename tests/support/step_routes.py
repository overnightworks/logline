import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from fastapi import FastAPI

from logline import StepTimer

STEP_LOGGER = "tests.steps"
STEP_EVENT = "gateway_call.ended"
EXECUTOR_LINE_LOGGER = "tests.executor"
EXECUTOR_LINE_EVENT = "work_item.ran"
STEP_AGENT_ID = "agent-7"
STEP_FAILURE_MESSAGE = "failure message that stays out of the line"


@dataclass(frozen=True)
class StepScenario:
    """What the step routes add, fail with and collide on, which the step tests read back."""

    failure_reason: str = "rate_limited"
    count: int = 42
    reserved_field: str = "module"


STEP = StepScenario()


def _step() -> StepTimer:
    return StepTimer(STEP_EVENT, logging.getLogger(STEP_LOGGER), agent_id=STEP_AGENT_ID)


type _Answer = dict[str, str | bool | None]


def _is_the_raised_object(caught: Exception, raised: Exception) -> _Answer:
    return {"same": caught is raised}


def _failure() -> ValueError:
    return ValueError(STEP_FAILURE_MESSAGE)


def _sync_step(*, failure: Exception | None) -> None:
    with _step():
        if failure is not None:
            raise failure


def _logged_step() -> None:
    logging.getLogger(EXECUTOR_LINE_LOGGER).info(EXECUTOR_LINE_EVENT)
    _sync_step(failure=None)


async def _generator_of_a_step() -> AsyncGenerator[int]:
    async with _step():
        yield 1
        yield 2


def _add_step_outcome_routes(app: FastAPI) -> None:
    """Routes that run one step to an outcome; the response says which exception got out."""

    @app.get("/step/ok")
    async def step_ok() -> _Answer:
        async with _step():
            pass
        return {"caught": None}

    @app.get("/step/failed")
    async def step_failed() -> _Answer:
        failure = _failure()
        try:
            async with _step():
                raise failure
        except ValueError as caught:
            return _is_the_raised_object(caught, failure)

    @app.get("/step/failed-escaping")
    async def step_failed_escaping() -> None:
        async with _step():
            raise _failure()

    @app.get("/step/add-reserved-escaping")
    async def step_add_reserved_escaping() -> None:
        async with _step() as step:
            step.add(**{STEP.reserved_field: "value"})

    @app.get("/step/timer-named-fields")
    async def step_timer_named_fields() -> _Answer:
        async with StepTimer(
            STEP_EVENT,
            logging.getLogger(STEP_LOGGER),
            agent_id=STEP_AGENT_ID,
            duration_ms=-1,
            outcome="failed",
            reason="caller",
            first_output_ms=-1,
            error_type="Caller",
            span_id="caller",
            parent_span_id="caller",
        ):
            pass
        return {"caught": None}


def _add_step_lifetime_routes(app: FastAPI) -> None:
    """Routes whose step is cancelled or lives in a generator."""

    @app.get("/step/cancelled")
    async def step_cancelled() -> _Answer:
        async def wait_forever() -> None:
            async with _step():
                await asyncio.Event().wait()

        waiting = asyncio.create_task(wait_forever())
        await asyncio.sleep(0)
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        return {"caught": None, "cancelled": waiting.cancelled()}

    @app.get("/step/fail-then-cancel")
    async def step_fail_then_cancel() -> _Answer:
        async def wait_forever() -> None:
            async with _step() as step:
                step.fail(STEP.failure_reason)
                await asyncio.Event().wait()

        waiting = asyncio.create_task(wait_forever())
        await asyncio.sleep(0)
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        return {"caught": None}

    @app.get("/step/generator-closed")
    async def step_generator_closed() -> _Answer:
        generator = _generator_of_a_step()
        await anext(generator)
        await generator.aclose()
        return {"caught": None}

    @app.get("/step/generator-finished")
    async def step_generator_finished() -> _Answer:
        async with contextlib.aclosing(_generator_of_a_step()) as generator:
            async for _ in generator:
                pass
        return {"caught": None}


def _add_step_end_routes(app: FastAPI) -> None:
    """Routes that end a step by hand, in a block or not, in an async or a sync endpoint."""

    @app.get("/step/end")
    async def step_end() -> _Answer:
        step = _step()
        step.add(output_tokens=STEP.count)
        step.end()
        return {"caught": None}

    @app.get("/step/sync-end")
    def step_sync_end() -> _Answer:
        _step().end()
        return {"caught": None}

    @app.get("/step/end-in-block")
    async def step_end_in_block() -> _Answer:
        async with _step() as step:
            step.end()
        return {"caught": None}

    @app.get("/step/end-cancelled")
    async def step_end_cancelled() -> _Answer:
        step = _step()
        step.add(output_tokens=STEP.count)
        step.end_cancelled()
        return {"caught": None}

    @app.get("/step/sync-end-cancelled")
    def step_sync_end_cancelled() -> _Answer:
        _step().end_cancelled()
        return {"caught": None}

    @app.get("/step/end-cancelled-in-block")
    async def step_end_cancelled_in_block() -> _Answer:
        async with _step() as step:
            step.end_cancelled()
        return {"caught": None}

    @app.get("/step/end-failed")
    async def step_end_failed() -> _Answer:
        step = _step()
        step.add(output_tokens=STEP.count)
        step.end_failed(_failure())
        return {"caught": None}

    @app.get("/step/sync-end-failed")
    def step_sync_end_failed() -> _Answer:
        _step().end_failed(_failure())
        return {"caught": None}

    @app.get("/step/end-failed-in-block")
    async def step_end_failed_in_block() -> _Answer:
        async with _step() as step:
            step.end_failed(_failure())
        return {"caught": None}


def _add_step_thread_routes(app: FastAPI) -> None:
    """Routes that run a step on a thread."""

    @app.get("/step/thread")
    async def step_thread() -> _Answer:
        await asyncio.to_thread(_sync_step, failure=None)
        return {"caught": None}

    @app.get("/step/executor")
    async def step_executor() -> _Answer:
        await asyncio.get_running_loop().run_in_executor(None, _logged_step)
        return {"caught": None}

    @app.get("/step/thread-failed")
    async def step_thread_failed() -> _Answer:
        failure = _failure()
        try:
            await asyncio.to_thread(_sync_step, failure=failure)
        except ValueError as caught:
            return _is_the_raised_object(caught, failure)
        return {"caught": None}

    @app.get("/step/sync-endpoint")
    def step_sync_endpoint() -> _Answer:
        _sync_step(failure=None)
        return {"caught": None}


def add_step_routes(app: FastAPI) -> None:
    """Add every step route."""
    _add_step_outcome_routes(app)
    _add_step_lifetime_routes(app)
    _add_step_end_routes(app)
    _add_step_thread_routes(app)
