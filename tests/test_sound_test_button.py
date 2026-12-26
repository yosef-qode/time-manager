"""A Play button for the study sound, so choosing one does not need a sitting."""

import os
from pathlib import Path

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
        def isLoaded(self): return True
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
        def isLoaded(self): return True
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
        def isLoaded(self): return True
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


def test_the_audio_output_is_still_alive_after_the_method_returns(dialog, monkeypatch, tmp_path):
    """The media branch's QAudioOutput must outlive `_test_sound`.

    It was a local, so Python dropped it the moment the method returned and the
    player played into nothing: the button looked like it did nothing.
    """
    from PySide6.QtMultimedia import QMediaPlayer

    monkeypatch.setattr("app.ui.qt.sound_probe.audio_problem", lambda path, **k: None)
    played: list[str] = []

    class FakePlayer:
        def __init__(self, parent=None):
            self._output = None
            self.source = ""

        def setAudioOutput(self, output):
            self._output = output

        def audioOutput(self):
            return self._output

        def setSource(self, url):
            self.source = url.toLocalFile()

        def play(self):
            played.append(self.source)

        def stop(self):
            pass

    import PySide6.QtMultimedia as qtmultimedia
    monkeypatch.setattr(qtmultimedia, "QMediaPlayer", FakePlayer)
    sound = tmp_path / "rain.mp3"
    sound.write_bytes(b"not really an mp3")
    # The page is where the method lives (the dialog forwards to it).
    monkeypatch.setattr(dialog.page, "_sound_to_test", lambda: str(sound))

    dialog.page._test_sound()
    # QUrl.toLocalFile() answers with forward slashes even on Windows, so the
    # comparison is made on paths, not on strings.
    assert [Path(item) for item in played] == [sound]
    # The page holds the output, and the player is pointed at it.
    assert dialog.page._test_audio is not None
    assert dialog.page._test_player.audioOutput() is dialog.page._test_audio


def test_the_test_button_plays_the_file_chosen_in_the_dialog(dialog, tmp_path, monkeypatch):
    """The chosen file, not only the stored one: Play is for the pick."""
    chosen = tmp_path / "mine.wav"
    chosen.write_bytes(b"RIFF")
    stored = tmp_path / "stored.wav"
    stored.write_bytes(b"RIFF")
    monkeypatch.setattr(dialog.page.service, "study_sound_path", lambda: str(stored))

    dialog.page.sound_path.setText(str(chosen))
    assert Path(dialog.page._sound_to_test()) == chosen

    # Nothing picked in the dialog: the stored sound is the one that would run.
    dialog.page.sound_path.setText("")
    assert Path(dialog.page._sound_to_test()) == stored

    # A path that is not a file any more is not played.
    dialog.page.sound_path.setText(str(tmp_path / "gone.wav"))
    assert Path(dialog.page._sound_to_test()) == stored
