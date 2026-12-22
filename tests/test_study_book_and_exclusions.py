"""The schedule's book, and the days the plan is off.

Two pieces of the plan's contract: a recurring schedule carries the book it is
for, resolved once when the plan is prepared, and the plan can name days it is
off, which neither the importer nor a regenerating schedule may put sittings on.
"""

import json

import pytest

from app.core.study.importer import FORMAT, import_study_plan, parse_study_plan
from app.core.study.models import StudySchedule
from app.core.study.schedule import sessions_for
from app.database.db import Database
from datetime import date as date_cls


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "t.db").connect()
    yield d
    d.close()


def entry(**overrides):
    values = {
        "name": "منطق · صفحة 1 لصفحة 21",
        "subject": "منطق",
        "pdf_path": "المنطق.pdf",
        "start_time": "18:29",
        "duration_seconds": 3780,
        "recurrence": "ONCE",
        "one_time_date": "2026-12-21",
        "allowed_apps": ["TimeManagerTray.exe"],
        "allowed_domains": [],
        "counted_apps": ["TimeManagerTray.exe"],
        "counted_domains": [],
        "enabled": True,
    }
    values.update(overrides)
    return values


def plan(*entries, **top):
    document = {"format": FORMAT, "app": "test", "sessions": list(entries)}
    document.update(top)
    return json.dumps(document, ensure_ascii=False)


def weekly(**overrides):
    values = dict(
        name="منطق · حل تمارين", start_time="18:00", duration_seconds=3600,
        recurrence="WEEKLY", weekdays=[1, 3], one_time_date="2026-12-21",
    )
    values.update(overrides)
    return entry(**values)


def schedule(**overrides):
    values = dict(
        subject="منطق", name="منطق · حل تمارين", start_time="18:00",
        duration_seconds=3600, recurrence="WEEKLY", weekdays=(1, 3),
        start_date="2026-12-21",
    )
    values.update(overrides)
    return StudySchedule(**values)


# ------------------------------------------------------------------ the book
def test_a_schedule_carries_the_book_it_is_for(db):
    book = "C:/books/منطق.pdf"
    saved = db.add_study_schedule(schedule(pdf_path=book))
    loaded = db.list_study_schedules()[0]
    assert loaded.id == saved and loaded.pdf_path == book


def test_a_book_must_be_a_pdf():
    with pytest.raises(ValueError):
        schedule(pdf_path="منطق.docx")
    assert schedule(pdf_path="  ").pdf_path is None


def test_the_schedule_book_wins_over_the_library(db):
    from app.service import AgentService

    service = AgentService(db_path=None)
    service.db = db
    path, previous = service.study_book_for("منطق", "C:/books/منطق.pdf")
    assert path == "C:/books/منطق.pdf"
    assert "منطق.pdf" in previous  # the placeholder is still replaceable


def test_without_a_book_the_library_copy_is_used(db):
    from app.service import AgentService

    db.set_study_file("منطق", "/library/منطق.pdf", library_path="/library/منطق.pdf")
    service = AgentService(db_path=None)
    service.db = db
    path, previous = service.study_book_for("منطق", None)
    assert path == "/library/منطق.pdf"
    assert "/library/منطق.pdf" in previous


def test_with_neither_the_subject_name_is_the_placeholder(db):
    from app.service import AgentService

    service = AgentService(db_path=None)
    service.db = db
    path, previous = service.study_book_for("فقه", None)
    assert path == "فقه.pdf" and previous == ("فقه.pdf",)


def test_generated_sittings_follow_the_book_and_keep_his_own_choice(db):
    first = db.add_study_schedule(schedule())
    schedule_row = db.list_study_schedules()[0]
    assert schedule_row.id == first
    db.sync_study_schedule(schedule_row, today="2026-12-21", horizon_days=14,
                           pdf_path="منطق.pdf")
    made = [s for s in db.list_study_sessions() if s.schedule_id == first]
    assert made and all(s.pdf_path == "منطق.pdf" for s in made)

    # He points one sitting at another file by hand.
    override = made[0]
    override.pdf_path = "C:/books/منطق-الجزء-الثاني.pdf"
    db.update_study_session(override)

    # The schedule gains a book: the sittings it wrote follow it, his does not.
    db.sync_study_schedule(schedule_row, today="2026-12-21", horizon_days=14,
                           pdf_path="C:/books/منطق.pdf",
                           previous_paths=("منطق.pdf",))
    after = {s.id: s for s in db.list_study_sessions()}
    assert after[override.id].pdf_path == "C:/books/منطق-الجزء-الثاني.pdf"
    others = [s for s in after.values() if s.id != override.id]
    assert others and all(s.pdf_path == "C:/books/منطق.pdf" for s in others)


def test_a_plan_whose_book_is_not_in_the_library_still_imports(db):
    result = import_study_plan(db, plan(weekly()))
    assert result.ok, result.problems
    assert result.imported == 1
    stored = db.list_study_schedules()[0]
    assert stored.pdf_path is None            # nothing to store at the schedule
    assert len(result.warnings) == 1          # and it says so
    # The subject is not dropped: its sittings still generate, with the
    # placeholder file, and the reader asks for the real one later.
    sittings = [s for s in db.list_study_sessions() if s.schedule_id == stored.id]
    assert sittings and all(s.pdf_path == "منطق.pdf" for s in sittings)


def test_a_plan_book_that_exists_is_stored_at_the_schedule(db, tmp_path):
    book = tmp_path / "المنطق.pdf"
    book.write_bytes(b"%PDF-1.4 test")
    result = import_study_plan(db, plan(weekly(pdf_path=str(book))))
    assert result.ok and not result.warnings
    assert db.list_study_schedules()[0].pdf_path == str(book)


# ------------------------------------------------------------ excluded days
def test_a_plan_without_excluded_dates_behaves_exactly_as_before(db):
    result = import_study_plan(db, plan(
        entry(),
        entry(name="فقه · صفحة 1", subject="فقه", start_time="17:00",
              duration_seconds=1800, one_time_date="2026-12-22"),
    ))
    assert result.ok and result.imported == 2
    assert result.skipped_excluded == 0
    assert db.study_excluded_dates() == frozenset()


def test_a_plan_can_name_the_days_it_is_off(db):
    result = import_study_plan(db, plan(
        entry(),
        entry(name="فقه · صفحة 1", subject="فقه", start_time="17:00",
              duration_seconds=1800, one_time_date="2026-12-22"),
        excluded_dates=["2026-12-22"],
    ))
    assert result.ok
    assert result.imported == 1 and result.skipped_excluded == 1
    assert db.study_excluded_dates() == frozenset({"2026-12-22"})
    assert [s.date for s in db.list_study_sessions()] == ["2026-12-21"]


def test_a_bad_excluded_date_is_refused_with_a_reason():
    parsed = parse_study_plan(plan(entry(), excluded_dates=["22-12-2026"]))
    assert not parsed.ok
    assert parsed.problems[0].key == "study.problem.excluded_bad_date"


def test_excluded_dates_must_be_a_list():
    parsed = parse_study_plan(plan(entry(), excluded_dates="2026-12-22"))
    assert not parsed.ok
    assert parsed.problems[0].key == "study.problem.excluded_not_list"


def test_a_weekly_schedule_does_not_generate_on_an_excluded_day(db):
    rule = schedule(weekdays=(1, 2, 3, 4, 5))  # every weekday
    db.set_study_excluded_dates(["2026-12-23"])
    rule_id = db.add_study_schedule(rule)
    rule.id = rule_id
    db.sync_study_schedule(rule, today="2026-12-21", horizon_days=7,
                           pdf_path="منطق.pdf",
                           excluded=db.study_excluded_dates())
    dates = {s.date for s in db.list_study_sessions()}
    assert "2026-12-23" not in dates
    assert "2026-12-22" in dates


def test_an_imported_plan_regenerates_around_the_excluded_days(db):
    """The rule and the excluded list are both stored by one import."""
    result = import_study_plan(db, plan(
        weekly(one_time_date="2026-12-21", weekdays=[1, 3]),
        excluded_dates=["2026-12-23"],
    ))
    assert result.ok and result.skipped_excluded == 0
    dates = {s.date for s in db.list_study_sessions()}
    assert "2026-12-21" in dates
    assert "2026-12-23" not in dates      # the excluded Wednesday
    assert "2026-12-28" in dates          # the next Monday still runs
