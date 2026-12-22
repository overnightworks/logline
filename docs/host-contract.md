# Host contract

For the developer who wires a process: what logline writes for a request and a WebSocket session, and what a
host must do for it. What a line must look like, and what a field means, is the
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
  `RequestLine` the block, before the line is written, else `failed` when an `Exception` does so or from status
  500, else `ok`, 4xx included.
- REQUEST-7: `status` is the status the middleware saw sent, or a `RequestLine` host set, before the line is
  written, else 500.
- REQUEST-8: The middleware writes the line with the last body chunk, else when the app ends: later work is not
  in `duration_ms`, and a later exception changes neither `outcome` nor `status`.
- REQUEST-9: `sub` is `null` until the host calls `set_sub` with the request's scope.
- **Host duty:** select these lines by `logline.REQUEST_EVENT` and `logline.WEBSOCKET_EVENT`, never by the
  literal event name.

Under uvicorn an exception stands on `asgi_app.failed`, not on the request line
([Errors](logging-standard.md#errors)). Under the middleware a cancellation still reaches the server, which
answers 500 before the response starts; once it has started, the line keeps the sent status, such as 200,
beside `cancelled`, so read the two together.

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

A turn on the socket has [its own trace](../README.md#a-turn-on-a-websocket).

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
  the context its [work item](../README.md#outgoing-calls) ran in, so neither is affected.
- `handle_error` is reached by an `Exception` only. Another `BaseException` ends the handler thread, and
  `configure`'s hook writes `thread.crashed` beside the `cancelled` request line, without a `trace_id`: time
  joins them only approximately. `SystemExit` writes no `thread.crashed`.
