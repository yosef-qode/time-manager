"""The notes the build publishes into version.json.

The app shows these under «إيه الجديد», so the one thing this must never do is
invent one: a version with nothing written down yields an empty list.
"""

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_notes.py"

CHANGELOG = """# Changelog

Intro paragraph that is not a note.

## Unreleased

- a thing not shipped yet

## 1.8.29

- first note
- second note
  with a wrapped line

## 1.8.28

- older note
"""


def _notes(version, text=CHANGELOG):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import release_notes
    finally:
        sys.path.pop(0)
    return release_notes.notes_for(text, version)


def test_the_section_for_the_version_is_what_comes_back():
    assert _notes("1.8.29") == ["first note", "second note"]


def test_a_leading_v_is_accepted():
    assert _notes("v1.8.28") == ["older note"]


def test_a_version_with_no_section_falls_back_to_unreleased():
    assert _notes("1.9.0") == ["a thing not shipped yet"]


def test_nothing_written_down_is_an_empty_list_not_an_error():
    assert _notes("1.8.29", "# Changelog\n\n## 1.8.29\n\nNo bullets here.\n") == []


def test_the_command_line_prints_json_for_the_build():
    """The build pipes this straight into dist/release-notes.json."""
    import json

    out = subprocess.run([sys.executable, str(SCRIPT), "1.8.29", "--json"],
                         capture_output=True, text=True, check=True)
    parsed = json.loads(out.stdout)
    assert isinstance(parsed, list) and parsed
    assert parsed[0] == _notes(
        "1.8.29", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))[0]


def test_the_repository_changelog_has_notes_for_the_next_build():
    """The feed's notes for the next release must not be empty by accident."""
    assert _notes("0.0.0", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
