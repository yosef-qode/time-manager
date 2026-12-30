#!/usr/bin/env python3
"""The release notes for one version, read from CHANGELOG.md.

The Windows build job runs this and leaves the result next to the portable zip;
the publish job writes it into version.json, which is what the app shows under
«إيه الجديد» / "What is new". Keeping the notes in the repository rather than in
the GitHub release body means the app can read them without a second request.

Each version carries both languages, one block each:

    ## 1.8.29

    ### العربية
    - ...

    ### English
    - ...

    python scripts/release_notes.py 1.8.29 --json
    -> {"ar": ["...", "..."], "en": ["...", "..."]}

A version with no section of its own falls back to the `Unreleased` section, so
a build made from main still has notes. A block nobody wrote comes back empty
and the app falls back to the other language, which beats refusing the feed over
a missing paragraph. Bullets that sit above any language subheading are read as
Arabic: that is the shape this file had before it was bilingual.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
FALLBACK_HEADINGS = ("unreleased",)
#: Subheading -> language key. Matching is case-insensitive on the first word.
LANGUAGES = {"العربية": "ar", "عربي": "ar", "arabic": "ar", "ar": "ar",
             "english": "en", "en": "en"}
DEFAULT_LANGUAGE = "ar"


def _heading_key(line: str) -> str:
    """`## v1.8.29 - something` -> `1.8.29`; anything else, lowercased."""
    title = line.lstrip("#").strip()
    first = title.split()[0] if title.split() else ""
    return first.lower().lstrip("v")


def _language_key(line: str) -> str:
    title = line.lstrip("#").strip().split()
    return LANGUAGES.get(title[0].lower(), "") if title else ""


def notes_for(text: str, version: str) -> dict[str, list[str]]:
    """{"ar": [...], "en": [...]} for this version, in file order."""
    wanted = [version.strip().lower().lstrip("v")] + list(FALLBACK_HEADINGS)
    for key in wanted:
        found: dict[str, list[str]] = {"ar": [], "en": []}
        inside = False
        language = DEFAULT_LANGUAGE
        for line in text.splitlines():
            if line.startswith("## "):
                if inside:
                    break               # next version: this one is done
                inside = _heading_key(line) == key
                language = DEFAULT_LANGUAGE
                continue
            if not inside:
                continue
            if line.startswith("### "):
                language = _language_key(line) or language
                continue
            stripped = line.strip()
            if stripped.startswith(("- ", "* ")):
                found[language].append(stripped[2:].strip())
        if found["ar"] or found["en"]:
            return found
    return {"ar": [], "en": []}


def _stdout_utf8() -> None:
    """Print the notes as UTF-8 whatever the console thinks it is.

    The notes are Arabic and English, and the Windows build step runs this with
    no UTF-8 console: printing them to a cp1252 stdout raised UnicodeEncodeError
    and failed the release over a bullet. The bytes the feed wants are UTF-8 in
    any case, so the stream is told that instead of being trusted.
    """
    stream = getattr(sys, "stdout", None)
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError):  # a pipe that cannot be re-encoded
            pass


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[1].strip():
        print("usage: release_notes.py <version> [--json]", file=sys.stderr)
        return 2
    _stdout_utf8()
    version = argv[1]
    as_json = "--json" in argv[2:]
    text = CHANGELOG.read_text(encoding="utf-8") if CHANGELOG.is_file() else ""
    notes = notes_for(text, version)
    if as_json:
        print(json.dumps(notes, ensure_ascii=False))
    else:
        for language in ("ar", "en"):
            for item in notes[language]:
                print(f"[{language}] {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
