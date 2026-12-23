# logline

The fleet's shared Python logger. Every app and service that calls it writes the same JSON record to
stdout, one request line per HTTP request, and carries W3C trace context across calls. It builds on
[structlog](https://www.structlog.org/) and [opentelemetry-api](https://opentelemetry.io/docs/languages/python/);
it imports no web framework. The reader is the developer who wires a host in: what a request's and a
WebSocket session's lines carry, which trace the process carries and what a host does for them is the
[host contract](docs/host-contract.md), and what a line must look like is the
[logging standard](docs/logging-standard.md).

Distribution `overnightworks-logline`, import package `logline`.

## Install

`overnightworks-logline` is not on PyPI. A host pins a tag by git. Put the tag in place of `vX.Y.Z`:

```toml
dependencies = [
    "overnightworks-logline @ git+https://github.com/overnightworks/logline@vX.Y.Z",
]
```

A host installed without a lock pins the tag's full commit instead, with the tag in a comment; the standard
"Depending on a fleet package" in overnightworks/quality `docs/release.md` says which hosts and why.

A host's Dependabot entry for uv ignores `overnightworks-*`, because Dependabot looks the name up on PyPI.
Tags are never moved; a broken release gets the next patch tag.

A library on a hop declares `overnightworks-logline` as a version range by name and puts its git URL only in
its dev group; the host pins the git tag, so one logline runs in the process and a tag outside the range is
refused. A library that pins a tag by git URL forces every host to pin the same tag. quality's fleet package
standard owns the rule and its check.

The range is `>=1.0,<2`; [Versioning](#versioning) says what a change to logline means for it.

```toml
# the library
dependencies = ["overnightworks-logline>=1.0,<2"]

[dependency-groups]
dev = ["overnightworks-logline"]

[tool.uv.sources]
overnightworks-logline = { git = "https://github.com/overnightworks/logline", tag = "vX.Y.Z", group = "dev" }
```

The host's `dependencies` stay as above.

## Quick start

```python
import httpx
import uvicorn
from fastapi import FastAPI, Request

from logline import RequestLineMiddleware, configure, set_sub

configure("notes")

app = FastAPI()
app.add_middleware(RequestLineMiddleware)


@app.get("/notes/{note_id}")
async def read_note(note_id: int, request: Request) -> dict[str, object]:
    set_sub(request.scope, "the-persons-sub")
    async with httpx.AsyncClient() as client:
        await client.get(f"http://tags.internal/notes/{note_id}")  # carries the request's trace
    return {"id": note_id}


if __name__ == "__main__":
    uvicorn.run(app, log_config=None)
```

- `configure(service)` runs once at the entry point, before the first line is written. It also makes every
  outgoing HTTP request, and every work item a `ThreadPoolExecutor` runs, carry the current trace, with no
  call-site code ([Outgoing calls](docs/host-contract.md#outgoing-calls)).
- `app.add_middleware(RequestLineMiddleware)` goes after the app's other middleware, so they run inside the
  request's trace.
- `set_sub(scope, sub)` and `set_client_ip(scope, ip)` take the ASGI scope. Call them from an async or a sync
  endpoint, from a dependency, or from below a `BaseHTTPMiddleware`. Outside a request or a WebSocket session they do nothing.
  They may run at any point before the response ends, so a sign-in callback that establishes the person calls
  `set_sub` itself.
- `set_route(scope, template)` names the route of an answer the framework leaves without one; see
  [the route of a mount or a plain route](docs/host-contract.md#the-route-of-a-mount-or-a-plain-route).

## Outgoing calls

Which trace an outgoing call and a thread pool's work carry is the
[host contract](docs/host-contract.md#outgoing-calls).

## Settings

| Variable | Effect |
|---|---|
| `LOG_LEVEL` | the root level: `debug`, `info`, `warning`, `error` or `critical`, case-insensitive; `info` when unset. Anything else, an empty value included, makes `configure` raise `ValueError` |
| `SERVICE_VERSION` | the `version` of every line; unset or empty makes it `null` |
| `OTEL_PROPAGATORS` | read by OpenTelemetry; unset or empty lets `configure` set the global propagator to W3C trace context, anything else leaves it as OpenTelemetry built it; `none` also stops the trace headers on outgoing requests ([Trace context](docs/host-contract.md#trace-context)) |

## The host's duties

logline shows what the app logs; the app keeps its logs meaningful and safe:

- An exception message is logged as written. A secret in a message, or in a field the app logs, is the app's
  defect: it raises and logs ids, never tokens or contents.
- No `logging.config.dictConfig` after `configure`: it replaces the handlers `configure` installed.
- uvicorn runs with `log_config=None` (see below).
- `configure` is the first call of the process; a crash before it stays Python's text on stderr.
- A host's own `loop.set_exception_handler` wins over logline's coding. A host handler that falls back to
  `loop.default_exception_handler` gets the coded line.
- Close what holds a resource before the process ends: an exception raised in a cleanup while the interpreter
  shuts down stays Python's text on stderr ([Crashes and warnings](#crashes-and-warnings)).
- A `multiprocessing` child catches and logs its own failure.

`logline.check` judges some of them in a host's source
([What a machine checks](docs/logging-standard.md#what-a-machine-checks)).

## Starting uvicorn

Call `configure` first, then give uvicorn `log_config=None` and no `log_level`: `uvicorn.run(app, log_config=None)`
or `uvicorn.Config(app, log_config=None)`. Under the uvicorn command line, call `configure` where the app
module is imported or in the app factory. `configure` routes uvicorn's loggers to the JSON handler and keeps
uvicorn's access log silent in every start mode, because the request line replaces it.

`configure` also rewrites every record on `uvicorn.error`, and the refusal line websockets writes there for an
upgrade that never reaches the app, into a literal event. Each keeps its level and carries no message text, process id, host, port or path. These events
and their `reason`, `status`, `task_count` and `error_type` values are public: renaming one is a breaking change.

| Event | Level | When | `reason` | Other field |
| --- | --- | --- | --- | --- |
| `server_bind.failed` | error | the server cannot bind its address | `port_taken` (address in use) or `os_error` | `error_type`: the `OSError` class |
| `http_request.refused` | warning | uvicorn refuses a request | `invalid_request` (not valid HTTP or HTTP/2), `unsupported_upgrade`, `websocket_library_missing` (an upgrade, and no WebSocket library is installed) or `concurrency_limit` (answered 503) | none |
| `asgi_app.contract_broken` | error | the app breaks the ASGI contract uvicorn checks | `response_not_started`, `response_not_completed` or `value_returned` (the app returned a value, which is left out) | none |
| `websocket_frame.refused` | error | a client's text frame is not UTF-8 | `invalid_utf8` | none |
| `app_lifespan.unsupported` | info | the app does not answer the lifespan scope | none | none |
| `asgi_app.failed` | error | the app raises in an HTTP request or a WebSocket, with the traceback in `exception` | none | `error_type`: the exception class |
| `websocket_upgrade.refused` | info | websockets answers a malformed WebSocket upgrade before any app task exists | none | `status`: the HTTP status |
| `server_process.started`, `server_process.finished` | info | the server process starts and ends | none | none |
| `server_process.limit_reached` | info | the server hit its request limit and stops | none | none |
| `server_listen.started` | info | the server listens, whatever the address form | none | none |
| `server_shutdown.started` | info | the server begins to stop | none | none |
| `server_shutdown.waiting` | info | the stop waits for work left | `connections` (an open connection) or `background_tasks` (a request the client left) | none |
| `server_shutdown.timed_out` | error | the graceful timeout ended and the server cancels the tasks left | none | `task_count`: the tasks cancelled |
| `uvicorn.unknown_record` | the record's level | a record on `uvicorn.error` whose template logline does not know | none | none |

An upgrade that reaches the app is never a `websocket_upgrade.refused` line: a denial response, a close before accept
and an app that returned without answering are `websocket.ended` lines (see
[The WebSocket session line](docs/host-contract.md#the-websocket-session-line)), under uvicorn's default WebSocket protocol and under
`ws="wsproto"`, which writes no refusal record of its own. `configure` drops websockets' `connection open`, its `connection closed` (the session line or the refusal says the same, and a
connection that never became a WebSocket has no record to keep),
uvicorn's `ASGI callable returned without completing handshake.` and `... without sending handshake.`, and the
refusal websockets writes in the task of the app, because the session line says the same. uvicorn's older
`ws="websockets"` implementation writes that refusal from another task, so it still writes
`websocket_upgrade.refused` beside the session line for a denial. uvicorn's "Waiting for application startup" and
"Waiting for application shutdown" lines are dropped, because the next line says the same.

A record of a template logline does not know, such as one a newer uvicorn adds, is the line
`uvicorn.unknown_record` at its level, with no text and no traceback: a later release names it. The line the app's
exception writes keeps its traceback in `exception`; no other `uvicorn.error` line carries one.

### The app's startup and shutdown lines

`RequestLineMiddleware` writes these lines from the ASGI `lifespan` scope, on the logger `logline.lifespan`, so they
read the same under any ASGI server. They are public: renaming one is a breaking change.

| Event | Level | When | Other field |
| --- | --- | --- | --- |
| `app_startup.completed`, `app_shutdown.completed` | info | the app answered the phase with `complete` | none |
| `app_startup.failed`, `app_shutdown.failed` | error | the app answered the phase with `failed`, or raised after it received the phase's message, with the traceback in `exception` | `error_type`: the exception class |

A `failed` answer carries the traceback of the exception being handled when the app sends it, as Starlette and FastAPI
do; an app that sends `failed` outside an exception gets the line without `error_type` and `exception`. The
middleware forwards the answer without its free-text `message`, so the server writes none. This changes what the
server receives: hypercorn shows no message in its own error. An exception raised before the app received
`lifespan.startup` is the ASGI spec's "lifespan unsupported" and writes no line.

The completed lines follow `LOG_LEVEL`, as uvicorn's did: at `warning` or above they are not written. The failed
lines are at error.

A host without the middleware, or an app that has no lifespan, gets no `app_*` lines. Behind uvicorn the middleware
owns them: `configure` drops uvicorn's own startup and shutdown lines, so a host that does not wrap its app loses
them.

## Never logged

What no line may carry is the logging standard's
[content rule](docs/logging-standard.md#never-logged). At `LOG_LEVEL=debug`, DEBUG records of other
libraries pass as those libraries write them, and some of those write paths, query strings, header values or
frames; logline neither masks nor caps them. `configure` also does the following at every `LOG_LEVEL`; a cap only
raises the floor, so a stricter `LOG_LEVEL` silences the capped logger too:

- renders exceptions as text, never as a dict with local variables;
- sets `sys.excepthook`, `threading.excepthook`, `warnings.showwarning` and `sys.unraisablehook`, so that the process's
  death, a thread's death, a Python warning and an exception raised in an object's cleanup are one line each on stdout
  (`process.crashed` and `thread.crashed` on `logline.crash`, `python_warning.raised` on `py.warnings`,
  `object_cleanup.failed` on `logline.crash`), where Python would print plain text on stderr;
- wraps asyncio's default exception handler and filters the logger `asyncio`, so that a failure asyncio reports is a
  coded line and no text of asyncio's, which carries the exception's message, an object's repr and source paths;
  `logline.testing.configured` restores the four hooks and the asyncio handling;
- sets the `httpx`, `httpx2`, `httpcore` and `httpcore2` loggers to WARNING, because their INFO lines carry the full URL
  with its query; the callee's request line with the same `trace_id` covers the call;
- sets the `mcp` tree to WARNING, because `mcp.client.streamable_http` logs the session id, which works like a bearer
  token, and a new INFO line must not leak;
- sets the `botocore` tree to WARNING, because `botocore.credentials` logs the absolute path of the credentials file at INFO;
- sets the `urllib3` tree to ERROR, because it writes a request's path with its query, and an origin's header text, at
  WARNING and both URLs of a redirect at INFO; it writes nothing at ERROR, so a retry that then succeeds leaves no line,
  and a request that fails still raises in the app;
- sets `sqlalchemy.dialects.postgresql` to WARNING, because it logs the text of a server notice;
- sets `piper` and `piper_tts` (the name of its loggers since Piper 1.9.0) to ERROR, because it writes spoken text and phonemes at DEBUG and WARNING;
- sets `opentelemetry.trace.span` to ERROR, because it logs a malformed member of an incoming `tracestate` header at WARNING;
- drops uvicorn's WebSocket connection lines, which carry the raw path with its query;
- drops records below INFO on `uvicorn.error`, because websockets writes the request path, every
  header and every frame there at DEBUG.

## Fleet standard: logging through logline

logline owns the fleet standard for where every covered server, app and library logs, how, and what a line
says: [docs/logging-standard.md](docs/logging-standard.md). What `logline.check` judges in a host's source, and
what it does not see, is its [What a machine checks](docs/logging-standard.md#what-a-machine-checks).

## Crashes and warnings

`configure` replaces Python's plain-text stderr output of four failures, and asyncio's free-text records, with one
coded line each on stdout, so a host installs no hook of its own. These events and their `error_type` values are public: renaming one is a breaking change.
A dying process exits with status 1 as before. Every `.failed` line carries the traceback in `exception` and the
exception class in `error_type`, and none carries a message text, an object's repr or a path outside the traceback.

| Event | Logger | Level | When | `error_type` |
| --- | --- | --- | --- | --- |
| `process.crashed` | `logline.crash` | critical | the process ends on an uncaught exception, with the traceback in `exception` | the exception class |
| `thread.crashed` | `logline.crash` | critical | a thread ends on an uncaught exception other than `SystemExit`, with the traceback in `exception` | the exception class |
| `python_warning.raised` | `py.warnings` | warning | Python issues a warning; its message text is written nowhere | the warning category |
| `object_cleanup.failed` | `logline.crash` | error | an exception is raised in `__del__`, a weakref callback or a finalizer, where nothing can catch it; no message and no repr of the object | the exception class |
| `asyncio_task.failed` | `asyncio` | error | a task or future whose exception nobody retrieved, a task that raised during `asyncio.run()` shutdown, a shielded future's exception, a task group's task that errored out after its parent completed, or an `asyncio.start_server` `client_connected_cb` that raised | the exception class |
| `asyncio_callback.failed` | `asyncio` | error | any other asyncio record that carries an exception, such as an exception in a callback, a fatal transport error or an exception in the default exception handler | the exception class |
| `asyncio.unknown_record` | `asyncio` | the record's own | every asyncio record from INFO up that carries no exception, such as a task destroyed while pending; no text and no traceback | none |

asyncio's records below INFO pass as asyncio writes them. Each failure is its own line; repeats are not folded.

The `asyncio` lines carry the `trace_id` of the task or callback that failed, where asyncio hands logline its
context: a task started inside a request, whose exception nobody retrieves, writes its line with that
request's `trace_id`, also when it is collected while another request runs. A plain future, a failure that names no
task (a `client_connected_cb`), a record asyncio writes outside its exception handler and an `object_cleanup.failed`
line carry `trace_id` `null`, never the trace that happens to be current.

Named gaps, each with its owner:

- An exception raised in a cleanup after logline's exit handler ran, such as a module global's `__del__` at
  interpreter shutdown, stays Python's text on stderr: a Python-level hook is told of none there, and it would hide
  the failure. The host closes what holds a resource before the process ends.
- A crash in a `multiprocessing` child is printed by Python's own bootstrap, not through `sys.excepthook`, even
  when the child called `configure`. The host catches and logs the child's failure.
- A crash before `configure` runs stays Python's text; the host calls `configure` first.
- Under an event loop that is not asyncio's own, such as uvloop, asyncio's handler is bypassed: every failure is an
  `asyncio_callback.failed` line with `trace_id` `null`, named by the filter alone. A host that adopts uvloop
  pulls the work to name its failures and carry their trace.
- An end the process cannot see (an OOM kill, SIGKILL) writes no line. The platform owns it: today the pod's last
  termination reason shows it, and one kill raises no alert.

## Testing a host

`logline.testing` provides helpers for a host's in-process tests and imports no test framework:

- `captured(service, *, level=None)` runs a block configured for `service` and yields a thread-safe `LogStream` bound directly to logline's root handler (leaving `sys.stdout` untouched, so capture works cleanly inside fixtures and nested blocks, and lines written from any thread inside the block are captured). Pass `level` (a logging integer or level name such as `"debug"`) to override `LOG_LEVEL` for the block. On exit it restores everything `configured` restores. One `configured` or `captured` block is open at a time per process, apart from nested ones: overlapping blocks in two threads restore the logging out of order.
- `LogStream` holds captured NDJSON output (and can also wrap existing text, e.g. `LogStream(result.stdout)`) with `.text()`, `.all(*, logger_prefix="")` (only the lines whose `logger` starts with the prefix), `.events(event, *further_events, logger=None)` (the lines of any of the named events, in the order written; `logger` restricts all of them), `.of_logger(logger)`, `.request_lines()`, `.wait_for(event, *, logger=None, count=1, timeout=5.0)`, `await .await_for(...)`, and `.assert_no_secret(secret, *, logger_prefix="")`. A `LogStream` is also a text sink, with `.write(text, /)` and `.flush()`: a host whose entry point calls `configure` itself captures that call's lines with `with configured("notes"), contextlib.redirect_stdout(logs): configure_logging()`, where `logs = LogStream()` and `configured` restores the logging afterwards. Check a secret through `assert_no_secret`, never `secret in logs.text()`: a line writes a non-ASCII character, a double quote, a backslash or a control character as a JSON escape, so the text does not contain such a secret, while `assert_no_secret` matches it as the line escapes it.
- `parse_lines(text, *, strict=True)` parses NDJSON into `list[LogLine]` (`type LogLine = dict[str, object]`), skipping blank lines and raising `ValueError` on malformed or non-object lines; pass `strict=False` to ignore non-`{` lines in mixed subprocess output. `LogStream(text, strict=False)` takes the same keyword for all its queries, so `LogStream(result.stdout, strict=False).events("app.started")` selects events from mixed output.
- `configured(service)` calls `configure(service)` writing to `sys.stdout`, and on exit restores the process's logging as it was before: the handlers, filters, level and propagation of the root logger and of the uvicorn, `asyncio`, HTTP client, `logline.request` and capped library loggers (the list under [Never logged](#never-logged)), structlog's configuration and the stdlib logger class its factory installs, the process's and the threads' exception hooks, the unraisable-exception hook and the warning display, OpenTelemetry's global propagator, whether outgoing requests and thread pool work items carry the trace and whether asyncio's failures are coded. Inside the block a covered client's request, and a work item of a thread pool, carries the current trace ([Outgoing calls](docs/host-contract.md#outgoing-calls)), so a test that asserts a request's exact headers sees it. After the block requests and work items carry the trace only if they did before it; the carriers stay on the HTTP clients' methods and on `ThreadPoolExecutor.submit`, which `configured` never reassigns, so a wrapper the host or a library put on one survives.

```python
from fastapi import FastAPI
from fastapi.testclient import TestClient

from logline import RequestLineMiddleware
from logline.testing import captured


def test_the_app_logs_its_request():
    app = FastAPI()
    app.add_middleware(RequestLineMiddleware)

    @app.get("/notes/{note_id}")
    def read_note(note_id: str):
        return {"id": note_id}

    with captured("notes") as logs:
        TestClient(app).get("/notes/7")

    (request,) = logs.request_lines()
    assert request["route"] == "/notes/{note_id}"
```

## Versioning

The version follows [semantic versioning](https://semver.org/). From 1.0 the public names are stable within a major:
only renaming or removing one, or changing its signature, is a major, and a patch release never breaks one. The one
semver exception: a change to the record, to an event name, to the headers `configure` puts on outgoing requests,
to the trace it gives a thread pool's work or to `configure`'s policy touches hosts only, so it is a
minor release with a **Breaking** note in the [release pages](https://github.com/overnightworks/logline/releases),
because hosts pin a tag and take it deliberately. The public modules are `logline`, `logline.check`, `logline.testing` and `logline.trace`; a public name is one that a
public module's `__all__` lists, and everything else may change in any release. Renaming a `Rule` code of
`logline.check` is a breaking change.

`src/logline/standard.json`, with its path, keys and entries, is public too, since readers outside the package read it at
a pinned tag. Adding a key, an entry, an attribute or a class is a minor release. Removing, renaming or moving one, or
changing what one means, is a minor release with a **Breaking** note, as a change to the record is.

## Development

[AGENTS.md](AGENTS.md) holds the repository's commands and rules. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
says which module owns what; [docs/VISION.md](docs/VISION.md) says what logline is for.

## Licence

MIT, see [LICENSE](LICENSE).
