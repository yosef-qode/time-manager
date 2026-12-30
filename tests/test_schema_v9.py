"""The v8 -> v9 upgrade: additive, idempotent, and safe to go back from."""

import sqlite3

import pytest

from app.database.db import SCHEMA_VERSION, Database

#: The shape a profile written by 1.5.0 (schema v8) has, cut down to the
#: tables this migration touches. Written out by hand on purpose: the point is
#: to open a file this build did not create.
V8_SCHEMA = """
CREATE TABLE schema_version (version INTEGER NOT NULL, applied_at TEXT NOT NULL);
CREATE TABLE rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, type TEXT NOT NULL,
    target TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE study_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL, start_time TEXT NOT NULL,
    duration_seconds INTEGER NOT NULL CHECK (duration_seconds BETWEEN 60 AND 86400),
    subject TEXT NOT NULL, name TEXT NOT NULL, pdf_path TEXT NOT NULL,
    allowed_apps_json TEXT NOT NULL DEFAULT '[]',
    counted_apps_json TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    plan_fingerprint TEXT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_study_sessions_identity
    ON study_sessions(date, start_time, subject, name);
CREATE TABLE study_file_paths (
    subject TEXT PRIMARY KEY, resolved_path TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
);
CREATE TABLE study_progress (
    pdf_path TEXT PRIMARY KEY, subject TEXT NOT NULL,
    last_page INTEGER NOT NULL CHECK (last_page >= 1), updated_at TEXT NOT NULL
);
"""


def build_v8(path):
    """A profile with one sitting, one document and one page of progress."""
    conn = sqlite3.connect(path)
    conn.executescript(V8_SCHEMA)
    conn.execute("INSERT INTO schema_version(version, applied_at) VALUES(8, '2026-09-23T10:00:00')")
    conn.execute(
        """INSERT INTO study_sessions(date,start_time,duration_seconds,subject,name,
           pdf_path,allowed_apps_json,counted_apps_json,enabled,plan_fingerprint,
           created_at,updated_at)
           VALUES('2026-12-21','16:00',3600,'منطق','logic','المنطق.pdf',
                  '["timemanagertray.exe"]','["timemanagertray.exe"]',1,'fp',
                  '2026-12-01T00:00:00','2026-12-01T00:00:00')"""
    )
    conn.execute(
        """INSERT INTO study_file_paths(subject,resolved_path,label,updated_at)
           VALUES('منطق','/home/his/المنطق.pdf','المنطق.pdf','2026-12-01T00:00:00')"""
    )
    conn.execute(
        """INSERT INTO study_progress(pdf_path,subject,last_page,updated_at)
           VALUES('/home/his/المنطق.pdf','منطق',42,'2026-12-01T00:00:00')"""
    )
    conn.commit()
    conn.close()


@pytest.fixture()
def upgraded(tmp_path):
    path = tmp_path / "v8.db"
    build_v8(path)
    db = Database(path).connect()
    yield db
    db.close()


def test_the_upgrade_adds_the_new_columns_and_the_schedule_table(upgraded):
    columns = {row["name"] for row in upgraded.conn.execute(
        "PRAGMA table_info(study_sessions)")}
    assert {"schedule_id", "allowed_domains_json", "counted_domains_json"} <= columns
    file_columns = {row["name"] for row in upgraded.conn.execute(
        "PRAGMA table_info(study_file_paths)")}
    assert {"library_path", "source_path", "digest"} <= file_columns
    tables = {row["name"] for row in upgraded.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "study_schedules" in tables
    version = upgraded.conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    assert version == SCHEMA_VERSION == 21
    # v10: a sitting can remember when it actually began, for the queue.
    # v12: the heartbeat that tells a restart how long the agent was not
    # watching. v14: the book a recurring schedule is for.
    pause_columns = {row["name"] for row in upgraded.conn.execute(
        "PRAGMA table_info(study_pauses)")}
    assert {"started_at", "seen_at", "skipped_at"} <= pause_columns
    # v15: the days the plan is off, a table of its own.
    assert "study_exclusions" in tables
    # v18: the questions a subject asks and the answers he gave, both new
    # tables, so an older profile gains them empty and keeps every row.
    assert {"study_questions", "study_answers"} <= tables
    # v19: the day log, one row per stretch of focus.
    assert "activity_log" in tables
    # v20: the folded per-day totals behind a year of history, and the study
    # days the stats page reads instead of the sittings table.
    assert {"activity_daily", "study_session_days", "category_overrides"} <= tables
    # v16: a website rule's target is its domain, so the card and the favicon
    # path agree with what the rule actually matches. v17 gives a game rule the
    # whole game's processes, so the launcher and the match are one rule.
    targets = {row["target"] for row in upgraded.conn.execute(
        "SELECT target FROM rules WHERE type='WEBSITE'")}
    assert all("://" not in str(target) for target in targets)
    # v14: the schedule remembers which book it is for; NULL until one is picked.
    schedule_columns = {row["name"] for row in upgraded.conn.execute(
        "PRAGMA table_info(study_schedules)")}
    assert "pdf_path" in schedule_columns


def test_nothing_he_had_is_lost_or_changed(upgraded):
    session = upgraded.list_study_sessions()[0]
    assert session.date == "2026-12-21" and session.subject == "منطق"
    assert session.allowed_apps == ("timemanagertray.exe",)
    # No sitting gains a website rule it never had, and none gains a schedule.
    assert session.allowed_domains == ()
    assert session.counted_domains == ()
    assert session.schedule_id is None
    assert upgraded.get_study_page("/home/his/المنطق.pdf") == 42
    # The website setting: a sitting stored before it existed had no website
    # restriction, so it comes back as Open internet, stored - not blank, and
    # not silently switched to Block all.
    assert session.website_policy == "open"
    assert upgraded.conn.execute(
        "SELECT website_policy FROM study_sessions"
    ).fetchone()["website_policy"] == "open"
    assert upgraded.get_study_file("منطق") == "/home/his/المنطق.pdf"
    info = upgraded.study_file_info("منطق")
    assert info["library_path"] is None and info["digest"] is None


def test_running_the_upgrade_again_changes_nothing(upgraded, tmp_path):
    before = [dict(row) for row in upgraded.conn.execute("SELECT * FROM study_sessions")]
    upgraded._migrate()  # the same call a second start makes
    after = [dict(row) for row in upgraded.conn.execute("SELECT * FROM study_sessions")]
    assert before == after


def test_an_older_build_can_still_read_the_file(upgraded):
    """A rollback keeps working: the v8 columns are all still there."""
    row = upgraded.conn.execute(
        """SELECT date,start_time,duration_seconds,subject,name,pdf_path,
           allowed_apps_json,counted_apps_json,enabled,plan_fingerprint
           FROM study_sessions"""
    ).fetchone()
    assert row["subject"] == "منطق"
    assert row["pdf_path"] == "المنطق.pdf"
    # The old path lookup an older build uses still answers.
    assert upgraded.conn.execute(
        "SELECT resolved_path FROM study_file_paths WHERE subject='منطق'"
    ).fetchone()["resolved_path"] == "/home/his/المنطق.pdf"


def test_a_sitting_can_now_be_given_websites_and_a_schedule(upgraded):
    from app.core.study.models import StudySchedule

    session = upgraded.list_study_sessions()[0]
    session.allowed_domains = ("khanacademy.org",)
    upgraded.update_study_session_checked(session)
    assert upgraded.get_study_session(session.id).allowed_domains == ("khanacademy.org",)

    schedule = StudySchedule(
        subject="منطق", name="logic", start_time="16:00", duration_seconds=3600,
        weekdays=(1, 3), start_date="2026-12-21", website_policy="block_all",
    )
    schedule.id = upgraded.add_study_schedule(schedule)
    assert upgraded.get_study_schedule(schedule.id).weekdays == (1, 3)
    assert upgraded.get_study_schedule(schedule.id).website_policy == "block_all"
