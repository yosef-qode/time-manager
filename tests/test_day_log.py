"""Tests for the day log: what had focus, and how the stretches are cut.

The clock is injected, so a "day" is a handful of calls rather than a handful
of hours.
"""

import pytest

from app.core.clock import FakeClock
from app.core.tracking.daylog import (
    KIND_APP, KIND_GAME, KIND_SITE, DayLog, Sample, summarise,
)


class _Store:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add_activity_row(self, **row) -> None:
        self.rows.append(row)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def _log(clock, **kwargs) -> tuple[DayLog, _Store]:
    store = _Store()
    return DayLog(store, clock, **kwargs), store


def test_one_stretch_becomes_one_row(clock) -> None:
    log, store = _log(clock)
    sample = Sample(kind=KIND_APP, name="code.exe", title="main.py")
    log.poll(sample, now=0.0)
    log.poll(sample, now=30.0)
    log.poll(sample, now=60.0)
    log.poll(None, now=90.0)
    assert len(store.rows) == 1
    assert store.rows[0]["seconds"] == 90
    assert store.rows[0]["name"] == "code.exe"
    assert store.rows[0]["kind"] == KIND_APP


def test_a_new_focus_closes_the_previous_stretch(clock) -> None:
    log, store = _log(clock)
    log.poll(Sample(KIND_APP, "code.exe"), now=0.0)
    log.poll(Sample(KIND_SITE, "youtube.com", title="YouTube", domain="youtube.com"), now=10.0)
    log.poll(None, now=25.0)
    assert [(r["name"], r["seconds"]) for r in store.rows] == [
        ("code.exe", 10),
        ("youtube.com", 15),
    ]


def test_a_title_change_is_a_new_stretch(clock) -> None:
    log, store = _log(clock)
    log.poll(Sample(KIND_SITE, "youtube.com", title="A", domain="youtube.com"), now=0.0)
    log.poll(Sample(KIND_SITE, "youtube.com", title="B", domain="youtube.com"), now=5.0)
    log.poll(None, now=9.0)
    assert [r["title"] for r in store.rows] == ["A", "B"]


def test_an_idle_machine_records_nothing(clock) -> None:
    log, store = _log(clock, idle_limit=180)
    sample = Sample(KIND_APP, "code.exe")
    log.poll(sample, now=0.0, idle_seconds=0)
    # He worked for a minute and then walked away. The idle ticks record
    # nothing, and the stretch ends where he was last seen - at that last
    # input - not at the moment the agent noticed he had gone.
    log.poll(sample, now=60.0, idle_seconds=60)
    log.poll(sample, now=300.0, idle_seconds=240)
    log.poll(sample, now=600.0, idle_seconds=540)
    assert [r["seconds"] for r in store.rows] == [60]
    assert len(store.rows) == 1


def test_a_long_stretch_is_cut_into_rows(clock) -> None:
    log, store = _log(clock, merge_seconds=60)
    sample = Sample(KIND_GAME, "League of Legends.exe")
    log.poll(sample, now=0.0)
    log.poll(sample, now=60.0)   # reaches the merge length: one row, reopen
    log.poll(sample, now=90.0)
    log.poll(None, now=120.0)
    assert [r["seconds"] for r in store.rows] == [60, 60]
    assert all(r["kind"] == KIND_GAME for r in store.rows)


def test_flush_writes_the_open_stretch_and_keeps_going(clock) -> None:
    log, store = _log(clock)
    log.poll(Sample(KIND_APP, "code.exe"), now=0.0)
    log.flush(now=20.0)
    log.poll(Sample(KIND_APP, "code.exe"), now=25.0)
    log.close(now=35.0)
    assert [r["seconds"] for r in store.rows] == [20, 15]


def test_a_stretch_under_a_second_is_not_a_row(clock) -> None:
    log, store = _log(clock)
    log.poll(Sample(KIND_APP, "code.exe"), now=0.0)
    log.poll(None, now=0.2)
    assert store.rows == []


def test_summarise_adds_the_day_up() -> None:
    rows = [
        {"kind": KIND_APP, "name": "code.exe", "seconds": 600,
         "started_at": "2026-12-29T09:00:00", "ended_at": "2026-12-29T09:10:00"},
        {"kind": KIND_APP, "name": "code.exe", "seconds": 300,
         "started_at": "2026-12-29T10:00:00", "ended_at": "2026-12-29T10:05:00"},
        {"kind": KIND_SITE, "name": "youtube.com", "seconds": 1200,
         "started_at": "2026-12-29T12:00:00", "ended_at": "2026-12-29T12:20:00"},
        {"kind": KIND_GAME, "name": "League of Legends.exe", "seconds": 1800,
         "started_at": "2026-12-29T21:00:00", "ended_at": "2026-12-29T21:30:00"},
    ]
    day = summarise(rows)
    assert day.total_seconds == 600 + 300 + 1200 + 1800
    assert day.totals[KIND_APP] == [("code.exe", 900)]
    assert day.totals[KIND_SITE] == [("youtube.com", 1200)]
    assert len(day.segments) == 4
    # Nine in the morning is 9/24 of the way along the line.
    start, end, kind = day.segments[0]
    assert round(start, 4) == round(9 / 24, 4)
    assert round(end, 4) == round((9 + 10 / 60) / 24, 4)
    assert kind == KIND_APP


def test_summarise_ignores_rows_with_nothing_in_them() -> None:
    day = summarise([{"kind": KIND_APP, "name": "", "seconds": 60},
                     {"kind": KIND_APP, "name": "x.exe", "seconds": 0}])
    assert day.total_seconds == 0
    assert day.totals == {}


# ------------------------------------------------------- a year of history
@pytest.fixture()
def db(tmp_path):
    from app.database.db import Database

    database = Database(tmp_path / "history.db").connect()
    yield database
    database.close()


def _row(db, day: str, name: str, seconds: int, kind: str = KIND_APP) -> None:
    db.add_activity_row(
        day=day, started=f"{day}T09:00:00", ended=f"{day}T10:00:00",
        seconds=seconds, kind=kind, name=name, title="a title", domain="",
    )


def test_detail_older_than_thirty_days_is_folded_not_lost(db) -> None:
    # Forty days, newest first, so the oldest ten fall outside the window.
    from datetime import date, timedelta

    today = date(2026, 12, 29)
    for offset in range(40):
        day = (today - timedelta(days=offset)).isoformat()
        _row(db, day, "code.exe", 600)
        _row(db, day, "code.exe", 300)
    counts = db.compact_activity(detail_days=30)
    assert counts["folded_days"] == 10
    # The detail of the last thirty days is untouched, stretches and all.
    assert len(db.activity_for_day((today - timedelta(days=29)).isoformat())) == 2
    # The older day keeps its total, without its stretches or its title.
    old = db.activity_for_day((today - timedelta(days=35)).isoformat())
    assert len(old) == 1 and old[0]["seconds"] == 900 and old[0]["title"] == ""
    # A second pass folds nothing: the rows it folded are gone.
    assert db.compact_activity(detail_days=30)["folded_days"] == 0


def test_a_range_reads_both_stores(db) -> None:
    from datetime import date, timedelta

    today = date(2026, 12, 29)
    for offset in (1, 45):
        _row(db, (today - timedelta(days=offset)).isoformat(), "code.exe", 600)
    db.compact_activity(detail_days=30)
    rows = db.activity_totals((today - timedelta(days=60)).isoformat(), today.isoformat())
    assert sorted(row["seconds"] for row in rows) == [600, 600]


def test_the_horizon_rolls_instead_of_growing_forever(db) -> None:
    from datetime import date, timedelta

    today = date(2026, 12, 29)
    _row(db, (today - timedelta(days=500)).isoformat(), "code.exe", 600)
    _row(db, (today - timedelta(days=40)).isoformat(), "code.exe", 600)
    db.compact_activity(detail_days=30, keep_days=365)
    first, last = db.activity_year_bounds()
    assert first == (today - timedelta(days=40)).isoformat()


def test_clearing_takes_the_folded_totals_too(db) -> None:
    from datetime import date, timedelta

    today = date(2026, 12, 29)
    _row(db, (today - timedelta(days=45)).isoformat(), "code.exe", 600)
    _row(db, today.isoformat(), "code.exe", 600)
    db.compact_activity(detail_days=30)
    assert db.clear_activity() == 2
    assert db.activity_for_day(today.isoformat()) == []
    assert db.activity_year_bounds() == (None, None)


def test_a_completed_sitting_writes_its_day_once(db) -> None:
    db.record_session_day("k1", day="2026-12-29", subject="منطق", seconds=1500)
    db.record_session_day("k1", day="2026-12-29", subject="منطق", seconds=1500)
    db.record_session_day("k2", day="2026-12-29", subject="منطق", seconds=600)
    assert db.study_days() == {"2026-12-29": {"منطق": 2100}}


def test_study_days_survive_the_sitting_being_deleted(db) -> None:
    """The stats read their own table, so history is not rewritten by a delete."""
    from app.core.study.models import StudySession

    session = StudySession(
        date="2026-12-29", start_time="18:00", duration_seconds=1800,
        subject="فقه", name="صفحة 1 لصفحة 5", pdf_path="book.pdf",
    )
    session_id = db.add_study_session(session)
    db.set_study_activity(
        f"{session.date}|{session.start_time}|{session.subject}|{session.name}",
        {"active_seconds": 1500, "passive_seconds": 0, "away_seconds": 0},
    )
    db.record_session_day(
        f"{session.date}|{session.start_time}|{session.subject}|{session.name}",
        day=session.date, subject=session.subject, seconds=1500,
    )
    db.delete_study_session(session_id)
    assert db.study_days()["2026-12-29"] == {"فقه": 1500}


def test_the_clock_stops_at_his_last_input(clock) -> None:
    """Time he was away is not credited to the app he left open.

    He used chrome until t=50 and walked away. The agent kept ticking, and at
    t=240 it could see 190 seconds of no input. Chrome's stretch ends at 50 -
    the last moment he touched the machine - not at 240.
    """
    log, store = _log(clock)
    app = Sample(KIND_APP, "chrome.exe")
    for moment in range(0, 51, 10):
        log.poll(app, now=float(moment), idle_seconds=0.0)
    log.poll(app, now=240.0, idle_seconds=190.0)
    assert [(row["name"], row["seconds"]) for row in store.rows] == [("chrome.exe", 50)]


def test_a_sleep_gap_is_not_credited(clock) -> None:
    """A machine asleep for three hours must not credit three hours.

    No tick happens while it sleeps, so the stretch that was open ends at the
    last tick that saw him - and the one after the gap starts fresh at now.
    """
    log, store = _log(clock)
    app = Sample(KIND_APP, "chrome.exe")
    log.poll(app, now=0.0, idle_seconds=0.0)
    log.poll(app, now=10.0, idle_seconds=10.0)
    log.poll(app, now=10800.0, idle_seconds=2.0, gap_seconds=10790.0)
    assert [(row["name"], row["seconds"]) for row in store.rows] == [("chrome.exe", 10)]
    # And the time after waking is counted again, from now.
    log.poll(None, now=10860.0, idle_seconds=0.0)
    assert [row["seconds"] for row in store.rows] == [10, 60]
