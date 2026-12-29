# Host contract

For the developer who wires a process: what logline writes for a request, a WebSocket session, uvicorn and the
app's startup and shutdown, which trace the process carries, what `configure` reads, caps and writes when
something fails, and what a host must do for it. What a line must look like, and what a field means, is the
[logging standard](logging-standard.md). A list item that opens with an ID is a rule logline's tests prove. A
**Host duty:** has no such test: the covered repositories carry it out and a scheduled audit judges it. A
sentence with neither explains.

## The request line

Ruled by the operator.

The operator ruled REQUEST-1 to REQUEST-3, apart from the logger name in REQUEST-1; no other sentence of this
section is ruled.

`RequestLineMiddleware` writes one line per HTTP request, and a [host without ASGI](#a-host-without-asgi)
writes it through `RequestLine`. A rule that names only the middleware is its alone.

- REQUEST-1: The middleware writes exactly one `request.ended` line for each HTTP request, on the logger
  `logline.request`.
- REQUEST-2: A request line says its request's route, `outcome`, `duration_ms`, person (`sub`) and client
  address (`ip`).
- REQUEST-3: The request line is written at INFO whatever `LOG_LEVEL` says: no setting turns it off.
- REQUEST-4: Beside the record's base keys it carries exactly `outcome`, `method`, `route`, `status`,
  `duration_ms`, `sub`, `ip`, `span_id` and `parent_span_id`, so no `error_type`.
- REQUEST-5: `method` is `CONNECT`, `DELETE`, `GET`, `HEAD`, `OPTIONS`, `PATCH`, `POST`, `PUT` or `TRACE`, and
  `_OTHER` for any other token.
- REQUEST-6: `outcome` is `cancelled` when a `BaseException` that is no `Exception` leaves the app, or for
  `RequestLine` the block, before the line is written, and `failed` when an `Exception` does so.
- REQUEST-16: When no exception leaves before the line is written, `outcome` is `cancelled` under the middleware
  when `status` is `null`, else `failed` from status 500, else `ok`, 4xx included.
- REQUEST-7: `status` is the status the middleware saw sent, or a `RequestLine` host set, before the line is
  written, else under the middleware `null` when the app had been handed `http.disconnect` before that, else 500.
- REQUEST-8: The middleware writes the line with the last body chunk, else when the app ends: later work is not
  in `duration_ms`, and a later exception changes neither `outcome` nor `status`.
- REQUEST-9: `sub` is `null` until the host calls `set_sub` with the request's scope.
- **Host duty:** select these lines by `logline.REQUEST_EVENT` and `logline.WEBSOCKET_EVENT`, never by the
  literal event name.

Under uvicorn an exception stands on `asgi_app.failed`, not on the request line
([Errors](logging-standard.md#errors)). Under the middleware a cancellation still reaches the server, which
answers 500 before the response starts while the connection stands; the line says 500 beside `cancelled`, or
`null` when the app had been handed `http.disconnect`. Once the response has started, the line keeps the sent
status, such as 200, beside `cancelled`, so read the two together.

Known gaps of the middleware:

- A handed `http.disconnect` says that the server reported the connection gone, not that the client left: a
  half-closed connection reads the same, and so does one the server closed itself, such as after uvicorn's own
  400 on a malformed chunk. An app that never calls `receive` and returns unanswered or raises after the client
  left reads `failed` with 500.
- A disconnect that leaves the app as an `Exception` reads `failed` with `status` `null`, like Starlette's
  `ClientDisconnect` from a body read by hand, or the `RuntimeError` of a `BaseHTTPMiddleware` above a
  middleware that holds the response's start: logline imports no web framework, so it cannot tell them from a
  failure.
- An app whose own fault makes it return unanswered only after the client left reads `cancelled`.

## The WebSocket session line

Ruled by the operator.

The operator ruled SOCKET-1 and SOCKET-2, apart from the logger name in SOCKET-1; no other sentence of this
section is ruled.

- SOCKET-1: Every WebSocket session behind the middleware leaves one `websocket.ended` line on the logger
  `logline.request`.
- SOCKET-2: The session runs in the trace of the upgrade's `traceparent`, else a new one; its line and every
  line of the session outside a turn carry that `trace_id`.
- SOCKET-3: The line is written when the app ends, at INFO whatever `LOG_LEVEL` says.
- SOCKET-4: Beside the record's base keys it carries exactly `outcome`, `route`, `duration_ms`, `sub`, `ip`,
  `close_code`, `span_id` and `parent_span_id`, and `status` only when the upgrade was not accepted.
- SOCKET-5: `outcome` is `failed` when an `Exception` leaves the app, `cancelled` when another `BaseException`
  does; else `ok` for an accepted session, `refused` for a denial response or close before accept, `failed`
  without an answer.
- SOCKET-6: `status` is the HTTP status the client got: the denial response's, 403 for a close before accept,
  500 when the app raised or returned before answering.
- SOCKET-7: `close_code` is the code of the last close message of either side, `null` when none was seen, as
  for an upgrade that was not accepted.
- SOCKET-8: `route`, `sub` and `ip` read as on a request line, and `set_route`, `set_sub` and `set_client_ip`
  set them.
- **Host duty:** wrap no whole socket in `unit_trace`: the session is in a trace already, and without a valid
  incoming `traceparent` the wrapper gives your lines another `trace_id` than the session line. A step that
  must stay out of the session's trace, such as a call made outside a turn, runs in `unit_trace(None)`.

A turn on the socket has [its own trace](#a-turn-on-a-websocket).

Known gaps:

- One trace spans a whole session, which may last hours, and a turn started with `unit_trace(None)` is not
  linked to it.
- A call a host makes outside a turn carries the session's trace into the service it calls.
- uvicorn's legacy `ws="websockets"` implementation writes its own lines from another task, without a
  `trace_id`.
- Under the same implementation a receive after the app's own close answers 1005, so an app that closes first
  and then drains the socket logs `close_code` 1005, not the code either side sent.

## The route of a mount or a plain route

Ruled by the operator.

The operator ruled REQUEST-10 and the duty to name a literal template; no other sentence of this section is
ruled.

- REQUEST-10: `route` is the template the host gave `set_route`, else under the middleware the path of the
  framework's `scope["route"]`, else `null`; it is never the request's path.
- REQUEST-11: A later `set_route` replaces an earlier one, and an empty template logs `null` without falling
  back to the framework's route.
- **Host duty:** name a route as a literal pattern written in the code, such as `/static` or `/mcp`, never the
  raw path or a value from the request: either puts personal data and unbounded values into every line.

Under FastAPI a `Mount` (static files, a mounted ASGI app), a plain Starlette `Route` and a `WebSocketRoute`
leave no template, so the host names it where it answers. A mounted FastAPI app leaves its own template,
relative to the mount. `route` is also `null` when no route matched (404) or a gate answered before the router
(401).

```python
from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from logline import set_route

app = FastAPI()


def named(template: str, app: ASGIApp) -> ASGIApp:
    async def named_app(scope: Scope, receive: Receive, send: Send) -> None:
        set_route(scope, template)
        await app(scope, receive, send)

    return named_app


async def mcp(request: Request) -> JSONResponse:
    set_route(request.scope, "/mcp")
    return JSONResponse({"ok": True})


app.mount("/static", named("/static", StaticFiles(directory="static")))  # a mounted app
app.router.routes.append(Route("/mcp", mcp))  # a plain Route endpoint
```

## The client address

Decided by the head.

- REQUEST-12: Under the middleware `ip` is the ASGI client address, `null` when the server gives none, until
  the host calls `set_client_ip`.
- **Host duty:** a host with its own client-address decider hands its answer over, for example webauth's:

  ```python
  set_client_ip(request.scope, resolve_client_ip(request))
  ```

- **Host duty:** a host without one runs uvicorn with proxy headers, trusting only the network of its reverse
  proxy:

  ```python
  uvicorn.run(app, log_config=None, proxy_headers=True, forwarded_allow_ips="<the proxy's network>")
  ```

## A host without ASGI

Decided by the head.

A host whose server is not ASGI, such as one built on the standard library's `http.server`, uses
`RequestLine(method, headers, *, ip=None)`, the writer the middleware uses too.

- REQUEST-13: A `RequestLine` line's `ip` is the one the host passed, `null` when none, and its `sub` is always
  `null`.
- REQUEST-14: `RequestLine` runs its block in the trace of the incoming `traceparent`, whatever the header
  name's case, else in a new one; every line logged inside carries its `trace_id`.
- REQUEST-15: An exception that leaves the block keeps the request's trace attached, so the host's own failure
  line carries the request's `trace_id`.
- **Host duty:** write the request line through `RequestLine`, never rebuild it.
- **Host duty:** write the failure line in `handle_error`, with the traceback (`logger.exception`) and no
  request value.
- **Host duty:** keep the server's own access log silent, as `log_message` below does.

The standard library's own `log_message` writes a plain-text access line with the raw path and query to stderr.

```python
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from logline import RequestLine

logger = logging.getLogger(__name__)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        with RequestLine(self.command, self.headers.items(), ip=self.client_address[0]) as line:
            line.set_route("/notes")
            line.set_status(200)
            self.send_response(200)
            self.end_headers()

    def log_message(self, format, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = False

    def handle_error(self, request, client_address):
        logger.exception("request_handling.failed")
```

`RequestLine` sends nothing: what the client gets is the host's, and the standard library closes the connection
without an answer when the handler raised. A disconnect has no outcome of its own: its exception
(`BrokenPipeError`, `ConnectionResetError`) leaving the block reads `failed`, one caught inside it, with a
status below 500 already set, `ok`.

Known gaps:

- A host that catches an exception outside the block and keeps the connection stacks the next request's trace
  on the stale one. The standard library closes the connection after `handle_error`, and a pool worker detaches
  the context its [work item](#work-in-a-thread-pool) ran in, so neither is affected.
- `handle_error` is reached by an `Exception` only. Another `BaseException` ends the handler thread, and
  `configure`'s hook writes `thread.crashed` beside the `cancelled` request line, without a `trace_id`: time
  joins them only approximately. `SystemExit` writes no `thread.crashed`.

## Trace context

Decided by the head.

The trace headers are the ones of [the global propagator](#the-global-propagator); CARRY-1 to CARRY-3 hold for
its W3C default.

- CARRY-1: A request or WebSocket session with a valid incoming `traceparent` continues that trace, its flags
  included.
- CARRY-2: A line logged in a request's handler, async or sync, carries the request's `trace_id`, and an
  incoming `tracestate` passes on to its outgoing calls.
- CARRY-3: A request or session without a valid `traceparent` starts a new trace with flags `00`.

### The global propagator

Ruled by the operator.

The operator ruled CARRY-4 and CARRY-5.

- CARRY-4: `configure` sets OpenTelemetry's global propagator to W3C trace context alone only while
  `OTEL_PROPAGATORS` is unset; set, the global stays as OpenTelemetry built it from the variable.
- CARRY-5: logline reads incoming trace headers and builds outgoing ones with that global propagator.

### What `OTEL_PROPAGATORS` changes

Decided by the head.

A host that never calls `configure` keeps OpenTelemetry's own default, trace context and baggage. A library
that asks OpenTelemetry itself to inject headers gets the ones `outgoing_headers()` gives.

- CARRY-6: An empty `OTEL_PROPAGATORS` counts as unset.
- CARRY-7: Once `configure` ran with it unset, neither logline nor another user of the global propagator, such
  as FastAPI, continues or forwards `baggage`.
- CARRY-8: With `OTEL_PROPAGATORS=none` every request and turn starts a new trace and `outgoing_headers()` is
  empty.
- CARRY-9: With `tracecontext,baggage`, baggage a handler set is forwarded, while logline continues no
  incoming baggage.

## Outgoing calls

Ruled by the operator.

The operator ruled CARRY-10 to CARRY-14 and everything else above the first subsection.

- CARRY-10: `configure` adds the global propagator's headers, with no call-site code, to every request through
  `http.client`, which `urllib.request`, urllib3 and botocore go through.
- CARRY-11: Where httpx or httpx2 is installed, it adds them to every `Client` and `AsyncClient` send, before
  any transport, custom and in-process ones included.
- CARRY-12: Where `websockets` is installed, it adds them to the opening handshake of its `websockets.asyncio`
  and `websockets.sync` clients.
- CARRY-13: A request that already carries `traceparent`, in any letter case, keeps it and gets no propagator
  header.
- CARRY-14: Under `OTEL_PROPAGATORS=none` no request of those clients gets a trace header.

requests goes through urllib3. No URL is excluded, so third parties receive `traceparent` and `tracestate`
too. The `websockets` carrier is proven on websockets 15 to 17, the range logline's tests run; a host on
another range is outside it.

Known gaps: aiohttp, the CONNECT request that opens a tunnel, urllib3's optional HTTP/2 and
`websockets.legacy` carry the trace only where the host passes `outgoing_headers()` to them.

### Work in a thread pool

Ruled by the operator.

The operator ruled CARRY-15 to CARRY-19 and the known gaps of this subsection.

- CARRY-15: `configure` makes each work item of a `ThreadPoolExecutor` that keeps its `prepare_context` run
  with its submitter's OpenTelemetry context, taken at `submit` and detached when the item ends.
- CARRY-16: `Executor.map`, asyncio's `run_in_executor` with its default executor and boto3's `upload_file`,
  `download_file`, `upload_fileobj` and `download_fileobj`, on its classic transfer client, carry the
  submitter's trace.
- CARRY-17: An item submitted inside a trace carries that trace, whatever its worker had attached; one
  submitted outside a trace carries none, also under `-X thread_inherit_context=1`.
- CARRY-18: An item's lines carry its submitter's `trace_id`, its steps name the submitter's span as
  `parent_span_id`, and its requests through the covered clients carry that trace.
- CARRY-19: Only OpenTelemetry's context is carried: other context variables stay the worker's, and a value an
  item sets persists to the next item on that worker.

Known gaps, each with the host's remedy:

- An executor whose class overrides `prepare_context` (`InterpreterPoolExecutor`), and `ProcessPoolExecutor`,
  run items in another interpreter or process: pass `current_traceparent()` as an argument and run the item
  inside `unit_trace(traceparent)`.
- An executor that overrides `submit` without calling it: submit `contextvars.copy_context().run, fn` instead
  of `fn`.
- A `threading.Thread` or `threading.Timer` a host or library starts: a thread doing one piece of the caller's
  work is started with `context=contextvars.copy_context()`, a `Timer` as
  [this gap](#where-a-trace-stops-and-where-it-travels-on) says.
- Under `-X thread_inherit_context=1` a long-lived thread started inside a trace keeps that trace, so its later
  lines and requests carry it: start such a thread outside a trace.

### Where a trace stops and where it travels on

Decided by the head.

- CARRY-20: Outside a trace, under the default propagator, logline adds no `traceparent` or `tracestate` to a
  request, and `outgoing_headers()` is empty.
- CARRY-21: A propagator that raises when logline asks it for a request's headers fails that request, and
  nothing is sent.

A redirect to another host carries the headers too. They hold no user data, but a caller's `traceparent` and
its passed-through `tracestate` travel on.

Known gaps beside those above:

- `threading.Timer` takes no `context=`: give it `contextvars.copy_context().run` as its function and the work
  as that function's argument.
- Under `-X thread_inherit_context=1` a done callback (`Future.add_done_callback`), which runs on the worker after
  its item ends, carries the trace the worker was started in, and so does work submitted from it.
- `multiprocessing.pool.ThreadPool` and `multiprocessing.dummy.Pool` run their own threads without
  `concurrent.futures`: run each task under `contextvars.copy_context().run`, or use a `ThreadPoolExecutor`.
- boto3's managed transfers on the CRT transfer client (`awscrt` installed, with `preferred_transfer_client`
  `"crt"`, or `"auto"` on an instance `awscrt` counts as optimized) send through a native client no hook
  reaches: choose `preferred_transfer_client="classic"` or set `BOTO_DISABLE_CRT=true`.

## Spans

Decided by the head.

What a closing line's `span_id` and `parent_span_id` are is the logging standard's
[Spans](logging-standard.md#spans). SPAN-4 and SPAN-5 hold under the default propagator, for a step in a
trace.

- SPAN-4: Inside a `StepTimer` block, `outgoing_headers()` and `current_traceparent()` name the step's span,
  the innermost one where steps nest.
- SPAN-5: A request a covered client sends inside a step, from a thread pool's work item too, carries the
  step's span.

So the callee's request line has the step's `span_id` as its `parent_span_id`.

### A WebSocket handshake inside a step

Ruled by the operator.

The operator ruled SPAN-6.

- SPAN-6: A `websockets` client opened inside a step carries the step's span in its handshake: the callee's
  session line names the step's `span_id` as its `parent_span_id`.

## A turn on a WebSocket

Ruled by the operator.

The operator ruled CARRY-22 and CARRY-23.

A WebSocket session runs in one trace, and its turns need their own, each ending with it:
`unit_trace(traceparent)` runs a block, one turn.

- CARRY-22: In a session outside a turn, `outgoing_headers()` and `current_traceparent()` return the session's
  trace, and `outgoing_headers()` the upgrade's `tracestate` with it.
- CARRY-23: When a `unit_trace` block ends, an exception included, the session's trace is current again, so
  the next line outside a turn carries the session's `trace_id`, not the turn's.

### Inside a turn

Decided by the head.

CARRY-24 and CARRY-25 hold under the default propagator.

- CARRY-24: A `unit_trace` block given a valid `traceparent` runs in that trace with the sender's span: its
  lines carry that `trace_id`.
- CARRY-25: A `unit_trace` block without a valid `traceparent` starts a new trace with flags `00`.

The sending side puts the value in the message it sends:

```python
from logline import current_traceparent, unit_trace


async def speak(websocket, text):
    with unit_trace(None):
        await websocket.send_json({"text": text, "traceparent": current_traceparent()})
        ...
```

The receiving side runs the turn under the value it received, `None` when the message has none. A host that
needs the failure line on its turn logs it inside the block:

```python
import logging

from logline import unit_trace

logger = logging.getLogger(__name__)


async def listen(websocket, handle_turn):
    async for message in websocket.iter_json():
        with unit_trace(message.get("traceparent")):
            try:
                await handle_turn(message)
            except Exception:
                logger.exception("turn.failed")
                raise
```

Known gap: `tracestate` is not carried in a message.

## Starting uvicorn

Decided by the head.

- **Host duty:** give `uvicorn.run` or `uvicorn.Config` `log_config=None` and no `log_level`, after
  [`configure`](#the-hosts-duties); under the uvicorn command line, call `configure` where the app module is
  imported or in the app factory.

`logline.check` judges the two options in the host's source
([JUDGE-8 to JUDGE-10](logging-standard.md#the-checks-rules)). SERVER-2 to SERVER-5 are about a server started
this way.

- SERVER-1: Once `configure` ran, uvicorn writes no access line, whether its config is built before or after,
  with `log_config=None` or uvicorn's default: the request line replaces it.
- SERVER-2: Every `uvicorn.error` line is an event of this table, with its row's level, `reason` and other
  field.

  | Event | Level | When | `reason` | Other field |
  | --- | --- | --- | --- | --- |
  | `server_bind.failed` | error | the server cannot bind its address | `port_taken` (address in use) or `os_error` | `error_type`: the `OSError` class |
  | `http_request.refused` | warning | uvicorn refuses a request or an upgrade | `invalid_request` (not valid HTTP or HTTP/2), `unsupported_upgrade`, `websocket_library_missing` (any upgrade while uvicorn has no WebSocket protocol, which also writes `unsupported_upgrade`) or `concurrency_limit` (answered 503) | none |
  | `asgi_app.contract_broken` | error | the app returns without a whole response, or returns a value | `response_not_started`, `response_not_completed` or `value_returned` (the value is left out) | none |
  | `websocket_frame.refused` | error | under `websockets-sansio`, a client's text frame is not UTF-8 | `invalid_utf8` | none |
  | `app_lifespan.unsupported` | info | under `lifespan="auto"`, an exception leaves the app's `lifespan` scope and it answered no `failed`, after a completed startup too | none | none |
  | `asgi_app.failed` | error | the app raises in an HTTP request or a WebSocket, with the traceback in `exception` | none | `error_type`: the exception class |
  | `websocket_upgrade.refused` | info | websockets refuses an upgrade outside a session the middleware owns: a malformed one, a denial or a close before accept of an app without the middleware, or one under `ws="websockets"` | none | `status`: the HTTP status |
  | `server_process.started`, `server_process.finished` | info | the server process starts; `finished` follows only a normal stop, not `server_bind.failed` or a failed app startup (`app_startup.failed` behind the middleware) | none | none |
  | `server_process.limit_reached` | info | the server hit its request limit and stops | none | none |
  | `server_listen.started` | info | the server listens on the address, Unix socket or descriptor its config names | none | none |
  | `server_shutdown.started` | info | the server begins to stop | none | none |
  | `server_shutdown.waiting` | info | the stop waits for work left | `connections` (an open connection) or `background_tasks` (a running task, such as of a client that left) | none |
  | `server_shutdown.timed_out` | error | the graceful timeout ended and the server cancels the tasks left | none | `task_count`: the tasks cancelled |
  | `uvicorn.unknown_record` | the record's | a record whose template logline does not know | none | none |

- SERVER-3: A line made of a uvicorn or websockets record holds the base keys and its row's fields, with no
  message text, process id, host, port or path; only `asgi_app.failed` carries a traceback.
- SERVER-4: `LOG_LEVEL` drops the `uvicorn.error` lines below its level: at `warning` no `info` line is written.
- SERVER-5: Behind the middleware, under `websockets-sansio` or `wsproto`, an upgrade that reaches the app
  writes no `websocket_upgrade.refused` line: its [session line](#the-websocket-session-line) says how it ended.

The event names and their `reason`, `status`, `task_count` and `error_type` values are public: renaming one is a
breaking change. `configure` drops websockets' `connection open` and `connection closed` and uvicorn's lines on
an unanswered upgrade and on the lifespan's phases: the session line, a refusal line and
[the app's lines](#the-apps-startup-and-shutdown-lines) say what they said, and a connection that never became a
WebSocket has nothing to report. A template a newer uvicorn adds is `uvicorn.unknown_record` until a release
names it.

Known gaps:

- Under `ws="websockets"`, websockets writes its refusal from another task, so a denial or a close before
  accept writes `websocket_upgrade.refused` beside its session line.
- Under `ws="wsproto"`, a malformed upgrade, and a denial or close before accept by an app without the
  middleware, write no line.

## The app's startup and shutdown lines

Decided by the head.

`RequestLineMiddleware` writes these lines from the messages of the ASGI `lifespan` scope, so no server decides
them. Their names are public: renaming one is a breaking change.

- SERVER-6: Behind the middleware, each phase the app completes or fails writes one line on `logline.lifespan`,
  as the table says, unless `LOG_LEVEL` drops it (SERVER-11).

  | Event | Level | When | Other field |
  | --- | --- | --- | --- |
  | `app_startup.completed`, `app_shutdown.completed` | info | the app answered the phase with `complete` | none |
  | `app_startup.failed`, `app_shutdown.failed` | error | the app answered the phase with `failed`, or an `Exception` left it after it received the phase's message and before it answered; the traceback is in `exception`, except as SERVER-7 says | `error_type`: the exception class |

- SERVER-7: A `failed` answer the app sends while it handles no exception writes its line without `error_type`
  and `exception`.
- SERVER-8: The middleware forwards a `failed` answer without its `message`, so the server cannot log that
  text.
- SERVER-9: An app that raises before it received `lifespan.startup` writes no line on `logline.lifespan`: ASGI
  reads that as lifespan unsupported.
- SERVER-10: Under uvicorn, an app without the middleware gets no `app_*` line: `configure` drops uvicorn's own
  startup and shutdown lines.
- SERVER-11: `LOG_LEVEL` drops the `logline.lifespan` lines below its level: at `warning` no `completed` line is
  written.

Starlette and FastAPI send `failed` while they handle the exception, so their lines carry the traceback.

## Settings

Decided by the head.

- CONFIGURE-1: `LOG_LEVEL` sets the root level: `debug`, `info`, `warning`, `error` or `critical`, in any letter
  case; unset, it is `info`.
- CONFIGURE-2: Any other `LOG_LEVEL`, an empty one included, makes `configure` raise `ValueError` before it
  changes the process's logging.
- CONFIGURE-3: `configure` replaces the root logger's handlers with one that writes to `sys.stdout`.

`SERVICE_VERSION` is the [record](logging-standard.md#the-record)'s `version`; `OTEL_PROPAGATORS` is under
[The global propagator](#the-global-propagator).

### The host's duties

- **Host duty:** call `configure` as the first call of the process.
- **Host duty:** set up no logging of your own: a later `logging.config.dictConfig` can replace the handler
  `configure` installed and disable loggers, and your own `sys.excepthook` takes the crash line's place.
  `logline.check` reports such a setup ([JUDGE-6](logging-standard.md#the-checks-rules)).

## Never logged

Ruled by the operator.

The operator ruled CONFIGURE-4 and the Host duty below; no other sentence of this section is ruled.

What no line may carry is the logging standard's [content rule](logging-standard.md#never-logged); logline
shows what the app logs.

- CONFIGURE-4: At `LOG_LEVEL=debug`, another library's DEBUG message is written unmasked, unless CONFIGURE-5
  caps its logger or CONFIGURE-6 drops it.
- **Host duty:** keep your logs meaningful and safe: raise with ids, since a secret in an exception's message
  ([RECORD-6](logging-standard.md#the-record)) is your app's defect.

Some libraries write paths, query strings, header values or frames at DEBUG.

### What `configure` caps and drops

Decided by the head.

- CONFIGURE-5: `configure` caps each logger tree of this table at its level; the cap only raises the floor, so
  a stricter `LOG_LEVEL` silences that tree too.

  | Logger tree | Level | What it would write |
  | --- | --- | --- |
  | `httpx`, `httpx2`, `httpcore`, `httpcore2` | WARNING | at INFO, the full URL with its query; the callee's request line with the same `trace_id` covers the call |
  | `mcp` | WARNING | the session id, which works like a bearer token (`mcp.client.streamable_http`); the whole tree, so a new INFO line cannot leak |
  | `botocore` | WARNING | at INFO, the absolute path of the credentials file (`botocore.credentials`) |
  | `urllib3` | ERROR | a request's path with its query and an origin's header text at WARNING, both URLs of a redirect at INFO; it writes nothing at ERROR, so a retry that then succeeds leaves no line, and a failed request still raises in the app |
  | `sqlalchemy.dialects.postgresql` | WARNING | the text of a server notice |
  | `piper`, `piper_tts` | ERROR | spoken text and phonemes, at DEBUG and WARNING; `piper_tts` names its loggers since Piper 1.9.0 |
  | `opentelemetry.trace.span` | ERROR | at WARNING, a malformed member of an incoming `tracestate` header |

- CONFIGURE-6: On `uvicorn.error`, `configure` drops uvicorn's `"WebSocket %s"` lines, which carry the raw path
  with its query, and every record below INFO, where websockets writes paths, headers and frames.

## Crashes and warnings

Ruled by the operator.

The operator ruled, in CRASH-1, the rows `object_cleanup.failed`, `asyncio_task.failed`,
`asyncio_callback.failed` and `asyncio.unknown_record`; in CRASH-2, what it says of their `.failed` lines; and
that renaming one of these four events is a breaking change. No other sentence of this section is ruled.

- CRASH-1: Once `configure` ran, each failure of this table writes its row's line on stdout and no text on
  stderr, unless `LOG_LEVEL` is above its level; the `asyncio` rows hold for asyncio's own loop and yield to
  CRASH-6.

  | Event | Logger | Level | When | `error_type` |
  | --- | --- | --- | --- | --- |
  | `process.crashed` | `logline.crash` | critical | the process ends on an uncaught exception other than `SystemExit`; its exit status stays Python's | the exception class |
  | `thread.crashed` | `logline.crash` | critical | a `threading.Thread` ends on an uncaught exception other than `SystemExit` | the exception class |
  | `python_warning.raised` | `py.warnings` | warning | Python shows a warning that names no stream; its message text and source location are written nowhere | the warning category |
  | `object_cleanup.failed` | `logline.crash` | error | Python cannot raise an exception, such as one in `__del__`, a weakref callback or a `weakref.finalize` run as its object is collected | the exception class |
  | `asyncio_task.failed` | `asyncio` | error | a task or future whose exception nobody retrieved, a task that raised during `asyncio.run()` shutdown, a shielded future's exception, a task group's task that errored out after its parent completed, or an `asyncio.start_server` `client_connected_cb` that raised | the exception class |
  | `asyncio_callback.failed` | `asyncio` | error | any other asyncio record from INFO up that carries an exception, such as one in a callback, a fatal transport error or a host's exception handler that raised | the exception class |
  | `asyncio.unknown_record` | `asyncio` | the record's own | an asyncio record from INFO up that carries no exception, such as a task destroyed while pending; no text and no traceback | none |

- CRASH-2: Each `.crashed` and `.failed` line of CRASH-1 carries the traceback in `exception` and the class in
  `error_type`, and no message, object repr or path outside the traceback.

These event names and their `error_type` values are public: renaming one is a breaking change.

### Traces, records below INFO, a host's handler and known gaps

Decided by the head.

- CRASH-3: An `asyncio` line carries the `trace_id` of the failed task or callback, where asyncio hands logline
  its context.
- CRASH-4: A plain future, a `client_connected_cb`, a record asyncio writes outside its exception handler and
  an `object_cleanup.failed` line have `trace_id` `null`, never the current trace.
- CRASH-5: An `asyncio` record below INFO passes as asyncio writes it.
- CRASH-6: A host's `loop.set_exception_handler` wins: logline writes no line for what it takes, and a handler
  that calls `loop.default_exception_handler` gets the coded line.

Known gaps:

- Two cleanups at interpreter exit are not named: a `weakref.finalize` that raises then writes `process.crashed`,
  though the process ends normally, and an exception raised after logline's exit handler ran, such as in a
  module global's `__del__`, stays Python's text on stderr, because a Python-level hook is told of none there.
  - **Host duty:** close what holds a resource before the process ends.
- A crash in a `multiprocessing` child is printed by Python's own bootstrap, not through `sys.excepthook`,
  even when the child called `configure`.
  - **Host duty:** a `multiprocessing` child catches and logs its own failure.
- A crash before `configure` runs stays Python's text; the first of
  [The host's duties](#the-hosts-duties) owns it.
- Under an event loop that is not asyncio's own, such as uvloop, asyncio's handler is bypassed: a failure that
  carries an exception is `asyncio_callback.failed`, one without is `asyncio.unknown_record`, both with
  `trace_id` `null`. A host that adopts uvloop pulls the work to name its failures and carry their trace.
- An end the process cannot see (an OOM kill, SIGKILL) writes no line. The platform owns it: today the pod's
  last termination reason shows it, and one kill raises no alert.
