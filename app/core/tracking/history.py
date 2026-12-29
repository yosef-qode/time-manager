"""The activity log over more than one day: a week, a year, and the stats.

The day screen answers "where did today go". These functions answer the same
question over a longer window, and they do it from one shape of input: rows of
``{day, kind, name, seconds}``, which is what the database hands back whether
the day is still stored as stretches or has been folded into a per-day total.

Everything here is pure: no database, no clock, no Qt. The week starts on
Sunday, because that is how the week is read where he lives, and every function
that needs "this week" takes it from `week_start` so the rule lives in one
place.

Two habits worth keeping, because a stats screen is easy to make dishonest:

* a day with nothing recorded is a gap, not a zero. It is left out of averages
  rather than dragging them down, and the screen says so.
* nothing is invented. Every number here is a sum, a count or a comparison of
  something the app measured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as date_cls
from datetime import timedelta

__all__ = [
    "DayTotal", "WeekSummary", "MonthTotal", "YearSummary", "StudyStats",
    "KINDS", "totals_by_day", "week_start", "week_days", "summarise_week",
    "summarise_year", "study_streaks", "build_stats",
]

from app.core.tracking.daylog import KIND_APP, KIND_GAME, KIND_SITE

#: The three kinds, in the order every screen shows them.
KINDS = (KIND_APP, KIND_GAME, KIND_SITE)

#: Sunday is the first day of the week here: Python's Monday=0 needs shifting.
_SUNDAY_FIRST_OFFSET = 6


@dataclass(frozen=True)
class DayTotal:
    """One day's totals: per kind, and the items inside each kind."""

    day: str
    totals: dict[str, int] = field(default_factory=dict)
    items: dict[str, list[tuple[str, int]]] = field(default_factory=dict)

    @property
    def total_seconds(self) -> int:
        return sum(self.totals.values())


def totals_by_day(rows: list[dict]) -> dict[str, DayTotal]:
    """Group ``{day, kind, name, seconds}`` rows into one total per day."""
    per_day: dict[str, dict[str, dict[str, int]]] = {}
    for row in rows:
        day = str(row.get("day") or "")
        kind = str(row.get("kind") or KIND_APP)
        name = str(row.get("name") or "")
        seconds = int(row.get("seconds") or 0)
        if not day or not name or seconds <= 0:
            continue
        per_day.setdefault(day, {}).setdefault(kind, {})
        bucket = per_day[day][kind]
        bucket[name] = bucket.get(name, 0) + seconds
    out: dict[str, DayTotal] = {}
    for day, kinds in per_day.items():
        totals = {kind: sum(items.values()) for kind, items in kinds.items()}
        items = {
            kind: sorted(bucket.items(), key=lambda item: (-item[1], item[0]))
            for kind, bucket in kinds.items()
        }
        out[day] = DayTotal(day=day, totals=totals, items=items)
    return out


def week_start(day: date_cls) -> date_cls:
    """The Sunday on or before `day`."""
    return day - timedelta(days=(day.weekday() - _SUNDAY_FIRST_OFFSET) % 7)


def week_days(start: date_cls) -> list[str]:
    """The seven ISO days of the week beginning at `start`."""
    return [(start + timedelta(days=offset)).isoformat() for offset in range(7)]


@dataclass(frozen=True)
class WeekSummary:
    """Seven days side by side, and the week's own totals."""

    start: str
    days: list[DayTotal]           # always seven, in Sunday-first order
    totals: dict[str, int]
    busiest_day: str | None
    busiest_seconds: int

    @property
    def total_seconds(self) -> int:
        return sum(self.totals.values())


def summarise_week(rows: list[dict], *, start: date_cls) -> WeekSummary:
    """One week's totals, with the empty days kept in place and left empty."""
    by_day = totals_by_day(rows)
    days = [by_day.get(day, DayTotal(day=day)) for day in week_days(start)]
    totals: dict[str, int] = {}
    for day in days:
        for kind, seconds in day.totals.items():
            totals[kind] = totals.get(kind, 0) + seconds
    busiest = max(days, key=lambda item: item.total_seconds, default=None)
    busiest_day = busiest.day if busiest and busiest.total_seconds else None
    return WeekSummary(
        start=start.isoformat(),
        days=days,
        totals=totals,
        busiest_day=busiest_day,
        busiest_seconds=busiest.total_seconds if busiest else 0,
    )


@dataclass(frozen=True)
class MonthTotal:
    """One month's totals, keyed by ``YYYY-MM``."""

    month: str
    totals: dict[str, int] = field(default_factory=dict)

    @property
    def total_seconds(self) -> int:
        return sum(self.totals.values())


@dataclass(frozen=True)
class YearSummary:
    """A year month by month, and the year's own totals."""

    year: int
    months: list[MonthTotal]        # newest month first
    totals: dict[str, int]
    days_recorded: int

    @property
    def total_seconds(self) -> int:
        return sum(self.totals.values())

    @property
    def average_per_day(self) -> int:
        """Tracked seconds per recorded day: gaps are not zeros."""
        return int(self.total_seconds / self.days_recorded) if self.days_recorded else 0


def summarise_year(rows: list[dict], *, year: int) -> YearSummary:
    """A calendar year, month by month, with empty months kept in place."""
    per_month: dict[str, dict[str, int]] = {}
    days: set[str] = set()
    for row in rows:
        day = str(row.get("day") or "")
        kind = str(row.get("kind") or KIND_APP)
        seconds = int(row.get("seconds") or 0)
        if not day or seconds <= 0:
            continue
        per_month.setdefault(day[:7], {}).setdefault(kind, 0)
        per_month[day[:7]][kind] += seconds
        days.add(day)
    months: list[MonthTotal] = []
    for month in sorted(per_month, reverse=True):
        months.append(MonthTotal(month=month, totals=dict(per_month[month])))
    totals: dict[str, int] = {}
    for month in months:
        for kind, seconds in month.totals.items():
            totals[kind] = totals.get(kind, 0) + seconds
    return YearSummary(year=year, months=months, totals=totals, days_recorded=len(days))


def study_streaks(days: set[str], *, today: date_cls) -> tuple[int, str | None, int, tuple[str, str] | None]:
    """(current run, its start, longest run, that run's first and last day).

    A run is consecutive calendar days that each have a completed sitting. A
    day with nothing recorded ends the run; a day that has not happened yet
    cannot. Today counts as soon as it has a sitting, and a run that reaches
    back to yesterday is still current, because the day is not over.
    """
    if not days:
        return 0, None, 0, None
    ordered = sorted(days)
    runs: list[tuple[str, str]] = []
    start = previous = ordered[0]
    for day in ordered[1:]:
        if date_cls.fromisoformat(day) - date_cls.fromisoformat(previous) == timedelta(days=1):
            previous = day
            continue
        runs.append((start, previous))
        start = previous = day
    runs.append((start, previous))

    # Ties go to the most recent run: "your longest streak" reading as the
    # older of two equal runs would be needlessly discouraging.
    longest = max(runs, key=lambda run: (_run_length(run), run[1]))
    current = 0
    current_start: str | None = None
    last_start, last_end = runs[-1]
    ends_today_or_yesterday = date_cls.fromisoformat(last_end) >= today - timedelta(days=1)
    if ends_today_or_yesterday:
        current = _run_length((last_start, last_end))
        current_start = last_start
    return current, current_start, _run_length(longest), longest


def _run_length(run: tuple[str, str]) -> int:
    first, last = run
    return (date_cls.fromisoformat(last) - date_cls.fromisoformat(first)).days + 1


@dataclass(frozen=True)
class StudyStats:
    """What the stats screen shows, all of it measured, none of it awarded."""

    longest_day: tuple[str, int] | None
    top_app: tuple[str, int] | None
    top_site: tuple[str, int] | None
    average_per_day: int
    days_recorded: int
    current_streak: int
    current_streak_start: str | None
    longest_streak: int
    longest_streak_range: tuple[str, str] | None
    best_weekday: tuple[int, int] | None    # 0 = Sunday
    subjects: list[tuple[str, int]]
    this_week_seconds: int
    last_week_seconds: int


def build_stats(
    *,
    activity_rows: list[dict],
    study_days: dict[str, dict[str, int]],
    today: date_cls,
) -> StudyStats:
    """Every number on the stats screen, from the two tables behind it.

    `activity_rows` is ``{day, kind, name, seconds}``; `study_days` is
    ``{day: {subject: seconds}}``, the per-day study totals written when a
    sitting completes. Nothing here reads the sittings table itself, so a
    deleted sitting does not rewrite history.
    """
    by_day = totals_by_day(activity_rows)
    longest_day: tuple[str, int] | None = None
    top_app: tuple[str, int] | None = None
    top_site: tuple[str, int] | None = None
    app_totals: dict[str, int] = {}
    site_totals: dict[str, int] = {}
    for day, total in by_day.items():
        if longest_day is None or total.total_seconds > longest_day[1]:
            longest_day = (day, total.total_seconds)
        for name, seconds in total.items.get(KIND_APP, []):
            app_totals[name] = app_totals.get(name, 0) + seconds
        for name, seconds in total.items.get(KIND_SITE, []):
            site_totals[name] = site_totals.get(name, 0) + seconds
    if app_totals:
        name = max(app_totals, key=lambda key: (app_totals[key], key))
        top_app = (name, app_totals[name])
    if site_totals:
        name = max(site_totals, key=lambda key: (site_totals[key], key))
        top_site = (name, site_totals[name])

    recorded = [total for total in by_day.values() if total.total_seconds > 0]
    average = (
        int(sum(total.total_seconds for total in recorded) / len(recorded))
        if recorded else 0
    )

    study_day_set = {day for day, subjects in study_days.items() if sum(subjects.values()) > 0}
    current, current_start, longest, longest_range = study_streaks(study_day_set, today=today)

    weekday_totals: dict[int, int] = {}
    for day, subjects in study_days.items():
        seconds = sum(subjects.values())
        if seconds <= 0:
            continue
        index = (date_cls.fromisoformat(day).weekday() + 1) % 7  # Sunday = 0
        weekday_totals[index] = weekday_totals.get(index, 0) + seconds
    best_weekday = None
    if weekday_totals:
        index = max(weekday_totals, key=lambda key: (weekday_totals[key], -key))
        best_weekday = (index, weekday_totals[index])

    subject_totals: dict[str, int] = {}
    for subjects in study_days.values():
        for subject, seconds in subjects.items():
            if seconds > 0:
                subject_totals[subject] = subject_totals.get(subject, 0) + seconds
    subjects = sorted(subject_totals.items(), key=lambda item: (-item[1], item[0]))

    this_start = week_start(today)
    last_start = this_start - timedelta(days=7)
    this_week = sum(
        seconds for day, subjects in study_days.items()
        if this_start.isoformat() <= day <= (this_start + timedelta(days=6)).isoformat()
        for seconds in subjects.values()
    )
    last_week = sum(
        seconds for day, subjects in study_days.items()
        if last_start.isoformat() <= day <= (last_start + timedelta(days=6)).isoformat()
        for seconds in subjects.values()
    )

    return StudyStats(
        longest_day=longest_day,
        top_app=top_app,
        top_site=top_site,
        average_per_day=average,
        days_recorded=len(recorded),
        current_streak=current,
        current_streak_start=current_start,
        longest_streak=longest,
        longest_streak_range=longest_range,
        best_weekday=best_weekday,
        subjects=subjects,
        this_week_seconds=this_week,
        last_week_seconds=last_week,
    )
