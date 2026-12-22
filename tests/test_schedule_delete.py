"""Deleting a plan: the numbers he is shown match what the delete really does."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def db(tmp_path):
    from app.database.db import Database
    return Database(tmp_path / "tm.db").connect()


def make_schedule(db, subject="منطق"):
    from app.core.study.models import StudySchedule
    return db.add_study_schedule(StudySchedule(
        subject=subject, name="مراجعة", start_time="18:00", duration_seconds=3600,
        recurrence="WEEKLY", weekdays=(1, 3), start_date="2026-12-21",
        end_date="2026-12-31",
    ))


def add_sitting(db, schedule_id, date, subject="منطق"):
    from app.core.study.models import StudySession
    db.add_study_session(StudySession(
        date=date, start_time="18:00", duration_seconds=3600, subject=subject,
        name="مراجعة", pdf_path="المنطق.pdf", schedule_id=schedule_id,
    ))


def test_the_numbers_are_the_rows_the_delete_removes(db):
    from app.ui.qt.schedule_delete import deletion_facts

    schedule_id = make_schedule(db)
    add_sitting(db, schedule_id, "2026-12-20")   # behind
    add_sitting(db, schedule_id, "2026-12-21")   # today, stays
    add_sitting(db, schedule_id, "2026-12-23")   # ahead
    add_sitting(db, schedule_id, "2026-12-28")   # ahead

    facts = deletion_facts(db, db.get_study_schedule(schedule_id), today="2026-12-21")
    assert facts.future == 2
    assert facts.future_dates == ("2026-12-23", "2026-12-28")
    assert facts.past_sittings == 2

    removed = db.delete_study_schedule(schedule_id, today="2026-12-21")
    assert removed == facts.future
    left = [s.date for s in db.list_study_sessions()]
    assert left == ["2026-12-20", "2026-12-21"]
    assert all(s.schedule_id is None for s in db.list_study_sessions())


def test_the_statement_says_what_goes_and_what_stays(db):
    from app.ui.qt.schedule_delete import deletion_facts, statement

    schedule_id = make_schedule(db)
    add_sitting(db, schedule_id, "2026-12-20")
    add_sitting(db, schedule_id, "2026-12-23")
    facts = deletion_facts(db, db.get_study_schedule(schedule_id), today="2026-12-21")
    words = statement(facts)
    assert "one sitting still ahead" in words
    assert "23/12" in words  # the app's own day format, not raw ISO
    assert "1 sittings already behind" in words
    assert "book" in words or "Book" in words


def test_the_dialog_offers_delete_and_cancel_and_cancels_by_default(qapp, db):
    from app.ui.qt.schedule_delete import DeleteScheduleDialog, deletion_facts

    schedule_id = make_schedule(db)
    add_sitting(db, schedule_id, "2026-12-23")
    facts = deletion_facts(db, db.get_study_schedule(schedule_id), today="2026-12-21")
    dialog = DeleteScheduleDialog(facts)
    try:
        assert dialog.cancel_button.isDefault() is True
        assert dialog.delete_button.isDefault() is False
        assert dialog.delete_button.text()
    finally:
        dialog.close()


def test_a_plans_book_is_copied_into_the_library_without_taking_over_the_subject(qapp, tmp_path, monkeypatch):
    """Choosing a book for a plan is not choosing it for every sitting."""
    from app.core.study.models import StudySchedule
    from app.service import AgentService
    from app.core.clock import FakeClock
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.session_editor import BookPicker

    source = tmp_path / "logic.pdf"
    source.write_bytes(_a_small_pdf())

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    try:
        picker = BookPicker(service)
        monkeypatch.setattr(
            "app.ui.qt.session_editor.QFileDialog.getOpenFileName",
            staticmethod(lambda *a, **k: (str(source), "")),
        )
        schedule = StudySchedule(
            subject="منطق", name="مراجعة", start_time="18:00", duration_seconds=3600,
            recurrence="WEEKLY", weekdays=(1,), start_date="2026-12-21",
        )
        updated = picker.choose_for_schedule(schedule)
        assert updated is not None and updated.pdf_path
        assert updated.pdf_path.endswith(".pdf")
        # The subject's own book is untouched: nothing was remembered for it.
        assert service.db.get_study_file("منطق") is None
        # Cancelling changes nothing.
        monkeypatch.setattr(
            "app.ui.qt.session_editor.QFileDialog.getOpenFileName",
            staticmethod(lambda *a, **k: ("", "")),
        )
        assert picker.choose_for_schedule(schedule) is None
    finally:
        service.stop()


def _a_small_pdf() -> bytes:
    return (b"%PDF-1.4\\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\\n"
            b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\\ntrailer<</Root 1 0 R>>\\n%%EOF")


def test_the_plans_dialog_lists_a_plan_with_what_it_has_ahead(qapp, tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.manage_plans import ManagePlansDialog

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    try:
        empty = ManagePlansDialog(service, today="2026-12-22")
        assert empty.empty_label.isVisible() or not empty._rows
        assert empty._rows == []
        empty.close()

        schedule_id = make_schedule(service.db)
        add_sitting(service.db, schedule_id, "2026-12-23")
        add_sitting(service.db, schedule_id, "2026-12-28")
        dialog = ManagePlansDialog(service, today="2026-12-22")
        try:
            assert len(dialog._rows) == 1
            row = dialog._rows[0]
            assert "2 ahead" in row.detail_label.text()
            assert row.subject_label.text().startswith("منطق")
            # The plan's own dates, in the app's day format, not raw ISO.
            assert "2026-12-21" not in row.detail_label.text()
            assert "21/12" in row.detail_label.text()
        finally:
            dialog.close()
    finally:
        service.stop()


def test_deleting_from_the_list_removes_the_plan_and_asks_for_a_refresh(qapp, tmp_path, monkeypatch):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt import manage_plans

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    try:
        schedule_id = make_schedule(service.db)
        add_sitting(service.db, schedule_id, "2026-12-23")
        dialog = manage_plans.ManagePlansDialog(service, today="2026-12-22")
        changes = []
        dialog.changed.connect(lambda: changes.append(True))
        # The confirmation itself is covered above; here the answer is "yes".
        monkeypatch.setattr(manage_plans.DeleteScheduleDialog, "exec",
                            lambda self: manage_plans.QDialog.DialogCode.Accepted)
        dialog._delete(schedule_id)
        assert changes == [True]
        assert dialog._rows == []
        assert service.study_schedules() == []
        dialog.close()
    finally:
        service.stop()
