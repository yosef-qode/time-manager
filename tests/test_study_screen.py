"""The study sessions screen: grouping (today first) and the real widgets."""

import os
from datetime import datetime, timedelta

import pytest

from app.service import Snapshot
from app.ui import viewmodel

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def item(**overrides):
    values = {
        "id": 1,
        "date": "2026-12-21",
        "start_time": "16:00",
        "duration_seconds": 3600,
        "subject": "منطق",
        "name": "منطق · صفحة 1 لصفحة 21",
        "pdf_path": "المنطق.pdf",
        "allowed_apps": ["timemanagertray.exe"],
        "counted_apps": ["timemanagertray.exe"],
        "enabled": True,
    }
    values.update(overrides)
    return values


NOW = datetime(2026, 12, 21, 15, 0).astimezone()


def test_today_comes_first_then_upcoming_then_finished():
    snapshot = Snapshot(study_sessions=[
        item(id=1, date="2026-12-20", start_time="09:00"),
        item(id=2, date="2026-12-21", start_time="16:00"),
        item(id=3, date="2026-12-23", start_time="10:00"),
    ], study_count=3)
    view = viewmodel.sessions_view(snapshot, NOW)
    assert [row.session_id for row in view.today] == [2]
    assert [row.session_id for row in view.upcoming] == [3]
    assert [row.session_id for row in view.past] == [1]
    assert view.count_label.endswith("3 scheduled")


def test_a_sitting_that_ran_today_moves_to_history():
    """Recorded time is what makes a sitting finished: this one has it."""
    ran = item(id=1, start_time="08:00", duration_seconds=1800)
    snapshot = Snapshot(study_sessions=[
        ran,
        item(id=2, start_time="16:00"),
    ], study_count=2,
        study_activity={viewmodel.session_key(ran): {"active_seconds": 1500,
                                                     "passive_seconds": 0,
                                                     "away_seconds": 0}})
    view = viewmodel.sessions_view(snapshot, NOW)
    assert [row.session_id for row in view.today] == [2]
    assert [row.session_id for row in view.past] == [1]
    assert view.past[0].not_started is False


def test_a_sitting_that_never_started_waits_instead_of_being_missed():
    """Its window is over and nothing was ever recorded: it is late, not gone.

    It used to appear under Finished as if it had run, then under its own
    "not started" group. Now it stays on the day as waiting for his press, and
    it only becomes missed when the date moves on.
    """
    snapshot = Snapshot(study_sessions=[
        item(id=1, start_time="08:00", duration_seconds=1800),
        item(id=2, start_time="16:00"),
    ], study_count=2)
    view = viewmodel.sessions_view(snapshot, NOW)
    assert [row.session_id for row in view.today] == [1, 2]
    assert view.today[0].waiting_behind is True
    assert view.today[0].can_skip is True
    assert view.missed == ()
    assert view.past == ()

    # The next day it is history, and it says it never started.
    later = viewmodel.sessions_view(snapshot, NOW + timedelta(days=1))
    assert later.today == () and later.missed == ()
    assert {row.session_id: row.not_started for row in later.past} == {1: True, 2: True}


def test_active_session_gets_the_banner_and_the_chip():
    snapshot = Snapshot(
        study_sessions=[item(id=1)],
        study_count=1,
        study_active={**item(id=1), "remaining_seconds": 1200,
                      "ends_at": "2026-12-21T17:00:00+02:00", "elapsed_seconds": 2400},
    )
    view = viewmodel.sessions_view(snapshot, datetime(2026, 12, 21, 16, 40).astimezone())
    assert view.today[0].active is True
    assert "منطق" in view.banner and "20m" in view.banner


def test_next_sitting_is_named_when_nothing_runs():
    snapshot = Snapshot(
        study_sessions=[item(id=1, date="2026-12-22", start_time="09:00")],
        study_count=1,
        study_next=item(id=1, date="2026-12-22", start_time="09:00"),
    )
    view = viewmodel.sessions_view(snapshot, NOW)
    assert view.banner == ""
    assert "منطق" in view.next_label and "09:00" in view.next_label


def test_empty_plan_reads_as_empty():
    view = viewmodel.sessions_view(Snapshot(), NOW)
    assert view.empty is True
    assert view.banner == "" and view.next_label == ""


def test_every_study_string_exists_in_both_languages():
    from app.i18n import EN, AR

    keys = {key for key in EN if key.startswith("study.") or key == "nav.sessions"}
    assert keys
    assert not (keys - set(AR))


def test_the_screen_renders_and_switches_language(qapp):
    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from app.i18n import set_language
    from app.ui.qt.sessions import SessionsPage

    page = SessionsPage()
    snapshot = Snapshot(study_sessions=[
        item(id=1, date="2026-12-20"),
        item(id=2, date="2026-12-21", start_time="16:00"),
        item(id=3, date="2026-12-23"),
    ], study_count=3)
    page.refresh(snapshot, NOW)
    assert page.rows["today"][0].name_label.text() == "منطق"
    assert page.empty.isHidden() is True

    page.refresh(Snapshot(), NOW)
    assert page.empty.isHidden() is False

    try:
        set_language("ar")
        page.retranslate()
        assert page.title_label.text() == "جلسات المذاكرة"
    finally:
        set_language("en")


def test_main_window_nav_opens_the_sessions_screen(qapp):
    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service)
        window._select_nav("sessions")
        assert window.pages.currentWidget() is window.sessions
        assert window.nav_sessions.isChecked() is True
        window._select_nav("reports")
        assert window.nav_sessions.isChecked() is False
    finally:
        service.stop(backup=False)


def test_focus_totals_read_as_an_estimate_on_the_row():
    key = "2026-12-21|16:00|منطق|منطق · صفحة 1 لصفحة 21"
    snapshot = Snapshot(
        study_sessions=[item(id=1)],
        study_count=1,
        study_activity={key: {"active_seconds": 2400, "passive_seconds": 300,
                              "away_seconds": 120}},
    )
    view = viewmodel.sessions_view(snapshot, datetime(2026, 12, 21, 16, 40).astimezone())
    assert "Estimate" in view.today[0].focus_label
    assert "40m" in view.today[0].focus_label


def test_no_recorded_totals_show_nothing_rather_than_zero():
    snapshot = Snapshot(study_sessions=[item(id=1)], study_count=1)
    view = viewmodel.sessions_view(snapshot, datetime(2026, 12, 21, 16, 40).astimezone())
    assert view.today[0].focus_label == ""


def test_settings_offers_the_study_sound_and_can_go_back_to_silence(qapp, tmp_path):
    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from app.ui.qt.demo import demo_service
    from app.ui.qt.settings_dialog import SettingsDialog

    service = demo_service()
    service.start()
    try:
        dialog = SettingsDialog(service)
        # A session has rain without him choosing anything.
        assert service.study_sound_enabled() is True
        assert service.study_sound_is_builtin() is True
        assert service.study_sound_path().endswith("rain-loop.wav")
        assert dialog.sound_enabled.isChecked() is True
        assert dialog.sound_path.text() == ""

        source = tmp_path / "rain.mp3"
        source.write_bytes(b"ID3" + b"0" * 100)
        stored = service.import_study_sound(str(source))
        assert stored.endswith(".mp3")
        assert service.study_sound_path() == stored
        assert service.study_sound_is_builtin() is False

        dialog._use_builtin_sound()
        assert service.study_sound_is_builtin() is True
        assert service.study_sound_path().endswith("rain-loop.wav")

        # Unticking is silence, and it sticks.
        dialog.sound_enabled.setChecked(False)
        assert service.study_sound_enabled() is False
        assert service.study_sound_path() == ""
        dialog.sound_enabled.setChecked(True)
        assert service.study_sound_path().endswith("rain-loop.wav")
    finally:
        service.stop(backup=False)


def test_a_session_starts_the_built_in_rain_on_a_gapless_loop(qapp):
    """The app's own audio path: a WAV goes to QSoundEffect, looped forever."""
    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from PySide6.QtMultimedia import QSoundEffect

    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service)
        window._start_study_sound()
        player = window._study_player
        assert isinstance(player, QSoundEffect), "a WAV must use the gapless loop path"
        assert player.loopCount() == int(QSoundEffect.Infinite.value)
        assert player.source().toLocalFile().endswith("rain-loop.wav")
        window._stop_study_sound()
        assert window._study_player is None
    finally:
        service.stop(backup=False)


def test_the_status_surface_reports_the_running_sitting(tmp_path):
    """A running session must reach the UI: banner, reader and chip all read it."""
    import os
    from datetime import datetime as dt

    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessSource

    os.environ.setdefault("HOME", str(tmp_path))
    service = AgentService(
        tmp_path / "t.db",
        clock=FakeClock(dt(2026, 12, 21, 16, 30)),
        source=FakeProcessSource(),
        concurrency_guard=False,
        bind_ipc=False,
    )
    service.start()
    try:
        from app.core.study.models import StudySession

        service.db.add_study_session(StudySession(
            date="2026-12-21", start_time="16:00", duration_seconds=3600,
            subject="منطق", name="منطق · صفحة 1 لصفحة 21", pdf_path="المنطق.pdf",
            allowed_apps=("timemanagertray.exe",),
        ))
        snapshot = service.snapshot()
        # Its time has come and nobody has pressed: the sitting is on the
        # screen, waiting, with its whole length and nothing spent.
        assert snapshot.study_active is not None
        assert snapshot.study_active["subject"] == "منطق"
        assert snapshot.study_active["ready"] is True
        assert snapshot.study_active["started_at"] is None
        assert snapshot.study_active["remaining_seconds"] == 3600
        assert snapshot.study_next is None

        # He presses Start at 16:30: the sitting runs from that moment.
        assert service.press_study() is True
        running = service.snapshot().study_active
        assert running["ready"] is False
        assert running["remaining_seconds"] == 3600
        view = viewmodel.sessions_view(snapshot, dt(2026, 12, 21, 16, 30).astimezone())
        assert view.today[0].active is True
        assert view.banner
    finally:
        service.stop(backup=False)


def test_a_missing_reader_does_not_take_the_window_down(qapp, monkeypatch):
    """A build without QtPdf must start, list sessions and say what is missing."""
    import sys

    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service)
        # Make the reader's module unimportable, exactly as a bundle without
        # PySide6.QtPdf behaves at runtime.
        monkeypatch.setitem(sys.modules, "app.ui.qt.pdf_reader", None)
        window._open_study_reader({
            "id": 1, "date": "2026-12-21", "start_time": "16:00",
            "duration_seconds": 3600, "subject": "منطق",
            "name": "منطق · صفحة 1 لصفحة 21", "pdf_path": "المنطق.pdf",
            "allowed_apps": ["timemanagertray.exe"],
            "counted_apps": ["timemanagertray.exe"], "enabled": True,
        })
        assert window._study_window is None
        assert window.sessions.reader_note.isHidden() is False
        assert window.sessions.reader_note.text()
        # The rest of the screen still works.
        window._select_nav("sessions")
        window.refresh()
        assert window.pages.currentWidget() is window.sessions
    finally:
        service.stop(backup=False)


def test_the_reader_selftest_reports_a_working_build():
    from app.main import cmd_reader_selftest

    assert cmd_reader_selftest() == 0
