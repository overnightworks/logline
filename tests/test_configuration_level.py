import logging

import httpx
import pytest
import structlog
import uvicorn

from logline import configure
from tests.support.apps import build_app
from tests.support.loggers import CAPPED_LOGGER_NAMES, CapturedLogs, cap_of
from tests.support.serving import serve

_ALL_LEVELS = ("debug", "info", "warning", "error", "critical")


def _emit_every_level_from_a_library() -> None:
    library = logging.getLogger("some_library")
    for level in _ALL_LEVELS:
        library.log(logging.getLevelNamesMapping()[level.upper()], "line at %s", level)


@pytest.mark.parametrize(
    ("setting", "appearing"),
    [
        (None, ("info", "warning", "error", "critical")),
        ("debug", _ALL_LEVELS),
        ("INFO", ("info", "warning", "error", "critical")),
        ("Warning", ("warning", "error", "critical")),
        ("error", ("error", "critical")),
        ("CRITICAL", ("critical",)),
    ],
)
def test_log_level_sets_which_lines_appear(
    monkeypatch: pytest.MonkeyPatch,
    captured_logs: CapturedLogs,
    setting: str | None,
    appearing: tuple[str, ...],
) -> None:
    if setting is not None:
        monkeypatch.setenv("LOG_LEVEL", setting)
    configure("levels")

    _emit_every_level_from_a_library()
    structlog.get_logger("tests").debug("structlog debug")

    lines = captured_logs().all()
    library_levels = tuple(line["level"] for line in lines if line["logger"] == "some_library")
    assert library_levels == appearing
    assert ("structlog debug" in {line["event"] for line in lines}) is (setting == "debug")


@pytest.mark.parametrize("setting", ["", "10", "warn", "fatal", "verbose", " info"])
def test_a_malformed_log_level_raises_naming_the_value_and_the_accepted_names(
    monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    monkeypatch.setenv("LOG_LEVEL", setting)

    with pytest.raises(ValueError) as raised:
        configure("levels")

    message = str(raised.value)
    assert repr(setting) in message
    for accepted in _ALL_LEVELS:
        assert accepted in message


def test_the_request_line_appears_at_the_error_level(
    monkeypatch: pytest.MonkeyPatch, captured_logs: CapturedLogs
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "error")
    configure("levels")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/items/1")

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    logs = captured_logs()
    assert [line["status"] for line in logs.request_lines()] == [200]
    assert {line["level"] for line in logs.all()} == {"info"}


_LEVELS = [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL]


def _steps_from(cap: int, steps: int) -> int:
    return _LEVELS[_LEVELS.index(cap) + steps]


@pytest.mark.parametrize("logger", CAPPED_LOGGER_NAMES)
@pytest.mark.parametrize(
    ("setting_steps", "emitted_steps", "appears"),
    [
        pytest.param(1, 0, False, id="a root level above the cap silences a line at the cap"),
        pytest.param(1, 1, True, id="a root level above the cap lets a line at that level through"),
        pytest.param(None, -1, False, id="the debug root level leaves a line below the cap out"),
        pytest.param(None, 0, True, id="the debug root level lets a line at the cap through"),
    ],
)
def test_a_logger_cap_only_raises_the_floor_of_the_log_level(
    monkeypatch: pytest.MonkeyPatch,
    captured_logs: CapturedLogs,
    logger: str,
    setting_steps: int | None,
    emitted_steps: int,
    appears: bool,
) -> None:
    cap = cap_of(logger)
    setting = logging.DEBUG if setting_steps is None else _steps_from(cap, setting_steps)
    emitted = _steps_from(cap, emitted_steps)
    monkeypatch.setenv("LOG_LEVEL", logging.getLevelName(setting).lower())
    configure("levels")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/items/1")
        logging.getLogger(logger).log(emitted, "capped library line")

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    events = {line["event"] for line in captured_logs().all()}
    assert ("capped library line" in events) is appears
