from logline.testing import LogLine
from tests.support.standard_file import RULES

denied_field_names: tuple[str, ...] = tuple(sorted(RULES["denied_field_names"]))
denied_field_suffixes: tuple[str, ...] = tuple(RULES["denied_field_suffixes"])
person_field_names: frozenset[str] = frozenset(
    name for name, field in RULES["shared_fields"].items() if field.get("class") == "person"
)


def assert_carried_only_under_person_fields(line: LogLine, *values: str) -> None:
    """Each of `values` stands on `line`, and only under keys the standard classes as `person`."""
    for value in values:
        keys = {key for key, held in line.items() if held == value}
        assert keys, f"{value!r} is on no key of the line"
        assert keys <= person_field_names, f"{value!r} stands under {sorted(keys)}"


def outside_the_traceback(line: LogLine) -> LogLine:
    return {key: value for key, value in line.items() if key != "exception"}


# What a `request.ended` line carries beside the record's base keys and the two span ids.
REQUEST_LINE_FIELDS: frozenset[str] = frozenset(
    {"outcome", "method", "route", "status", "duration_ms", "sub", "ip"}
)
