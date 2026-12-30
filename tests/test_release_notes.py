"""The notes the build publishes into version.json.

The app shows these under «إيه الجديد» / "What is new", in the app's own
language, so the one thing this must never do is invent one: a version with
nothing written down yields empty lists and the app says so.
"""

from pathlib import Path
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_notes.py"

CHANGELOG = """# Changelog

Intro paragraph that is not a note.

## Unreleased

### العربية

- not shipped yet

### English

- a thing not shipped yet

## 1.8.29

### العربية

- first note
- second note

### English

- first note in english

## 1.8.28

- older note, from before the file was bilingual
"""


def _notes(version, text=CHANGELOG):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import release_notes
    finally:
        sys.path.pop(0)
    return release_notes.notes_for(text, version)


def test_both_languages_come_back_for_the_version():
    notes = _notes("1.8.29")
    assert notes["ar"] == ["first note", "second note"]
    assert notes["en"] == ["first note in english"]


def test_a_leading_v_is_accepted():
    assert _notes("v1.8.29")["en"] == ["first note in english"]


def test_a_version_with_no_section_falls_back_to_unreleased():
    notes = _notes("1.9.0")
    assert notes["ar"] == ["not shipped yet"]
    assert notes["en"] == ["a thing not shipped yet"]


def test_bullets_from_before_the_file_was_bilingual_read_as_arabic():
    notes = _notes("1.8.28")
    assert notes["ar"] == ["older note, from before the file was bilingual"]
    assert notes["en"] == []


def test_nothing_written_down_is_empty_lists_not_an_error():
    assert _notes("1.8.29", "# Changelog\n\n## 1.8.29\n\nNothing here.\n") == {
        "ar": [], "en": []}


def test_the_command_line_prints_both_languages_as_json():
    """The build pipes this straight into dist/release-notes.json."""
    out = subprocess.run([sys.executable, str(SCRIPT), "1.8.29", "--json"],
                         capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    parsed = json.loads(out.stdout)
    assert set(parsed) == {"ar", "en"}
    repo = _notes("1.8.29", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert parsed["ar"] == repo["ar"] and parsed["en"] == repo["en"]


def test_the_repository_changelog_is_bilingual_for_the_version_being_built():
    """A release that ships one language by accident is a silent regression."""
    from app import __version__

    notes = _notes(__version__, (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert notes["ar"] and notes["en"]


def test_the_command_line_survives_a_console_that_cannot_print_arabic():
    """The Windows build step has no UTF-8 console: cp1252 used to kill it."""
    import os

    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    out = subprocess.run([sys.executable, str(SCRIPT), "1.8.29", "--json"],
                         capture_output=True, text=True, check=False, env=env)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["ar"]
