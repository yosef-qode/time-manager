#!/usr/bin/env python3
"""The release notes for one version, read from CHANGELOG.md.

The Windows build job runs this and leaves the result next to the portable zip;
the publish job writes those lines into version.json, which is what the app
shows under «إيه الجديد». Keeping the notes in the repository rather than in the
GitHub release body means the app can read them without a second request.

    python scripts/release_notes.py 1.8.29 --json   -> ["one line", "another"]
    python scripts/release_notes.py 1.8.29          -> one line per bullet

A version with no section of its own falls back to the `Unreleased` section, so
a build made from main still has notes. Nothing written down is not an error:
the list comes back empty and the app says so, instead of the build failing over
a missing paragraph.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
FALLBACK_HEADINGS = ("unreleased",)


def _heading_key(line: str) -> str:
    """`## v1.8.29 - something` -> `1.8.29`; anything else, lowercased."""
    title = line.lstrip("#").strip()
    first = title.split()[0] if title.split() else ""
    return first.lower().lstrip("v")


def notes_for(text: str, version: str) -> list[str]:
    """The bullet lines under this version's heading, in file order."""
    wanted = [version.strip().lower().lstrip("v")] + list(FALLBACK_HEADINGS)
    for key in wanted:
        items: list[str] = []
        inside = False
        for line in text.splitlines():
            if line.startswith("## "):
                if inside:
                    break               # next section: this one is done
                inside = _heading_key(line) == key
                continue
            if not inside:
                continue
            stripped = line.strip()
            if stripped.startswith(("- ", "* ")):
                items.append(stripped[2:].strip())
        if items:
            return items
    return []


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[1].strip():
        print("usage: release_notes.py <version> [--json]", file=sys.stderr)
        return 2
    version = argv[1]
    as_json = "--json" in argv[2:]
    text = CHANGELOG.read_text(encoding="utf-8") if CHANGELOG.is_file() else ""
    items = notes_for(text, version)
    if as_json:
        print(json.dumps(items, ensure_ascii=False))
    else:
        for item in items:
            print(f"- {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
