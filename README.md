# logline

The fleet's shared Python logger. Every app and service that calls it writes the same JSON record to
stdout, one request line per HTTP request, and carries W3C trace context across calls. It builds on
[structlog](https://www.structlog.org/) and [opentelemetry-api](https://opentelemetry.io/docs/languages/python/);
it imports no web framework. The reader is the developer who wires a host in: what a request's and a
WebSocket session's lines carry, which server, startup, shutdown and crash lines are written, which trace the
process carries, what `configure` reads and caps and what a host does for them is the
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

## Testing a host

`logline.testing` provides helpers for a host's in-process tests and imports no test framework:

- `captured(service, *, level=None)` runs a block configured for `service` and yields a thread-safe `LogStream` bound directly to logline's root handler (leaving `sys.stdout` untouched, so capture works cleanly inside fixtures and nested blocks, and lines written from any thread inside the block are captured). Pass `level` (a logging integer or level name such as `"debug"`) to override `LOG_LEVEL` for the block. On exit it restores everything `configured` restores. One `configured` or `captured` block is open at a time per process, apart from nested ones: overlapping blocks in two threads restore the logging out of order.
- `LogStream` holds captured NDJSON output (and can also wrap existing text, e.g. `LogStream(result.stdout)`) with `.text()`, `.all(*, logger_prefix="")` (only the lines whose `logger` starts with the prefix), `.events(event, *further_events, logger=None)` (the lines of any of the named events, in the order written; `logger` restricts all of them), `.of_logger(logger)`, `.request_lines()`, `.wait_for(event, *, logger=None, count=1, timeout=5.0)`, `await .await_for(...)`, and `.assert_no_secret(secret, *, logger_prefix="")`. A `LogStream` is also a text sink, with `.write(text, /)` and `.flush()`: a host whose entry point calls `configure` itself captures that call's lines with `with configured("notes"), contextlib.redirect_stdout(logs): configure_logging()`, where `logs = LogStream()` and `configured` restores the logging afterwards. Check a secret through `assert_no_secret`, never `secret in logs.text()`: a line writes a non-ASCII character, a double quote, a backslash or a control character as a JSON escape, so the text does not contain such a secret, while `assert_no_secret` matches it as the line escapes it.
- `parse_lines(text, *, strict=True)` parses NDJSON into `list[LogLine]` (`type LogLine = dict[str, object]`), skipping blank lines and raising `ValueError` on malformed or non-object lines; pass `strict=False` to ignore non-`{` lines in mixed subprocess output. `LogStream(text, strict=False)` takes the same keyword for all its queries, so `LogStream(result.stdout, strict=False).events("app.started")` selects events from mixed output.
- `configured(service)` calls `configure(service)` writing to `sys.stdout`, and on exit restores the process's logging as it was before: the handlers, filters, level and propagation of the root logger and of the uvicorn, `asyncio`, HTTP client, `logline.request` and capped library loggers ([What `configure` caps and drops](docs/host-contract.md#what-configure-caps-and-drops)), structlog's configuration and the stdlib logger class its factory installs, the process's and the threads' exception hooks, the unraisable-exception hook and the warning display, OpenTelemetry's global propagator, whether outgoing requests and thread pool work items carry the trace and whether asyncio's failures are coded. Inside the block a covered client's request, and a work item of a thread pool, carries the current trace ([Outgoing calls](docs/host-contract.md#outgoing-calls)), so a test that asserts a request's exact headers sees it. After the block requests and work items carry the trace only if they did before it; the carriers stay on the HTTP clients' methods and on `ThreadPoolExecutor.submit`, which `configured` never reassigns, so a wrapper the host or a library put on one survives.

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
