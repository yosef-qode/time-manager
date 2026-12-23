"""A staged build is only a build if it can actually boot.

He turned the computer on and got PyInstaller's bootloader dialog: "Failed to
start embedded python interpreter!". A staged folder carried an exe but no
`_internal` payload, was treated as complete, and was handed the next launch.
"""

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _build(root, version, *, exe=True, payload=True, payload_file=True):
    folder = root / version
    folder.mkdir(parents=True)
    if exe:
        (folder / "TimeManagerTray.exe").write_bytes(b"stub")
    if payload:
        inner = folder / "_internal"
        inner.mkdir()
        if payload_file:
            (inner / "python311.dll").write_bytes(b"payload")
    return folder


# ------------------------------------------------------------------ what counts
def test_an_exe_without_its_payload_is_not_a_build(tmp_path):
    from app.core.update import is_bootable, staged_launch_target

    root = tmp_path / "updates"
    _build(root, "9.9.9", payload=False)
    assert is_bootable(root / "9.9.9") is False
    assert staged_launch_target("1.0.0", root) is None


def test_an_empty_payload_folder_is_not_a_build(tmp_path):
    from app.core.update import is_bootable

    root = tmp_path / "updates"
    _build(root, "9.9.9", payload_file=False)
    assert is_bootable(root / "9.9.9") is False


def test_a_whole_build_is(tmp_path):
    from app.core.update import is_bootable, staged_launch_target

    root = tmp_path / "updates"
    _build(root, "9.9.9")
    assert is_bootable(root / "9.9.9") is True
    assert staged_launch_target("1.0.0", root) == root / "9.9.9"


def test_a_half_unpacked_newer_folder_does_not_hide_a_whole_one(tmp_path):
    from app.core.update import staged_launch_target

    root = tmp_path / "updates"
    _build(root, "9.9.9")
    _build(root, "9.9.10", payload=False)
    chosen = staged_launch_target("1.0.0", root)
    assert chosen is not None and chosen.name == "9.9.9"


# -------------------------------------------------------------------- pruning
def test_pruning_never_deletes_the_folder_we_are_running_from(tmp_path, monkeypatch):
    from app.core import update

    root = tmp_path / "updates"
    mine = _build(root, "9.9.9")
    other = _build(root, "9.8.0")
    monkeypatch.setattr(sys, "executable", str(mine / "TimeManagerTray.exe"))
    removed = update.prune_staged(root, keep="9.9.10")
    assert removed == ["9.8.0"]
    assert mine.is_dir() and not other.exists()


def test_pruning_leaves_nothing_half_deleted_under_a_launchable_name(tmp_path):
    """The folder disappears by rename first, so a crash cannot leave an exe
    with no payload behind."""
    from app.core import update

    root = tmp_path / "updates"
    bad = _build(root, "9.9.9", payload=False)
    assert update.prune_staged(root, keep="9.9.10") == ["9.9.9"]
    assert not bad.exists()
    assert list(root.glob("9.9.9*")) == []


def test_a_leftover_from_an_interrupted_prune_is_cleared(tmp_path):
    from app.core import update

    root = tmp_path / "updates"
    _build(root, "9.9.9")
    leftover = root / "9.8.0.deleting"
    leftover.mkdir()
    (leftover / "TimeManagerTray.exe").write_bytes(b"stub")
    update.prune_staged(root, keep="9.9.9")
    assert not leftover.exists()


def test_discarding_refuses_the_running_folder(tmp_path, monkeypatch):
    from app.core import update

    root = tmp_path / "updates"
    mine = _build(root, "9.9.9", payload=False)
    monkeypatch.setattr(sys, "executable", str(mine / "TimeManagerTray.exe"))
    assert update.discard_staged(mine) is False
    assert mine.is_dir()
    monkeypatch.undo()
    assert update.discard_staged(mine) is True
    assert not mine.exists()


# --------------------------------------------------------------- the hand-off
def test_the_entry_point_discards_an_incomplete_staged_build(monkeypatch, tmp_path):
    """It must run the copy that is running, not leave a bootloader dialog."""
    import app.main as main_mod
    from app.core import update

    root = tmp_path / "updates"
    broken = _build(root, "9.9.9", payload=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update, "staged_launch_target", lambda *a, **k: broken)
    monkeypatch.setattr(update, "updates_root", lambda: root)
    spawned = []
    monkeypatch.setattr(main_mod.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))
    assert main_mod._start_staged_build_if_newer() is False
    assert spawned == []
    assert not broken.exists(), "the broken folder is still there to be tried again"


def test_the_restart_button_refuses_an_incomplete_staged_build(qapp, tmp_path, monkeypatch):
    from app.core import update as update_mod
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.main_window import MainWindow
    from app.i18n import tr

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    window = MainWindow(service, tray=None)
    try:
        info = update_mod.ReleaseInfo(version="9.9.9", url="https://example.invalid/x.zip",
                                      sha256="0" * 64, size=1)
        window._show_update_offer(info)
        window._finish_update(info)
        broken = _build(tmp_path / "updates", "9.9.9", payload=False)
        monkeypatch.setattr(update_mod, "staged_launch_target", lambda *a, **k: broken)
        spawned = []
        monkeypatch.setattr("subprocess.Popen", lambda *a, **k: spawned.append(a))
        window._restart_into_update()
        assert spawned == []
        assert window.update_label.text() == tr("update.failed")
        assert not broken.exists()
    finally:
        window.close()
        service.stop()
