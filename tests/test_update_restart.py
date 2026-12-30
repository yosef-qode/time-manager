"""The Restart button in the update notice: what it does, and when it refuses."""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _service(tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessSource
    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessSource())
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


def _offer(window):
    from app.core.update import ReleaseInfo
    info = ReleaseInfo(version="9.9.9", url="https://example.invalid/x.zip",
                       sha256="0" * 64, size=1)
    window._show_update_offer(info)
    window._finish_update(info)


def test_a_staged_update_offers_a_restart_not_a_dead_end(window):
    from app.i18n import tr
    _offer(window)
    assert window.update_button.isHidden() is False
    assert window.update_button.text() == tr("update.restart")
    assert window.update_button.isEnabled()


def test_a_running_sitting_turns_the_restart_off_and_says_why(window, monkeypatch):
    from app.i18n import tr

    _offer(window)
    monkeypatch.setattr(window.service, "snapshot",
                        lambda: SimpleNamespace(study_active={"id": 1}))
    window._update_restart_enabled()
    assert window.update_button.isEnabled() is False
    # The reason is a sentence he can read, not only a tooltip.
    assert window.update_label.text() == tr("update.restart_wait")
    # A restart pressed while a sitting runs must start nothing and quit nothing.
    import subprocess

    from app.core import update as update_mod

    spawned, quits = [], []
    monkeypatch.setattr(update_mod, "staged_launch_target", lambda *a, **k: None)
    monkeypatch.setattr(subprocess, "Popen",
                        lambda argv, **kw: spawned.append(argv) or SimpleNamespace())
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.instance",
                        staticmethod(lambda: SimpleNamespace(quit=lambda: quits.append(True))))
    window._restart_into_update()
    assert spawned == [] and quits == []


def test_the_restart_starts_the_new_exe_on_disk_and_quits(window, monkeypatch, tmp_path):
    import subprocess

    from app.core import update as update_mod

    staged = tmp_path / "9.9.9"
    staged.mkdir()
    (staged / "TimeManagerTray.exe").write_bytes(b"stub")
    (staged / "_internal").mkdir()
    (staged / "_internal" / "python311.dll").write_bytes(b"payload")
    monkeypatch.setattr(update_mod, "staged_launch_target", lambda *a, **k: staged)
    _offer(window)

    spawned = []
    monkeypatch.setattr(subprocess, "Popen",
                        lambda argv, **kw: spawned.append((argv, kw)) or SimpleNamespace())
    quits = []
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.instance",
                        staticmethod(lambda: SimpleNamespace(quit=lambda: quits.append(True))))
    window._restart_into_update()
    assert spawned, "nothing was started"
    argv, kwargs = spawned[0]
    assert argv[0].endswith("TimeManagerTray.exe")
    assert str(staged) in argv[0]
    assert quits == [True]


def test_no_staged_build_says_it_failed_instead_of_quitting(window, monkeypatch):
    from app.core import update as update_mod
    from app.i18n import tr

    _offer(window)
    monkeypatch.setattr(update_mod, "staged_launch_target", lambda *a, **k: None)
    quits = []
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.instance",
                        staticmethod(lambda: SimpleNamespace(quit=lambda: quits.append(True))))
    window._restart_into_update()
    assert quits == []
    assert window.update_title.text() == tr("update.failed")
