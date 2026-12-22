"""Delete confirmations that stop asking when he says so, and only then.

Deleting a rule or a whole plan has no undo, so the question is the default and
stays the default for anyone who never answers it. Once he ticks "Don't ask me
again", that kind of delete stops asking - and the Settings page can bring the
question back.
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
def service(tmp_path):
    svc = _service(tmp_path)
    yield svc
    svc.stop()


# ----------------------------------------------------------------- the setting
def test_asking_is_the_default_when_nothing_is_stored(service):
    from app.ui.qt.confirm import ASK_RULE_KEY, ASK_SCHEDULE_KEY, should_ask

    assert should_ask(service.db, ASK_RULE_KEY) is True
    assert should_ask(service.db, ASK_SCHEDULE_KEY) is True


def test_the_answer_survives_in_the_database(service):
    from app.ui.qt.confirm import ASK_RULE_KEY, ASK_SCHEDULE_KEY, set_asking, should_ask

    set_asking(service.db, ASK_RULE_KEY, False)
    assert should_ask(service.db, ASK_RULE_KEY) is False
    # The two kinds are tracked apart: silencing rules must not silence plans.
    assert should_ask(service.db, ASK_SCHEDULE_KEY) is True
    set_asking(service.db, ASK_RULE_KEY, True)
    assert should_ask(service.db, ASK_RULE_KEY) is True


def test_a_settings_read_that_fails_still_asks():
    from app.ui.qt.confirm import should_ask

    class Broken:
        def get_setting(self, key, default=None):
            raise RuntimeError("database is locked")

    assert should_ask(Broken(), "confirm_delete_rule") is True


# ------------------------------------------------------------------ rule delete
@pytest.fixture()
def window(qapp, service):
    from app.ui.qt.main_window import MainWindow

    win = MainWindow(service, tray=None)
    yield win
    win.close()


def _a_rule(service):
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    rule = Rule(name="Instagram", type=RuleType.APPLICATION, target="Instagram.exe",
                executable="Instagram.exe", daily_limit_seconds=1800,
                warning_seconds=(300,), action=Action.CLOSE, mode=Mode.NORMAL)
    service.save_rule(rule)
    return next(r for r in service.db.list_rules() if r.target == "Instagram.exe")


def test_deleting_a_rule_asks_and_the_checkbox_stops_it_asking(window, service, monkeypatch):
    from app.ui.qt import confirm

    rule = _a_rule(service)
    asked = []
    monkeypatch.setattr(confirm, "ask_rule_delete",
                        lambda parent, target: asked.append(target) or (True, True))
    window._delete_rule(rule.id)
    assert asked == ["Instagram.exe"]
    assert service.db.list_rules() == []
    assert confirm.should_ask(service.db, confirm.ASK_RULE_KEY) is False

    # Next time there is no question at all.
    rule = _a_rule(service)
    monkeypatch.setattr(confirm, "ask_rule_delete",
                        lambda parent, target: asked.append(target) or (True, True))
    window._delete_rule(rule.id)
    assert asked == ["Instagram.exe"]
    assert service.db.list_rules() == []


def test_saying_no_deletes_nothing_and_keeps_asking(window, service, monkeypatch):
    from app.ui.qt import confirm

    rule = _a_rule(service)
    monkeypatch.setattr(confirm, "ask_rule_delete", lambda parent, target: (False, True))
    window._delete_rule(rule.id)
    assert [r.id for r in service.db.list_rules()] == [rule.id]
    assert confirm.should_ask(service.db, confirm.ASK_RULE_KEY) is True


def test_the_rule_box_really_carries_the_checkbox(qapp):
    """The dialog built by hand, not a stub: the box must be on it."""
    from app.ui.qt import confirm

    box = confirm.rule_box(None, "Instagram.exe")
    try:
        assert box.checkBox() is not None
        assert box.checkBox().text() == "Don't ask me again"
        assert "Instagram.exe" in box.text()
        assert box.defaultButton().text() == "Cancel"
    finally:
        box.deleteLater()


# -------------------------------------------------------------- schedule delete
def _facts():
    from app.ui.qt.schedule_delete import DeletionFacts

    return DeletionFacts(subject="Math", name="Algebra", future_dates=("2026-12-24",),
                         past_sittings=3, past_with_time=3, book="", excluded_days=0)


def test_the_plan_dialog_offers_the_checkbox_and_reports_it(qapp):
    from app.ui.qt.schedule_delete import DeleteScheduleDialog

    dialog = DeleteScheduleDialog(_facts())
    try:
        assert dialog.wants_silence() is False
        dialog.dont_ask.setChecked(True)
        assert dialog.wants_silence() is True
        assert dialog.dont_ask.text() == "Don't ask me again"
    finally:
        dialog.close()


def _plan(service):
    from app.core.study.models import StudySchedule

    schedule = StudySchedule(subject="Math", name="Algebra", start_time="16:00",
                             duration_seconds=5040, recurrence="WEEKLY",
                             weekdays=(1, 2, 3, 4, 5, 6, 7),
                             start_date="2026-12-20", end_date="2026-12-30")
    service.save_study_schedule(schedule)
    return next(s for s in service.study_schedules() if s.name == "Algebra")


def test_a_plan_deleted_without_asking_still_says_what_was_kept(qapp, service, monkeypatch):
    from app.ui.qt import confirm, manage_plans

    plan = _plan(service)
    confirm.set_asking(service.db, confirm.ASK_SCHEDULE_KEY, False)

    def refuse(*args, **kwargs):
        raise AssertionError("the dialog was shown although he asked not to")

    monkeypatch.setattr(manage_plans, "DeleteScheduleDialog", refuse)
    dialog = manage_plans.ManagePlansDialog(service, today="2026-12-22")
    try:
        dialog._delete(plan.id)
        assert [s.name for s in service.study_schedules()] == []
        assert dialog.notice_label.isVisibleTo(dialog)
        text = dialog.notice_label.text()
        assert "Algebra" in text
        # The dialog's own sentence survives: what went and what stayed.
        assert "Kept" in text
    finally:
        dialog.close()


def test_a_plan_still_asks_by_default_and_can_silence_itself(qapp, service, monkeypatch):
    from app.ui.qt import confirm, manage_plans, schedule_delete

    plan = _plan(service)
    shown = []

    class FakeDialog:
        def __init__(self, facts, parent=None):
            shown.append(facts)
            self.dont_ask = type("Box", (), {"isChecked": lambda self: True})()

        def exec(self):
            from PySide6.QtWidgets import QDialog

            return QDialog.DialogCode.Accepted

        def close(self):
            pass

        def wants_silence(self):
            return self.dont_ask.isChecked()

    monkeypatch.setattr(manage_plans, "DeleteScheduleDialog", FakeDialog)
    dialog = manage_plans.ManagePlansDialog(service, today="2026-12-22")
    try:
        dialog._delete(plan.id)
        assert len(shown) == 1
        assert service.study_schedules() == []
        assert confirm.should_ask(service.db, confirm.ASK_SCHEDULE_KEY) is False
        assert dialog.notice_label.isHidden()
    finally:
        dialog.close()
    assert schedule_delete is not None


# ------------------------------------------------------------------- the switch
def test_the_settings_page_can_turn_asking_back_on(qapp, service):
    from app.ui.qt import confirm
    from app.ui.qt.settings_dialog import SettingsDialog

    confirm.set_asking(service.db, confirm.ASK_RULE_KEY, False)
    dialog = SettingsDialog(service, parent=None)
    try:
        assert dialog.confirm_rule.isChecked() is False
        assert dialog.confirm_schedule.isChecked() is True
        dialog.confirm_rule.setChecked(True)
        assert confirm.should_ask(service.db, confirm.ASK_RULE_KEY) is True
        dialog.confirm_schedule.setChecked(False)
        assert confirm.should_ask(service.db, confirm.ASK_SCHEDULE_KEY) is False
    finally:
        dialog.close()
