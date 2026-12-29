"""Pomodoro inside a study session: work and break intervals, nothing more.

A session's duration stays exactly what the plan says. Pomodoro only divides
that window: work, break, work, break, and a longer break after every so many
work intervals. The whole cycle is derived from how far into the session he is
(seconds that actually counted, so a pause freezes the cycle with everything
else), which means it survives a restart without any stored state and cannot
drift from the session's own clock.

The shape comes from a preset, because that is how he named them: 25/5, 40/10,
45/15, or his own two numbers. The long break is not a fourth number to
explain: it is **three times the short break, capped at 30 minutes**. So 25/5
gives 15, 40/10 gives 30, and 45/15 gives 30 (the cap, not 45).

Rules for the edges, decided here rather than left to chance:

* An interval never extends the session. A break that would run past the end
  of the session is cut short by the session ending, and the screen shows the
  interval's remaining time clipped to the session's own remaining time.
* A pause during a work interval freezes that interval: the work time left is
  exactly what it was when he walked away, and it resumes there.
* A break is not idleness. The session does not pause for being away during a
  break, and the break advances in real time, because a break is for leaving
  the desk.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

DEFAULT_WORK_SECONDS = 25 * 60
DEFAULT_BREAK_SECONDS = 5 * 60
DEFAULT_CYCLES_BEFORE_LONG = 4
#: Three short breaks' worth, and never more than half an hour.
LONG_BREAK_FACTOR = 3
LONG_BREAK_CAP_SECONDS = 30 * 60

#: Quick starting points, in minutes: (work, break). They fill the two
#: numbers; they are not the only choices, and nothing is stored as "a preset".
PRESETS: dict[str, tuple[int, int]] = {
    "25/5": (25, 5),
    "40/10": (40, 10),
    "45/15": (45, 15),
}
#: What a session can hold: the same bounds the importer puts on a session's
#: own length, plus the two rules that keep a split sensible.
MIN_WORK_MINUTES = 5
MIN_BREAK_MINUTES = 1
MAX_INTERVAL_MINUTES = 24 * 60


def long_break_seconds(break_seconds: int) -> int:
    """The long break that goes with a short one: 3x, capped at 30 minutes."""
    return min(max(0, int(break_seconds)) * LONG_BREAK_FACTOR, LONG_BREAK_CAP_SECONDS)


class IntervalKind(str, Enum):
    WORK = "WORK"
    BREAK = "BREAK"
    LONG_BREAK = "LONG_BREAK"


@dataclass(frozen=True)
class PomodoroConfig:
    """Global settings; one cycle shape for every session."""

    enabled: bool = True
    work_seconds: int = DEFAULT_WORK_SECONDS
    break_seconds: int = DEFAULT_BREAK_SECONDS
    cycles_before_long_break: int = DEFAULT_CYCLES_BEFORE_LONG

    def __post_init__(self) -> None:
        for name, value, low, high in (
            ("work_seconds", self.work_seconds, 60, 24 * 3600),
            ("break_seconds", self.break_seconds, 60, 24 * 3600),
        ):
            if not low <= int(value) <= high:
                raise ValueError(f"{name} must be between {low} and {high} seconds.")
        if not 1 <= int(self.cycles_before_long_break) <= 24:
            raise ValueError("cycles_before_long_break must be between 1 and 24.")

    @property
    def long_break_seconds(self) -> int:
        return long_break_seconds(self.break_seconds)

    @property
    def work_minutes(self) -> int:
        return self.work_seconds // 60

    @property
    def break_minutes(self) -> int:
        return self.break_seconds // 60

    @property
    def cycle_seconds(self) -> int:
        """One full round: N work intervals, N-1 short breaks, one long break."""
        return (
            self.cycles_before_long_break * self.work_seconds
            + (self.cycles_before_long_break - 1) * self.break_seconds
            + self.long_break_seconds
        )

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "work_minutes": self.work_minutes,
            "break_minutes": self.break_minutes,
            "long_break_minutes": self.long_break_seconds // 60,
            "cycles_before_long_break": self.cycles_before_long_break,
        }

    @classmethod
    def from_settings(cls, get) -> "PomodoroConfig":
        """Build from a settings reader (`db.get_setting(key, default)`).

        The two numbers he set are the truth. A quick-start split only ever
        writes them, so there is no second place where the shape lives.
        """
        return cls(
            enabled=bool(get("study_pomodoro_enabled", True)),
            work_seconds=int(get("study_pomodoro_work_seconds", DEFAULT_WORK_SECONDS)),
            break_seconds=int(get("study_pomodoro_break_seconds", DEFAULT_BREAK_SECONDS)),
            cycles_before_long_break=int(
                get("study_pomodoro_cycles", DEFAULT_CYCLES_BEFORE_LONG)
            ),
        )


def split_problems(
    work_minutes: int,
    break_minutes: int,
    shortest_session_seconds: int | None = None,
) -> list[tuple[str, str]]:
    """What is wrong with a split, as (field, i18n key) pairs. Empty is good.

    The rules, in the words they are shown in:

    * work at least 5 minutes, and no more than 24 hours;
    * break at least 1 minute, and never more than half the work time, so a
      long break cannot be set against a little study;
    * work must fit inside the shortest sitting in the plan, or that sitting
      would never get a single work interval.

    Nothing is clamped: a corrected number is a number he did not choose.
    """
    problems: list[tuple[str, str]] = []
    try:
        work = int(work_minutes)
    except (TypeError, ValueError):
        return [("work", "study.pomodoro.work_number")]
    try:
        rest = int(break_minutes)
    except (TypeError, ValueError):
        return [("break", "study.pomodoro.break_number")]
    if work < MIN_WORK_MINUTES:
        problems.append(("work", "study.pomodoro.work_min"))
    elif work > MAX_INTERVAL_MINUTES:
        problems.append(("work", "study.pomodoro.work_max"))
    if rest < MIN_BREAK_MINUTES:
        problems.append(("break", "study.pomodoro.break_min"))
    elif rest * 2 > work:
        problems.append(("break", "study.pomodoro.break_over_half"))
    if (
        shortest_session_seconds
        and work * 60 > int(shortest_session_seconds)
        and not any(field == "work" for field, _ in problems)
    ):
        problems.append(("work", "study.pomodoro.work_over_session"))
    return problems


@dataclass(frozen=True)
class PomodoroInterval:
    """Which interval he is in, and how much of it is left."""

    kind: IntervalKind
    index: int          # 1-based work interval number within the current round
    remaining_seconds: int
    length_seconds: int
    round_number: int = 1

    @property
    def is_work(self) -> bool:
        return self.kind is IntervalKind.WORK

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "index": self.index,
            "round": self.round_number,
            "remaining_seconds": self.remaining_seconds,
            "length_seconds": self.length_seconds,
        }


def interval_at(elapsed_seconds: int, config: PomodoroConfig,
                session_remaining_seconds: int | None = None) -> PomodoroInterval | None:
    """The interval at `elapsed_seconds` into the session.

    `session_remaining_seconds` clips the answer: an interval never outlives
    the session that contains it.
    """
    if not config.enabled:
        return None
    elapsed = max(0, int(elapsed_seconds))
    cycle = config.cycle_seconds
    round_number = elapsed // cycle + 1
    position = elapsed % cycle

    work = config.work_seconds
    short = config.break_seconds
    long_break = config.long_break_seconds
    for index in range(1, config.cycles_before_long_break + 1):
        if position < work:
            return PomodoroInterval(
                kind=IntervalKind.WORK, index=index,
                remaining_seconds=_clip(work - position, session_remaining_seconds),
                length_seconds=work,
                round_number=round_number,
            )
        position -= work
        is_last = index == config.cycles_before_long_break
        span = long_break if is_last else short
        if position < span:
            return PomodoroInterval(
                kind=IntervalKind.LONG_BREAK if is_last else IntervalKind.BREAK,
                index=index,
                remaining_seconds=_clip(span - position, session_remaining_seconds),
                length_seconds=span,
                round_number=round_number,
            )
        position -= span
    return None  # pragma: no cover - the arithmetic above always lands


def _clip(remaining: int, session_remaining_seconds: int | None) -> int:
    if session_remaining_seconds is None:
        return max(0, remaining)
    return max(0, min(remaining, session_remaining_seconds))


def work_elapsed_seconds(elapsed_seconds: int, config: PomodoroConfig) -> int:
    """How much of `elapsed_seconds` was work rather than break."""
    if not config.enabled:
        return max(0, int(elapsed_seconds))
    elapsed = max(0, int(elapsed_seconds))
    work = config.work_seconds
    short = config.break_seconds
    long_break = config.long_break_seconds
    cycle = config.cycle_seconds
    rounds, position = divmod(elapsed, cycle)
    done = rounds * config.cycles_before_long_break * work
    for index in range(1, config.cycles_before_long_break + 1):
        if position <= 0:
            break
        step = min(position, work)
        done += step
        position -= step
        if position <= 0:
            break
        span = long_break if index == config.cycles_before_long_break else short
        position -= min(position, span)
    return done


def work_remaining_seconds(
    elapsed_seconds: int,
    config: PomodoroConfig,
    session_remaining_seconds: int,
) -> int:
    """Study seconds still ahead of him, with the breaks taken out.

    This is the number the reader counts down: a 30-minute sitting on 25/5
    reads 25 minutes of study, because the five-minute break is not study time.
    Derived from the same arithmetic as `interval_at`, so it needs no stored
    state, cannot drift from the session's own clock, and freezes with it.
    """
    remaining = max(0, int(session_remaining_seconds))
    if not config.enabled:
        return remaining
    total = int(elapsed_seconds) + remaining
    work_total, _rest = pomodoro_split(total, config)
    done = work_elapsed_seconds(int(elapsed_seconds), config)
    return max(0, min(remaining, work_total - done))


def pomodoro_split(duration_seconds: int, config: PomodoroConfig) -> tuple[int, int]:
    """How a window divides into (work, break) seconds.

    Breaks are inside the window, not added to it, and the last interval is
    cut where the session ends, so the two numbers always add up to the
    session's own duration. That is what the screen shows, so a 45-minute
    sitting reads as 30 minutes of work and 15 of breaks rather than looking
    like 45 minutes of work.
    """
    total = max(0, int(duration_seconds))
    if not config.enabled or total == 0:
        return total, 0
    work = rest = 0
    elapsed = 0
    while elapsed < total:
        interval = interval_at(elapsed, config)
        if interval is None:  # pragma: no cover - config is enabled here
            break
        span = min(interval.remaining_seconds, total - elapsed)
        if interval.is_work:
            work += span
        else:
            rest += span
        if span <= 0:  # pragma: no cover - guards a zero-length interval
            break
        elapsed += span
    return work, rest
