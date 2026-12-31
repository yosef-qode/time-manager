"""What he was in, all day: apps, games and sites, with the window title.

The usage rules answer "how much of this app is left". This answers a different
question - "where did the day go" - so it records what had focus and for how
long, whether or not a rule covers it, and it does so for the whole day rather
than inside a study sitting.

How it is kept small: one row per uninterrupted stretch, not one per tick. A
stretch ends when the focused thing changes, when the window title changes
(which is how a browser moving between pages shows up), or when it has run for
`merge_seconds`, whichever comes first. A minute of reading one page is one
row, not sixty.

What it refuses to do: count time he was not there. When the machine has been
idle past `idle_limit`, the open stretch is closed at the last moment he was
seen and nothing is recorded until he comes back. A sleeping machine therefore
shows a gap, not eight hours of "Desktop".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

__all__ = ["DayLog", "Sample", "DaySummary", "summarise", "is_own_app",
           "OWN_EXE_NAMES", "KIND_APP", "KIND_GAME", "KIND_SITE"]

log = logging.getLogger(__name__)

#: What the row was: an application, a game, or a website in a browser.
KIND_APP = "app"
KIND_GAME = "game"
KIND_SITE = "site"

#: Time Manager's own two images. The window he is looking at and the tray in
#: the corner are the tool, not something he did: they never count as usage,
#: neither in the day screen nor in the statistics.
OWN_EXE_NAMES = frozenset({"timemanager.exe", "timemanagertray.exe"})


def is_own_app(name: str) -> bool:
    """True when this activity row is Time Manager itself."""
    return str(name or "").strip().lower() in OWN_EXE_NAMES


@dataclass(frozen=True)
class Sample:
    """One moment: what had focus, what it was called, and what it showed."""

    kind: str
    name: str
    title: str = ""
    domain: str = ""

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.kind, self.name, self.domain, self.title)


class DayLog:
    """Turns the focused window into stretches, and the stretches into rows."""

    def __init__(
        self,
        db,
        clock,
        *,
        merge_seconds: int = 300,
        idle_limit: float = 180.0,
    ) -> None:
        self._db = db
        self._clock = clock
        self._merge = max(30, int(merge_seconds))
        self._idle_limit = float(idle_limit)
        self._current: Sample | None = None
        #: When the stretch began, on both clocks: the monotonic one measures
        #: it (a wall-clock change cannot lengthen a row), the wall one dates
        #: it (which day it belongs to, and what the row says it started).
        self._since: float | None = None
        self._since_wall: datetime | None = None

    # ------------------------------------------------------------------ poll
    def poll(
        self,
        sample: Sample | None,
        *,
        now: float | None = None,
        idle_seconds: float | None = None,
        gap_seconds: float | None = None,
    ) -> None:
        """Record what is focused now; `None` means nothing was."""
        moment = self._clock.mono() if now is None else float(now)
        if gap_seconds and gap_seconds > 0:
            # The machine slept, or the agent was blocked: no tick happened, so
            # nothing was seen. The stretch that was open ended at the last
            # tick, not now - otherwise a laptop asleep for three hours credits
            # three hours to whatever was in front when it went to sleep.
            self._close(moment - float(gap_seconds))
        if idle_seconds is not None and idle_seconds >= self._idle_limit:
            # He is not at the machine: close what was open and record nothing
            # until he is back. The stretch ends where he was last seen - at
            # his last input - not at the moment the agent noticed he was gone.
            self._close(moment - float(idle_seconds))
            return
        if sample is None or not sample.name:
            self._close(moment)
            return
        if self._current is not None and sample.key == self._current.key:
            began = moment if self._since is None else self._since
            if moment - began >= self._merge:
                # Long enough to be its own row: close it and reopen the same
                # thing, so one row never grows to an unreadable block.
                self._close(moment)
                self._open(sample, moment)
            return
        self._close(moment)
        self._open(sample, moment)

    # ---------------------------------------------------------------- close
    def _open(self, sample: Sample, moment: float) -> None:
        self._current = sample
        self._since = moment
        self._since_wall = self._clock.local_now()

    def _close(self, moment: float) -> None:
        if self._current is None or self._since is None:
            self._current = None
            self._since = None
            self._since_wall = None
            return
        seconds = int(round(moment - self._since))
        sample = self._current
        began = self._since_wall or self._clock.local_now()
        # `began.fromtimestamp(...)` is the classmethod: it returns a NAIVE
        # local datetime whatever `began` was, so every row this wrote had an
        # aware start and a naive end. The day page subtracts the two, so one
        # row was enough to close the app on launch (1.8.30, exit code 1).
        # Adding the stretch keeps the same convention on both ends.
        ended = began + timedelta(seconds=seconds)
        self._current = None
        self._since = None
        self._since_wall = None
        if seconds < 1:
            return
        try:
            self._db.add_activity_row(
                day=began.strftime("%Y-%m-%d"),
                started=began.isoformat(timespec="seconds"),
                ended=ended.isoformat(timespec="seconds"),
                seconds=seconds,
                kind=sample.kind,
                name=sample.name,
                title=sample.title,
                domain=sample.domain,
            )
        except Exception:  # noqa: BLE001 - a lost row must not stop the app
            log.warning("Could not record an activity stretch.", exc_info=True)

    def flush(self, *, now: float | None = None) -> None:
        """Write the stretch in progress, and keep it open."""
        moment = self._clock.mono() if now is None else float(now)
        sample = self._current
        if sample is None or self._since is None:
            return
        self._close(moment)
        self._open(sample, moment)

    def close(self, *, now: float | None = None) -> None:
        """Write the stretch in progress and stop."""
        moment = self._clock.mono() if now is None else float(now)
        self._close(moment)


@dataclass(frozen=True)
class DaySummary:
    """One day, ready to draw: totals per kind, and the day's own shape."""

    #: kind -> [(name, seconds)], longest first.
    totals: dict[str, list[tuple[str, int]]]
    #: Every row's place on a 24-hour line: (start fraction, end fraction, kind).
    segments: list[tuple[float, float, str]]
    #: Tracked seconds, which is not the same as the day's length: gaps are
    #: time he was not at the machine, and they are left empty on purpose.
    total_seconds: int


def _local(value: object) -> datetime | None:
    """A stored timestamp as a local aware datetime, or None if it is unusable.

    Rows written before the day log moved to aware timestamps are naive, and a
    stretch that was still open across that change can have a naive start and an
    aware end in the same row. Subtracting those raises TypeError, and because
    the day page summarises on its first refresh, that one row took the whole
    window down before it was ever shown. Naive values are read as local wall
    clock time, which is what they were written as.
    """
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.astimezone()
    return parsed


def summarise(rows: list[dict]) -> DaySummary:
    """Turn one day's rows into totals per kind and a line for the timeline."""
    per_kind: dict[str, dict[str, int]] = {}
    segments: list[tuple[float, float, str]] = []
    total = 0
    for row in rows:
        kind = str(row.get("kind") or KIND_APP)
        name = str(row.get("name") or "")
        seconds = int(row.get("seconds") or 0)
        if not name or seconds <= 0:
            continue
        total += seconds
        bucket = per_kind.setdefault(kind, {})
        bucket[name] = bucket.get(name, 0) + seconds
        start = _local(row.get("started_at"))
        end = _local(row.get("ended_at"))
        if start is None or end is None:
            continue
        day_start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        left = (start - day_start).total_seconds() / 86400.0
        right = (end - day_start).total_seconds() / 86400.0
        left = max(0.0, min(1.0, left))
        right = max(left, min(1.0, right))
        segments.append((left, right, kind))
    totals = {
        kind: sorted(bucket.items(), key=lambda item: (-item[1], item[0]))
        for kind, bucket in per_kind.items()
    }
    return DaySummary(totals=totals, segments=segments, total_seconds=total)
