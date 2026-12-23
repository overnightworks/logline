# logline

The fleet's shared Python logger. Every app and service that calls it writes the same JSON record to
stdout, one request line per HTTP request, and carries W3C trace context across calls. It builds on
[structlog](https://www.structlog.org/) and [opentelemetry-api](https://opentelemetry.io/docs/languages/python/);
it imports no web framework. This page is for the developer who wires a host in.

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

## Testing a host

`logline.testing` lets a host's tests configure logline for a block, capture its JSON lines and query
them; it imports no test framework. Its docstrings say what each helper does and restores.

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

Check that a secret stays out of the lines with `logs.assert_no_secret(secret)`, never with
`secret in logs.text()`: a line writes some characters as JSON escapes, so the text search misses such a secret.

## Documentation

- [Host contract](docs/host-contract.md): what logline writes and reads in a process, which trace it carries and
  what a host does for it.
- [Logging standard](docs/logging-standard.md): what a line must look like.
- [Architecture overview](docs/ARCHITECTURE.md): which module owns what.
- [Vision](docs/VISION.md): what logline is for.

## Versioning

The version follows [semantic versioning](https://semver.org/). From 1.0 the public names are stable within a major:
only renaming or removing one, or changing its signature, is a major, and a patch release never breaks one. Semver
has two exceptions here, each a minor release with a **Breaking** note in the
[release pages](https://github.com/overnightworks/logline/releases), never a patch, because hosts pin a tag and take
it deliberately. One is a change to the record, to an event name, to the headers `configure` puts on outgoing
requests, to the trace it gives a thread pool's work or to `configure`'s policy, all of which touch hosts only. The
other is removing or renaming a public method or attribute of a public class, or changing its signature. The public
modules are `logline`, `logline.check`, `logline.testing` and `logline.trace`; a public name is one that a public
module's `__all__` lists. What is neither such a name nor a public method or attribute of a public class may change
in any release. Renaming a `Rule` code of `logline.check` is a breaking change.

`src/logline/standard.json`, with its path, keys and entries, is public too, since readers outside the package read it at
a pinned tag. Adding a key, an entry, an attribute or a class is a minor release. Removing, renaming or moving one, or
changing what one means, is a minor release with a **Breaking** note, as a change to the record is.

## Development

[AGENTS.md](AGENTS.md) holds the repository's commands and rules.

## Licence

MIT, see [LICENSE](LICENSE).
