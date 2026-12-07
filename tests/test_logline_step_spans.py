import json
import re

import pytest
import uvicorn
from websockets.asyncio.client import connect

from logline import REQUEST_EVENT, configure
from logline.standard import CLOSING_LINE_KEYS
from logline.testing import LogLine, LogStream
from tests.support.apps import build_app
from tests.support.incoming_trace import (
    INCOMING_SPAN_ID,
    INCOMING_TRACE_ID,
    INCOMING_TRACEPARENT,
    TRACEPARENT_PATTERN,
)
from tests.support.loggers import CapturedLogs, session_lines
from tests.support.outgoing_clients import A_CALLERS_TRACE_ID
from tests.support.serving import WEBSOCKET_IMPLEMENTATIONS, get, serve, serve_requests_answered
from tests.support.span_routes import CALLEE_PATH, TURNS_PATH
from tests.support.step_routes import (
    EXECUTOR_LINE_EVENT,
    EXECUTOR_LINE_LOGGER,
    STEP_EVENT,
    STEP_LOGGER,
)

pytestmark = pytest.mark.integration

_HEX_SPAN_ID = re.compile(r"[0-9a-f]{16}")
_OPENTELEMETRY_CONTEXT_LOGGER = "opentelemetry.context"


def _request_of(lines: LogStream, route: str) -> LogLine:
    (line,) = [line for line in lines.request_lines() if line["route"] == route]
    return line


def _span_of_traceparent(traceparent: object) -> str:
    match = TRACEPARENT_PATTERN.match(str(traceparent))
    assert match
    return match["span_id"]


@pytest.mark.parametrize(
    "path",
    [
        "/step/ok",
        "/step/failed",
        "/step/failed-escaping",
        "/step/cancelled",
        "/step/thread",
        "/step/executor",
        "/step/sync-endpoint",
        "/span/task",
        "/step/generator-finished",
        "/step/generator-closed",
        "/span/generator-dropped",
        "/span/context-manager",
        "/step/end",
        "/step/sync-end",
        "/step/end-in-block",
        "/step/end-cancelled",
        "/step/sync-end-cancelled",
        "/step/end-cancelled-in-block",
        "/step/end-failed",
        "/step/sync-end-failed",
        "/step/end-failed-in-block",
    ],
)
def test_a_step_line_names_its_own_span_and_the_requests_span_as_its_parent(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    _, lines, _ = serve_requests_answered(capsys, [get(path, traceparent=INCOMING_TRACEPARENT)])

    (request,) = lines.request_lines()
    (step,) = lines.of_logger(STEP_LOGGER)
    assert step["trace_id"] == request["trace_id"] == INCOMING_TRACE_ID
    assert step["parent_span_id"] == request["span_id"]
    assert _HEX_SPAN_ID.fullmatch(str(step["span_id"]))
    assert step["span_id"] != request["span_id"]
    assert lines.of_logger(_OPENTELEMETRY_CONTEXT_LOGGER) == []


def test_a_line_inside_a_work_item_of_the_default_executor_carries_the_requests_trace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines, _ = serve_requests_answered(
        capsys, [get("/step/executor", traceparent=INCOMING_TRACEPARENT)]
    )

    (work_item_line,) = lines.of_logger(EXECUTOR_LINE_LOGGER)
    assert (work_item_line["event"], work_item_line["trace_id"]) == (
        EXECUTOR_LINE_EVENT,
        INCOMING_TRACE_ID,
    )


@pytest.mark.parametrize(
    ("incoming", "parent_span_id"),
    [
        pytest.param({"traceparent": INCOMING_TRACEPARENT}, INCOMING_SPAN_ID, id="incoming"),
        pytest.param({}, None, id="new-trace"),
    ],
)
def test_a_request_line_names_its_span_with_the_incoming_span_as_parent_or_null(
    capsys: pytest.CaptureFixture[str], incoming: dict[str, str], parent_span_id: str | None
) -> None:
    _, lines, answers = serve_requests_answered(capsys, [get("/trace", **incoming)])

    (line,) = lines.request_lines()
    assert line["parent_span_id"] == parent_span_id
    outgoing = answers[0].json()["headers"]["traceparent"]
    assert line["span_id"] == _span_of_traceparent(outgoing)


def test_a_step_inside_a_step_names_the_outer_step_as_its_parent_and_hands_on_its_own_span(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines, answers = serve_requests_answered(
        capsys, [get("/span/nested", traceparent=INCOMING_TRACEPARENT)]
    )

    inner, outer = lines.of_logger(STEP_LOGGER)
    (request,) = lines.request_lines()
    assert (inner["position"], outer["position"]) == ("inner", "outer")
    assert inner["parent_span_id"] == outer["span_id"]
    assert outer["parent_span_id"] == request["span_id"]
    assert _span_of_traceparent(answers[0].json()["traceparent"]) == inner["span_id"]


def test_a_callee_requested_from_inside_a_step_names_the_step_as_its_parent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines, _ = serve_requests_answered(
        capsys, [get("/span/call", traceparent=INCOMING_TRACEPARENT)]
    )

    (step,) = lines.of_logger(STEP_LOGGER)
    callee = _request_of(lines, CALLEE_PATH)
    assert callee["parent_span_id"] == step["span_id"]
    assert callee["trace_id"] == INCOMING_TRACE_ID
    assert step["parent_span_id"] == _request_of(lines, "/span/call")["span_id"]


@pytest.mark.parametrize("how", ["exit", "end", "end-cancelled", "end-failed"])
def test_a_step_that_ended_leaves_the_requests_span_current_for_the_next_step(
    capsys: pytest.CaptureFixture[str], how: str
) -> None:
    _, lines, _ = serve_requests_answered(
        capsys, [get(f"/span/after/{how}", traceparent=INCOMING_TRACEPARENT)]
    )

    (request,) = lines.request_lines()
    first, second = lines.of_logger(STEP_LOGGER)
    assert (first["position"], second["position"]) == ("first", "second")
    assert {first["parent_span_id"], second["parent_span_id"]} == {request["span_id"]}


@pytest.mark.parametrize("how", ["end", "end-cancelled", "end-failed"])
def test_a_step_entered_after_its_line_was_written_leaves_a_step_inside_under_the_requests_span(
    capsys: pytest.CaptureFixture[str], how: str
) -> None:
    _, lines, _ = serve_requests_answered(
        capsys, [get(f"/span/entered-after/{how}", traceparent=INCOMING_TRACEPARENT)]
    )

    (request,) = lines.request_lines()
    written, inside = lines.of_logger(STEP_LOGGER)
    assert (written["position"], inside["position"]) == ("written", "inside")
    assert inside["parent_span_id"] == request["span_id"]


def test_a_field_named_like_a_span_key_never_reaches_the_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines, _ = serve_requests_answered(capsys, [get("/step/timer-named-fields")])

    (line,) = lines.of_logger(STEP_LOGGER)
    assert "caller" not in {line["span_id"], line["parent_span_id"]}


def test_only_the_closing_lines_carry_the_standards_span_keys(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines, _ = serve_requests_answered(capsys, [get("/trace"), get("/step/ok")])

    all_lines = lines.all()
    closing = [line for line in all_lines if line["event"] in {REQUEST_EVENT, STEP_EVENT}]
    others = [line for line in all_lines if line not in closing]
    assert len(closing) == 3
    assert others
    assert all(CLOSING_LINE_KEYS <= line.keys() for line in closing)
    assert not any(CLOSING_LINE_KEYS & line.keys() for line in others)


type _Turn = dict[str, str | None]


def _turn(action: str, traceparent: str | None) -> _Turn:
    return {"do": action, "traceparent": traceparent}


def _play(
    captured_logs: CapturedLogs, implementation: str, turns: list[_Turn]
) -> tuple[list[_Turn], LogStream]:
    """Send each turn to the served socket; return its answers and every line written."""
    configure("span-service")
    answers: list[_Turn] = []

    async def exercise(base_url: str) -> None:
        async with connect(base_url.replace("http", "ws") + TURNS_PATH) as websocket:
            for turn in turns:
                await websocket.send(json.dumps(turn))
                answers.append(json.loads(await websocket.recv()))

    serve(uvicorn.Config(build_app(), log_config=None, ws=implementation), exercise)
    return answers, captured_logs()


@pytest.mark.parametrize("implementation", WEBSOCKET_IMPLEMENTATIONS)
def test_a_step_in_a_turn_names_the_senders_span_as_its_parent(
    captured_logs: CapturedLogs, implementation: str
) -> None:
    answers, lines = _play(captured_logs, implementation, [_turn("step", INCOMING_TRACEPARENT)])

    (step,) = lines.of_logger(STEP_LOGGER)
    assert (step["trace_id"], step["parent_span_id"]) == (INCOMING_TRACE_ID, INCOMING_SPAN_ID)
    assert _span_of_traceparent(answers[0]["traceparent"]) == step["span_id"]


@pytest.mark.parametrize("implementation", WEBSOCKET_IMPLEMENTATIONS)
def test_a_step_in_a_turn_without_a_valid_traceparent_names_the_turns_fresh_span_as_its_parent(
    captured_logs: CapturedLogs, implementation: str
) -> None:
    answers, lines = _play(captured_logs, implementation, [_turn("step", None)])

    (step,) = lines.of_logger(STEP_LOGGER)
    assert step["trace_id"] == str(answers[0]["traceparent"]).split("-")[1]
    assert _HEX_SPAN_ID.fullmatch(str(step["parent_span_id"]))
    (session,) = session_lines(lines)
    assert step["parent_span_id"] != session["span_id"]


@pytest.mark.parametrize("implementation", WEBSOCKET_IMPLEMENTATIONS)
def test_a_step_closed_in_another_turn_keeps_its_own_trace(
    captured_logs: CapturedLogs, implementation: str
) -> None:
    other_trace = A_CALLERS_TRACE_ID
    other_span = "b7ad6b7169203331"
    later_span = "a3ce929d0e0e4736"

    _, lines = _play(
        captured_logs,
        implementation,
        [
            _turn("enter", INCOMING_TRACEPARENT),
            _turn("exit", f"00-{other_trace}-{other_span}-01"),
            _turn("step", f"00-{other_trace}-{later_span}-01"),
        ],
    )

    closed, later = lines.of_logger(STEP_LOGGER)
    assert (closed["trace_id"], closed["parent_span_id"]) == (INCOMING_TRACE_ID, INCOMING_SPAN_ID)
    assert (later["trace_id"], later["parent_span_id"]) == (other_trace, later_span)
    assert lines.of_logger(_OPENTELEMETRY_CONTEXT_LOGGER) == []


@pytest.mark.parametrize("implementation", WEBSOCKET_IMPLEMENTATIONS)
def test_a_step_run_after_one_closed_in_another_turn_belongs_to_the_current_turn(
    captured_logs: CapturedLogs, implementation: str
) -> None:
    other_trace = A_CALLERS_TRACE_ID
    other_span = "b7ad6b7169203331"

    _, lines = _play(
        captured_logs,
        implementation,
        [
            _turn("enter", INCOMING_TRACEPARENT),
            _turn("exit-then-step", f"00-{other_trace}-{other_span}-01"),
        ],
    )

    closed, later = lines.of_logger(STEP_LOGGER)
    assert (closed["trace_id"], closed["parent_span_id"]) == (INCOMING_TRACE_ID, INCOMING_SPAN_ID)
    assert (later["trace_id"], later["parent_span_id"]) == (other_trace, other_span)


@pytest.mark.parametrize("implementation", WEBSOCKET_IMPLEMENTATIONS)
def test_a_session_line_names_its_span_and_the_upgrades_span_as_parent_or_null(
    captured_logs: CapturedLogs, implementation: str
) -> None:
    _, lines = _play(captured_logs, implementation, [_turn("step", None)])

    (session,) = session_lines(lines)
    assert _HEX_SPAN_ID.fullmatch(str(session["span_id"]))
    assert session["parent_span_id"] is None
