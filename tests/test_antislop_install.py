"""The antislop rulebook is installed, at one recorded version.

He asked for it in the repo and applied from now on, so the pieces that make
it usable are checked here: the core file, the six skill folders we chose, the
pointer block in the entry file, and the version we installed.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("antislop", "antislop-ui", "antislop-copywriting", "antislop-human",
          "antislop-layoutmobile", "antislop-code")


def test_the_core_file_is_at_the_root():
    core = ROOT / "antislop.md"
    assert core.is_file()
    text = core.read_text(encoding="utf-8")
    assert text.startswith("# antislop")
    # The rules themselves, not a stub pointing somewhere else.
    assert "Hard Gate" in text and "Delivery Gate" in text


def test_the_six_skill_folders_are_here_and_none_is_empty():
    for name in SKILLS:
        folder = ROOT / "skills" / name
        assert folder.is_dir(), name
        skill = folder / "SKILL.md"
        assert skill.is_file(), name
        assert skill.stat().st_size > 200, name
    # antislop-human carries its contrast checker; we do not ship the pixel
    # skill because we never clone a page from a reference.
    assert (ROOT / "skills" / "antislop-human" / "contrast-check.py").is_file()
    assert not (ROOT / "skills" / "antislop-pixel").exists()


def test_the_installed_version_is_recorded():
    version = (ROOT / "skills" / "VERSION").read_text(encoding="utf-8").strip()
    assert version == "4.1.4"
    # ...and the skill folder agrees with it.
    own = (ROOT / "skills" / "antislop" / "VERSION").read_text(encoding="utf-8").strip()
    assert own == version


def test_the_entry_file_points_at_the_core_and_the_skills():
    entry = ROOT / "AGENTS.md"
    assert entry.is_file()
    text = entry.read_text(encoding="utf-8")
    assert "<!-- antislop:start -->" in text and "<!-- antislop:end -->" in text
    assert "`antislop.md`" in text
    for name in SKILLS:
        assert f"skills/{name}/SKILL.md" in text, name
    assert "antislop-pixel" not in text.split("<!-- antislop:start -->")[1]
    # The version is named where a reader will see it.
    assert "4.1.4" in text
    # The desktop caveat is part of the install, not an afterthought.
    assert "Qt desktop" in text


def test_the_license_travels_with_the_rules():
    license_file = ROOT / "antislop-LICENSE"
    assert license_file.is_file()
    assert "MIT License" in license_file.read_text(encoding="utf-8")
