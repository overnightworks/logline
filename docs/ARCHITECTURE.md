# logline architecture

## 1. Context and Scope

logline is a library inside each host process of the fleet. It has no server, storage or network of its own.
It does three things there. It turns each line that reaches the root logger into one JSON object on stdout. It
writes lines of its own for requests, WebSocket sessions, app startup and shutdown, crashes and timed steps.
It carries a W3C trace through the process and into its outgoing calls.

The host calls little: `configure` installs hooks and filters on the process, and `RequestLineMiddleware`
reads the ASGI messages.

What a host can rely on is in the two contracts: the [logging standard](logging-standard.md) says what a line
must look like, and the [host contract](host-contract.md) what logline writes and what a host must do. Host
developers start at the [README](../README.md).

```mermaid
flowchart LR
    caller["Caller"] -- "HTTP or WebSocket,<br/>traceparent" --> host
    subgraph process["Host process"]
        host["Host app, its libraries<br/>and its server"] -- "log calls and<br/>logline's public names" --> logline["logline"]
    end
    logline -- "one JSON object per line" --> stdout[("stdout")]
    stdout --> platform["Platform<br/>collects"]
    host -- "HTTP or WebSocket handshake,<br/>trace headers added by logline" --> callee["Callee service"]
```

*What is outside logline? Sources: the host contract, `configuration` and `outgoing_trace`.*

Callers are not trusted. The platform owns collection and retention.

## 2. Building Block View

Which names are public is in the README's [Versioning](../README.md#versioning). The diagram draws every
import between logline's modules. `logline` in it is the package's `__init__`.

```mermaid
flowchart TD
    subgraph compose["Composition"]
        logline
        testing
        configuration
    end
    subgraph adapter["Adapter"]
        outgoing_trace
    end
    subgraph core["Core"]
        request
        websocket
        lifespan
        step
        uvicorn_records
        asyncio_records
        process_failures
        record
        trace
        standard
        asgi
        check
    end
    logline --> configuration & request & step & trace
    testing --> configuration & request
    configuration --> record & request & uvicorn_records & asyncio_records & process_failures & outgoing_trace
    outgoing_trace --> trace
    request --> asgi & lifespan & websocket & step & trace
    websocket --> asgi & step
    lifespan --> asgi
    step --> trace & standard
    uvicorn_records --> record & websocket
    asyncio_records --> record
    record --> trace & standard
    trace --> standard
    check --> standard
```

*Which module uses which? Source: the import statements of `src/logline`.*

**Composition**

- The package `logline` owns the version and gathers the top-level public names. No behaviour lives there.
- `configuration` owns what `configure` changes in the process and how it is given back. It composes the other
  modules' hooks and filters and holds none of their state.
- `testing` owns how a host's tests run `configure` and query its lines. It imports no test framework and none
  of the modules whose state `configuration` restores.

**Adapter**

- `outgoing_trace` owns how the current trace leaves the process, and how it enters thread pool work, with no
  call-site code. It is the only module that imports an HTTP or WebSocket client, a third-party one only where
  the host installed it.

**Core: what writes or shapes lines**

- `record` owns which fields reach a line and what every line is stamped with. It lets no nested value and no
  denied field through.
- `request` owns the request line, the session line and the record of person, address and route behind them. It
  reads no identity from headers and derives no route from the path; `_note_framework_route` says why.
- `websocket` owns how a WebSocket session ended, read from its ASGI messages. It writes no line; `request`
  does.
- `lifespan` owns the app's startup and shutdown lines. It forwards no message text of a failed answer.
- `step` owns the `outcome` values, the clock behind every `duration_ms`, `StepTimer` and `FailedRuns`.
  `StepTimer` writes through the caller's standard-library logger, never through structlog.
- `uvicorn_records` owns which records on `uvicorn.error` are dropped and what the others are named. It never
  reads a record's formatted text.
- `asyncio_records` owns how asyncio's failures become lines. It does not raise into asyncio.
- `process_failures` owns the lines of a crashed process or thread, a Python warning and a failed object
  cleanup. Outside a traceback, they carry no message, object repr or source location.

**Core: shared rules**

- `trace` owns how a trace and its spans are started, continued, read and handed on. It keeps no copy of them
  outside OpenTelemetry's context.
- `standard` owns how the machine rules of the logging standard are read from `standard.json`. It imports only
  the standard library. `record` writes the base keys as literals, and a test holds a written line's keys equal
  to `base_keys` in the file.
- `check` owns the verdict on one Python source against those rules. It parses the code and never imports or
  runs it, and no runtime module imports it.
- `asgi` holds the ASGI type aliases and decides nothing.

`scripts/generate_standard_tables.py` writes the logging standard's tables from `standard.json`; a static check
fails when they differ. The package reads no shared field from that file: those are for people and for readers
outside it.

## 3. Runtime View

The core flow is one HTTP request behind the middleware.

```mermaid
sequenceDiagram
    participant S as Server
    participant M as RequestLineMiddleware
    participant R as RequestLine
    participant T as trace
    participant A as Host app
    participant O as stdout
    S->>M: http scope
    M->>R: line for this scope, entered
    R->>T: request_trace(headers)
    T-->>R: fresh span in OpenTelemetry's context
    M->>A: scope, its state holds the line's record
    A->>M: set_sub, set_client_ip, set_route (into that record)
    A->>O: any line, trace_id read from the context
    A->>M: last body chunk, or the app ends
    M->>R: end() or the block's exit
    R->>O: request.ended
    R->>T: detach, unless an exception left the block
```

*How does a request get one line and one trace? Source: `request` and `trace`.*

The other flows are variations of it:

- A `StepTimer` block inside the request opens a child span and makes it current, so a nested step and an
  outgoing call name it. The [Spans](logging-standard.md#spans) rules let the lines of one trace rebuild the
  tree.
- A WebSocket session runs the whole `websocket` scope in one trace, and `unit_trace` gives a turn inside it
  [its own](host-contract.md#a-turn-on-a-websocket).
- A host without ASGI [takes the middleware's part itself](host-contract.md#a-host-without-asgi) with
  `RequestLine`.

## 4. Deployment View

There is nothing of logline to deploy or run. A host installs it at a released git tag and calls `configure` at
its entry point; it then runs in the host's process.

## 5. Crosscutting Concepts

**Trust.** The host and the libraries it loads are trusted, and logline writes what they tell it, including who
the person and the client address are. A public caller is not trusted. It can send a `traceparent`, which
chooses the `trace_id` and parent span of its request's lines: that poisons correlation and no data. It also chooses the path
and query, which logline's request line leaves out.

**Content.** What no line may carry is the standard's [content rule](logging-standard.md#never-logged). What
`configure` caps and drops, and what `LOG_LEVEL=debug` lets through, is the host contract's
[Never logged](host-contract.md#never-logged). logline masks nothing; the [vision](VISION.md) says why.

**Proof strategy.** Runtime behaviour is proven through a real FastAPI app behind the middleware under a real
`uvicorn.Server`, and `RequestLine` through a real `ThreadingHTTPServer` in a thread, by reading stdout. Only
the clock and randomness may be faked. These integration tests are marked `integration` and named after the
adapter or composition module or the script they drive. Pure logic has unit tests, named after a core module,
that import no adapter. Branch coverage is 100 % over all tests. CI's `lowest-direct` job runs the tests on the
lowest declared dependency versions.

## 6. Constraints and reasons

- **logline speaks ASGI, and the core imports no adapter.** It imports no web framework or server, so every
  host can take it. The core opens no connection and starts no process, so its logic is proven without them.
  `.importlinter` holds both.
- **The trace lives only in OpenTelemetry's context.** A second context variable could disagree with it. A
  worker thread gets the context the framework copies, or the one `outgoing_trace` attaches around a work item.
  The parent span id sits beside the span in that context.
- **The global propagator is the one owner of the header rule.** `configure` sets it unless
  `OTEL_PROPAGATORS` is set, and `trace` reads it on every call, so logline and a library that injects headers
  itself cannot differ.
- **A line written after its work has moved on carries that work's trace, or none.** A step's line is written
  in the step's context, an asyncio failure in the failed task's or callback's, and a failed object cleanup in
  an empty one. The trace that happens to be current may be another request's.
- **A server record that only repeats a line of the middleware is dropped.** So `lifespan`, `websocket` and
  `uvicorn_records` change together. For a refused upgrade, `websocket` marks the app's task and the filter
  asks it.
- **uvicorn's records are never recognised by their formatted text.** A uvicorn record is known by its
  template. An asyncio failure is known by its context, but its message still decides between
  `asyncio_task.failed` and `asyncio_callback.failed`: an unretrieved or shielded future and a failed
  `client_connected_cb` differ only by the message. Other formatted messages carry hosts, ports, the app's
  text and object reprs.
- **A patch is installed once and stays.** The client, thread pool and asyncio hooks sit behind an on or off
  state. Removing one would also remove a wrapper that a host or library put on top.
- **Each module records the process state it changes.** `configuration` composes those records, so `testing`
  restores a process without knowing what was patched.

## 7. Not chosen

- uvicorn's access log for the request line: it writes the raw path with its query and has no `sub`. It reopens
  if uvicorn offers a structured line without the path.
- A middleware per framework: one ASGI middleware serves every ASGI host. It reopens if a framework needs
  something for its lines that ASGI messages do not carry.
- Reading the person and the address from headers: the host owns who the person is and which proxy it trusts.
  It reopens if every host takes both from one trusted source.
- OpenTelemetry's instrumentation packages: the one for httpx brings six packages, four of them betas, pins
  `opentelemetry-api` exactly and wraps only the default transports. Those for `urllib` and urllib3 add nothing
  to the `http.client` hook, import urllib3 unconditionally and log an error where the client is missing. It
  reopens if they wrap every transport without pinning the API or importing a client the host lacks.

## 8. Risks and Technical Debt

Gaps a host can see stand in the host contract: [a route that logs `null`](host-contract.md#the-route-of-a-mount-or-a-plain-route),
[when a request line is written](host-contract.md#the-request-line),
[one trace for a whole session](host-contract.md#the-websocket-session-line),
[a trace left attached without ASGI](host-contract.md#a-host-without-asgi),
[a tunnel or client the trace misses](host-contract.md#outgoing-calls) and
[failures under uvloop](host-contract.md#crashes-and-warnings).

Weak points to know before a change:

- The hooks sit on methods of the standard library and third parties, and `uvicorn_records` matches uvicorn's
  and websockets' message templates, and `asyncio_records` matches the endings ` exception was never
  retrieved` and ` exception in shielded future` and the text `Unhandled exception in client_connected_cb`.
  An upgrade can change any of them. A new uvicorn template logs as `uvicorn.unknown_record` until logline
  names it; a changed asyncio ending or text logs a future or client callback failure as
  `asyncio_callback.failed`.
- A step inside an async generator stays current between two `yield`s, which can give the consumer's later
  steps the wrong parent. `StepTimer`'s docstring says when.
- A public client can choose its `trace_id`. Stripping `traceparent` at the edge is the platform's.
- logline cannot tell a route template from a raw path; that the host passes a literal is its duty.
- `step` and `outgoing_trace` read OpenTelemetry's context directly, and no import contract keeps that to
  `trace`.
