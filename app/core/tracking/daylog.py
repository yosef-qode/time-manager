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
from datetime import datetime

__all__ = ["DayLog", "Sample", "KIND_APP", "KIND_GAME", "KIND_SITE"]

log = logging.getLogger(__name__)

#: What the row was: an application, a game, or a website in a browser.
KIND_APP = "app"
KIND_GAME = "game"
KIND_SITE = "site"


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
    ) -> None:
        """Record what is focused now; `None` means nothing was."""
        moment = self._clock.mono() if now is None else float(now)
        if idle_seconds is not None and idle_seconds >= self._idle_limit:
            # He is not at the machine: close what was open and record nothing
            # until he is back. The stretch ends where it was last seen.
            self._close(moment)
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
        ended = began.fromtimestamp(began.timestamp() + seconds)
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
