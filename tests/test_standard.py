import pytest

from logline.process_failures import PROCESS_CRASHED, THREAD_CRASHED
from logline.request import REQUEST_EVENT
from logline.standard import EVENT_NAME_PATTERN
from tests.support.standard_file import RULES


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


@pytest.mark.parametrize(
    ("section", "optional_keys"),
    [("shared_fields", {"class"}), ("base_keys", set[str]())],
    ids=["a shared field has at most one class", "a base key has no class"],
)
def test_each_entry_states_its_type_and_its_use_in_prose(
    section: str, optional_keys: set[str]
) -> None:
    """RECORD-11, RECORD-12."""
    for name, entry in RULES[section].items():
        assert {"type", "use"} <= entry.keys() <= {"type", "use"} | optional_keys, name
        assert all(isinstance(value, str) and value for value in entry.values()), name
        assert "](" not in entry["use"], name
        assert "://" not in entry["use"], name
