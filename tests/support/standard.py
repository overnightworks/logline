import json
from importlib.resources import files

from logline.standard import EVENT_NAME_PATTERN
from tests.support.lines import Line

_RULES = json.loads(files("logline").joinpath("standard.json").read_text(encoding="utf-8"))

denied_field_names: tuple[str, ...] = tuple(sorted(_RULES["denied_field_names"]))
denied_field_suffixes: tuple[str, ...] = tuple(_RULES["denied_field_suffixes"])
event_name_pattern = EVENT_NAME_PATTERN
person_field_names: frozenset[str] = frozenset(
    name for name, field in _RULES["shared_fields"].items() if field.get("class") == "person"
)


def assert_carried_only_under_person_fields(line: Line, *values: str) -> None:
    """Each of `values` stands on `line`, and only under keys the standard classes as `person`."""
    for value in values:
        keys = {key for key, held in line.items() if held == value}
        assert keys, f"{value!r} is on no key of the line"
        assert keys <= person_field_names, f"{value!r} stands under {sorted(keys)}"
