# Logging standard

Ruled by the operator.

The fleet standard "Logging through logline", for whoever writes, reads or checks a log line in a covered
repository: what a line must look like, and what judges it. A list item that opens with an ID is a rule
logline's tests prove. A **Host duty:**, **Library duty:** or **Reader duty:** has no such test: the covered
repositories carry out the host and library duties, whoever reads `standard.json`, such as the platform, carries
out the reader duties, and a scheduled audit judges all these duties, whether log points, levels and single errors
are right included.

## Who is covered, from when

- **Host duty:** every fleet repository whose code runs as a deployed process (a server, a worker or an app) is
  covered, and every library whose code runs on a hop of such a process.
- **Host duty:** forks of third-party projects, pure command-line tools and code that runs in a person's browser,
  which is no deployed process, are not covered; the server end of the connection it opens logs that hop.
- **Host duty:** new code complies at once; existing repositories adopt now.
- **Host duty:** `service` is one name per deployed process: the app's main process takes the app's name, every
  other process `<app>-<role>`, such as `presentator-worker`.
- **Host duty:** depend on logline at a released logline tag.

## The record

- RECORD-1: Every line, from structlog, the standard library, uvicorn and other libraries, is one JSON object
  with the keys of the table below plus the key-value fields the caller adds.

<!-- generated from src/logline/standard.json by scripts/generate_standard_tables.py: record -->

| Key | Type | Use |
|---|---|---|
| `ts` | string | ISO 8601, UTC |
| `level` | string | the level's name, as Levels lists them |
| `service` | string | the name given to `configure` |
| `version` | string, `null` for none | the environment variable `SERVICE_VERSION` at `configure`, `null` when it is unset or empty |
| `logger` | string | the logger's name |
| `event` | string | the message |
| `trace_id` | 32 hex digits, `null` for none | the running trace's id: the request's, the WebSocket session's or the turn's; `null` outside a trace |

<!-- end generated: record -->

- **Host duty:** an image build bakes `SERVICE_VERSION` from the release it builds.

### What a field holds

Decided by the head.

- RECORD-2: A caller's field named like a base key (`base_keys` in `src/logline/standard.json`) is overwritten.
- RECORD-3: Only text, numbers, booleans and `null` reach the line: an object or nested value is dropped from a
  structlog event as from a standard-library record's `extra=` fields.
- RECORD-4: Neither path copies a caller's `exception`, the key the traceback renders into. The standard-library
  path also copies no caller's `event` and drops uvicorn's `color_message`.
- RECORD-5: A `nan` or infinite number is written `null`, never `NaN` or `Infinity`.
- RECORD-6: An exception renders as Python's text traceback in `exception`: frames, message and the whole chain
  (`__cause__`, `__context__`, the members of an `ExceptionGroup`), never local variables.

## Never logged

- RECORD-7: At the default level and above, no line logline writes carries credentials, tokens, cookies, header
  values, contents (bodies, messages, prompts, transcripts, audio) or raw paths and query strings.
- **Host duty:** at the default level and above, add none of those through a field, and a secret, a token or
  contents at no level: log ids and the `trace_id`.
- RECORD-8: The record drops every field on the deny list, `denied_field_names` and `denied_field_suffixes` in
  `src/logline/standard.json`.

RECORD-7 leaves an exception's text alone: `exception` holds it as raised (RECORD-6), `process.crashed`
included, so a path in urllib3's `MaxRetryError` stands there. What `LOG_LEVEL=debug` lets through, and what
`configure` caps, is the host contract's [Never logged](host-contract.md#never-logged).

## Where to log

- **Host duty:** write one line at each of these points, at this level.

  | Point | Level |
  |---|---|
  | Inbound HTTP request (the middleware writes it) | info |
  | Unit of work that is not an HTTP request (a turn, a job run, a queue message), one line at its end | info; error when it failed |
  | Step inside a unit (each outbound call to another process, each wait or compute stage the caller waits on), one line at its end | info; warning when it failed and the unit went on; error when the unit failed with it |
  | State change of a domain object | info |
  | Refusal, with `reason` | info |
  | Background run | info; a run that found no work writes no line, a run with work writes one line with its counts, a failing repeating run writes its first failure (warning, with its `reason`) and its recovery (info); `failed_run_count` stands on the recovery only and counts the failed runs of the streak, and the runs between write no line ([`FailedRuns`](#the-helpers) keeps the count) |
  | Process start, ready and stop | info |
  | Error, once, where the exception stops | error |

- **Host duty:** write no start line of a short step, no line per item, frame, chunk or token, no second request
  line and not the same error at each layer.

## Event names

- EVENT-1: An event matches `event_name_pattern` in `standard.json`, `<noun>.<verb_past>`, snake_case with one
  dot and no service prefix, such as `turn.ended`, `hearing.ended` or `sign_in.refused`.
- EVENT-2: The request line's event is `request.ended` (`REQUEST_EVENT`), with an `outcome`, and the WebSocket
  session line's is `websocket.ended` (`WEBSOCKET_EVENT`).
- **Host duty:** `event` is a literal with no values in it, one event per step, whatever its outcome.
- **Host duty:** `.ended` closes a timed step and always carries `duration_ms`, `outcome`, `span_id` and
  `parent_span_id`; a hand-written `.ended` line carries no span, so a step is written by `StepTimer`.
- **Host duty:** `.started` is only for a process or for work that runs for minutes.
- **Host duty:** `.failed` is an error outside a timed step.

## What a machine checks

`src/logline/standard.json`, in the logline package, owns the deny list, the event-name pattern, the calls and
assignments that are a host's own logging setup, the record's base keys, the keys of a closing line and the
shared fields; the tables of [The record](#the-record) and [Shared fields](#shared-fields) are generated from it.

- JUDGE-1: `logline.check` judges a host's source: a literal event name of the standard's form, no value
  formatted into a message, no field on the deny list and no logging setup of the host's own.

Quality's gate runs `logline.check` over hosts; which hosts it judges, with which logline tag's rules and whether it
fails a build are quality's [rules](https://github.com/overnightworks/quality/blob/main/docs/rules.md).

### The check's rules

Decided by the head.

- JUDGE-2: `event_not_literal`: the event of a logging call or of `StepTimer(...)` stands for no string literal,
  as a formatted text or a name the check cannot resolve does.
- JUDGE-3: `event_name_shape`: the event of a logging call or of `StepTimer(...)` stands for a literal that does
  not match `event_name_pattern` in `standard.json`, the form `<noun>.<verb_past>` of
  [EVENT-1](#event-names).
- JUDGE-4: `message_args`: a standard-library logging call passes positional arguments after the event.
- JUDGE-5: `denied_field`: a denied field is a keyword of a structlog call, `.bind(...)` on a logger,
  `bind_contextvars(...)`, `StepTimer(...)` or `step.add(...)`, or a literal key of an `extra=` dict.
- JUDGE-6: `own_setup`: the source calls one of `own_setup_calls` in `standard.json`, such as
  `logging.basicConfig`, or assigns one of its `own_setup_assignments`, such as `sys.excepthook`.
- JUDGE-7: Setup on a named library logger, such as `addFilter` or `setLevel` on
  `logging.getLogger("httpx")`, is not `own_setup`.
- JUDGE-8: `uvicorn_log_config`: `uvicorn.run`, `uvicorn.main.run` or `uvicorn.Config` gets a `log_config` other
  than a literal `None`, or no `log_config` while none of its options are hidden.
- JUDGE-9: `uvicorn_log_level`: `uvicorn.run`, `uvicorn.main.run` or `uvicorn.Config` gets a `log_level`.
- JUDGE-10: `uvicorn_options_hidden`: `uvicorn.run`, `uvicorn.main.run` or `uvicorn.Config` gets a `**` argument,
  a `*` argument or a positional argument after the app, which hide its options.
- JUDGE-11: `hand_written_ended`: a logging call writes an event of the standard's form that ends in
  `closing_event_suffix` (`.ended`), which only `StepTimer` writes with its span.
- JUDGE-12: A logging call is `debug`, `info`, `warning`, `error`, `exception`, `critical` or `log` on a logger;
  its event is the first argument, the second for `log`.
- JUDGE-13: A logger is the `logging` module, a result of `logging.getLogger`, `structlog.get_logger`,
  `structlog.stdlib.get_logger` or `.bind(...)` on a logger, a name assigned such a result directly, or a name
  with an unquoted annotation of `logging.Logger` or structlog's `BoundLogger`.
- JUDGE-14: The check resolves a file's imports, aliases included. A relative import names no standard-library or
  third-party module: `from . import logging` is not the `logging` module.
- JUDGE-15: An event may name a module-level `Final` or `Final[str]` (from `typing` or `typing_extensions`) string
  constant of the file, or a member of its module-level `StrEnum` class assigned a string literal.
- JUDGE-16: The check judges the literal such a constant or member stands for, its shape and `.ended` suffix, as
  one written at the call.
- JUDGE-17: A name stands for no constant or member where an enclosing function binds it, when it is bound twice, as
  a constant without `Final`, as an `auto()` member or from another file.
- JUDGE-18: An event parameter counts as literal when the file calls its function, by name or on an instance
  only, and every such call passes it a matching literal, constant or member; the check follows one hop.
- JUDGE-19: A logging call whose event is a function parameter is `hand_written_ended` when some call of that
  function in the file, read as for JUDGE-18, passes it such a `.ended` literal.
- JUDGE-20: A `@staticmethod` called through its class counts for JUDGE-18 too, its arguments read from its
  first parameter.
- JUDGE-21: The logging call of an event parameter may stand in a nested function that does not bind the name.
- JUDGE-22: Where a file imports a name both relatively and absolutely, in any scope, the absolute import counts
  for the whole file.

Correct code the check still finds, each with its rewrite:

- Calls are counted by the function's name alone, so a method of the same name in a second class counts too: its
  non-literal argument reads as `event_not_literal` where the first one logs, its `.ended` literal as
  `hand_written_ended`. Give the two methods different names.
- A name that is a logger anywhere in the file is one everywhere in it, `self.` and `cls.` set aside, so another
  class's `self.log.error("Name is missing")` on an object that is no logger is judged. Give that object another
  name.
- A parameter's default is not read: `def f(event="job.accepted")` called as `f()` is `event_not_literal`. Drop
  the default and pass the literal in the call.
- A helper that logs its event parameter is `event_not_literal` when only other files call it, or when the event
  reaches it through a second function's parameter. Let the helper build the fields, and write the logging call
  with its literal event in the caller.
- An instance method called through its class (`Worker.note(worker, "job.accepted")`) is read one place off, so
  a literal passed by position is `event_not_literal`. Call it on the instance.

What the check does not see, so a clean result is not a proof:

- A logger handed in without an annotation, and one bound in another file.
- A logger bound by an assignment expression, as in `if (log := logging.getLogger()):`.
- A logger copied from another name, such as `self._log = log`, unless the new name is annotated as a logger.
- `.bind(...)` on a logger the check does not trace, as on those above or on the result of `.new(...)`,
  `.unbind(...)` or `.try_unbind(...)`: neither a denied field in it nor the lines of its result; the record
  still drops the field at runtime.
- An `Optional[logging.Logger]` annotation; the `logging.Logger | None` form is read.
- `step.add(...)` on a timer the file does not bind from `StepTimer(...)`, such as one received as a parameter.
- A `Final` constant or `StrEnum` class declared inside a module-level statement such as `if`; an event that
  names it stays `event_not_literal`.
- An `extra=` given as a variable, and any `**fields`; the record still drops a denied field at runtime.
- A logging function imported by name, such as `from logging import warning`.
- An event passed as a keyword (`event=`, `msg=`); only the positional event is read.
- An annotated or augmented assignment to `sys.excepthook`; only a plain assignment is own setup.
- A host's own `loop.set_exception_handler`, which wins over logline's coding of asyncio's failures.
- A parameter reassigned before it is logged; the check judges the literal each caller passes.
- A `.ended` literal passed by position to an instance method called through its class, since its arguments are
  read one place off.
- The uvicorn command line's `--log-level` in a Dockerfile or Compose file.

## Shared fields

- **Host duty:** a field has the same name and type in every app. A new field is an id, a number whose name
  carries its unit, or a code from a closed set.
- **Host duty:** a field named `<entity>_id` is a string, a durable id; one named `<noun>_count`,
  `<noun>_bytes`, `<noun>_tokens` or `<noun>_ms` is a number.

<!-- generated from src/logline/standard.json by scripts/generate_standard_tables.py: shared_fields -->

| Field | Type | Use |
|---|---|---|
| `duration_ms` | number | the step's start to the line's `ts`, on a monotonic clock, each process measuring its own |
| `first_output_ms` | number | the time to the first output, streaming steps only |
| `outcome` | an `Outcome` value (The helpers) | on every `.ended` line |
| `span_id` | 16 hex digits, `null` for none | the span a closing line is |
| `parent_span_id` | 16 hex digits, `null` for none | the span that started it |
| `reason` | code from a closed set in the app | why it was refused, failed or ended |
| `error_type` | string | the exception's class name |
| `status` | integer, `null` for none | the HTTP status of an outbound call or of a request line, or the status the client got for a WebSocket upgrade the app did not accept |
| `close_code` | integer, `null` for none | the close code of a WebSocket session, from the closed set the protocol defines |
| `sub` | string | the person |
| `ip` | string, `null` for none | the client address |

<!-- end generated: shared_fields -->

`span_id` and `parent_span_id` are described in [Spans](#spans), `ip` in the host contract's
[The client address](host-contract.md#the-client-address).

- RECORD-10: A line writes the person's id as `sub`, never as `subject_id` or `user_id`, which the deny list
  holds.

### Who a field names

Decided by the head.

- RECORD-9: `sub` and `ip` are `person` fields of `shared_fields` in `src/logline/standard.json`.
- RECORD-11: `shared_fields` is an object keyed by field name; each entry has a `type`, a `use` for people, which
  may hold inline code and no link, and at most one `class`, present only where the field has one.
- RECORD-12: `base_keys` is an object of the same shape for the record's keys, without a class.

The class `person` marks a field whose value identifies or locates a person; it wins over any class a later
addition brings, so a field that is `person` stays `person`.

- **Reader duty:** to refuse every field naming a person, refuse every name whose `class` is `person`.
- **Reader duty:** the two tables follow the order of the entries in the file; take it as no order.

## Levels

- **Host duty:** log each line at the level that says what happened.
  - `info`: something happened as designed, a refusal included.
  - `warning`: degraded, but the unit went on.
  - `error`: a unit or step failed and its unit did not go on.
  - `critical`: the process cannot go on, or data is at risk.
  - `debug`: developer detail.

## The helpers

- EVENT-3: `Outcome` is the one owner of the `outcome` values `ok`, `refused`, `failed` and `cancelled`, a
  `StrEnum` that writes as its text.
- EVENT-4: `StepTimer`, as `with` or `async with`, writes a step's one `.ended` line in `finally`, with
  `duration_ms` and `outcome`, through the standard-library logger the caller names.
- EVENT-5: A step is `ok`, `refused` after `refuse(reason)`, `failed` after `fail(reason)` or an `Exception`, or
  `cancelled` on any other `BaseException`; the exception propagates.
- EVENT-6: A step an `Exception` failed carries `error_type`, the class name, and never the message or a
  traceback; one ended by `fail(reason)` alone carries `reason` and no `error_type`.
- EVENT-7: A step's line is info, warning after `degraded()`, and error when it failed, or warning when it
  failed after `handled()`; degraded and failed unhandled stays error.
- EVENT-8: `first_output()` adds `first_output_ms` to the step's line, from its first call only.
- EVENT-9: A failing repeating run counted by `FailedRuns` marks its first failure a warning with its `reason`,
  marks no line for the runs after it, and adds `failed_run_count` to its recovery, an info line.

## Errors

- **Host duty:** the layer where the exception stops writes the one line; a layer that re-raises writes none.
- **Host duty:** a traceback goes only on an exception the code did not expect.

## Correlation

`trace_id` is the one correlation id.

- **Host duty:** every outbound call and every message of a unit carries it
  ([Trace context](host-contract.md#trace-context)).
- **Host duty:** the service where a turn begins starts the turn's trace, and every later message of the turn
  carries it, a call back to that service included.

## Spans

A line that closes a piece of work is also its span: it names itself and the span that started it, so the lines
of one `trace_id` rebuild the tree of what called what and where the time went.

- SPAN-1: Only the request line, the WebSocket session line and `StepTimer` lines carry `span_id` and
  `parent_span_id` (`closing_line_keys` in `standard.json`), 16 lowercase hex digits.
- SPAN-2: Each closing line's two ids are as this table states.

  | Line | `span_id` | `parent_span_id` |
  |---|---|---|
  | request, session | the span logline opens for it, the one `traceparent` hands on | the incoming `traceparent`'s span id, `null` for a new trace |
  | step | the span its block opened | the span current when the block was entered: the request's, the session's, the sender's inside a turn, or an outer step's |

- SPAN-3: A step outside any trace has no span: `span_id` and `parent_span_id` are `null`, and it starts no
  trace.

## A library on a hop

A host owns a process's entry point; a library on a hop is code imported into it; one repository may hold both.

- **Host duty:** only the host calls `configure` and adds the middleware.
- **Library duty:** never call `configure` or structlog; a cap on another library's logger lives in `configure`.
- **Library duty:** log through a standard-library logger named under the package: the literal event as the
  message, fields in `extra=`, timed steps through logline's `StepTimer` on that logger.
- **Library duty:** the code in the same process that makes a call or runs a wait writes its step line; its
  caller writes no line for the same step.
- **Library duty:** whoever takes a unit off a wire or a timer, host or library, writes its unit line and starts
  its trace through logline's helper.
- **Library duty:** event names are public: renaming one is **Breaking** on the release page.

## Deviations

- **Host duty:** a deviation is a request that names its enduring harm. logline's head reviews it, only the
  operator rules it, and a ruled deviation is recorded here; none is recorded today.

## The target picture

One spoken turn across three services. After the first line, `version`, `logger` and the full `trace_id` are
cut for width only.

```json
{"ts":"2026-11-15T16:02:11.640113Z","level":"info","service":"speech","version":"1.9.0","logger":"speech_service.live_session","event":"turn_end_wait.ended","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7","parent_span_id":"5a1c0f3e9b2d4a10","duration_ms":640.0,"outcome":"ok","reason":"silence","item_id":"item_81c2"}
{"ts":"2026-11-15T16:02:11.982260Z","level":"info","service":"speech","event":"hearing.ended","trace_id":"4bf92f35","span_id":"1b7e4c92d0a35f68","parent_span_id":"5a1c0f3e9b2d4a10","duration_ms":342.1,"outcome":"ok","item_id":"item_81c2","audio_ms":3120,"partial_count":2}
{"ts":"2026-11-15T16:02:11.991402Z","level":"info","service":"hopin","event":"transcript_relay.ended","trace_id":"4bf92f35","span_id":"2c8d51e7a4f90b13","parent_span_id":"5a1c0f3e9b2d4a10","duration_ms":8.6,"outcome":"ok","room_id":"room_5d0e","agent_id":"agent_19"}
{"ts":"2026-11-15T16:02:12.066318Z","level":"info","service":"personas","event":"turn_setup.ended","trace_id":"4bf92f35","span_id":"4e0a73c9b6d12f35","parent_span_id":"3d9b62f8c5e01a24","duration_ms":71.3,"outcome":"ok","agent_id":"agent_19"}
{"ts":"2026-11-15T16:02:13.310247Z","level":"info","service":"personas","event":"model_request.ended","trace_id":"4bf92f35","span_id":"5f1b84dac7e23046","parent_span_id":"3d9b62f8c5e01a24","duration_ms":1243.9,"first_output_ms":418.2,"outcome":"ok","status":200,"input_tokens":5210,"output_tokens":64}
{"ts":"2026-11-15T16:02:15.202431Z","level":"info","service":"speech","event":"speak.ended","trace_id":"4bf92f35","span_id":"92f5c81e0b4a6d7a","parent_span_id":"81e4b70dfa395c69","duration_ms":1876.4,"first_output_ms":186.5,"outcome":"ok","audio_ms":4100,"character_count":61}
{"ts":"2026-11-15T16:02:15.204018Z","level":"info","service":"speech","event":"request.ended","trace_id":"4bf92f35","span_id":"81e4b70dfa395c69","parent_span_id":"70d3a6fce9284b58","outcome":"ok","method":"POST","route":"/v1/audio/speech","status":200,"duration_ms":1878.0,"sub":"9d2c4b1e-6f0a-4c3d-8a77-1b5e0c9f2d41","ip":"10.42.1.17"}
{"ts":"2026-11-15T16:02:15.217306Z","level":"info","service":"hopin","event":"speak.ended","trace_id":"4bf92f35","span_id":"70d3a6fce9284b58","parent_span_id":"6ac295ebd8f13a47","duration_ms":1893.2,"first_output_ms":201.7,"outcome":"ok","room_id":"room_5d0e","agent_id":"agent_19"}
{"ts":"2026-11-15T16:02:15.222540Z","level":"info","service":"hopin","event":"request.ended","trace_id":"4bf92f35","span_id":"6ac295ebd8f13a47","parent_span_id":"3d9b62f8c5e01a24","outcome":"ok","method":"POST","route":"/mcp","status":200,"duration_ms":1899.5,"sub":"c81f0a55-2b9e-4d17-9e3a-7f6d21a4b0c2","ip":"10.42.2.8"}
{"ts":"2026-11-15T16:02:15.230077Z","level":"info","service":"personas","event":"turn.ended","trace_id":"4bf92f35","span_id":"3d9b62f8c5e01a24","parent_span_id":"2c8d51e7a4f90b13","duration_ms":3235.0,"outcome":"ok","agent_id":"agent_19","model_request_count":1,"tool_call_count":1}
```

One web request with an outbound call and one error; for width, all three lines leave out `version` and `logger`,
and after the first line the `trace_id` is shortened:

```json
{"ts":"2026-11-15T16:07:40.118204Z","level":"info","service":"skat","event":"token_request.ended","trace_id":"0af7651916cd43dd8448eb211c80319c","span_id":"b9c7c989f97918e1","parent_span_id":"c3a4e1f07d2b9856","duration_ms":84.2,"outcome":"ok","status":200}
{"ts":"2026-11-15T16:07:40.129733Z","level":"error","service":"skat","event":"sign_in.failed","trace_id":"0af76519","error_type":"OperationalError","exception":"Traceback (most recent call last):\n  ...\nsqlalchemy.exc.OperationalError: connection refused"}
{"ts":"2026-11-15T16:07:40.131090Z","level":"info","service":"skat","event":"request.ended","trace_id":"0af76519","span_id":"c3a4e1f07d2b9856","parent_span_id":null,"outcome":"failed","method":"GET","route":"/auth/callback","status":500,"duration_ms":96.7,"sub":null,"ip":"203.0.113.9"}
```

Why this log is the target:

- **What happened:** each line is one finished thing under a fixed event name, and the ten lines are the turn's
  whole path through three services under one `trace_id`.
- **Where the time went:** `ts` minus `duration_ms` is a step's start, so the gaps between services are the
  network. The turn takes about 2.5 s from the person's silence to the first audio: 640 ms wait, 342 ms hearing,
  9 ms relay, 71 ms setup, 1244 ms model and 202 ms to first audio.
- **Both sides of a hop:** `speak.ended` in speech and in hopin differ by 17 ms, so the relay is not the problem.
- **What failed:** one error line names the exception's class and the frame that raised it, and the request line
  shows the 500.
- **What it leaves out:** transcripts, spoken text, prompts, tokens, paths, queries, start lines and per-chunk
  lines. Ids point to the content instead.
