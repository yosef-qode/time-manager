"""A day whose rows were written on both sides of the aware-timestamp change.

His profile was migrated on 30 Dec and still holds sittings from before it, so
`activity_log` contains naive timestamps next to aware ones - and a stretch that
was open across the change has a naive start and an aware end in the same row.
Subtracting those raised TypeError, the day page summarises on its first
refresh, and the window died before it was ever shown (1.8.30, exit code 1).
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core.tracking.daylog import summarise  # noqa: E402


def _row(start, end, seconds=60, name="Code"):
    return {"kind": "app", "name": name, "seconds": seconds,
            "started_at": start, "ended_at": end}


def test_naive_and_aware_rows_summarise_together():
    rows = [
        _row("2026-12-29 09:00:00", "2026-12-29 09:01:00"),
        _row("2026-12-29T10:00:00+02:00", "2026-12-29T10:01:00+02:00"),
        # The row that used to kill the window: written across the change.
        _row("2026-12-29 11:00:00", "2026-12-29T11:00:30+02:00", seconds=30,
             name="Browser"),
    ]
    summary = summarise(rows)
    assert summary.total_seconds == 150
    assert len(summary.segments) == 3
    # Every segment is a fraction of the day, whatever the row's convention.
    for left, right, _kind in summary.segments:
        assert 0.0 <= left <= right <= 1.0


def test_a_naive_row_lands_at_its_local_wall_clock_time():
    """Naive values were written as local time, so they are read back that way."""
    summary = summarise([_row("2026-12-29 12:00:00", "2026-12-29 12:10:00")])
    left, right, _kind = summary.segments[0]
    assert 0.49 < left < 0.51
    assert left < right


def test_an_unreadable_row_is_skipped_not_raised():
    summary = summarise([
        _row("", ""),
        _row("not a date", "also not"),
        _row("2026-12-29 12:00:00", "2026-12-29 12:10:00"),
    ])
    assert summary.total_seconds == 180      # the bad rows still count time
    assert len(summary.segments) == 1        # but they cannot be placed


def test_a_row_that_ends_before_it_starts_does_not_invert_the_day():
    summary = summarise([_row("2026-12-29 12:00:00", "2026-12-29 09:00:00")])
    left, right, _kind = summary.segments[0]
    assert left <= right


# ------------------------------------------------------- the window itself
def _service(tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessSource

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessSource())
    return service


def _insert_old_rows(service, day="2026-12-29"):
    """Rows as 1.8.28 wrote them: naive, plus one aware end."""
    conn = service.db._conn
    conn.execute(
        "INSERT INTO activity_log(day, started_at, ended_at, seconds, kind, name, title, domain)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (day, "2026-12-29 09:00:00", "2026-12-29 09:30:00", 1800, "app", "Code", "", ""),
    )
    conn.execute(
        "INSERT INTO activity_log(day, started_at, ended_at, seconds, kind, name, title, domain)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (day, "2026-12-29 10:00:00", "2026-12-29T10:30:00+02:00", 1800, "app", "Browser", "", ""),
    )
    conn.commit()


def test_the_main_window_opens_on_a_profile_with_old_rows(qapp, tmp_path):
    """The test that would have caught the 1.8.30 startup crash."""
    from app.ui.qt.main_window import MainWindow

    service = _service(tmp_path)
    service.start_background()
    _insert_old_rows(service)
    try:
        window = MainWindow(service, tray=None)
        # The day page summarises during construction: reaching here means the
        # window survived its own first refresh.
        window._select_nav("day")
        window.refresh()
        assert window.day_page is not None
        window.close()
    finally:
        service.stop()


def test_a_broken_day_says_so_instead_of_taking_the_window_down(qapp, tmp_path, monkeypatch):
    from app.ui.qt import day as day_module
    from app.ui.qt.main_window import MainWindow

    def boom(rows):
        raise TypeError("can't subtract offset-naive and offset-aware datetimes")

    service = _service(tmp_path)
    service.start_background()
    monkeypatch.setattr(day_module, "summarise", boom)
    try:
        window = MainWindow(service, tray=None)
        window._select_nav("day")
        window.refresh()
        assert window.day_page.empty.isHidden() is False
        window.close()
    finally:
        service.stop()


def test_a_row_this_build_writes_has_one_convention_on_both_ends(tmp_path):
    """The writer, not only the reader: `began.fromtimestamp` gave a naive end.

    That is how the bad rows were made in the first place - `SystemClock.local_now`
    is aware, the classmethod `fromtimestamp` is not - so a fix that only
    normalised on read would keep producing them.
    """
    from datetime import datetime

    from app.core.clock import FakeClock
    from app.core.tracking.daylog import DayLog, Sample
    from app.database.db import Database

    db = Database(tmp_path / "w.db").connect()
    clock = FakeClock()
    log = DayLog(db, clock, merge_seconds=30)
    log.poll(Sample(kind="app", name="Code", title="", domain=""), now=clock.mono())
    clock.advance(120)
    log.poll(None, now=clock.mono())
    db.close()

    db = Database(tmp_path / "w.db").connect()
    try:
        rows = db._conn.execute("SELECT * FROM activity_log").fetchall()
    finally:
        db.close()
    assert len(rows) == 1
    row = dict(rows[0])
    started = datetime.fromisoformat(row["started_at"])
    ended = datetime.fromisoformat(row["ended_at"])
    assert (started.tzinfo is None) == (ended.tzinfo is None), row
    # And the day page can place it.
    summary = summarise([row])
    assert len(summary.segments) == 1
    assert summary.total_seconds == 120
