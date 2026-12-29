"""The activity log over a week, a year, and the stats screen.

Everything here is arithmetic over rows the app measured. The two rules that
matter most, and that a stats screen gets wrong quietly:

* an empty day is a gap, not a zero, so it never drags an average down;
* nothing is invented - a number that cannot be measured is absent, not 0.
"""

from datetime import date, timedelta

import pytest

from app.core.tracking.history import (
    build_stats, study_streaks, summarise_week, summarise_year, totals_by_day,
    week_start,
)


def row(day: str, name: str, seconds: int, kind: str = "app") -> dict:
    return {"day": day, "kind": kind, "name": name, "seconds": seconds}


# ------------------------------------------------------------------ the week
def test_the_week_starts_on_sunday() -> None:
    # 2026-12-29 is a Tuesday; the Sunday on or before it is the 27th.
    assert week_start(date(2026, 12, 29)) == date(2026, 12, 27)
    assert week_start(date(2026, 12, 27)) == date(2026, 12, 27)
    assert week_start(date(2027, 1, 2)) == date(2026, 12, 27)


def test_a_week_keeps_its_empty_days_in_place() -> None:
    rows = [row("2026-12-27", "Code", 600), row("2026-12-29", "Chrome", 300, "site")]
    week = summarise_week(rows, start=date(2026, 12, 27))
    assert [day.day for day in week.days] == [
        "2026-12-27", "2026-12-28", "2026-12-29", "2026-12-30",
        "2026-12-31", "2027-01-01", "2027-01-02",
    ]
    assert week.days[1].total_seconds == 0        # nothing recorded that day
    assert week.totals == {"app": 600, "site": 300}
    assert week.busiest_day == "2026-12-27"
    assert week.busiest_seconds == 600


def test_a_week_with_nothing_recorded_has_no_busiest_day() -> None:
    week = summarise_week([], start=date(2026, 12, 27))
    assert week.busiest_day is None
    assert week.total_seconds == 0


# ------------------------------------------------------------------ the year
def test_a_year_sums_months_newest_first() -> None:
    rows = [
        row("2026-01-05", "Code", 100), row("2026-01-06", "Code", 200),
        row("2026-03-01", "Word", 400, "app"),
    ]
    year = summarise_year(rows, year=2026)
    assert [month.month for month in year.months] == ["2026-03", "2026-01"]
    assert year.totals == {"app": 700}
    assert year.days_recorded == 3
    assert year.average_per_day == 233      # 700 / 3, and gaps are not zeros


# ----------------------------------------------------------------- streaks
def test_a_streak_counts_consecutive_days_with_a_sitting() -> None:
    days = {"2026-12-24", "2026-12-25", "2026-12-27", "2026-12-28"}
    current, start, longest, span = study_streaks(days, today=date(2026, 12, 29))
    assert current == 2 and start == "2026-12-27"
    assert longest == 2 and span == ("2026-12-27", "2026-12-28")


def test_a_streak_that_ended_before_yesterday_is_not_current() -> None:
    days = {"2026-12-20", "2026-12-21"}
    current, start, longest, _ = study_streaks(days, today=date(2026, 12, 29))
    assert current == 0 and start is None
    assert longest == 2


def test_a_streak_reaching_yesterday_is_still_current() -> None:
    days = {"2026-12-27", "2026-12-28"}
    current, _, _, _ = study_streaks(days, today=date(2026, 12, 29))
    assert current == 2


def test_no_sittings_is_no_streak() -> None:
    assert study_streaks(set(), today=date(2026, 12, 29)) == (0, None, 0, None)


# ------------------------------------------------------------------ the stats
def test_the_stats_measure_what_the_app_recorded() -> None:
    today = date(2026, 12, 29)
    activity = [
        row("2026-12-28", "Code", 3600),
        row("2026-12-28", "Chrome", 1800, "site"),
        row("2026-12-29", "Code", 1200),
        row("2026-12-29", "WhatsApp", 600),
    ]
    study = {
        "2026-12-27": {"منطق": 1800},
        "2026-12-28": {"منطق": 900, "فقه": 600},
        "2026-12-22": {"فقه": 1200},
    }
    stats = build_stats(activity_rows=activity, study_days=study, today=today)
    assert stats.longest_day == ("2026-12-28", 5400)
    assert stats.top_app == ("Code", 4800)
    assert stats.top_site == ("Chrome", 1800)
    assert stats.days_recorded == 2
    assert stats.average_per_day == 3600        # (5400 + 1800) / 2
    assert stats.current_streak == 2
    assert stats.subjects[0] == ("منطق", 2700)
    assert stats.this_week_seconds == 1800 + 900 + 600   # Sun 27 and Mon 28
    assert stats.last_week_seconds == 1200               # Tue 22
    # Sunday (0) is his best study day: 1800 there against 1500 on Monday.
    assert stats.best_weekday == (0, 1800)


def test_stats_with_nothing_recorded_say_nothing() -> None:
    stats = build_stats(activity_rows=[], study_days={}, today=date(2026, 12, 29))
    assert stats.longest_day is None
    assert stats.top_app is None and stats.top_site is None
    assert stats.average_per_day == 0 and stats.days_recorded == 0
    assert stats.best_weekday is None and stats.subjects == []


def test_totals_by_day_ignores_empty_names_and_zero_rows() -> None:
    rows = [row("2026-12-29", "", 100), row("2026-12-29", "Code", 0),
            row("2026-12-29", "Code", 60)]
    assert totals_by_day(rows)["2026-12-29"].totals == {"app": 60}
