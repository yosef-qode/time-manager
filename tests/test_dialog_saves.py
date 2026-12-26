"""Every dialog that writes, driven the way he drives it (1.8.17).

The lesson of 26 Dec was that our tests exercised each side alone: the service
was called with correct arguments, the dialog built a dictionary nobody checked
the shape of, and the seam between them broke in his hands. So each of these
opens the real dialog, fills the real fields, presses the real button, and
looks at what was actually stored.
"""

import pytest


@pytest.fixture()
def service(tmp_path):
    from app.service import AgentService

    svc = AgentService(tmp_path / "t.db", concurrency_guard=False, bind_ipc=False)
    svc.start()
    yield svc
    svc.stop(backup=False)


# ------------------------------------------------------------------- the rule
def test_the_rule_dialog_stores_what_he_typed(service, qapp, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from app.ui.qt import rule_editor

    # The confirmation box is a modal of its own; the store is what matters.
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.Ok)

    dialog = rule_editor.RuleDialog(None)
    dialog.store = service.save_rule
    dialog.show()
    qapp.processEvents()
    dialog.name.setText("Discord evenings")
    dialog.target.setText("discord.exe")
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(30)
    dialog.save_button.click()
    qapp.processEvents()

    assert dialog.error.isHidden(), dialog.error.text()
    assert dialog.result() == rule_editor.RuleDialog.Accepted
    stored = [rule for rule in service.db.list_rules() if rule.name == "Discord evenings"]
    assert len(stored) == 1
    assert stored[0].executable == "discord.exe"


def test_a_failing_store_keeps_the_rule_dialog_open_and_says_why(service, qapp):
    from app.ui.qt import rule_editor

    def explode(rule):
        raise RuntimeError("the database is locked")

    dialog = rule_editor.RuleDialog(None)
    dialog.store = explode
    dialog.show()
    qapp.processEvents()
    dialog.name.setText("Discord evenings")
    dialog.target.setText("discord.exe")
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(30)
    dialog.save_button.click()
    qapp.processEvents()

    assert dialog.result() != rule_editor.RuleDialog.Accepted
    assert not dialog.error.isHidden()
    assert "the database is locked" in dialog.error.text()
    # And what he typed is still there to fix.
    assert dialog.name.text() == "Discord evenings"


# --------------------------------------------------------------- the settings
def test_the_settings_dialog_saves_the_interval_it_shows(service, qapp):
    from app.ui.qt.settings_dialog import SettingsDialog

    dialog = SettingsDialog(service)
    dialog.show()
    qapp.processEvents()
    dialog.interval.setValue(7)
    dialog.save_button.click()
    qapp.processEvents()

    # The page saves in place and stays open; the window's Back closes it.
    assert service.db.get_setting("monitoring_interval") == 7.0


# ------------------------------------------------------------ the delete plan
def test_the_delete_dialog_returns_his_answer_and_his_silence(qapp):
    from app.ui.qt.schedule_delete import DeleteScheduleDialog, DeletionFacts

    facts = DeletionFacts(
        subject="فقه", name="فقه · صفحة 1",
        future_dates=("2026-12-27", "2026-12-28"), past_sittings=3,
        past_with_time=1, book="فقه.pdf", excluded_days=0,
    )
    dialog = DeleteScheduleDialog(facts)
    dialog.show()
    qapp.processEvents()
    dialog.dont_ask.setChecked(True)
    dialog.delete_button.click()
    qapp.processEvents()

    assert dialog.result() == DeleteScheduleDialog.Accepted
    assert dialog.wants_silence() is True


def test_a_plan_delete_that_fails_says_so_in_the_dialog(service, qapp):
    """The plans dialog acted on the service with nothing around the call."""
    from app.core.study.models import RECURRENCE_WEEKLY, StudySchedule
    from app.ui.qt import manage_plans

    service.db.add_study_schedule(StudySchedule(
        subject="فقه", name="فقه · صفحة 1", start_time="13:00",
        duration_seconds=3000, recurrence=RECURRENCE_WEEKLY, weekdays=(5,),
        start_date="2026-12-26",
    ))
    schedule = service.db.list_study_schedules()[0]

    def explode(schedule_id):
        raise RuntimeError("the plan is in use")

    # No question this time: the dialog asks before deleting, and a modal in a
    # test blocks forever. The question itself has its own test above.
    from app.ui.qt import confirm

    confirm.set_asking(service.db, confirm.ASK_SCHEDULE_KEY, False)
    dialog = manage_plans.ManagePlansDialog(service, today="2026-12-26")
    dialog.show()
    qapp.processEvents()
    service.delete_study_schedule = explode
    dialog._delete(schedule.id)
    qapp.processEvents()

    assert dialog.notice_label.isVisible()
    assert "the plan is in use" in dialog.notice_label.text()
