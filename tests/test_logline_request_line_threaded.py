import pytest

from logline import REQUEST_EVENT, Outcome, RequestLine
from logline.trace import current_trace_id
from tests.support.apps import HOST_CLIENT_IP, HOST_ROUTE, SUB
from tests.support.incoming_trace import INCOMING_SPAN_ID, INCOMING_TRACE_ID, INCOMING_TRACEPARENT
from tests.support.serving import Call, get
from tests.support.standard import assert_carried_only_under_person_fields
from tests.support.threaded_host import (
    CANCELLED_PATH,
    ENDED_EARLY_PATH,
    ENDED_IN_ANOTHER_TRACE_PATH,
    HANDLE_ERROR_EVENT,
    HANDLED_EVENT,
    HOST_LOGGER,
    IDENTITY_PATH,
    LOGGING_PATH,
    NO_STATUS_PATH,
    OK_PATH,
    RAISES_PATH,
    REFUSED_PATH,
    STEP_ENTERED_OUTSIDE_A_TRACE_PATH,
    STEP_PATH,
    UNAVAILABLE_PATH,
    serve_threaded_requests,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("path", "sent", "method", "status", "outcome"),
    [
        pytest.param(OK_PATH, "GET", "GET", 200, Outcome.OK, id="ok"),
        pytest.param(OK_PATH, "DELETE", "DELETE", 200, Outcome.OK, id="a-standard-method"),
        pytest.param(OK_PATH, "BREW", "_OTHER", 200, Outcome.OK, id="another-method-is-other"),
        pytest.param(REFUSED_PATH, "GET", "GET", 404, Outcome.OK, id="a-4xx-is-the-hosts-answer"),
        pytest.param(UNAVAILABLE_PATH, "GET", "GET", 503, Outcome.FAILED, id="a-5xx-fails"),
        pytest.param(RAISES_PATH, "GET", "GET", 500, Outcome.FAILED, id="an-exception-fails"),
        pytest.param(CANCELLED_PATH, "GET", "GET", 500, Outcome.CANCELLED, id="a-base-exception"),
        pytest.param(NO_STATUS_PATH, "GET", "GET", 500, Outcome.FAILED, id="no-status-set"),
    ],
)
def test_a_threaded_host_writes_the_requests_method_outcome_and_status(
    capsys: pytest.CaptureFixture[str],
    path: str,
    sent: str,
    method: str,
    status: int,
    outcome: Outcome,
) -> None:
    _, lines = serve_threaded_requests(capsys, [Call(path, method=sent)])

    (line,) = lines.request_lines()
    assert (line["event"], line["method"], line["outcome"], line["status"]) == (
        REQUEST_EVENT,
        method,
        outcome.value,
        status,
    )


def test_a_threaded_host_reports_no_sub_or_route_and_the_client_address_until_it_sets_them(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # One server per request: a handler writes its line after it answered, so two requests of
    # one server may write their lines in either order.
    _, plain_lines = serve_threaded_requests(capsys, [get(OK_PATH)])
    _, identified_lines = serve_threaded_requests(capsys, [get(IDENTITY_PATH)])

    (plain,) = plain_lines.request_lines()
    (identified,) = identified_lines.request_lines()
    assert (plain["sub"], plain["ip"], plain["route"]) == (None, "127.0.0.1", None)
    assert (identified["sub"], identified["ip"], identified["route"]) == (
        SUB,
        HOST_CLIENT_IP,
        HOST_ROUTE,
    )


def test_a_threaded_host_writes_the_sub_and_the_client_address_only_under_person_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(capsys, [get(IDENTITY_PATH)])

    (line,) = lines.request_lines()
    assert_carried_only_under_person_fields(line, SUB, HOST_CLIENT_IP)


def test_a_threaded_host_continues_the_incoming_trace_on_every_line_of_the_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(
        capsys, [Call(LOGGING_PATH, headers={"traceparent": INCOMING_TRACEPARENT})]
    )

    (inside,) = lines.of_logger(HOST_LOGGER)
    (line,) = lines.request_lines()
    assert inside["event"] == HANDLED_EVENT
    assert {inside["trace_id"], line["trace_id"]} == {INCOMING_TRACE_ID}


def test_a_threaded_host_starts_a_new_trace_for_a_request_without_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # One server per request: two requests of one server may write their lines in either order.
    traces: list[tuple[object, object]] = []
    for _ in range(2):
        _, lines = serve_threaded_requests(capsys, [get(LOGGING_PATH)])
        (inside,) = lines.of_logger(HOST_LOGGER)
        (line,) = lines.request_lines()
        traces.append((inside["trace_id"], line["trace_id"]))

    assert all(inside == line and inside is not None for inside, line in traces)
    assert traces[0][0] != traces[1][0]


def test_the_hosts_failure_line_joins_the_trace_and_a_base_exception_leaves_a_crash_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(
        capsys,
        [
            Call(RAISES_PATH, headers={"traceparent": INCOMING_TRACEPARENT}),
            get(CANCELLED_PATH),
        ],
    )

    (failed,) = lines.of_logger(HOST_LOGGER)
    assert (failed["event"], failed["trace_id"]) == (HANDLE_ERROR_EVENT, INCOMING_TRACE_ID)
    (crashed,) = lines.events("thread.crashed")
    assert crashed["error_type"] == "HostCancelled"
    assert sorted(str(line["outcome"]) for line in lines.request_lines()) == [
        "cancelled",
        "failed",
    ]


def test_ending_the_line_before_the_block_ends_writes_it_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(capsys, [get(ENDED_EARLY_PATH)])

    (line,) = lines.request_lines()
    assert (line["outcome"], line["status"]) == ("ok", 200)


@pytest.mark.parametrize(
    ("headers", "parent_span_id"),
    [
        pytest.param({"traceparent": INCOMING_TRACEPARENT}, INCOMING_SPAN_ID, id="incoming"),
        pytest.param({}, None, id="new-trace"),
    ],
)
def test_a_threaded_hosts_step_names_the_request_as_its_parent_and_the_line_its_own_span(
    capsys: pytest.CaptureFixture[str], headers: dict[str, str], parent_span_id: str | None
) -> None:
    _, lines = serve_threaded_requests(capsys, [Call(STEP_PATH, headers=headers)])

    (step,) = lines.of_logger(HOST_LOGGER)
    (line,) = lines.request_lines()
    assert line["parent_span_id"] == parent_span_id
    assert step["parent_span_id"] == line["span_id"]
    assert step["span_id"] != line["span_id"]
    assert step["trace_id"] == line["trace_id"]


def test_a_request_line_reads_its_headers_case_insensitively() -> None:
    with RequestLine("GET", [("TRACEPARENT", INCOMING_TRACEPARENT)]):
        assert current_trace_id() == INCOMING_TRACE_ID


@pytest.mark.usefixtures("host_with_otel_propagators_none")
def test_a_threaded_host_follows_the_global_propagator_when_otel_propagators_is_set(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(
        capsys, [Call(LOGGING_PATH, headers={"traceparent": INCOMING_TRACEPARENT})]
    )

    (line,) = lines.request_lines()
    assert line["trace_id"] not in {None, INCOMING_TRACE_ID}


def test_a_step_entered_outside_a_trace_keeps_no_trace_when_it_ends_inside_a_trace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(capsys, [get(STEP_ENTERED_OUTSIDE_A_TRACE_PATH)])

    (step,) = lines.of_logger(HOST_LOGGER)
    assert (step["trace_id"], step["span_id"], step["parent_span_id"]) == (None, None, None)


def test_a_request_line_ended_inside_another_trace_keeps_its_own_trace_and_span(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_threaded_requests(
        capsys, [Call(ENDED_IN_ANOTHER_TRACE_PATH, headers={"traceparent": INCOMING_TRACEPARENT})]
    )

    (line,) = lines.request_lines()
    assert (line["trace_id"], line["parent_span_id"]) == (INCOMING_TRACE_ID, INCOMING_SPAN_ID)
