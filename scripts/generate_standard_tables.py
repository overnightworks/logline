#!/usr/bin/env python3
"""Write the logging standard's tables that restate `src/logline/standard.json`: keys and fields.

The file owns the record's keys and the shared fields; this generator renders each as a table
between its markers in the document and leaves every other line alone. `--check` writes nothing and
fails when the document would change, so CI catches drift.
"""

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
STANDARD = Path("src/logline/standard.json")
DOCUMENT = Path("docs/logging-standard.md")
COMMAND = "scripts/generate_standard_tables.py"
CHECK_FLAG = "--check"
CELL_BREAKERS = re.compile(r"[|\r\n]")

Entries = Mapping[str, Mapping[str, str]]


class GenerationError(Exception):
    """The standard or the document cannot yield the tables."""


def _start_marker(region: str) -> str:
    return f"<!-- generated from {STANDARD} by {COMMAND}: {region} -->"


def _end_marker(region: str) -> str:
    return f"<!-- end generated: {region} -->"


def _cell(name: str, entry: Mapping[str, str], attribute: str) -> str:
    try:
        text = entry[attribute]
    except KeyError as missing:
        raise GenerationError(f"{STANDARD}: `{name}` has no {missing}") from None
    if CELL_BREAKERS.search(text):
        raise GenerationError(
            f"{STANDARD}: `{name}` has a `|` or a line break in its {attribute}, "
            "which breaks a table row"
        )
    return text


def _row(name: str, entry: Mapping[str, str]) -> str:
    return f"| `{name}` | {_cell(name, entry, 'type')} | {_cell(name, entry, 'use')} |"


def _table(heading: str, entries: Entries) -> str:
    header = [f"| {heading} | Type | Use |", "|---|---|---|"]
    return "\n".join([*header, *(_row(name, entry) for name, entry in entries.items())])


def _regions(
    base_keys: Entries, shared_fields: Entries, closing_line_keys: Sequence[str]
) -> dict[str, str]:
    for name in closing_line_keys:
        if name not in shared_fields:
            raise GenerationError(
                f"{STANDARD}: closing line key `{name}` is not described in shared_fields"
            )
    return {"record": _table("Key", base_keys), "shared_fields": _table("Field", shared_fields)}


def _replace_region(text: str, region: str, table: str) -> str:
    start, end = _start_marker(region), _end_marker(region)
    before, found_start, rest = text.partition(start)
    _, found_end, after = rest.partition(end)
    if not (found_start and found_end):
        raise GenerationError(
            f"{DOCUMENT}: the region `{region}` lacks its {start!r} or {end!r} marker"
        )
    return f"{before}{start}\n\n{table}\n\n{end}{after}"


def main(arguments: Sequence[str], root: Path = REPOSITORY) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        CHECK_FLAG, action="store_true", help="fail instead of writing when the document is stale"
    )
    check = parser.parse_args(arguments).check
    document = root / DOCUMENT
    current = document.read_text(encoding="utf-8")
    try:
        rules = json.loads((root / STANDARD).read_text(encoding="utf-8"))
        generated = current
        regions = _regions(rules["base_keys"], rules["shared_fields"], rules["closing_line_keys"])
        for region, table in regions.items():
            generated = _replace_region(generated, region, table)
    except GenerationError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    if generated == current:
        return 0
    if check:
        sys.stderr.write(f"{DOCUMENT} differs from {STANDARD}; run {COMMAND} to regenerate it\n")
        return 1
    document.write_text(generated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
