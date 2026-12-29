"""The study-session state machine: remind, hold, pause, wait, cycle.

One dated sitting at a time. The machine is driven by the monitor loop, once
per tick, and its state is derived from the clock and the sessions table
rather than from a row written at start-up. That is deliberate: a machine that
is restarted mid-session must still enforce the session it is standing in the
middle of, and a session that was missed because the machine was off must not
invent a run that never happened.

Five states, and every transition between them is where side effects happen:

    IDLE --(its start time arrives)--> READY        the announcement, nothing on
    READY --(he presses start)--> ACTIVE            full length from the press
    ACTIVE --(nobody there for a while)--> PAUSED   time stops, apps released
    PAUSED --(he is back)--> ACTIVE                 time resumes, allow-list on
    ACTIVE --(a Pomodoro break ends)--> WAITING     time stops, apps released
    WAITING --(he presses continue)--> ACTIVE       work starts full, list on
    ACTIVE --(its duration ends)--> IDLE            everything released

READY is the sitting's own wait: its clock time has come, and nothing happens
until he presses Start. The clock has not started, nothing is closed or
covered, and the rain is quiet. It waits for as long as the sitting lasts; past
that the sitting is spent and never started, exactly as a missed one was.

A break is the other way round and stays that way: a work interval ending
starts the break by itself, and a break ending waits for his press.

PAUSED and WAITING are states, not gaps between states: both are audited, both
are shown plainly, and in both the sitting's clock stands still. Nothing is
counted as study or as absence while either holds, and nothing is closed.

While ACTIVE every tick asks `AllowlistPolicy` who is outside the list and
asks `ProcessCloser` to close them, politely first. Nothing is killed at the
instant a session starts: the same graceful-then-force path the rules use.

Pomodoro divides the sitting's own duration into work and break intervals, so
breaks are counted inside the window, never added to it. Work behaves exactly
as a session always did. A break releases the allow-list, stops the rain, and
does not pause for being away, because a break is for leaving the desk. A work
interval ending starts the break by itself; a break ending does not start work,
because that direction is his to give.

A run adopted after a restart does not re-remind: the reminder belongs to the
moment the session starts, not to the moment the agent notices it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from app.core.clock import Clock
from app.core.enforcement.closer import ProcessCloser
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot
from app.core.study.idle_prompt import IDLE_PROMPT_SECONDS, idle_decision
from app.core.study.activity import (
    ActivityTotals,
    StudyActivity,
    StudyActivityProbe,
    classify,
)
from app.core.study.blocker import BlockTarget, blocked_target
from app.core.study.models import (
    WEBSITE_OPEN,
    StudyMode,
    StudyPauseState,
    StudySession,
)
from app.core.security.bypass import SUPPORTED_BROWSER_EXES as BROWSER_EXES
from app.core.study.policy import AllowlistPolicy
from app.core.study.pomodoro import IntervalKind, PomodoroConfig, PomodoroInterval, interval_at
from app.core.timeutils import local_day_str
from app.database.db import Database

log = logging.getLogger(__name__)


class SessionPhase(str, Enum):
    IDLE = "IDLE"
    #: Its clock time has come and it waits for his press. Nothing runs.
    READY = "READY"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    WAITING = "WAITING"


def session_key(session: StudySession) -> str:
    """The key a sitting is stored under (activity, pauses, waits)."""
    return f"{session.date}|{session.start_time}|{session.subject}|{session.name}"


@dataclass(frozen=True)
class ActiveSession:
    """One sitting, with the clock already worked out for the caller."""

    session: StudySession
    started: datetime
    ends: datetime
    elapsed_seconds: int
    remaining_seconds: int
    #: Absence pause: time given back because nobody was there.
    paused_seconds: int = 0
    paused: bool = False
    #: True when the pause came from his own button rather than from absence:
    #: that one waits for him to resume and never ends by itself.
    paused_manual: bool = False
    #: The wait after a break: time given back because he has not pressed
    #: continue. `waiting` means the wait is live right now.
    waited_seconds: int = 0
    waiting: bool = False
    waiting_seconds: int = 0
    #: The sitting's time has come and it has not begun: he has not pressed
    #: Start. Nothing is running, nothing is closed, and the clock is at zero.
    ready: bool = False

    @property
    def key(self) -> str:
        return session_key(self.session)


@dataclass(frozen=True)
class StudyTick:
    """What one tick decided. Empty when no session is running."""

    phase: SessionPhase = SessionPhase.IDLE
    active: ActiveSession | None = None
    started_now: bool = False
    ended_now: bool = False
    pause_started: bool = False
    resumed: bool = False
    waiting_started: bool = False
    #: The sitting's clock time arrived this tick: the announcement goes out.
    ready_started: bool = False
    to_close: tuple[ProcessInfo, ...] = ()
    protected: tuple[tuple[ProcessInfo, str], ...] = ()
    closed: tuple[int, ...] = ()
    activity: StudyActivity | None = None
    totals: ActivityTotals | None = None
    pomodoro: PomodoroInterval | None = None
    #: The foreground app being covered right now (None when nothing is).
    block: BlockTarget | None = None

    @property
    def running(self) -> bool:
        return self.active is not None

    @property
    def holding(self) -> bool:
        """True when the allow-list is being enforced right now."""
        if self.phase is not SessionPhase.ACTIVE:
            return False
        return self.pomodoro is None or self.pomodoro.is_work


# ------------------------------------------------------------------ schedule
def _start_moment(session: StudySession) -> datetime:
    """The session's local start as an aware datetime."""
    hour, minute = (int(part) for part in session.start_time.split(":"))
    day = datetime.fromisoformat(session.date)
    return day.replace(hour=hour, minute=minute).astimezone()


def _moment(value: str | None) -> datetime | None:
    """A stored moment as an aware datetime (naive rows get the local zone)."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:  # pragma: no cover - a hand-edited row
        return None
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


@dataclass(frozen=True)
class Frozen:
    """One sitting's frozen time at a moment, live amounts and totals."""

    paused_now: int
    waiting_now: int
    waiting: bool
    given_back: int


def _frozen(state: StudyPauseState, now: datetime) -> Frozen:
    """One sitting's frozen time at `now`.

    Both freezes give time back: an absence pause, and the wait after a break.
    The totals already given back are stored; the live part of each is worked
    out from the moment it began, so a restart changes nothing.
    """
    paused_since = _moment(state.paused_since)
    break_end = _moment(state.break_ends_at)
    paused_now = max(0, int((now - paused_since).total_seconds())) if paused_since else 0
    waiting = break_end is not None and now >= break_end
    waiting_now = max(0, int((now - break_end).total_seconds())) if waiting else 0
    given_back = (int(state.paused_seconds) + paused_now
                  + int(state.waited_seconds) + waiting_now)
    return Frozen(paused_now=paused_now, waiting_now=waiting_now, waiting=waiting,
                  given_back=given_back)


def _active_item(session: StudySession, started: datetime,
                 state: StudyPauseState, now: datetime,
                 *, ready: bool = False) -> ActiveSession:
    """One sitting as the caller sees it, with the clock already worked out.

    `ready` is the sitting whose time has come and that he has not started:
    its clock has not begun, so it shows its whole length and no end it could
    be held to. The end it shows is what it would be if he pressed now.
    """
    frozen = _frozen(state, now)
    if ready:
        return ActiveSession(
            session=session,
            started=started,
            ends=now + timedelta(seconds=session.duration_seconds),
            elapsed_seconds=0,
            remaining_seconds=session.duration_seconds,
            ready=True,
        )
    elapsed = int((now - started).total_seconds()) - frozen.given_back
    return ActiveSession(
        session=session,
        started=started,
        ends=started + timedelta(seconds=session.duration_seconds + frozen.given_back),
        elapsed_seconds=max(0, elapsed),
        remaining_seconds=max(0, session.duration_seconds - elapsed),
        paused_seconds=int(state.paused_seconds) + frozen.paused_now,
        paused=state.paused_since is not None,
        paused_manual=bool(state.paused_manual),
        waited_seconds=int(state.waited_seconds) + frozen.waiting_now,
        waiting=frozen.waiting,
        waiting_seconds=frozen.waiting_now,
    )


def active_session(
    sessions: list[StudySession],
    now: datetime,
    states: dict[str, StudyPauseState] | None = None,
    sequential: bool = False,
    catch_up: bool = False,
) -> ActiveSession | None:
    """The session running (or paused, or waiting) at `now`, or None.

    Sessions are local wall clock. A sitting whose clock is frozen keeps its
    window open: its remaining time stood still, so it stays a candidate until
    that time is spent.

    When more than one could be running (a plan can overlap; the importer
    reports that rather than dropping it) a running sitting beats a frozen one,
    and within each group the earliest start wins. That single rule gives the
    behaviour asked for: a sitting that is paused or waiting never fights the
    sitting that starts after it, and the answer is stable from tick to tick.

    A sitting only runs once he has pressed Start, so the moment it began is
    the stored press, never its scheduled time. A sitting whose clock time has
    come and that has no press is READY: it is the current sitting, and it is
    holding, but nothing about it is running. It keeps holding after its own
    clock time has gone by - late is still late, not missed - until the date
    moves on, when a sitting he never started is behind him. A sitting he
    skipped is not offered at all.

    `sequential` hands the question to the day's queue instead: each sitting
    begins when its turn comes and keeps its full length from that moment, so
    only one sitting can ever be the current one.
    """
    if sequential:
        return sequence_session(sessions, now, states)
    today = local_day_str(now)
    states = states or {}

    def current_for(day: str) -> ActiveSession | None:
        """The sitting of one day that is running, waiting or ready now."""
        running: list[ActiveSession] = []
        frozen: list[ActiveSession] = []
        ready: list[ActiveSession] = []
        for session in sessions:
            if not session.enabled or session.date != day:
                continue
            scheduled = _start_moment(session)
            if scheduled > now:
                continue
            state = states.get(session_key(session), StudyPauseState())
            if state.skipped_at:
                # He chose to pass it: it will not run, and it is not offered.
                continue
            pressed = _moment(state.started_at)
            if pressed is None:
                # Not begun: it waits for his press, and it keeps waiting after
                # its own clock time has gone by. A sitting he never started is
                # missed when the date moves on, not when its hour does.
                ready.append(_active_item(session, scheduled, state, now, ready=True))
                continue
            item = _active_item(session, pressed, state, now)
            if item.remaining_seconds <= 0:
                continue
            (frozen if (item.paused or item.waiting) else running).append(item)
        group = running or frozen or ready
        if not group:
            return None
        group.sort(key=lambda item: (item.started, item.session.id or 0))
        return group[0]

    current = current_for(today)
    if current is not None or not catch_up:
        return current
    # Nothing of today is his to do right now, so yesterday's unstarted
    # sittings are still reachable - one day back, never further.
    return current_for(local_day_str(now - timedelta(days=1)))


@dataclass(frozen=True)
class SequenceSlot:
    """One sitting as the day's queue places it.

    `starts` is when it actually begins: its own clock time, or later when the
    sitting before it overran, and for a sitting he has begun, the moment he
    pressed. `begun` says he has pressed Start; `ready` says the queue has
    reached it and it is holding for that press; `done` says its time is spent,
    whether it ran or was never started; `reached` says its turn has come.
    """

    session: StudySession
    starts: datetime
    ends: datetime
    begun: bool
    reached: bool
    done: bool
    skipped: bool = False
    ready: bool = False


def _day_sessions(sessions: list[StudySession], now: datetime,
                  states: dict[str, StudyPauseState]) -> list[StudySession]:
    """Today's sittings in clock order, plus yesterday's if one is still open.

    Yesterday is included only when it actually began, so a queue that ran past
    midnight keeps the sitting it is in the middle of instead of dropping it at
    00:00. An unstarted sitting from yesterday stays out: it never ran, and it
    must not start now.
    """
    today = local_day_str(now)
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    out: list[StudySession] = []
    for session in sessions:
        if not session.enabled:
            continue
        if session.date == today:
            out.append(session)
        elif session.date == yesterday:
            state = states.get(session_key(session))
            if state is not None and state.started_at:
                out.append(session)
    out.sort(key=lambda item: (item.date, item.start_minute(), item.id or 0))
    return out


def day_chain(sessions: list[StudySession], now: datetime,
              states: dict[str, StudyPauseState] | None = None) -> list[SequenceSlot]:
    """Today's sittings as a queue: when each really starts and really ends.

    A sitting with a recorded start keeps it: the press is what survives a
    restart, and the sitting's whole length counts from it. One the queue has
    reached and he has not begun holds its own window - its turn, its length,
    nothing running - and the queue waits for it until that window is spent.
    One the queue has not reached waits for the sitting before it, and for its
    own clock time if that is later: the queue only ever delays a sitting,
    never brings it forward.

    Time a sitting gave back (an absence pause, a wait at «كمل», a break
    waiting to be started) lengthens the sitting and therefore pushes
    everything after it, which is the point.
    """
    states = states or {}
    slots: list[SequenceSlot] = []
    cursor: datetime | None = None
    #: True once a sitting the queue has reached is holding for his press: the
    #: ones behind it wait their turn rather than all claiming to be current.
    holding = False
    for session in _day_sessions(sessions, now, states):
        state = states.get(session_key(session), StudyPauseState())
        scheduled = _start_moment(session)
        earliest = max(scheduled, cursor) if cursor is not None else scheduled
        recorded = _moment(state.started_at)
        skipped_at = _moment(state.skipped_at)
        begun = recorded is not None
        reached = earliest <= now
        if skipped_at is not None:
            # He skipped it: the sitting keeps its place in the plan and its own
            # time on the screen, its window is simply over, and the queue
            # carries on from the moment he skipped it.
            starts = recorded or scheduled
            ends = skipped_at
            resume = max(scheduled, skipped_at)
            slots.append(SequenceSlot(session=session, starts=starts, ends=ends,
                                      begun=begun, reached=reached, done=True,
                                      skipped=True))
            cursor = resume
            continue
        if begun:
            starts = recorded
        else:
            # Not begun: it keeps its place in the queue at its own window.
            # `now` would move the estimate every tick and push the rest of
            # the day back for as long as he does not press.
            starts = earliest
        given_back = _frozen(state, now).given_back if begun else 0
        ends = starts + timedelta(seconds=session.duration_seconds + given_back)
        # A sitting the queue never began is not spent when its own window runs
        # out: he was never offered it, so it keeps holding for his press, the
        # way a late sitting holds in the normal mode. Only a sitting that has
        # actually begun (or one he skipped) is done; the rest of the day moves
        # on when the date does.
        done = (ends <= now) if begun else False
        # One at a time: the first of them is the current sitting, and the ones
        # behind it wait their turn instead of all being "ready".
        ready = reached and not begun and not done and not holding
        if ready:
            holding = True
        slots.append(SequenceSlot(session=session, starts=starts, ends=ends,
                                  begun=begun, reached=reached, done=done,
                                  ready=ready))
        # The chain rolls forward for every sitting, begun or not: a sitting the
        # queue has not reached is still placed after the one before it, so the
        # estimates for the rest of the day move with the queue instead of
        # freezing at their own clock times.
        cursor = ends
    return slots


def sequence_session(sessions: list[StudySession], now: datetime,
                     states: dict[str, StudyPauseState] | None = None) -> ActiveSession | None:
    """The sitting the queue is on at `now`, or None.

    The queue is on one sitting: the one he is doing, or the one whose turn has
    come and that is holding for his press.
    """
    states = states or {}
    for slot in day_chain(sessions, now, states):
        if slot.done:
            continue
        if not slot.begun and not slot.ready:
            continue
        state = states.get(session_key(slot.session), StudyPauseState())
        return _active_item(slot.session, slot.starts, state, now,
                            ready=not slot.begun)
    return None


def next_session(
    sessions: list[StudySession],
    now: datetime,
    states: dict[str, StudyPauseState] | None = None,
    sequential: bool = False,
) -> ActiveSession | None:
    """The next sitting that has not started yet, or None."""
    if sequential:
        pending = sequence_next(sessions, now, states)
        if pending is not None:
            return pending
    best: ActiveSession | None = None
    for session in sessions:
        if not session.enabled:
            continue
        started = _start_moment(session)
        if started <= now:
            continue
        if best is None or started < best.started:
            best = ActiveSession(
                session=session,
                started=started,
                ends=started + timedelta(seconds=session.duration_seconds),
                elapsed_seconds=0,
                remaining_seconds=session.duration_seconds,
            )
    return best


def sequence_next(sessions: list[StudySession], now: datetime,
                  states: dict[str, StudyPauseState] | None = None) -> ActiveSession | None:
    """The next sitting the queue will reach today, or None.

    A sitting the queue has already reached but not begun is the next one, not
    the one after it: its turn has come.
    """
    states = states or {}
    for slot in day_chain(sessions, now, states):
        if slot.done or slot.begun or slot.ready:
            continue
        return ActiveSession(
            session=slot.session,
            started=slot.starts,
            ends=slot.ends,
            elapsed_seconds=0,
            remaining_seconds=slot.session.duration_seconds,
        )
    return None


# ------------------------------------------------------------------- machine
class StudySessionMachine:
    """Reminds at the start, then holds the allow-list for the duration."""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        *,
        policy: AllowlistPolicy | None = None,
        closer: ProcessCloser | None = None,
        notifier=None,
        probe: StudyActivityProbe | None = None,
        presence_seconds: int = 300,
        activity_flush_seconds: int = 15,
        away_pause_seconds: int | None = None,
        web_connected=None,
        mode: StudyMode | str | None = None,
        block_instead_of_close: bool | None = None,
        sequential: bool | None = None,
    ) -> None:
        self._db = db
        self._clock = clock
        self._policy = policy or AllowlistPolicy()
        self._closer = closer
        self._notifier = notifier
        self._probe = probe or StudyActivityProbe()
        self._presence = max(30, int(presence_seconds))
        self._flush_every = max(1, int(activity_flush_seconds))
        self._pause_after = away_pause_seconds  # None = read the setting
        #: Asked once per quiet stretch: set when the question goes out,
        #: cleared the moment he touches the machine again.
        self._quiet_asked = False
        #: Called with (active, quiet_seconds) when a long quiet stretch
        #: earns the question. None means nobody can ask, so the runner
        #: pauses as it always did.
        self.quiet_asker = None
        #: None = read `study_mode` from the database on every tick, so a change
        #: in Settings takes effect on the next tick instead of at the next
        #: start. Tests pin it by passing a mode.
        #:
        #: `block_instead_of_close` is the older spelling of the same choice,
        #: kept so a caller that still passes it keeps its meaning: True was
        #: "cover the app" (Overlay), False was "close it" (Strict close).
        if block_instead_of_close is not None:
            mode = StudyMode.OVERLAY if block_instead_of_close else StudyMode.STRICT_CLOSE
        self._mode_override = StudyMode.parse(mode) if mode is not None else None
        #: None = read `study_sessions_in_sequence` from the database on every
        #: tick, so the switch takes effect without a restart. Tests pin it.
        self._sequential_override = None if sequential is None else bool(sequential)
        #: True when the browser extension is connected and can enforce a
        #: website setting. None means "assume it is": a study sitting must not
        #: start closing browsers because a caller did not say.
        self._web_connected = web_connected
        self._blocked_key: str | None = None
        self._block: BlockTarget | None = None
        self._phase: SessionPhase | None = None  # None = nothing observed yet
        self._key: str | None = None
        self._totals = ActivityTotals()
        self._last_tick_mono: float | None = None
        self._last_flush_mono: float | None = None
        self._activity: StudyActivity | None = None
        self._away_seconds = 0.0
        self._last_interval: tuple[str, int, int] | None = None
        self._waiting_announced = False
        self.last_error = ""

    def set_probe(self, probe: StudyActivityProbe) -> None:
        """Hand in the reader's probe once the Qt layer owns one."""
        self._probe = probe

    # ------------------------------------------------------------------ reads
    def sessions(self) -> list[StudySession]:
        return self._db.list_study_sessions(enabled_only=True)

    def states(self) -> dict[str, StudyPauseState]:
        return self._db.list_study_states()

    def web_connected(self) -> bool:
        """Can the extension enforce a website setting right now?"""
        if self._web_connected is None:
            return True
        try:
            return bool(self._web_connected())
        except Exception:  # noqa: BLE001 - a broken probe must not stop a tick
            return True

    @staticmethod
    def _browsers(snapshot: SystemSnapshot) -> tuple[ProcessInfo, ...]:
        """Browser processes the study policy had left alone."""
        return tuple(
            process for process in snapshot.processes
            if process.exe.lower() in BROWSER_EXES
        )

    def mode(self) -> StudyMode:
        """How an app outside the allow-list is dealt with, right now."""
        if self._mode_override is not None:
            return self._mode_override
        return StudyMode.parse(self._db.get_setting("study_mode", StudyMode.STRICT_CLOSE.value))

    def pomodoro_config(self) -> PomodoroConfig:
        return PomodoroConfig.from_settings(self._db.get_setting)

    def pause_after_seconds(self) -> int:
        """How long nobody at the machine pauses a sitting; 0 turns it off.

        The default lives in one place - `app.core.study.idle_prompt` - so the
        number the runner uses and the number the prompt is built around cannot
        drift apart. It used to be written here and in the service, two copies
        of 120 that had to be changed together or not at all.
        """
        if self._pause_after is not None:
            return max(0, int(self._pause_after))
        return max(0, int(self._db.get_setting(
            "study_away_pause_seconds", IDLE_PROMPT_SECONDS) or 0))

    def sequential(self) -> bool:
        """Whether sittings run as a queue instead of against clock windows."""
        if self._sequential_override is not None:
            return self._sequential_override
        return bool(self._db.get_setting("study_sessions_in_sequence", False))

    def current(self) -> ActiveSession | None:
        return active_session(
            self.sessions(), self._clock.local_now().astimezone(), self.states(),
            sequential=self.sequential(),
        )

    def upcoming(self) -> ActiveSession | None:
        return next_session(
            self.sessions(), self._clock.local_now().astimezone(), self.states(),
            sequential=self.sequential(),
        )

    def interval(self, active: ActiveSession) -> PomodoroInterval | None:
        """The interval running now.

        A sitting waiting for its press, and one waiting at «كمل», are both
        between intervals: neither is spending time.
        """
        if active.waiting or active.ready:
            return None
        return interval_at(
            active.elapsed_seconds, self.pomodoro_config(),
            session_remaining_seconds=active.remaining_seconds,
        )

    # ------------------------------------------------------- the quiet question
    def quiet_answered(self, *, keep_going: bool, now: datetime | None = None) -> bool:
        """The answer to "still studying?".

        "Yes" gives the sitting its time back and starts a fresh quiet stretch,
        so the question comes again only after another full one. "No" pauses it
        where it is, which is the same pause the timer would have made: nothing
        is lost, and it resumes when he is back.
        """
        now = now or self._clock.local_now().astimezone()
        active = active_session(self.sessions(), now, self.states())
        if active is None:
            return False
        if keep_going:
            self._away_seconds = 0.0
            self._quiet_asked = True
            return True
        self._pause(active, now)
        self._away_seconds = 0.0
        return True

    # ------------------------------------------------------------------ skip
    def skip(self, key: str) -> bool:
        """Take a sitting out of the day: it will not run, and the next one may.

        Nothing is deleted and the plan is untouched: the sitting keeps its
        place and its record, it simply will not run. This is the way past a
        sitting he does not want to do, in the queue and out of it: with the
        queue off, a sitting that is waiting for his press would otherwise sit
        there until midnight, with every later one behind it.
        """
        state = self._db.get_study_state(key)
        if state.skipped_at:
            return False
        now = self._clock.local_now().astimezone().replace(microsecond=0)
        self._db.set_study_state(key, replace(state, skipped_at=now.isoformat()))
        self._audit("STUDY_SESSION_SKIPPED", "info", f"{key}: skipped at {now:%H:%M}")
        if self._key == key:
            self._cancel_pending()
            self._note_block(None)
        return True

    # ------------------------------------------------------------- the press
    def press(self) -> bool:
        """The one button he presses, whatever the sitting is waiting for.

        Start for a sitting whose time has come, continue for a break that is
        over. One control on the screen, one call, and the sitting's own state
        decides what it means.
        """
        active = self.current()
        if active is None:
            return False
        if active.ready:
            return self.start_session()
        if active.waiting:
            return self.resume_break()
        return False

    def start_session(self, now: datetime | None = None) -> bool:
        """He pressed Start: the sitting begins now and keeps its full length.

        The press is the only thing that starts a sitting, and the moment is
        stored, so a restart comes back to the same clock and a sitting he
        never started never runs.
        """
        active = self.current()
        if active is None or not active.ready:
            return False
        state = self._db.get_study_state(active.key)
        if state.started_at:
            return False
        now = now or self._clock.local_now().astimezone().replace(microsecond=0)
        self._db.set_study_state(active.key, replace(
            state, started_at=now.isoformat(), seen_at=now.isoformat()))
        self._audit("STUDY_SESSION_STARTED", "info",
                    f"{active.key} at {now:%H:%M} for "
                    f"{active.session.duration_seconds}s, "
                    f"allowed: {', '.join(active.session.allowed_apps) or 'nothing'}")
        self._last_interval = None
        self._waiting_announced = False
        return True

    # -------------------------------------------------------------- the wait
    def resume_break(self) -> bool:
        """He pressed continue: the wait becomes counted, work starts full.

        Nothing about the sitting's own time changes: the wait was frozen, so
        the session carries on from exactly where it stopped.
        """
        active = self.current()
        if active is None or not active.waiting:
            return False
        state = self._db.get_study_state(active.key)
        self._db.set_study_state(
            active.key,
            replace(
                state,
                waited_seconds=int(state.waited_seconds) + active.waiting_seconds,
                break_ends_at=None,
            ),
        )
        self._audit("STUDY_BREAK_CONTINUED", "info",
                    f"{active.key}: after waiting {active.waiting_seconds}s")
        self._waiting_announced = False
        self._last_interval = None
        self._announce_work_start(active)
        return True

    # ------------------------------------------------------------------- tick
    def tick(self, snapshot: SystemSnapshot) -> StudyTick:
        now = self._clock.local_now().astimezone()
        sequential = self.sequential()
        if sequential:
            self._absorb_gap(now)
        active = active_session(self.sessions(), now, self.states(), sequential=sequential)
        previous_phase = self._phase
        previous_key = self._key

        started_now = False
        ended_now = False
        pause_started = False
        resumed = False
        waiting_started = False
        ready_started = False

        if active is None:
            if previous_phase is not None and previous_phase is not SessionPhase.IDLE:
                ended_now = True
                self._flush_activity(force=True)
                self._audit("STUDY_SESSION_ENDED", "info",
                            f"{previous_key or 'session'} released")
                self._record_session_day(previous_key)
                self._cancel_pending()
            self._phase = SessionPhase.IDLE
            self._key = None
            self._away_seconds = 0.0
            self._last_interval = None
            self._waiting_announced = False
            self._note_block(None)
            self._last_tick_mono = self._clock.mono()
            return StudyTick(phase=SessionPhase.IDLE, ended_now=ended_now)

        if previous_key != active.key:
            # A new sitting starts its own accounting; the previous one's
            # totals were flushed when it ended.
            self._totals = ActivityTotals()
            self._last_tick_mono = None
            self._last_flush_mono = None
            self._away_seconds = 0.0
            self._last_interval = None
            self._waiting_announced = False
        if previous_phase is not None and previous_phase is not SessionPhase.IDLE \
                and previous_key != active.key:
            # One sitting gave way to another without a gap: release the first
            # before arming the second, so its reminder still belongs to it.
            ended_now = True
            self._flush_activity(force=True)
            self._record_session_day(previous_key)
            self._audit("STUDY_SESSION_ENDED", "info",
                        f"{previous_key} replaced by {active.key}")
            if not sequential:
                # A queue keeps the finished sitting's start: it is the record
                # that the sitting ran, and dropping it would put the sitting
                # back in front of the queue.
                self._abandon_frozen_time(previous_key)
        if active.ready:
            # Its clock time has come and he has not pressed Start: the
            # announcement goes out once, and then nothing happens at all.
            watched = (previous_phase is not None
                       and previous_phase is not SessionPhase.READY)
            # A machine that starts this late never saw the moment arrive, so
            # it says nothing: the announcement belongs to the moment, not to
            # the agent noticing it.
            fresh = (now - active.started).total_seconds() <= self.READY_ANNOUNCE_SECONDS
            if watched or (previous_phase is None and fresh):
                ready_started = True
                self._audit("STUDY_SESSION_READY", "info",
                            f"{active.key}: waiting for him to press start")
                self._remind(active)
        elif previous_phase is SessionPhase.READY and previous_key == active.key:
            # He pressed Start between ticks: the sitting is running now. The
            # press wrote the audit row and the start moment itself.
            started_now = True

        self._key = active.key

        now_mono = self._clock.mono()
        delta = 0
        if self._last_tick_mono is not None:
            delta = int(max(0.0, now_mono - self._last_tick_mono))

        activity = self._classify(active, snapshot)
        interval = self.interval(active)
        pause_after = self.pause_after_seconds()

        # --- the sitting's own wait: nothing happens at all ---------------
        if active.ready:
            self._away_seconds = 0.0
        # --- the wait: frozen, and ended only by him -----------------------
        elif active.waiting:
            if previous_phase is not SessionPhase.WAITING or not self._waiting_announced:
                waiting_started = previous_phase is not SessionPhase.WAITING
                self._enter_wait(active, previous_phase)
            self._away_seconds = 0.0
        elif previous_phase is SessionPhase.WAITING and previous_key == active.key:
            # Continue was pressed between ticks; the machine catches up here.
            resumed = True
        # --- the absence pause, work time only ------------------------------
        elif active.paused:
            if active.paused_manual:
                # He paused it himself: only he ends this one, even with him
                # sitting right there in front of the machine.
                self._away_seconds = 0.0
            elif activity != StudyActivity.AWAY:
                self._resume(active, now)
                resumed = True
                # Re-read the sitting so this tick already reports it running
                # again, with the remaining time it just got back.
                active = active_session(self.sessions(), now, self.states()) or active
            self._away_seconds = 0.0
        elif pause_after > 0 and (interval is None or interval.is_work):
            if activity == StudyActivity.AWAY:
                self._away_seconds += delta
                decision = idle_decision(
                    idle_seconds=self._away_seconds,
                    sitting_elapsed_seconds=active.elapsed_seconds,
                    prompt_after_seconds=pause_after,
                    already_asked=self._quiet_asked,
                )
                if decision.reason == "quiet" and self.quiet_asker is not None:
                    # Ask before taking his time away. The clock restarts, so
                    # an unanswered question pauses on the next full stretch
                    # rather than instantly, and the question is not repeated.
                    self._quiet_asked = True
                    self._away_seconds = 0.0
                    try:
                        self.quiet_asker(active, pause_after)
                    except Exception:  # noqa: BLE001 - asking must not kill the tick
                        log.exception("Could not ask whether he is still studying.")
                elif self._away_seconds >= pause_after:
                    self._pause(active, now)
                    pause_started = True
                    self._away_seconds = 0.0
                    # Report the sitting as paused from this tick on, with the
                    # time it just stopped at.
                    active = active_session(self.sessions(), now, self.states()) or active
            else:
                self._away_seconds = 0.0
                # He is back: the next quiet stretch earns its own question.
                self._quiet_asked = False

        if active.ready:
            phase = SessionPhase.READY
        elif active.waiting:
            phase = SessionPhase.WAITING
        elif active.paused or pause_started:
            phase = SessionPhase.PAUSED
        else:
            phase = SessionPhase.ACTIVE

        # A break's end is remembered while it runs, so a restart during the
        # break still lands in the wait instead of quietly resuming work.
        if interval is not None and not interval.is_work:
            self._remember_break_end(active, interval, now)
        elif interval is None and not active.waiting:
            self._forget_break_end(active)

        # --- the allow-list -------------------------------------------------
        # Two things release it, and only two: a pomodoro break (the apps are
        # open on purpose, and the screen says so) and the wait after one (he
        # has not pressed continue yet). An absence pause does NOT release it:
        # he asked for the clock to stop while he is away and the rule to hold,
        # so a sitting paused at 20 minutes still closes what it would have
        # closed, and picks the clock up again when he is back.
        to_close: tuple[ProcessInfo, ...] = ()
        protected: tuple[tuple[ProcessInfo, str], ...] = ()
        block: BlockTarget | None = None
        on_break = interval is not None and not interval.is_work
        enforcing = not active.waiting and not on_break and not active.ready
        if enforcing:
            decision = self._policy.decide(
                snapshot, allowed_apps=active.session.allowed_apps
            )
            # A sitting that restricts websites needs the extension to do it.
            # Without the extension the restriction cannot be enforced, so the
            # browser is closed for the length of the sitting: "open internet"
            # is the only setting that leaves the browser alone.
            if active.session.website_policy != WEBSITE_OPEN and not self.web_connected():
                decision = decision.with_extra_targets(self._browsers(snapshot))
            protected = decision.protected
            mode = self.mode()
            if mode is StudyMode.OVERLAY:
                block = blocked_target(
                    snapshot, decision,
                    subject=active.session.subject,
                    remaining_seconds=active.remaining_seconds,
                    interval_remaining_seconds=(
                        interval.remaining_seconds if interval is not None else None
                    ),
                )
                self._note_block(block)
            else:
                self._note_block(None)
                to_close = decision.to_close
                if self._closer is not None and decision.pids_to_close:
                    self._closer.request(0, active.session.subject,
                                         decision.pids_to_close, now_mono)
        else:
            # A break, or the wait after one: nothing is closed and nothing is
            # covered, and anything in flight is cancelled.
            self._cancel_pending()
            self._note_block(None)
        closed = self._poll_closer()

        if interval is not None:
            self._note_interval(active, interval)

        self._phase = phase
        self._account(active, activity, delta, counting=phase is SessionPhase.ACTIVE)

        return StudyTick(
            phase=phase,
            active=active,
            started_now=started_now,
            ended_now=ended_now,
            pause_started=pause_started,
            resumed=resumed,
            waiting_started=waiting_started,
            ready_started=ready_started,
            to_close=to_close,
            protected=protected,
            closed=tuple(closed),
            activity=activity,
            totals=self._totals,
            pomodoro=interval,
            block=block,
        )

    # --------------------------------------------------------------- helpers
    #: A gap between ticks longer than this is not a busy machine: the agent was
    #: not running, or the machine slept. That time is not study time.
    GAP_SECONDS = 30

    #: How late a machine may start and still announce a sitting's wait. Past
    #: this the moment has gone: he was not looking at the screen either.
    READY_ANNOUNCE_SECONDS = 60

    def _absorb_gap(self, now: datetime) -> None:
        """Give back the time the agent spent not running, or asleep.

        A sitting's clock is wall clock, so nothing stops it while the process
        is gone or the machine is asleep. The heartbeat written on every flush
        says when the sitting was last watched; a longer gap than a tick is
        time nobody spent studying, so it is added to the sitting's given-back
        time and the sitting resumes where it stopped instead of coming back
        finished.
        """
        states = self.states()
        for slot in day_chain(self.sessions(), now, states):
            key = session_key(slot.session)
            state = states.get(key)
            if state is None or not state.started_at or state.skipped_at:
                continue
            if state.paused_since or state.break_ends_at:
                # A pause or a wait is already giving this time back live.
                return
            seen = _moment(state.seen_at)
            if seen is None:
                continue
            gap = int((now - seen).total_seconds())
            if gap <= self.GAP_SECONDS:
                continue
            self._db.set_study_state(key, replace(
                state,
                paused_seconds=int(state.paused_seconds) + gap,
                seen_at=now.replace(microsecond=0).isoformat(),
            ))
            self._audit("STUDY_SESSION_GAP_GIVEN_BACK", "info",
                        f"{key}: {gap}s with the agent not running")
            return

    def _touch(self, key: str) -> None:
        """A heartbeat: this sitting was being watched just now."""
        if not self.sequential():
            return
        state = self._db.get_study_state(key)
        if not state.started_at:
            return
        now = self._clock.local_now().astimezone().replace(microsecond=0)
        self._db.set_study_state(key, replace(state, seen_at=now.isoformat()))

    def _classify(self, active: ActiveSession, snapshot: SystemSnapshot) -> StudyActivity:
        return classify(
            state=self._probe.snapshot(),
            expected_pdf=active.session.pdf_path,
            foreground_exe=snapshot.foreground_exe(),
            counted_apps=active.session.counted_apps,
            now_mono=self._clock.mono(),
            idle_seconds=snapshot.idle_seconds,
            presence_seconds=self._presence,
        )

    def _account(self, active: ActiveSession, activity: StudyActivity, delta: int,
                 *, counting: bool = True) -> None:
        """Add the elapsed tick to the sitting's totals, flushing now and then.

        A paused or waiting tick counts as neither study nor absence: it is
        time the sitting gave back, so there is nothing to divide it into.
        """
        now = self._clock.mono()
        if delta > 0 and counting:
            self._totals = self._totals.add(activity, delta)
        self._last_tick_mono = now
        self._activity = activity
        if self._last_flush_mono is None:
            self._last_flush_mono = now
        if now - self._last_flush_mono >= self._flush_every:
            self._flush_activity()

    def _flush_activity(self, *, force: bool = False) -> None:
        if self._key is None:
            return
        try:
            self._db.set_study_activity(self._key, {
                "active_seconds": self._totals.active_seconds,
                "passive_seconds": self._totals.passive_seconds,
                "away_seconds": self._totals.away_seconds,
            })
            self._last_flush_mono = self._clock.mono()
            self._touch(self._key)
        except Exception:  # noqa: BLE001 - accounting must not stop enforcement
            log.warning("Could not store the study activity totals.", exc_info=True)

    # ----------------------------------------------------------------- pauses
    def _pause(self, active: ActiveSession, now: datetime, *,
               manual: bool = False) -> None:
        state = self._db.get_study_state(active.key)
        self._db.set_study_state(
            active.key,
            replace(state, paused_since=now.isoformat(), paused_manual=manual),
        )
        self._audit(
            "STUDY_SESSION_PAUSED", "info",
            f"{active.key}: "
            + ("paused from the reader" if manual
               else f"nobody at the machine for {self.pause_after_seconds()}s"),
        )
        self._cancel_pending()

    def _resume(self, active: ActiveSession, now: datetime) -> None:
        state = self._db.get_study_state(active.key)
        since = _moment(state.paused_since)
        extra = max(0, int((now - since).total_seconds())) if since else 0
        self._db.set_study_state(
            active.key,
            replace(state, paused_seconds=int(state.paused_seconds) + extra,
                    paused_since=None, paused_manual=False),
        )
        self._audit("STUDY_SESSION_RESUMED", "info",
                    f"{active.key}: back after {extra}s paused")

    def pause_manually(self, *, now: datetime | None = None) -> bool:
        """Freeze the running sitting because he asked, from the reader."""
        active = self.current()
        if active is None or active.ready or active.paused:
            return False
        moment = now or self._clock.local_now()
        self._pause(active, moment, manual=True)
        return True

    def resume_manually(self, *, now: datetime | None = None) -> bool:
        """Unfreeze a sitting he paused himself, and nothing else."""
        active = self.current()
        if active is None or not active.paused_manual:
            return False
        moment = now or self._clock.local_now()
        self._resume(active, moment)
        return True

    def _record_session_day(self, key: str | None) -> None:
        """Write what a finished sitting counted, once, for the stats.

        The stats read this instead of the sittings table, so a sitting he
        deletes later does not rewrite a month of history. Keyed by the
        sitting, so a sitting that ends twice rewrites its row rather than
        adding a second one.
        """
        if not key or self._db is None:
            return
        parts = str(key).split("|")
        if len(parts) < 3:
            return
        day, _start, subject = parts[0], parts[1], parts[2]
        try:
            totals = self._db.get_study_activity(key)
            seconds = int(totals.get("active_seconds", 0) or 0)
            self._db.record_session_day(
                str(key), day=day, subject=subject, seconds=max(0, seconds)
            )
        except Exception:  # noqa: BLE001 - a stat must never stop a sitting
            log.warning("Could not record the sitting's day total.", exc_info=True)

    def _abandon_frozen_time(self, key: str | None) -> None:
        """A sitting superseded by a later one drops its frozen time, so it
        stops competing for the screen and its remaining time is spent."""
        if not key:
            return
        state = self._db.get_study_state(key)
        if state == StudyPauseState():
            return
        # Only the frozen time goes: the press, the skip and the heartbeat are
        # the sitting's record, not its freeze, and a sitting he skipped must
        # not come back because another one took the screen.
        cleared = replace(state, paused_seconds=0, paused_since=None,
                          waited_seconds=0, break_ends_at=None)
        if cleared == StudyPauseState():
            self._db.clear_study_state(key)
        else:
            self._db.set_study_state(key, cleared)
        self._audit("STUDY_SESSION_SUPERSEDED", "info",
                    f"{key}: the next sitting started while this one was frozen")

    # ------------------------------------------------------------------ wait
    def _remember_break_end(self, active: ActiveSession, interval: PomodoroInterval,
                            now: datetime) -> None:
        """Store when this break ends, so the wait survives a restart."""
        end = (now + timedelta(seconds=interval.remaining_seconds)).replace(microsecond=0)
        state = self._db.get_study_state(active.key)
        stored = _moment(state.break_ends_at)
        if stored is not None and abs((stored - end).total_seconds()) <= 1:
            return
        self._db.set_study_state(active.key, replace(state, break_ends_at=end.isoformat()))

    def _forget_break_end(self, active: ActiveSession) -> None:
        """No break is running and none is waited on: drop a stale marker."""
        state = self._db.get_study_state(active.key)
        if state.break_ends_at is None:
            return
        self._db.set_study_state(active.key, replace(state, break_ends_at=None))

    def _enter_wait(self, active: ActiveSession, previous_phase: SessionPhase | None) -> None:
        if previous_phase is not SessionPhase.WAITING:
            self._audit(
                "STUDY_SESSION_WAITING", "info",
                f"{active.key}: break over, waiting for continue "
                f"({active.waiting_seconds}s so far)",
            )
        self._cancel_pending()
        if not self._waiting_announced:
            self._waiting_announced = True
            self._announce_wait(active)

    # ------------------------------------------------------------- intervals
    def _note_interval(self, active: ActiveSession, interval: PomodoroInterval) -> None:
        """Speak only when the interval actually changes while we are watching.

        The first tick of a sitting never announces: a session that just
        started has already said so in its reminder, and a sitting adopted
        after a restart is not starting now.
        """
        marker = (interval.kind.value, interval.index, interval.round_number)
        first = self._last_interval is None
        if marker == self._last_interval:
            return
        self._last_interval = marker
        if first:
            return
        if interval.is_work:
            self._announce_work_start(active)
        else:
            self._announce_break(active, interval)

    def _announce_work_start(self, active: ActiveSession) -> None:
        config = self.pomodoro_config()
        self._notify(
            "study.pomodoro_work_title",
            "study.pomodoro_work_body",
            subject=active.session.subject,
            duration=self._duration(config.work_seconds),
        )

    def _announce_break(self, active: ActiveSession, interval: PomodoroInterval) -> None:
        self._notify(
            "study.pomodoro_break_title",
            "study.pomodoro_break_body",
            duration=self._duration(interval.length_seconds),
        )

    def _announce_wait(self, active: ActiveSession) -> None:
        self._notify(
            "study.break_over_title",
            "study.break_over_body",
            duration=self._duration(0),
        )

    def _notify(self, title_key: str, body_key: str, **kwargs) -> None:
        if self._notifier is None:
            return
        from app.i18n import tr

        try:
            self._notifier.notify(tr(title_key), tr(body_key, **kwargs), urgent=False)
        except Exception:  # noqa: BLE001 - a failed toast must not stop the session
            log.warning("Could not deliver a study notification.", exc_info=True)

    @staticmethod
    def _duration(seconds: int) -> str:
        from app.ui.viewmodel import format_duration

        return format_duration(seconds)

    # -------------------------------------------------------------- blocking
    def blocked(self) -> BlockTarget | None:
        """The app being covered right now, as the last tick decided."""
        return self._block

    def _note_block(self, block: BlockTarget | None) -> None:
        """Audit what was covered, and when the cover came off."""
        key = block.key if block is not None else None
        if key == self._blocked_key:
            self._block = block
            return
        if block is not None:
            self._audit("STUDY_BLOCK_SHOWN", "info",
                        f"{block.exe} pid={block.pid} covered, "
                        f"{block.remaining_seconds}s left in {block.subject}")
        elif self._blocked_key is not None:
            self._audit("STUDY_BLOCK_CLEARED", "info",
                        f"{self._blocked_key} released")
        self._blocked_key = key
        self._block = block

    # --------------------------------------------------------------- closing
    def _poll_closer(self) -> list[int]:
        closed: list[int] = []
        if self._closer is None:
            return closed
        for result in self._closer.poll(self._clock.mono()):
            if result.ok:
                closed.append(result.pid)
            self._audit(
                "STUDY_SESSION_CLOSE", "info" if result.ok else "warning",
                f"{result.rule_name} pid={result.pid} {result.method}",
            )
        return closed

    def _cancel_pending(self) -> None:
        if self._closer is None:
            return
        for pid in self._closer.pending():
            self._closer.cancel(pid)

    def _remind(self, active: ActiveSession) -> None:
        if self._notifier is None:
            return
        from app.i18n import tr
        from app.ui.viewmodel import format_duration

        try:
            self._notifier.notify(
                tr("study.reminder_title"),
                tr(
                    "study.reminder_body",
                    subject=active.session.subject,
                    duration=format_duration(active.session.duration_seconds),
                ),
                urgent=True,
            )
        except Exception:  # noqa: BLE001 - a failed toast must not stop the session
            log.warning("Could not deliver the study reminder.", exc_info=True)

    def _audit(self, kind: str, severity: str, detail: str) -> None:
        try:
            self._db.log_audit(kind, severity, detail)
        except Exception:  # noqa: BLE001 - audit must never break enforcement
            log.warning("Could not write the study audit row.", exc_info=True)
