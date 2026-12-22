import pytest

from logline.process_failures import PROCESS_CRASHED, THREAD_CRASHED
from logline.request import REQUEST_EVENT
from logline.standard import EVENT_NAME_PATTERN
from tests.support.standard import BASE_KEY_ENTRIES, SHARED_FIELD_ENTRIES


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


def _is_prose_without_links(use: str) -> bool:
    return bool(use) and "](" not in use and "://" not in use


def test_each_shared_field_states_its_type_its_use_and_at_most_one_class() -> None:
    """RECORD-11."""
    for name, entry in SHARED_FIELD_ENTRIES.items():
        assert {"type", "use"} <= entry.keys() <= {"type", "use", "class"}, name
        assert all(isinstance(value, str) for value in entry.values()), name
        assert _is_prose_without_links(entry["use"]), name


def test_each_base_key_states_its_type_and_its_use_without_a_class() -> None:
    """RECORD-12."""
    for name, entry in BASE_KEY_ENTRIES.items():
        assert entry.keys() == {"type", "use"}, name
        assert all(isinstance(value, str) for value in entry.values()), name
        assert _is_prose_without_links(entry["use"]), name
