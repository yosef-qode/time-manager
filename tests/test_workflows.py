"""Guards on the GitHub workflow files: what may write, and what may run.

Plain text checks on purpose: PyYAML is not a dependency of this project, and
these rules are simple enough to state as text.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
USES = re.compile(r"^\s*(?:- )?uses:\s*(\S+)", re.MULTILINE)
PINNED = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w.-]+)*@[0-9a-f]{40}$")


def _workflows():
    return sorted(WORKFLOWS.glob("*.yml"))


def test_every_action_is_pinned_to_a_commit_sha():
    unpinned = []
    for path in _workflows():
        for ref in USES.findall(path.read_text(encoding="utf-8")):
            if not PINNED.match(ref):
                unpinned.append(f"{path.name}: {ref}")
    assert unpinned == [], "actions must be pinned to a full commit SHA: " + ", ".join(unpinned)


def test_only_the_publish_job_can_write_to_contents():
    for path in _workflows():
        text = path.read_text(encoding="utf-8")
        writes = [m.start() for m in re.finditer(r"contents:\s*write", text)]
        if not writes:
            continue
        publish_at = text.find("\n  publish:")
        assert publish_at != -1, f"{path.name} grants write but has no publish job"
        for at in writes:
            assert at > publish_at, f"{path.name}: contents: write outside the publish job"


def test_the_windows_build_is_read_only_until_publish():
    text = (WORKFLOWS / "windows-build.yml").read_text(encoding="utf-8")
    top = text.split("\njobs:", 1)[0]
    assert "contents: read" in top
    assert "contents: write" not in top
    build = text.split("\n  build:", 1)[1].split("\n  publish:", 1)[0]
    assert "contents: write" not in build
    assert "needs: build" in text
