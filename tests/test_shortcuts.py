"""The portable build's Start-menu shortcut: per-user, quiet, and removable.

Nothing here touches a real Start menu: every test injects its own `appdata`,
and the Windows-only .lnk writer is replaced by a creator that writes a file.
The one thing that cannot be proven here is that the COM code produces a .lnk
Windows accepts - that is `--shortcut-selftest` on the Windows gate.
"""

import os

from app.windows import shortcuts


def _creator(path, target, arguments, description):
    path.write_text(f"{target}|{arguments}|{description}", encoding="utf-8")
    return True


def test_first_run_creates_one_per_user_shortcut(tmp_path):
    appdata = tmp_path / "Roaming"
    made = shortcuts.ensure(True, appdata=appdata, creator=_creator, platform_ok=True)
    assert made is True
    link = shortcuts.shortcut_path(appdata=appdata)
    assert link.is_file()
    # Per-user, under %APPDATA%, never ProgramData and never all-users.
    assert "Microsoft" in str(link) and "Start Menu" in str(link)
    assert str(appdata) in str(link)
    assert "ProgramData" not in str(link)
    target, arguments, description = link.read_text(encoding="utf-8").split("|")
    assert target == shortcuts.launch_target()[0]
    assert description


def test_a_second_run_rewrites_the_same_one_shortcut(tmp_path):
    """One shortcut, rewritten in place.

    It used to be "it exists, leave it", which is how an update left him with a
    shortcut pointing at the build that had just been replaced. Rewriting is
    what keeps the pointer true, so a second run does something on purpose.
    """
    appdata = tmp_path / "Roaming"
    assert shortcuts.ensure(True, appdata=appdata, creator=_creator, platform_ok=True) is True
    assert shortcuts.ensure(True, appdata=appdata, creator=_creator, platform_ok=True) is True
    links = list((appdata).rglob("*.lnk"))
    assert len(links) == 1
    assert not list((appdata).rglob("*.new"))  # the replacement is not left behind


def test_turning_it_off_removes_it_and_it_stays_gone(tmp_path):
    appdata = tmp_path / "Roaming"
    shortcuts.ensure(True, appdata=appdata, creator=_creator, platform_ok=True)
    link = shortcuts.shortcut_path(appdata=appdata)
    assert link.is_file()
    assert shortcuts.ensure(False, appdata=appdata, creator=_creator, platform_ok=True) is True
    assert not link.exists()
    # Off stays off: nothing puts it back.
    assert shortcuts.ensure(False, appdata=appdata, creator=_creator, platform_ok=True) is False
    assert not link.exists()


def test_a_failure_is_logged_and_never_raised(tmp_path, caplog):
    appdata = tmp_path / "Roaming"

    def boom(path, target, arguments, description):
        raise OSError("the folder is locked")

    assert shortcuts.ensure(True, appdata=appdata, creator=boom, platform_ok=True) is False
    assert not shortcuts.shortcut_path(appdata=appdata).exists()
    assert any("Start menu shortcut" in r.message for r in caplog.records)


def test_a_creator_that_reports_failure_is_reported_not_hidden(tmp_path, caplog):
    appdata = tmp_path / "Roaming"

    def refused(path, target, arguments, description):
        return False

    assert shortcuts.ensure(True, appdata=appdata, creator=refused, platform_ok=True) is False
    assert any("was not created" in r.message for r in caplog.records)


def test_off_windows_it_is_a_clean_no_op(tmp_path):
    appdata = tmp_path / "Roaming"
    assert shortcuts.ensure(True, appdata=appdata, creator=_creator, platform_ok=False) is False
    assert not (appdata / "Microsoft").exists()
    assert shortcuts.ensure(False, appdata=appdata, creator=_creator, platform_ok=False) is False


def test_the_real_platform_is_respected(tmp_path):
    """On this machine (Linux) the default platform check must say no."""
    appdata = tmp_path / "Roaming"
    if os.name == "nt":  # pragma: no cover - the Windows gate runs the real path
        return
    assert shortcuts.ensure(True, appdata=appdata, creator=_creator) is False
    assert not appdata.exists()


def test_the_shortcut_path_is_where_windows_looks(tmp_path):
    link = shortcuts.shortcut_path(appdata=tmp_path)
    assert link.name == "TimeManager.lnk"
    assert link.parent.name == "Programs"
    assert link.parent.parent.name == "Start Menu"
    assert link.parent.parent.parent.name == "Windows"
