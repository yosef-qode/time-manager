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
def test_a_launch_repairs_both_pointers(monkeypatch, tmp_path):
    """`_add_to_start_menu` is what runs before any widget exists."""
    from types import SimpleNamespace

    from app.ui.qt import app as app_module

    called: list[tuple[str, object]] = []

    monkeypatch.setattr(shortcuts, "sync_with_setting",
                        lambda enabled, **kw: called.append(("shortcut", enabled)))
    monkeypatch.setattr(startup, "sync_with_setting",
                        lambda enabled, **kw: called.append(("run", enabled)))

    service = SimpleNamespace(settings=SimpleNamespace(
        start_menu_shortcut=True, launch_at_startup=True))
    app_module._add_to_start_menu(service)
    assert called == [("shortcut", True), ("run", True)]


def test_autostart_off_leaves_the_run_key_alone(monkeypatch):
    """A Run entry he made himself is not deleted by a launch."""
    from types import SimpleNamespace

    from app.ui.qt import app as app_module

    called: list[tuple[str, object]] = []
    monkeypatch.setattr(shortcuts, "sync_with_setting",
                        lambda enabled, **kw: called.append(("shortcut", enabled)))
    monkeypatch.setattr(startup, "sync_with_setting",
                        lambda enabled, **kw: called.append(("run", enabled)))

    service = SimpleNamespace(settings=SimpleNamespace(
        start_menu_shortcut=True, launch_at_startup=False))
    app_module._add_to_start_menu(service)
    assert called == [("shortcut", True)]
