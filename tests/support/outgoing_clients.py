"""Real HTTP clients and a real server that records the headers each request arrived with."""

import asyncio
import http.client
import importlib
import io
import logging
import tempfile
import urllib.request
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx
import httpx2
import pytest
import urllib3
import websockets.asyncio.client
import websockets.sync.client
from websockets.exceptions import InvalidStatus

from logline import StepTimer, unit_trace
from logline.trace import request_trace
from tests.support.incoming_trace import INCOMING_TRACEPARENT
from tests.support.serving_in_a_thread import serving_in_a_thread
from tests.support.step_routes import STEP_EVENT, STEP_LOGGER

type Headers = dict[str, str]
type Call = Callable[[str, Headers], None]
type TraceScope = Callable[[], AbstractContextManager[None]]
type Transfer = Callable[[str], None]
type ReceivedHeaders = dict[str, list[str]]


class _AWSHeaders(Protocol):
    def add_header(self, key: str, value: str) -> None: ...


class _AWSRequest(Protocol):
    @property
    def headers(self) -> _AWSHeaders: ...


class _EventEmitter(Protocol):
    def register(self, event_name: str, handler: Callable[..., None]) -> None: ...


class _ClientMeta(Protocol):
    @property
    def events(self) -> _EventEmitter: ...


class _BotocoreS3Client(Protocol):
    @property
    def meta(self) -> _ClientMeta: ...
    def head_bucket(self, *, Bucket: str) -> object: ...


class _Boto3S3Client(Protocol):
    def upload_file(self, filename: str, bucket: str, key: str) -> None: ...
    def download_file(self, bucket: str, key: str, filename: str) -> None: ...
    def upload_fileobj(self, fileobj: io.BytesIO, bucket: str, key: str) -> None: ...
    def download_fileobj(self, bucket: str, key: str, fileobj: io.BytesIO) -> None: ...


# boto3 and botocore ship no type stubs; load them once behind narrow Protocols here.
_BOTO3 = importlib.import_module("boto3")
_BOTOCORE_SESSION = importlib.import_module("botocore.session")
BOTOCORE_HTTP_CLIENT_ERROR: type[Exception] = importlib.import_module(
    "botocore.exceptions"
).HTTPClientError

TRACEPARENT = "traceparent"
TRACESTATE = "tracestate"
INCOMING_TRACESTATE = "vendor=incoming"
A_CALLERS_TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
A_CALLERS_TRACEPARENT = f"00-{A_CALLERS_TRACE_ID}-b7ad6b7169203331-01"


@dataclass
class Received:
    """One request as the server saw it: method, headers by lower-case name and the peer's port."""

    method: str
    headers: ReceivedHeaders
    client_port: int


@dataclass
class EchoServer:
    url: str
    received: list[Received] = field(default_factory=list[Received])

    @property
    def last(self) -> ReceivedHeaders:
        return self.received[-1].headers


def _handler_recording(server: EchoServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # Keep-alive: a client's connection serves its next request.
        protocol_version = "HTTP/1.1"

        def _answer(self) -> None:
            headers: ReceivedHeaders = {}
            for name, value in self.headers.items():
                headers.setdefault(name.lower(), []).append(value)
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            server.received.append(Received(self.command, headers, self.client_address[1]))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = _answer
        do_HEAD = _answer
        do_PUT = _answer

        def log_message(self, format: str, *args: object) -> None:
            """The standard library's access line is not under test."""

    return Handler


@pytest.fixture
def echo() -> Iterator[EchoServer]:
    """A real `EchoServer`: a server that records the headers of every request it gets."""
    recorder = EchoServer(url="")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_recording(recorder))
    server.daemon_threads = True
    recorder.url = f"http://127.0.0.1:{server.server_port}"
    with serving_in_a_thread(server):
        yield recorder


def _with_http_client(url: str, headers: Headers) -> None:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname or "", parts.port)
    try:
        connection.request("GET", "/", headers=headers)
        connection.getresponse().read()
    finally:
        connection.close()


def _with_urllib_request(url: str, headers: Headers) -> None:
    with urllib.request.urlopen(
        urllib.request.Request(f"http://{urlsplit(url).netloc}", headers=headers)
    ) as response:
        response.read()


def _with_urllib3(url: str, headers: Headers) -> None:
    with urllib3.PoolManager() as pool:
        pool.request("GET", url, headers=headers)


def _with_botocore(url: str, headers: Headers) -> None:
    client = cast(
        _BotocoreS3Client,
        _BOTOCORE_SESSION.get_session().create_client(
            "s3",
            endpoint_url=url,
            region_name="us-east-1",
            aws_access_key_id="dummy-key-id",
            aws_secret_access_key="dummy-secret",
        ),
    )

    def add_caller_headers(request: _AWSRequest, **_: object) -> None:
        for name, value in headers.items():
            request.headers.add_header(name, value)

    client.meta.events.register("before-sign.s3.HeadBucket", add_caller_headers)
    client.head_bucket(Bucket="a-bucket")


def with_httpx_family(client_module: ModuleType, **client_options: object) -> tuple[Call, Call]:
    """The `Client` and the `AsyncClient` call of `client_module`, built with `client_options`."""

    def sync(url: str, headers: Headers) -> None:
        with client_module.Client(**client_options) as client:
            client.get(url, headers=headers)

    def asynchronous(url: str, headers: Headers) -> None:
        async def call() -> None:
            async with client_module.AsyncClient(**client_options) as client:
                await client.get(url, headers=headers)

        asyncio.run(call())

    return sync, asynchronous


_HTTPX_CALL, _HTTPX_ASYNC_CALL = with_httpx_family(httpx)
_HTTPX2_CALL, _HTTPX2_ASYNC_CALL = with_httpx_family(httpx2)


def _websocket_url(url: str) -> str:
    return url.replace("http://", "ws://", 1)


# The echo server answers the opening handshake 200, which a websockets client refuses as
# `InvalidStatus`; any other failure is the test's.
def _with_websockets_sync(url: str, headers: Headers) -> None:
    with suppress(InvalidStatus):
        websockets.sync.client.connect(_websocket_url(url), additional_headers=headers)


def _with_websockets_asyncio(url: str, headers: Headers) -> None:
    async def call() -> None:
        with suppress(InvalidStatus):
            await websockets.asyncio.client.connect(_websocket_url(url), additional_headers=headers)

    asyncio.run(call())


def _in_a_pool_with_submit(url: str, headers: Headers) -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_with_http_client, url, headers).result()


class _HostsPool(ThreadPoolExecutor):
    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        return super().submit(fn, *args, **kwargs)


def _in_a_pool_subclass(url: str, headers: Headers) -> None:
    with _HostsPool(max_workers=1) as pool:
        pool.submit(_with_http_client, url, headers).result()


def _in_a_pool_with_map(url: str, headers: Headers) -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        list(pool.map(_with_http_client, [url], [headers]))


def _in_run_in_executor(url: str, headers: Headers) -> None:
    async def call() -> None:
        await asyncio.get_running_loop().run_in_executor(None, _with_http_client, url, headers)

    asyncio.run(call())


# Every covered client by a name that is its test id.
CLIENTS: dict[str, Call] = {
    "http.client": _with_http_client,
    "urllib.request": _with_urllib_request,
    "urllib3": _with_urllib3,
    "botocore": _with_botocore,
    "httpx": _HTTPX_CALL,
    "httpx-async": _HTTPX_ASYNC_CALL,
    "httpx2": _HTTPX2_CALL,
    "httpx2-async": _HTTPX2_ASYNC_CALL,
    "websockets": _with_websockets_sync,
    "websockets-async": _with_websockets_asyncio,
    "thread-pool-submit": _in_a_pool_with_submit,
    "thread-pool-subclass": _in_a_pool_subclass,
    "thread-pool-map": _in_a_pool_with_map,
    "run-in-executor": _in_run_in_executor,
}


def _s3_client(url: str) -> _Boto3S3Client:
    return cast(
        _Boto3S3Client,
        _BOTO3.client(
            "s3",
            endpoint_url=url,
            region_name="us-east-1",
            aws_access_key_id="dummy-key-id",
            aws_secret_access_key="dummy-secret",
        ),
    )


def _upload_file(url: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory, "source")
        source.write_bytes(b"content")
        _s3_client(url).upload_file(str(source), "a-bucket", "a-key")


def _download_file(url: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        _s3_client(url).download_file("a-bucket", "a-key", str(Path(directory, "target")))


def _upload_fileobj(url: str) -> None:
    _s3_client(url).upload_fileobj(io.BytesIO(b"content"), "a-bucket", "a-key")


def _download_fileobj(url: str) -> None:
    _s3_client(url).download_fileobj("a-bucket", "a-key", io.BytesIO())


# Each managed transfer of boto3, which sends from the pool of its own, by a name that is its test
# id, and the methods of the requests it sends.
TRANSFERS: dict[str, tuple[Transfer, set[str]]] = {
    "upload_file": (_upload_file, {"PUT"}),
    "download_file": (_download_file, {"HEAD", "GET"}),
    "upload_fileobj": (_upload_fileobj, {"PUT"}),
    "download_fileobj": (_download_fileobj, {"HEAD", "GET"}),
}


@contextmanager
def inside_a_request() -> Generator[None]:
    with request_trace([(TRACEPARENT, INCOMING_TRACEPARENT), (TRACESTATE, INCOMING_TRACESTATE)]):
        yield


@contextmanager
def inside_a_step() -> Generator[None]:
    with inside_a_request(), StepTimer(STEP_EVENT, logging.getLogger(STEP_LOGGER)):
        yield


@contextmanager
def inside_a_turn() -> Generator[None]:
    with unit_trace(INCOMING_TRACEPARENT):
        yield


# Each way a trace is current, by a name that is its test id.
SCOPES: dict[str, TraceScope] = {
    "request": inside_a_request,
    "step": inside_a_step,
    "turn": inside_a_turn,
}
