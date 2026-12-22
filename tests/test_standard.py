import pytest

from logline.process_failures import PROCESS_CRASHED, THREAD_CRASHED
from logline.request import REQUEST_EVENT
from logline.standard import EVENT_NAME_PATTERN


@pytest.mark.parametrize(
    "event", [REQUEST_EVENT, PROCESS_CRASHED, THREAD_CRASHED, "turn.ended", "sign_in.refused"]
)
def test_the_event_pattern_accepts_a_literal_noun_and_past_verb(event: str) -> None:
    """EVENT-1."""
    assert EVENT_NAME_PATTERN.fullmatch(event)


@pytest.mark.parametrize(
    "event", ["order placed", "turn", "a.b.c", "Turn.ended", "turn.ended.", "app.turn.ended"]
)
def test_the_event_pattern_refuses_a_message_a_prefix_and_a_missing_verb(event: str) -> None:
    """EVENT-1."""
    assert not EVENT_NAME_PATTERN.fullmatch(event)
