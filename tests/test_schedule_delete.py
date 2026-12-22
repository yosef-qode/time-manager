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
    assert "1 sitting(s) still ahead" in words
    assert "2026-12-23" in words
    assert "1 sitting(s) already behind" in words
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
