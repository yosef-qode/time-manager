"""A Play button for the study sound, so choosing one does not need a sitting."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def dialog(qapp, tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.settings_dialog import SettingsDialog

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    dlg = SettingsDialog(service, parent=None)
    yield dlg
    dlg.close()
    service.stop()


class _FakePlayer:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


def test_pressing_it_plays_and_pressing_again_stops(dialog, monkeypatch):
    import app.ui.qt.settings_dialog as sd

    played = []

    class FakeEffect:
        def __init__(self):
            self.stopped = 0

        def setSource(self, *_a): pass
        def setLoopCount(self, *_a): pass
        def setVolume(self, *_a): pass
        def play(self): played.append(True)
        def stop(self): self.stopped += 1

    monkeypatch.setattr("PySide6.QtMultimedia.QSoundEffect", FakeEffect)
    monkeypatch.setattr(sd, "audio_problem_probe", lambda path: None, raising=False)
    monkeypatch.setattr("app.ui.qt.sound_probe.audio_problem", lambda path, **k: None)
    dialog._test_sound()
    assert played == [True]
    assert dialog.sound_test.text() == "Stop"
    first = dialog._test_player
    dialog._test_sound()                     # second press
    assert dialog._test_player is None
    assert first.stopped == 1
    assert dialog.sound_test.text() == "Play"


def test_it_stops_by_itself(dialog, monkeypatch):
    monkeypatch.setattr("app.ui.qt.sound_probe.audio_problem", lambda path, **k: None)

    class FakeEffect:
        def __init__(self): self.stopped = 0
        def setSource(self, *_a): pass
        def setLoopCount(self, *_a): pass
        def setVolume(self, *_a): pass
        def play(self): pass
        def stop(self): self.stopped += 1

    monkeypatch.setattr("PySide6.QtMultimedia.QSoundEffect", FakeEffect)
    dialog._test_sound()
    player = dialog._test_player
    dialog._test_timer.timeout.emit()        # what the 4 s timer does
    assert dialog._test_player is None and player.stopped == 1


def test_closing_the_dialog_stops_it(dialog, monkeypatch):
    monkeypatch.setattr("app.ui.qt.sound_probe.audio_problem", lambda path, **k: None)

    class FakeEffect:
        def __init__(self): self.stopped = 0
        def setSource(self, *_a): pass
        def setLoopCount(self, *_a): pass
        def setVolume(self, *_a): pass
        def play(self): pass
        def stop(self): self.stopped += 1

    monkeypatch.setattr("PySide6.QtMultimedia.QSoundEffect", FakeEffect)
    dialog._test_sound()
    player = dialog._test_player
    dialog.close()
    assert dialog._test_player is None and player.stopped == 1


def test_a_silent_file_is_reported_not_played(dialog, monkeypatch):
    monkeypatch.setattr("app.ui.qt.sound_probe.audio_problem",
                        lambda path, **k: "set.study_sound_no_audio")
    played = []
    monkeypatch.setattr("PySide6.QtMultimedia.QSoundEffect",
                        lambda: played.append(True))
    dialog._test_sound()
    assert played == []
    assert dialog.sound_test.text() == "Play"
    assert dialog.sound_hint.text() != ""
