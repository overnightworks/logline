import logging

import pytest

from logline.step import Outcome, StepTimer

_LOGGER = "scenario.steps"
_EVENT = "gateway_call.ended"
_AGENT_ID = "agent-7"


def test_a_step_line_is_written_through_the_logger_the_caller_names_without_configure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reads the logger directly through caplog, not through uvicorn and stdout.

    A host that never calls `configure` is the case under test, and `configure` would replace
    the host's own logging setup.
    """
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        with StepTimer(_EVENT, logging.getLogger(_LOGGER), agent_id=_AGENT_ID):
            pass

    (record,) = caplog.records
    assert (record.name, record.getMessage(), record.levelno) == (
        _LOGGER,
        _EVENT,
        logging.INFO,
    )
    assert vars(record)["outcome"] == Outcome.OK.value
    assert vars(record)["agent_id"] == _AGENT_ID


@pytest.mark.parametrize("field", ["name", "module", "process", "args", "message", "asctime"])
def test_a_field_named_like_a_log_record_attribute_is_refused_when_the_timer_is_built(
    field: str,
) -> None:
    with pytest.raises(ValueError, match=field):
        StepTimer(_EVENT, logging.getLogger(_LOGGER), **{field: 1})
