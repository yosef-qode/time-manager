"""An update must not take the Start-menu entry and autostart with it (1.8.19).

He reported it plainly: every update removes the app from the Start menu and
from startup, so he has to find the exe and set both up again.

The cause is not the updater deleting anything. An update is staged into its
own versioned folder and the app relaunches from there, so the .lnk and the
HKCU Run entry - both absolute paths written once - pointed at a folder that
`prune_staged` then removed. And the shortcut code refused to touch a shortcut
that already existed, so the dead pointer stayed dead.

These tests hold the two halves shut: the shortcut is rewritten on every launch
with the exe that is running now, and the Run entry is refreshed on every launch
while autostart is on.
"""

import sys

import pytest

from app.windows import shortcuts, startup


def _creator(targets):
    def make(path, target, arguments, description):
        targets.append(target)
        path.write_text(f"{target}|{arguments}|{description}", encoding="utf-8")
        return True

    return make


def _target_of(appdata):
    link = shortcuts.shortcut_path(appdata=appdata)
    return link.read_text(encoding="utf-8").split("|")[0]


# --------------------------------------------------------------- the shortcut
def test_an_update_rewrites_the_shortcut_to_the_new_exe(tmp_path, monkeypatch):
    appdata = tmp_path / "Roaming"
    made: list[str] = []
    old = str(tmp_path / "updates" / "1.8.18" / "TimeManagerTray.exe")
    new = str(tmp_path / "updates" / "1.8.19" / "TimeManagerTray.exe")

    monkeypatch.setattr(shortcuts, "launch_target", lambda: (old, ""))
    assert shortcuts.ensure(True, appdata=appdata, creator=_creator(made), platform_ok=True)
    assert _target_of(appdata) == old

    # The next launch runs from the new folder, which is what the old rule
    # ignored: it saw an existing .lnk and did nothing.
    monkeypatch.setattr(shortcuts, "launch_target", lambda: (new, ""))
    assert shortcuts.ensure(True, appdata=appdata, creator=_creator(made), platform_ok=True)
    assert _target_of(appdata) == new
    assert made == [old, new]


def test_a_failed_rewrite_leaves_the_working_shortcut_in_place(tmp_path):
    appdata = tmp_path / "Roaming"
    shortcuts.ensure(True, appdata=appdata, creator=_creator([]), platform_ok=True)
    before = _target_of(appdata)

    def refuse(path, target, arguments, description):
        return False

    assert shortcuts.ensure(True, appdata=appdata, creator=refuse, platform_ok=True) is False
    assert _target_of(appdata) == before       # the old one still works
    assert not list(appdata.rglob("*.new"))    # and nothing is left half-written


# ------------------------------------------------------------- the Run entry
class _Key:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeWinReg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values: dict[str, str] = {}
        self.writes: list[str] = []

    def CreateKeyEx(self, root, path, reserved, access):
        return _Key()

    def OpenKey(self, root, path, reserved, access):
        return _Key()

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value
        self.writes.append(value)

    def QueryValueEx(self, key, name):
        return (self.values[name], self.REG_SZ)


def test_the_run_entry_follows_the_exe_after_an_update(monkeypatch, tmp_path):
    fake = _FakeWinReg()
    monkeypatch.setattr(sys, "executable", str(tmp_path / "updates" / "1.8.18" / "TimeManagerTray.exe"))
    assert startup.enable(winreg=fake) is True
    first = fake.values[startup.APP_NAME]
    assert "1.8.18" in first

    monkeypatch.setattr(sys, "executable", str(tmp_path / "updates" / "1.8.19" / "TimeManagerTray.exe"))
    assert startup.enable(winreg=fake) is True
    second = fake.values[startup.APP_NAME]
    assert "1.8.19" in second and second != first


# --------------------------------------------------------- the launch itself
def _launch(monkeypatch, *, startup_on=True, start_menu=True, desktop=True,
            stored=""):
    """Run the per-launch sync with fakes, and report what it did."""
    from types import SimpleNamespace

    from app.ui.qt import app as app_module

    done: list[tuple[str, object]] = []
    monkeypatch.setattr(shortcuts, "sync_with_setting",
                        lambda enabled, **kw: done.append(("start_menu", enabled)))
    monkeypatch.setattr(shortcuts, "ensure_desktop",
                        lambda enabled, **kw: done.append(("desktop", enabled)))
    monkeypatch.setattr(startup, "sync_with_setting",
                        lambda enabled, **kw: done.append(("run", enabled)))

    db = _FakeDB()
    if stored:
        db.values["last_exe_path"] = stored
    service = SimpleNamespace(settings=SimpleNamespace(
        start_menu_shortcut=start_menu, desktop_shortcut=desktop,
        launch_at_startup=startup_on), db=db)
    app_module._add_to_start_menu(service)
    return done, db


def test_a_launch_rewrites_every_pointer_it_owns(monkeypatch):
    done, db = _launch(monkeypatch)
    assert done == [("start_menu", True), ("desktop", True), ("run", True)]
    assert db.values["last_exe_path"]      # so the next move is visible


def test_autostart_off_leaves_the_run_key_alone(monkeypatch):
    """A Run entry he made himself is not deleted by a launch."""
    done, _ = _launch(monkeypatch, startup_on=False)
    assert ("run", True) not in done


def test_the_desktop_icon_is_not_forced_on_him(monkeypatch):
    done, _ = _launch(monkeypatch, desktop=False)
    assert ("desktop", True) not in done


def test_a_moved_folder_still_rewrites_the_pointers(monkeypatch):
    """The update case: a new folder, the same repair."""
    done, db = _launch(monkeypatch, stored=r"C:\Apps\TM-1.8.25\TimeManagerTray.exe")
    assert ("start_menu", True) in done
    assert ("desktop", True) in done
    assert ("run", True) in done
    assert db.values["last_exe_path"] != r"C:\Apps\TM-1.8.25\TimeManagerTray.exe"


# ------------------------------------------------- and when the folder moved
class _FakeDB:
    def __init__(self, **values):
        self.values = dict(values)

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        self.values[key] = value


def test_the_desktop_entry_is_written_for_the_running_exe(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    made: list[str] = []
    new = str(tmp_path / "Apps" / "1.8.26" / "TimeManagerTray.exe")
    monkeypatch.setattr(shortcuts, "launch_target", lambda: (new, ""))

    assert shortcuts.ensure_desktop(True, home=home, creator=_creator(made),
                                   platform_ok=True)
    link = shortcuts.desktop_shortcut_path(home=home)
    assert link.read_text(encoding="utf-8").split("|")[0] == new

    # Turning it off removes it, and nothing is left behind.
    assert shortcuts.ensure_desktop(False, home=home, platform_ok=True)
    assert not link.exists()


def test_the_desktop_icon_has_a_stable_name() -> None:
    """The name cannot change per version, or he ends up with two icons."""
    assert shortcuts.desktop_shortcut_path().name == shortcuts.LINK_NAME
