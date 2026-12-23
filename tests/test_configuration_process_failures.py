import asyncio
import importlib
import io
import subprocess
import sys
import threading
import warnings
from pathlib import Path

import pytest

from logline.standard import BASE_KEYS, OWN_SETUP_ASSIGNMENTS
from logline.testing import LogStream, captured, configured
from tests.support.failing_process import (
    SECRET,
    Leaky,
    forget_a_failing_task,
    raise_the_failure,
)
from tests.support.loggers import CapturedLogs
from tests.support.outgoing_clients import inside_a_request
from tests.support.standard import outside_the_traceback

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

_REPOSITORY = Path(__file__).parents[1]


def _run_failing_process(failure: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tests.support.failing_process", failure],
        cwd=_REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("failure", "event", "level", "logger", "error_type", "exit_status"),
    [
        ("crash", "process.crashed", "critical", "logline.crash", "RuntimeError", 1),
        ("thread", "thread.crashed", "critical", "logline.crash", "RuntimeError", 0),
        ("warning", "python_warning.raised", "warning", "py.warnings", "DeprecationWarning", 0),
        ("task", "asyncio_task.failed", "error", "asyncio", "RuntimeError", 0),
        *(
            (failure, "object_cleanup.failed", "error", "logline.crash", "RuntimeError", 0)
            for failure in (
                "unraisable",
                "unraisable_in_exit_handler",
                "weakref_callback",
                "finalizer",
            )
        ),
    ],
)
def test_a_failing_process_writes_one_record_line_on_stdout(
    failure: str,
    event: str,
    level: str,
    logger: str,
    error_type: str,
    exit_status: int,
) -> None:
    """CRASH-1, CRASH-2."""
    result = _run_failing_process(failure)

    (line,) = LogStream(result.stdout).events(event)
    assert (line["level"], line["logger"], line["error_type"]) == (level, logger, error_type)
    traceback: set[str] = set() if event == "python_warning.raised" else {"exception"}
    assert line.keys() == BASE_KEYS | {"error_type"} | traceback
    assert (SECRET in str(line.get("exception"))) is bool(traceback)
    assert SECRET not in str(outside_the_traceback(line))
    assert (result.returncode, result.stderr) == (exit_status, "")


@pytest.mark.parametrize(
    ("level", "events"),
    [
        pytest.param(
            "warning",
            [
                "thread.crashed",
                "python_warning.raised",
                "object_cleanup.failed",
                "asyncio_task.failed",
            ],
            id="warning keeps every failure line",
        ),
        pytest.param(
            "error",
            ["thread.crashed", "object_cleanup.failed", "asyncio_task.failed"],
            id="error drops the warning line",
        ),
        pytest.param("critical", ["thread.crashed"], id="critical keeps only the crash line"),
    ],
)
def test_log_level_drops_the_failure_lines_below_it(level: str, events: list[str]) -> None:
    """CRASH-1."""
    with captured("dropping", level=level) as logs:
        thread = threading.Thread(target=raise_the_failure)
        thread.start()
        thread.join()
        warnings.warn(SECRET, UserWarning, stacklevel=1)
        Leaky()
        asyncio.run(forget_a_failing_task())

    assert [line["event"] for line in logs.all()] == events


def test_a_crash_keeps_its_message_inside_the_traceback() -> None:
    result = _run_failing_process("crash")

    (line,) = LogStream(result.stdout).events("process.crashed")
    assert SECRET in str(line["exception"])
    assert SECRET not in str(outside_the_traceback(line))


def test_a_process_that_exits_with_a_text_writes_it_on_stderr_and_no_line() -> None:
    """CRASH-1."""
    result = _run_failing_process("exit_with_text")

    assert LogStream(result.stdout).events("process.crashed") == []
    assert SECRET not in result.stdout
    assert (result.returncode, result.stderr) == (1, f"{SECRET}\n")


def test_an_unraisable_line_carries_no_message_and_no_object_text() -> None:
    """CRASH-2."""
    result = _run_failing_process("unraisable")

    (line,) = LogStream(result.stdout).events("object_cleanup.failed")
    assert SECRET in str(line["exception"])
    outside = str(outside_the_traceback(line))
    assert SECRET not in outside
    assert "Leaky" not in outside
    assert "err_msg" not in line


def test_an_object_cleaned_up_at_interpreter_teardown_keeps_python_text_on_stderr() -> None:
    result = _run_failing_process("unraisable_at_teardown")

    assert SECRET in result.stderr
    assert "object_cleanup.failed" not in result.stdout
    assert result.returncode == 0


def test_a_warning_line_carries_no_message_text(captured_logs: CapturedLogs) -> None:
    """CRASH-1."""
    with configured("warned"):
        warnings.warn(SECRET, UserWarning, stacklevel=1)

    (line,) = captured_logs().events("python_warning.raised")
    assert SECRET not in str(line)


def test_a_thread_that_exits_with_system_exit_writes_no_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CRASH-1."""
    with configured("exiting"):
        thread = threading.Thread(target=sys.exit)
        thread.start()
        thread.join()

    assert capsys.readouterr().out == ""


def test_the_process_hook_writes_a_critical_line_in_process(
    captured_logs: CapturedLogs,
) -> None:
    with configured("dying"):
        try:
            raise ValueError(SECRET)
        except ValueError as error:
            sys.excepthook(type(error), error, error.__traceback__)

    (line,) = captured_logs().events("process.crashed")
    assert (line["level"], line["error_type"]) == ("critical", "ValueError")


def _hooks() -> tuple[object, ...]:
    return (sys.excepthook, threading.excepthook, warnings.showwarning, sys.unraisablehook)


def test_leaving_the_block_restores_the_hooks_the_host_had() -> None:
    before = _hooks()

    with configured("restoring"):
        assert all(inside is not host for inside, host in zip(_hooks(), before, strict=True))

    assert before == _hooks()


def _callables_by_name(module_names: set[str]) -> dict[str, object]:
    return {
        f"{module_name}.{attribute}": value
        for module_name in module_names
        for attribute, value in vars(importlib.import_module(module_name)).items()
        if callable(value)
    }


def test_configuring_replaces_exactly_the_hooks_logline_check_refuses_to_assign() -> None:
    module_names = {name.rpartition(".")[0] for name in OWN_SETUP_ASSIGNMENTS}
    before = _callables_by_name(module_names)

    with configured("owners"):
        inside = _callables_by_name(module_names)

    replaced = {name for name, hook in before.items() if inside[name] is not hook}
    assert replaced == OWN_SETUP_ASSIGNMENTS


def test_the_unraisable_hook_writes_an_error_line_in_process(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with configured("collecting"):
        Leaky()

    captured = capsys.readouterr()
    (line,) = LogStream(captured.out).events("object_cleanup.failed")
    assert (line["level"], line["logger"], line["error_type"]) == (
        "error",
        "logline.crash",
        "RuntimeError",
    )
    assert captured.err == ""


def test_an_unraisable_line_carries_no_trace_even_inside_a_request(
    captured_logs: CapturedLogs,
) -> None:
    """CRASH-4."""
    with configured("collecting"), inside_a_request():
        Leaky()

    (line,) = captured_logs().events("object_cleanup.failed")
    assert line["trace_id"] is None


def test_a_thread_that_raises_writes_a_critical_line_in_process(
    captured_logs: CapturedLogs,
) -> None:
    def fail() -> None:
        raise ValueError(SECRET)

    with configured("threading"):
        thread = threading.Thread(target=fail)
        thread.start()
        thread.join()

    (line,) = captured_logs().events("thread.crashed")
    assert (line["level"], line["error_type"]) == ("critical", "ValueError")


def test_a_warning_sent_to_a_named_stream_stays_text_in_that_stream(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CRASH-1."""
    stream = io.StringIO()

    with configured("warnings"):
        warnings.showwarning(SECRET, DeprecationWarning, "host.py", 1, file=stream)

    assert SECRET in stream.getvalue()
    assert capsys.readouterr().out == ""
