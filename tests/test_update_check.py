"""Checking for updates: on demand, on a timer, and into the build you asked for.

Three things are covered here, all of them from the complaint that the app
"keeps downloading an old update":

* the check runs more than once, and he can run it himself,
* the check always answers - on the latest, newer available, or it failed,
* a restart starts exactly the build that was staged, never a different folder,
* older staged copies are deleted instead of piling up.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _service(tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    return service


@pytest.fixture()
def window(qapp, tmp_path):
    from app.ui.qt.main_window import MainWindow

    service = _service(tmp_path)
    win = MainWindow(service, tray=None)
    yield win
    win.close()
    service.stop()


def _staged(root, version, exe="TimeManagerTray.exe"):
    """A staged build: the exe *and* the PyInstaller payload it needs to boot."""
    folder = root / version
    folder.mkdir(parents=True)
    if exe:
        (folder / exe).write_bytes(b"stub")
        (folder / "_internal").mkdir()
        (folder / "_internal" / "python311.dll").write_bytes(b"payload")
    return folder


def _release(version):
    from app.core.update import ReleaseInfo

    return ReleaseInfo(version=version, url="https://example.invalid/x.zip",
                       sha256="0" * 64, size=1)


# --------------------------------------------------------------- what gets started
def test_the_restart_starts_the_version_that_was_staged(tmp_path):
    """A newer, complete folder must not win over the one he just downloaded."""
    from app.core.update import staged_launch_target

    root = tmp_path / "updates"
    _staged(root, "9.9.9")
    _staged(root, "9.9.10")
    chosen = staged_launch_target("1.0.0", root, prefer="9.9.9")
    assert chosen is not None and chosen.name == "9.9.9"


def test_an_incomplete_staged_build_is_a_failure_not_an_older_start(tmp_path):
    """The old loop: half-unpacked 9.9.9, so it started 9.8.0 and asked again."""
    from app.core.update import staged_launch_target

    root = tmp_path / "updates"
    _staged(root, "9.8.0")
    _staged(root, "9.9.9", exe=None)
    assert staged_launch_target("1.0.0", root, prefer="9.9.9") is None
    # Without a preference the launch-time hand-off still takes what is whole.
    fallback = staged_launch_target("1.0.0", root)
    assert fallback is not None and fallback.name == "9.8.0"


def test_the_window_asks_for_the_version_it_staged(window, monkeypatch):
    from app.core import update as update_mod

    asked = {}

    def fake_target(current, root=None, exe_names=(), *, prefer=None):
        asked["prefer"] = prefer
        return None

    monkeypatch.setattr(update_mod, "staged_launch_target", fake_target)
    window._show_update_offer(_release("9.9.9"))
    window._finish_update(_release("9.9.9"))
    window._restart_into_update()
    assert asked["prefer"] == "9.9.9"


# --------------------------------------------------------------------- pruning
def test_staging_drops_the_copies_it_replaced(tmp_path):
    from app.core.update import prune_staged

    root = tmp_path / "updates"
    _staged(root, "9.8.0")
    _staged(root, "9.9.0")
    _staged(root, "9.9.9")
    removed = prune_staged(root, keep="9.9.9")
    assert sorted(removed) == ["9.8.0", "9.9.0"]
    assert [child.name for child in root.iterdir()] == ["9.9.9"]


def test_pruning_without_a_keep_leaves_only_the_newest(tmp_path):
    from app.core.update import prune_staged

    root = tmp_path / "updates"
    _staged(root, "9.8.0")
    _staged(root, "9.9.9")
    assert prune_staged(root) == ["9.8.0"]
    assert [child.name for child in root.iterdir()] == ["9.9.9"]


# ---------------------------------------------------------------- the check itself
def test_the_check_runs_again_after_launch(window):
    from app.ui.qt.main_window import UPDATE_RECHECK_MS

    assert window.update_timer.isActive()
    assert window.update_timer.interval() == UPDATE_RECHECK_MS


@pytest.fixture()
def dialog(qapp, tmp_path):
    from app.ui.qt.settings_dialog import SettingsDialog

    service = _service(tmp_path)
    dlg = SettingsDialog(service, parent=None)
    yield dlg
    dlg.close()
    service.stop()


def _run_check(dialog, monkeypatch, info=None, error=None):
    """Press Check now and let the worker thread's signal land."""
    from app.core import update as update_mod

    def fake_feed():
        if error is not None:
            raise error
        return info

    monkeypatch.setattr(update_mod, "fetch_feed", fake_feed)
    dialog.check_updates()
    for _ in range(200):
        if not dialog._checking:
            break
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()
    assert dialog._checking is False, "the check never came back"


def test_checking_when_nothing_is_newer_says_so(dialog, monkeypatch):
    from app import __version__
    from app.i18n import tr

    _run_check(dialog, monkeypatch, info=_release(__version__))
    assert dialog.update_status.text() == tr("set.update_current", version=__version__)
    assert dialog.update_check.isEnabled()


def test_checking_finds_a_newer_build_and_offers_it(dialog, monkeypatch):
    from app.i18n import tr

    offered = []
    dialog.update_available.connect(offered.append)
    _run_check(dialog, monkeypatch, info=_release("9.9.9"))
    assert dialog.update_status.text() == tr("set.update_available", version="9.9.9")
    assert [getattr(item, "version", "") for item in offered] == ["9.9.9"]


def test_a_check_that_cannot_reach_github_says_so(dialog, monkeypatch):
    from app.core.update import UpdateError
    from app.i18n import tr

    _run_check(dialog, monkeypatch, error=UpdateError("offline"))
    assert dialog.update_status.text() == tr("set.update_failed")
    assert dialog.update_check.isEnabled()


def test_the_row_names_the_running_version(dialog):
    from app import __version__
    from app.i18n import tr

    assert dialog.update_status.text() == tr("set.update_hint", version=__version__)
    assert dialog.update_check.text() == tr("set.update_check")
    assert dialog.updates_box.title() == tr("set.group_updates")
