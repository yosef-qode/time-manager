"""Delete every study plan and sitting, with a backup first and nothing else touched."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def service(tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessSource

    svc = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                       source=FakeProcessSource(), bind_ipc=False)
    svc.start_background()
    yield svc
    svc.stop(backup=False)


def _days(offset: int) -> str:
    """A date relative to the real today: these tests are about counting."""
    from datetime import date, timedelta

    return (date.today() + timedelta(days=offset)).isoformat()


def _seed(service):
    """A plan with one sitting behind, one ahead, a book, a rule and usage."""
    from app.core.rules.models import Rule
    from app.core.study.models import StudySchedule, StudySession
    from app.core.types import Action, Mode, RuleType

    schedule = StudySchedule(subject="Math", name="Algebra", start_time="16:00",
                             duration_seconds=5040, recurrence="WEEKLY",
                             weekdays=(1, 2, 3, 4, 5, 6, 7),
                             start_date=_days(-8), end_date=_days(2))
    service.save_study_schedule(schedule)
    plan = next(s for s in service.study_schedules() if s.name == "Algebra")
    service.db.add_study_session(StudySession(
        date=_days(-7), start_time="16:00", duration_seconds=5040, subject="Math",
        name="Algebra", pdf_path="algebra.pdf", schedule_id=plan.id))
    service.db.add_study_session(StudySession(
        date=_days(1), start_time="16:00", duration_seconds=5040, subject="Math",
        name="Algebra", pdf_path="algebra.pdf", schedule_id=plan.id))
    service.db.set_study_page("algebra.pdf", "Math", 42)
    service.db.set_study_file("Math", "algebra.pdf")
    service.save_rule(Rule(name="Instagram", type=RuleType.APPLICATION,
                           target="Instagram.exe", executable="Instagram.exe",
                           daily_limit_seconds=1800, warning_seconds=(300,),
                           action=Action.CLOSE, mode=Mode.NORMAL))
    return plan


def test_the_counts_are_the_rows_that_will_go(service):
    _seed(service)
    counts = service.study_plan_counts(_days(-3))
    assert counts["plans"] == 1
    assert counts["ahead"] == 1
    assert counts["behind"] == 1
    assert counts["recorded"] == 1


def test_a_backup_is_taken_before_anything_is_deleted(service, monkeypatch, tmp_path):
    _seed(service)
    order = []
    from app.service import AgentService

    real_backup = AgentService.backup
    real_delete = service.db.delete_all_study_data

    def backup(self):
        order.append("backup")
        return tmp_path / "backup.zip"

    def delete():
        order.append("delete")
        return real_delete()

    monkeypatch.setattr(AgentService, "backup", backup)
    monkeypatch.setattr(service.db, "delete_all_study_data", delete)
    backup, removed = service.wipe_study_data()
    assert order == ["backup", "delete"]
    assert backup == tmp_path / "backup.zip"
    assert removed["study_sessions"] == 2
    assert real_backup is not None


def test_a_failed_backup_deletes_nothing(service, monkeypatch):
    _seed(service)

    def boom(self):
        raise OSError("disk full")

    monkeypatch.setattr(type(service), "backup", boom)
    with pytest.raises(OSError):
        service.wipe_study_data()
    assert service.db.study_plan_counts(_days(-3))["plans"] == 1


def test_the_wipe_clears_study_and_leaves_everything_else(service):
    _seed(service)
    service.wipe_study_data()
    counts = service.study_plan_counts(_days(-3))
    assert counts == {"plans": 0, "ahead": 0, "behind": 0, "recorded": 0}
    # Not study: rules, the library book and the page he left it on.
    assert [r.target for r in service.db.list_rules()] == ["Instagram.exe"]
    assert service.db.get_study_file("Math") == "algebra.pdf"
    assert service.db.get_study_page("algebra.pdf") == 42


def test_the_snapshot_is_empty_afterwards(service):
    _seed(service)
    service.wipe_study_data()
    snap = service.snapshot()
    assert snap.study_count == 0
    assert snap.study_sessions == []
    assert snap.study_active is None


def test_the_button_states_the_numbers_and_needs_a_confirm(qapp, service, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from app.ui.qt.settings_dialog import SettingsPage

    _seed(service)
    page = SettingsPage(service)
    try:
        seen = {}

        def fake_exec(self):
            seen["text"] = self.text()
            seen["buttons"] = [b.text() for b in self.buttons()]
            return 0

        monkeypatch.setattr(QMessageBox, "exec", fake_exec)
        page.wipe_study_button.click()
        assert "1 plans" in seen["text"]
        assert "1 sittings still ahead" in seen["text"]
        assert "1 sittings behind you" in seen["text"]
        assert "backups" in seen["text"]
        # Nothing was deleted: he did not press the destructive button.
        assert service.db.study_plan_counts(_days(-3))["plans"] == 1
    finally:
        page.close()


def test_a_profile_with_nothing_to_delete_says_so(service, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from app.ui.qt.settings_dialog import SettingsPage

    page = SettingsPage(service)
    try:
        def refuse(*_a, **_k):
            raise AssertionError("a box opened for an empty profile")

        monkeypatch.setattr(QMessageBox, "exec", refuse)
        page.wipe_study_button.click()
        assert page.message.text() != ""
    finally:
        page.close()


def test_the_window_repaints_after_a_wipe(qapp, service, monkeypatch):
    from app.ui.qt.main_window import MainWindow
    from app.ui.qt.settings_dialog import SettingsPage

    _seed(service)
    window = MainWindow(service, tray=None)
    try:
        calls = []
        monkeypatch.setattr(window, "refresh", lambda: calls.append("refresh"))
        monkeypatch.setattr(window, "refresh_sessions", lambda: calls.append("sessions"))
        monkeypatch.setattr(window, "refresh_timeline", lambda: calls.append("timeline"))
        window.settings_page.study_cleared.emit()
        assert calls == ["refresh", "sessions", "timeline"]
        assert isinstance(window.settings_page, SettingsPage)
    finally:
        window.close()
