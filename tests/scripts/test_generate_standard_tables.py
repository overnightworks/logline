"""The generator of the standard's tables from `standard.json`, driven against a scenario root."""

import json
import runpy
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import generate_standard_tables

pytestmark = pytest.mark.integration

_STANDARD = {
    "base_keys": {"ts": {"type": "string", "use": "the instant"}},
    "closing_line_keys": ["span_id"],
    "shared_fields": {
        "span_id": {"type": "16 hex digits", "use": "the span a line closes"},
        "ip": {"class": "person", "type": "string", "use": "the client address"},
    },
}
_START = "<!-- generated from src/logline/standard.json by scripts/generate_standard_tables.py: "
_DOCUMENT = f"""# Title

Prose before.

{_START}record -->
a stale table
<!-- end generated: record -->

Prose between.

{_START}shared_fields -->
<!-- end generated: shared_fields -->

Prose after.
"""
_OUTSIDE_THE_REGIONS = (
    "# Title\n\nProse before.\n\n",
    "\n\nProse between.\n\n",
    "\n\nProse after.\n",
)


def _scenario(root: Path) -> Path:
    (root / "src/logline").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "src/logline/standard.json").write_text(json.dumps(_STANDARD), encoding="utf-8")
    (root / "docs/logging-standard.md").write_text(_DOCUMENT, encoding="utf-8")
    return root


type _Rules = dict[str, Any]


def _no_edit(_root: Path) -> None:
    return None


def _edit_document(root: Path, old: str, new: str) -> None:
    document = root / "docs/logging-standard.md"
    document.write_text(document.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def _document_edit(old: str, new: str) -> Callable[[Path], None]:
    return lambda root: _edit_document(root, old, new)


def _edit_standard(root: Path, edit: Callable[[_Rules], object]) -> None:
    path = root / "src/logline/standard.json"
    rules = json.loads(path.read_text(encoding="utf-8"))
    edit(rules)
    path.write_text(json.dumps(rules), encoding="utf-8")


def _standard_edit(edit: Callable[[_Rules], object]) -> Callable[[Path], None]:
    return lambda root: _edit_standard(root, edit)


def test_writing_renders_both_regions_and_keeps_the_text_outside_them(tmp_path: Path) -> None:
    root = _scenario(tmp_path)

    assert generate_standard_tables.main([], root) == 0

    document = (root / "docs/logging-standard.md").read_text(encoding="utf-8")
    assert "| `ts` | string | the instant |" in document
    assert "| `ip` | string | the client address |" in document
    assert "a stale table" not in document
    assert all(text in document for text in _OUTSIDE_THE_REGIONS)
    assert document.startswith(_OUTSIDE_THE_REGIONS[0])
    assert document.endswith(_OUTSIDE_THE_REGIONS[2])


def test_writing_a_current_document_changes_nothing(tmp_path: Path) -> None:
    root = _scenario(tmp_path)
    generate_standard_tables.main([], root)
    current = (root / "docs/logging-standard.md").read_bytes()

    assert generate_standard_tables.main([], root) == 0
    assert (root / "docs/logging-standard.md").read_bytes() == current


@pytest.mark.parametrize(
    ("arrange", "arguments", "exit_code", "message"),
    [
        pytest.param(_no_edit, ["--check"], 0, "", id="a_current_document_is_green"),
        pytest.param(
            _document_edit("the instant", "an instant"),
            ["--check"],
            1,
            "run scripts/generate_standard_tables.py",
            id="a_document_edit_inside_a_region_is_red",
        ),
        pytest.param(
            _standard_edit(lambda rules: rules["base_keys"]["ts"].update(use="another")),
            ["--check"],
            1,
            "run scripts/generate_standard_tables.py",
            id="a_standard_edit_is_red",
        ),
        pytest.param(
            _document_edit(": record -->", " -->"),
            [],
            1,
            "`record`",
            id="a_missing_start_marker_is_red_when_writing",
        ),
        pytest.param(
            _document_edit("<!-- end generated: shared_fields -->", ""),
            ["--check"],
            1,
            "`shared_fields`",
            id="a_missing_end_marker_is_red_when_checking",
        ),
        pytest.param(
            _standard_edit(lambda rules: rules["base_keys"]["ts"].pop("use")),
            ["--check"],
            1,
            "`ts` has no 'use'",
            id="a_base_key_without_a_use_is_red",
        ),
        pytest.param(
            _standard_edit(lambda rules: rules["shared_fields"]["ip"].pop("type")),
            [],
            1,
            "`ip` has no 'type'",
            id="a_shared_field_without_a_type_is_red",
        ),
        pytest.param(
            _standard_edit(lambda rules: rules["base_keys"]["ts"].update(type="a | b")),
            [],
            1,
            "`ts` has a `|` or a line break in its type",
            id="a_pipe_in_a_type_is_red",
        ),
        pytest.param(
            _standard_edit(lambda rules: rules["shared_fields"]["ip"].update(use="one\ntwo")),
            ["--check"],
            1,
            "`ip` has a `|` or a line break in its use",
            id="a_line_break_in_a_use_is_red",
        ),
        pytest.param(
            _standard_edit(lambda rules: rules["closing_line_keys"].append("parent_span_id")),
            ["--check"],
            1,
            "`parent_span_id`",
            id="a_closing_line_key_without_a_description_is_red",
        ),
    ],
)
def test_checking_and_writing_exit_by_what_the_files_hold(
    arrange: Callable[[Path], None],
    arguments: list[str],
    exit_code: int,
    message: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _scenario(tmp_path)
    generate_standard_tables.main([], root)
    arrange(root)
    before = (root / "docs/logging-standard.md").read_bytes()
    capsys.readouterr()

    assert generate_standard_tables.main(arguments, root) == exit_code
    assert message in capsys.readouterr().err
    assert (root / "docs/logging-standard.md").read_bytes() == before


def test_the_command_line_checks_the_committed_document(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["generate_standard_tables.py", "--check"])

    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(generate_standard_tables.__file__, run_name="__main__")

    assert exit_.value.code == 0


def test_the_regeneration_command_the_failure_names_runs_as_written() -> None:
    command = generate_standard_tables.REPOSITORY / generate_standard_tables.COMMAND

    assert subprocess.run([command, "--check"], check=False).returncode == 0
