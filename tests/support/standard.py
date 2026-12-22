import json
from importlib.resources import files

from logline.testing import LogLine

_RULES = json.loads(files("logline").joinpath("standard.json").read_text(encoding="utf-8"))

SHARED_FIELD_ENTRIES: dict[str, dict[str, str]] = _RULES["shared_fields"]
BASE_KEY_ENTRIES: dict[str, dict[str, str]] = _RULES["base_keys"]
denied_field_names: tuple[str, ...] = tuple(sorted(_RULES["denied_field_names"]))
denied_field_suffixes: tuple[str, ...] = tuple(_RULES["denied_field_suffixes"])
person_field_names: frozenset[str] = frozenset(
    name for name, field in SHARED_FIELD_ENTRIES.items() if field.get("class") == "person"
)


def assert_carried_only_under_person_fields(line: LogLine, *values: str) -> None:
    """Each of `values` stands on `line`, and only under keys the standard classes as `person`."""
    for value in values:
        keys = {key for key, held in line.items() if held == value}
        assert keys, f"{value!r} is on no key of the line"
        assert keys <= person_field_names, f"{value!r} stands under {sorted(keys)}"


def outside_the_traceback(line: LogLine) -> LogLine:
    return {key: value for key, value in line.items() if key != "exception"}
