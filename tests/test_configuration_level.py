import logging

import httpx
import pytest
import structlog
import uvicorn

from logline import configure
from logline.testing import captured
from tests.support.apps import build_app
from tests.support.loggers import CAPPED_LOGGER_NAMES, CapturedLogs, cap_of
from tests.support.serving import serve

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_logging")]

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

# The child loggers each capped library writes through, which inherit the cap of their parent.
_CHILD_OF_CAPPED = {
    "mcp": ("mcp.client.streamable_http",),
    "botocore": ("botocore.credentials",),
    "piper": ("piper.voice",),
    "piper_tts": ("piper_tts.voice", "piper_tts.phoneme_ids"),
}
_EMITTING_LOGGERS = [
    *((name, name) for name in CAPPED_LOGGER_NAMES),
    *((name, child) for name, children in _CHILD_OF_CAPPED.items() for child in children),
]


def _steps_from(cap: int, steps: int) -> int:
    return _LEVELS[_LEVELS.index(cap) + steps]


@pytest.mark.parametrize(
    ("capped", "emitting"),
    [pytest.param(*pair, id=f"{pair[1]} under the cap of {pair[0]}") for pair in _EMITTING_LOGGERS],
)
@pytest.mark.parametrize(
    ("setting_steps", "emitted_steps", "appears"),
    [
        pytest.param(1, 0, False, id="a root level above the cap silences a line at the cap"),
        pytest.param(1, 1, True, id="a root level above the cap lets a line at that level through"),
        pytest.param(None, -1, False, id="the debug root level leaves a line below the cap out"),
        pytest.param(None, 0, True, id="the debug root level lets a line at the cap through"),
        pytest.param(None, None, False, id="the debug root level leaves a debug line out"),
    ],
)
def test_a_logger_cap_only_raises_the_floor_of_the_log_level(
    capped: str,
    emitting: str,
    setting_steps: int | None,
    emitted_steps: int | None,
    appears: bool,
) -> None:
    cap = cap_of(capped)
    setting = logging.DEBUG if setting_steps is None else _steps_from(cap, setting_steps)
    emitted = logging.DEBUG if emitted_steps is None else _steps_from(cap, emitted_steps)

    with captured("levels", level=setting) as stream:
        logging.getLogger(emitting).log(emitted, "capped library line")

    assert ("capped library line" in {line["event"] for line in stream.all()}) is appears


def test_a_capped_logger_line_stays_off_the_request_path(
    monkeypatch: pytest.MonkeyPatch, captured_logs: CapturedLogs
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "info")
    configure("levels")

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url) as client:
            await client.get("/items/1")
        logging.getLogger("httpx").log(logging.INFO, "capped library line")

    serve(uvicorn.Config(build_app(), log_config=None), exercise)

    logs = captured_logs()
    assert [line["status"] for line in logs.request_lines()] == [200]
    assert "capped library line" not in {line["event"] for line in logs.all()}
