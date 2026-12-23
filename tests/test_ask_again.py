"""The way back sits where the delete happened, not only in Settings."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def window(qapp, tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.main_window import MainWindow

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None), bind_ipc=False)
    service.start_background()
    win = MainWindow(service, tray=None)
    yield win
    win.close()
    service.stop()


def _rule(service):
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    rule = Rule(name="Instagram", type=RuleType.APPLICATION, target="Instagram.exe",
                executable="Instagram.exe", daily_limit_seconds=1800,
                warning_seconds=(300,), action=Action.CLOSE, mode=Mode.NORMAL)
    service.save_rule(rule)
    return next(r for r in service.db.list_rules() if r.target == "Instagram.exe")


def test_a_silenced_rule_delete_offers_the_way_back(window):
    from app.ui.qt import confirm

    confirm.set_asking(window.service.db, confirm.ASK_RULE_KEY, False)
    rule = _rule(window.service)
    window._delete_rule(rule.id)
    assert window.ask_again_button.isVisibleTo(window) is True
    window.ask_again_button.click()
    assert confirm.should_ask(window.service.db, confirm.ASK_RULE_KEY) is True
    assert window.ask_again_button.isHidden() is True
    assert window.banner.text() != ""


def test_a_normal_delete_shows_no_such_button(window):
    from app.ui.qt import confirm

    assert confirm.should_ask(window.service.db, confirm.ASK_RULE_KEY) is True
    rule = _rule(window.service)
    # Answering the question: the box says yes, and the button stays out of it.
    from app.ui.qt import confirm as confirm_mod

    original = confirm_mod.ask_rule_delete
    confirm_mod.ask_rule_delete = lambda parent, target: (True, False)
    try:
        window._delete_rule(rule.id)
    finally:
        confirm_mod.ask_rule_delete = original
    assert window.ask_again_button.isHidden() is True


def test_a_silenced_plan_delete_offers_the_way_back(qapp, tmp_path):
    from app.core.study.models import StudySchedule
    from app.ui.qt import confirm, manage_plans

    service = window_service = None
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None), bind_ipc=False)
    service.start_background()
    try:
        schedule = StudySchedule(subject="Math", name="Algebra", start_time="16:00",
                                 duration_seconds=5040, recurrence="WEEKLY",
                                 weekdays=(1, 2, 3, 4, 5, 6, 7),
                                 start_date="2026-12-20", end_date="2026-12-30")
        service.save_study_schedule(schedule)
        plan = next(s for s in service.study_schedules() if s.name == "Algebra")
        confirm.set_asking(service.db, confirm.ASK_SCHEDULE_KEY, False)
        dialog = manage_plans.ManagePlansDialog(service, today="2026-12-22")
        try:
            dialog._delete(plan.id)
            assert dialog.ask_again_button.isVisibleTo(dialog) is True
            dialog.ask_again_button.click()
            assert confirm.should_ask(service.db, confirm.ASK_SCHEDULE_KEY) is True
            assert dialog.ask_again_button.isHidden() is True
            assert dialog.notice_label.text() != ""
        finally:
            dialog.close()
    finally:
        service.stop()
    assert window_service is None
