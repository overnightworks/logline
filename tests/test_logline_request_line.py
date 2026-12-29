import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response, StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from logline import (
    REQUEST_EVENT,
    Outcome,
    RequestLineMiddleware,
    configure,
    set_client_ip,
    set_sub,
)
from logline.request import REQUEST_LOGGER_NAME
from logline.standard import BASE_KEYS, CLOSING_LINE_KEYS
from logline.testing import LogStream
from tests.support.apps import (
    BACKGROUND_LOGGER,
    CANCELLED_PATH,
    CHAIN_CAUSE_MESSAGE,
    CHAIN_MESSAGE,
    EMPTY_ROUTE_PATH,
    GATED_PATH,
    GROUP_MEMBER_MESSAGES,
    HOST_CLIENT_IP,
    HOST_ROUTE,
    MCP_ROUTE,
    MOUNTED_APP,
    NAMED_STATIC_MOUNT,
    PLAIN_ROUTE,
    SERVER_ERROR_PATH,
    STATIC_MOUNT,
    STREAM_CANCELLED_PATH,
    STREAM_RAISES_PATH,
    SUB,
    UNAVAILABLE_PATH,
    build_app,
)
from tests.support.clock import Clock
from tests.support.loggers import UVICORN_ERROR_LOGGER, CapturedLogs
from tests.support.serving import (
    Call,
    get,
    send_a_raw_request,
    serve,
    serve_requests,
    serve_requests_answered,
)
from tests.support.standard import (
    REQUEST_LINE_FIELDS,
    assert_carried_only_under_person_fields,
    denied_field_names,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

# Twelve digits: the timestamps, process ids and trace ids in the output cannot hold them by chance.
_UNGUESSABLE_ID = "918273645012"
_LOGGERS_OF_THE_REQUEST = {REQUEST_LOGGER_NAME, BACKGROUND_LOGGER}


@pytest.mark.parametrize(
    ("sent", "logged"),
    [
        ("CONNECT", "CONNECT"),
        ("DELETE", "DELETE"),
        ("GET", "GET"),
        ("HEAD", "HEAD"),
        ("OPTIONS", "OPTIONS"),
        ("PATCH", "PATCH"),
        ("POST", "POST"),
        ("PUT", "PUT"),
        ("TRACE", "TRACE"),
        ("BREW", "_OTHER"),
        ("PROPFIND", "_OTHER"),
    ],
)
def test_the_method_of_a_line_is_a_standard_method_or_other(
    capsys: pytest.CaptureFixture[str], sent: str, logged: str
) -> None:
    """REQUEST-5."""
    _, lines = serve_requests(capsys, [Call(PLAIN_ROUTE, method=sent)])

    assert lines.request_lines()[0]["method"] == logged


@pytest.mark.parametrize(
    ("path", "route", "status"),
    [
        pytest.param(f"/items/{_UNGUESSABLE_ID}", "/items/{item_id}", 200, id="api-route"),
        pytest.param("/async-route", HOST_ROUTE, 200, id="api-route-replaced-by-set-route"),
        pytest.param("/reset-route", HOST_ROUTE, 200, id="last-set-route-wins"),
        pytest.param(EMPTY_ROUTE_PATH, None, 200, id="api-route-given-an-empty-template"),
        pytest.param(MCP_ROUTE, MCP_ROUTE, 200, id="plain-route-naming-itself"),
        pytest.param(PLAIN_ROUTE, None, 200, id="plain-route"),
        pytest.param(f"{MOUNTED_APP}/{_UNGUESSABLE_ID}", "/{name}", 200, id="mounted-app-route"),
        pytest.param(f"{STATIC_MOUNT}/{_UNGUESSABLE_ID}.txt", None, 200, id="static-mount"),
        pytest.param(
            f"{NAMED_STATIC_MOUNT}/{_UNGUESSABLE_ID}.txt",
            NAMED_STATIC_MOUNT,
            200,
            id="static-mount-naming-itself",
        ),
        pytest.param(f"/{_UNGUESSABLE_ID}", None, 404, id="no-route"),
        pytest.param(GATED_PATH, None, 401, id="gate-answering-401"),
    ],
)
def test_the_route_of_a_line_is_the_template_the_framework_or_host_left_and_never_the_path(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, path: str, route: str | None, status: int
) -> None:
    """RECORD-7, REQUEST-10, REQUEST-11."""
    (tmp_path / f"{_UNGUESSABLE_ID}.txt").write_text("static content")

    output, lines = serve_requests(
        capsys,
        [get(f"{path}?search=private-query")],
        config=uvicorn.Config(build_app(static_directory=tmp_path), log_config=None),
    )

    (line,) = lines.request_lines()
    assert line["event"] == REQUEST_EVENT
    assert line["method"] == "GET"
    assert (line["route"], line["status"]) == (route, status)
    assert isinstance(line["duration_ms"], float)
    assert line["duration_ms"] >= 0
    assert _UNGUESSABLE_ID not in output
    assert "private-query" not in output


@pytest.mark.parametrize(
    ("endpoint", "below_base_http_middleware"),
    [("/sync-route", False), ("/async-route", True), ("/sync-route", True)],
)
def test_a_route_set_in_an_endpoint_reaches_the_line(
    capsys: pytest.CaptureFixture[str], endpoint: str, below_base_http_middleware: bool
) -> None:
    """REQUEST-10."""
    app = build_app(below_base_http_middleware=below_base_http_middleware)

    _, lines = serve_requests(capsys, [get(endpoint)], config=uvicorn.Config(app, log_config=None))

    (line,) = lines.request_lines()
    assert line["route"] == HOST_ROUTE


def test_a_request_whose_endpoint_raised_logs_500_and_a_traceback_without_its_locals(
    capsys: pytest.CaptureFixture[str],
) -> None:
    output, lines = serve_requests(capsys, [get("/boom", **{"x-secret": "secret-in-a-local"})])

    (line,) = lines.request_lines()
    assert line["route"] == "/boom"
    assert line["status"] == 500
    (failure,) = [
        line for line in lines.of_logger(UVICORN_ERROR_LOGGER) if line["level"] == "error"
    ]
    assert "RuntimeError: boom after reading 17 characters" in str(failure["exception"])
    assert "secret-in-a-local" not in output


@pytest.mark.parametrize(
    ("path", "status", "outcome"),
    [
        pytest.param("/items/1", 200, Outcome.OK, id="success"),
        pytest.param("/missing", 404, Outcome.OK, id="client-error-status"),
        pytest.param(GATED_PATH, 401, Outcome.OK, id="gate-refusal-status"),
        pytest.param(UNAVAILABLE_PATH, 503, Outcome.FAILED, id="server-error-status"),
        pytest.param("/boom", 500, Outcome.FAILED, id="app-raised-an-exception"),
        pytest.param(CANCELLED_PATH, 500, Outcome.CANCELLED, id="app-raised-a-cancellation"),
    ],
)
def test_the_request_line_names_how_the_request_ended(
    capsys: pytest.CaptureFixture[str], path: str, status: int, outcome: Outcome
) -> None:
    """EVENT-2, REQUEST-6, REQUEST-7, REQUEST-16."""
    _, lines = serve_requests(capsys, [get(path, **{"x-secret": "value"})])

    (line,) = lines.request_lines()
    assert line["event"] == "request.ended"
    assert (line["status"], line["outcome"]) == (status, outcome.value)


@pytest.mark.parametrize("path", ["/chained", "/chained-sync"])
def test_an_endpoint_raising_from_a_cause_logs_both_types_and_messages_in_one_text(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    _, lines = serve_requests(capsys, [get(path)])

    (line,) = lines.request_lines()
    assert line["status"] == 500
    (failure,) = [
        line for line in lines.of_logger(UVICORN_ERROR_LOGGER) if line["level"] == "error"
    ]
    text = str(failure["exception"])
    assert f"KeyError: {CHAIN_CAUSE_MESSAGE!r}" in text
    assert f"ValueError: {CHAIN_MESSAGE}" in text
    assert "direct cause of the following exception" in text


def test_an_endpoint_raising_an_exception_group_logs_every_member(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_requests(capsys, [get("/group")])

    (failure,) = [
        line for line in lines.of_logger(UVICORN_ERROR_LOGGER) if line["level"] == "error"
    ]
    text = str(failure["exception"])
    first, second = GROUP_MEMBER_MESSAGES
    assert f"ValueError: {first}" in text
    assert f"TypeError: {second}" in text


def test_the_request_line_is_written_when_the_response_ends_not_after_background_work(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-8."""
    _, lines = serve_requests(capsys, [get("/background-task")])

    written = [line["logger"] for line in lines.all() if line["logger"] in _LOGGERS_OF_THE_REQUEST]
    assert written == [REQUEST_LOGGER_NAME, BACKGROUND_LOGGER]


def test_an_exception_after_the_response_ended_leaves_the_line_the_response_wrote(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-8."""
    _, lines = serve_requests(capsys, [get("/background-task-raising")])

    (line,) = lines.request_lines()
    assert (line["status"], line["outcome"]) == (200, Outcome.OK.value)


def test_a_streamed_response_gets_one_line_when_its_last_chunk_is_sent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-8."""
    _, lines = serve_requests(capsys, [get("/stream")])

    (line,) = lines.request_lines()
    assert line["route"] == "/stream"
    assert line["status"] == 200
    written = [line["logger"] for line in lines.all() if line["logger"] in _LOGGERS_OF_THE_REQUEST]
    assert written == [BACKGROUND_LOGGER, REQUEST_LOGGER_NAME]


def test_each_request_gets_exactly_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    """EVENT-2, REQUEST-1."""
    _, lines = serve_requests(
        capsys, [get("/items/1"), get("/items/2"), get("/missing"), get("/async-sub")]
    )

    ended = lines.events("request.ended")
    assert [(line["logger"], line["status"]) for line in ended] == [
        ("logline.request", status) for status in (200, 200, 404, 200)
    ]


@pytest.mark.parametrize("below_base_http_middleware", [False, True])
@pytest.mark.parametrize("endpoint", ["/async-sub", "/sync-sub"])
def test_a_sub_set_in_an_endpoint_reaches_the_line(
    capsys: pytest.CaptureFixture[str], endpoint: str, below_base_http_middleware: bool
) -> None:
    """REQUEST-9."""
    app = build_app(below_base_http_middleware=below_base_http_middleware)

    _, lines = serve_requests(capsys, [get(endpoint)], config=uvicorn.Config(app, log_config=None))

    (line,) = lines.request_lines()
    assert line["sub"] == SUB


def test_a_request_without_a_known_person_logs_a_null_sub(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-9."""
    _, lines = serve_requests(capsys, [get("/items/1")])

    (line,) = lines.request_lines()
    assert line["sub"] is None


def test_the_ip_is_the_asgi_client_until_the_host_sets_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-12."""
    _, lines = serve_requests(capsys, [get("/items/1"), get("/host-client-ip")])

    default, set_by_host = lines.request_lines()
    assert default["ip"] == "127.0.0.1"
    assert set_by_host["ip"] == HOST_CLIENT_IP


_FORWARDED_CLIENT = "203.0.113.9"


def _behind_a_trusted_proxy() -> uvicorn.Config:
    return uvicorn.Config(
        build_app(), log_config=None, proxy_headers=True, forwarded_allow_ips="127.0.0.1"
    )


def test_behind_a_trusted_proxy_the_ip_is_the_forwarded_client(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, lines = serve_requests(
        capsys,
        [get("/items/1", **{"x-forwarded-for": _FORWARDED_CLIENT})],
        config=_behind_a_trusted_proxy(),
    )

    (line,) = lines.request_lines()
    assert line["ip"] == _FORWARDED_CLIENT


def test_the_sub_and_the_client_address_stand_only_under_person_fields_of_the_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RECORD-9, RECORD-10."""
    _, lines = serve_requests(
        capsys,
        [get("/async-sub", **{"x-forwarded-for": _FORWARDED_CLIENT})],
        config=_behind_a_trusted_proxy(),
    )

    (line,) = lines.request_lines()
    assert_carried_only_under_person_fields(line, SUB, _FORWARDED_CLIENT)
    assert (line["sub"], line["ip"]) == (SUB, _FORWARDED_CLIENT)
    assert {"subject_id", "user_id"} <= set(denied_field_names)


def test_no_credential_header_query_or_body_reaches_any_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RECORD-7."""
    call = Call(
        "/body?api_key=secret-query",
        method="POST",
        headers={"authorization": "Bearer secret-token", "cookie": "session=secret-cookie"},
        content=b"secret-body",
    )

    output, lines = serve_requests(capsys, [call])

    (line,) = lines.request_lines()
    assert line["route"] == "/body"
    for secret in ("secret-token", "secret-cookie", "secret-query", "secret-body"):
        assert secret not in output


def _run_http_scope(app: Callable[[Any, Any, Any], Awaitable[None]], scope: dict[str, Any]) -> None:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        return None

    asyncio.run(RequestLineMiddleware(app)(scope, receive, send))


def test_a_server_without_state_or_client_still_gets_a_line_with_a_null_ip(
    captured_logs: CapturedLogs,
) -> None:
    """REQUEST-12."""
    configure("request-service")

    async def app(scope: Any, receive: Any, send: Any) -> None:
        set_sub(scope, SUB)
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    _run_http_scope(app, {"type": "http", "method": "GET", "headers": []})

    (line,) = captured_logs().request_lines()
    assert (line["sub"], line["ip"], line["status"], line["route"]) == (SUB, None, 204, None)


def test_an_app_that_sent_no_response_logs_500(captured_logs: CapturedLogs) -> None:
    """REQUEST-7, REQUEST-8."""
    configure("request-service")

    async def app(scope: Any, receive: Any, send: Any) -> None:
        set_client_ip(scope, HOST_CLIENT_IP)

    _run_http_scope(app, {"type": "http", "method": "GET", "headers": []})

    (line,) = captured_logs().request_lines()
    assert (line["status"], line["ip"]) == (500, HOST_CLIENT_IP)


@pytest.mark.parametrize(
    ("path", "status", "outcome", "cut_short"),
    [
        pytest.param(SERVER_ERROR_PATH, 500, Outcome.FAILED, False, id="a-500-the-app-answered"),
        pytest.param(STREAM_RAISES_PATH, 200, Outcome.FAILED, True, id="raised-after-the-start"),
        pytest.param(
            STREAM_CANCELLED_PATH, 200, Outcome.CANCELLED, True, id="cancelled-after-the-start"
        ),
    ],
)
def test_a_line_keeps_the_status_already_sent(
    capsys: pytest.CaptureFixture[str], path: str, status: int, outcome: Outcome, cut_short: bool
) -> None:
    """REQUEST-6, REQUEST-7, REQUEST-16."""
    configure("request-service")
    cut = pytest.raises(httpx.RemoteProtocolError) if cut_short else contextlib.nullcontext()

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            with cut:
                await client.get(path)

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    (line,) = LogStream(capsys.readouterr().out).request_lines()
    assert (line["status"], line["outcome"]) == (status, outcome.value)


def _stream_that_never_ends(*chunks_before_the_wait: bytes) -> ASGIApp:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        async def chunks() -> AsyncIterator[bytes]:
            for chunk in chunks_before_the_wait:
                yield chunk
            await asyncio.Event().wait()
            yield b"never sent"

        await StreamingResponse(chunks())(scope, receive, send)

    return app


def _once_the_client_left(then: ASGIApp) -> ASGIApp:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass
        await then(scope, receive, send)

    return app


def _raising(failure: BaseException) -> ASGIApp:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        raise failure

    return app


@pytest.mark.parametrize(
    ("app", "read_before_leaving", "status", "outcome"),
    [
        pytest.param(
            GZipMiddleware(_stream_that_never_ends()),
            None,
            None,
            Outcome.CANCELLED,
            id="returned-while-a-layer-held-the-start",
        ),
        pytest.param(
            _once_the_client_left(_raising(ValueError())),
            None,
            None,
            Outcome.FAILED,
            id="raised-an-exception-after-the-disconnect",
        ),
        pytest.param(
            _once_the_client_left(_raising(asyncio.CancelledError())),
            None,
            None,
            Outcome.CANCELLED,
            id="raised-a-cancellation-after-the-disconnect",
        ),
        pytest.param(
            _once_the_client_left(Response()),
            None,
            200,
            Outcome.OK,
            id="answered-after-the-disconnect",
        ),
        pytest.param(
            _stream_that_never_ends(b"first chunk"),
            b"first chunk",
            200,
            Outcome.OK,
            id="left-mid-stream",
        ),
    ],
)
def test_the_line_of_a_left_client_keeps_a_status_only_when_the_app_sent_one(
    capsys: pytest.CaptureFixture[str],
    app: ASGIApp,
    read_before_leaving: bytes | None,
    status: int | None,
    outcome: Outcome,
) -> None:
    """REQUEST-6, REQUEST-7, REQUEST-16."""
    configure("request-service")
    entered = asyncio.Event()

    async def entering_app(scope: Scope, receive: Receive, send: Send) -> None:
        entered.set()
        await app(scope, receive, send)

    async def exercise(base_url: str) -> None:
        reader, writer = await send_a_raw_request(
            base_url,
            lambda host: f"GET / HTTP/1.1\r\nHost: {host}\r\nAccept-Encoding: gzip\r\n\r\n",
        )
        await entered.wait()
        if read_before_leaving is not None:
            await reader.readuntil(read_before_leaving)
        writer.close()

    served = RequestLineMiddleware(entering_app)
    serve(uvicorn.Config(served, log_config=None, lifespan="off"), exercise)

    (line,) = LogStream(capsys.readouterr().out).request_lines()
    assert (line["status"], line["outcome"]) == (status, outcome.value)


async def _returns_unanswered(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()


def test_an_unanswered_request_of_a_connected_client_logs_the_500_the_server_answers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-7, REQUEST-16."""
    app = RequestLineMiddleware(_returns_unanswered)
    config = uvicorn.Config(app, log_config=None, lifespan="off")

    _, lines, (answer,) = serve_requests_answered(capsys, [get("/")], config=config)

    (line,) = lines.request_lines()
    assert answer.status_code == 500
    assert (line["status"], line["outcome"]) == (500, Outcome.FAILED.value)


def test_a_request_line_carries_its_own_fields_and_no_other(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQUEST-2, REQUEST-4."""
    _, lines = serve_requests(capsys, [get("/boom", **{"x-secret": "value"}), get("/async-sub")])

    failed, known = lines.request_lines()
    for line in (failed, known):
        assert line.keys() == BASE_KEYS | CLOSING_LINE_KEYS | REQUEST_LINE_FIELDS
    said = (known["route"], known["outcome"], known["sub"], known["ip"])
    assert said == ("/async-sub", Outcome.OK.value, SUB, "127.0.0.1")
    assert failed["outcome"] == Outcome.FAILED.value


def test_a_request_line_says_how_long_its_request_took(
    capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    """REQUEST-2."""
    app = build_app()

    @app.get("/takes-two-seconds")
    async def takes_two_seconds() -> None:
        clock.advance(2)

    _, lines = serve_requests(
        capsys, [get("/takes-two-seconds")], config=uvicorn.Config(app, log_config=None)
    )

    (line,) = lines.request_lines()
    assert line["duration_ms"] == 2000


def test_the_request_line_is_written_at_info_whatever_the_log_level(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQUEST-3."""
    monkeypatch.setenv("LOG_LEVEL", "critical")

    _, lines = serve_requests(capsys, [get("/items/1")])

    (line,) = lines.request_lines()
    assert line["level"] == "info"


def test_a_scope_of_another_type_reaches_the_app_without_a_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("request-service")
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["type"])

    _run_http_scope(app, {"type": "unknown"})

    assert (seen, capsys.readouterr().out) == (["unknown"], "")
