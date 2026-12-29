"""Tests for the day log: what had focus, and how the stretches are cut.

The clock is injected, so a "day" is a handful of calls rather than a handful
of hours.
"""

import pytest

from app.core.clock import FakeClock
from app.core.tracking.daylog import KIND_APP, KIND_GAME, KIND_SITE, DayLog, Sample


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
    log.poll(Sample(KIND_APP, "code.exe"), now=0.0)
    # He walked away: the stretch ends where he was last seen, and the idle
    # ticks record nothing at all.
    log.poll(Sample(KIND_APP, "code.exe"), now=60.0, idle_seconds=200)
    log.poll(Sample(KIND_APP, "code.exe"), now=600.0, idle_seconds=500)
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
