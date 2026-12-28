"""A sitting announces its start and waits for his press (1.8.12).

He asked for the sitting to say "study time has come" and then hold: the clock
frozen, nothing closed, the rain quiet, until he presses Start. From that press
it gets its full length. The hard part is the persistence: the press is the
only thing that starts a sitting, so it is stored, and everything else is
derived from it - a restart comes back to the same clock, a sitting he never
started never runs, and a sitting he has started is never announced twice.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.adapters import RecordingNotifier
from app.core.enforcement.closer import ProcessCloser
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot
from app.core.study.models import StudyPauseState, StudySession
from app.core.study.policy import AllowlistPolicy
from app.core.study.runner import (
    SessionPhase,
    StudySessionMachine,
    active_session,
    day_chain,
    session_key,
)
from app.database.db import Database
from app.i18n import tr
from app.ui.viewmodel import sessions_view


class FakeController:
    """Records closes instead of touching a real process."""

    def __init__(self) -> None:
        self.alive_pids = {10, 11}
        self.close_requests: list[int] = []
        self.forced: list[int] = []

    def alive(self, pid: int) -> bool:
        return pid in self.alive_pids

    def name_of(self, pid: int) -> str:
        return f"pid{pid}"

    def request_close(self, pid: int) -> bool:
        self.close_requests.append(pid)
        self.alive_pids.discard(pid)
        return True

    def force_close(self, pid: int) -> bool:
        self.forced.append(pid)
        self.alive_pids.discard(pid)
        return True


def session(**overrides):
    values = dict(
        date="2026-12-21",
        start_time="16:00",
        duration_seconds=3600,
        subject="منطق",
        name="منطق · صفحة 1 لصفحة 21",
        pdf_path="المنطق.pdf",
        allowed_apps=("timemanagertray.exe",),
        counted_apps=("timemanagertray.exe",),
    )
    values.update(overrides)
    return StudySession(**values)


def rogue_in_front():
    """He is there, and a disallowed app is in front of him."""
    return SystemSnapshot(
        processes=(ProcessInfo(pid=10, exe="discord.exe"),
                   ProcessInfo(pid=11, exe="timemanagertray.exe")),
        foreground_pid=10,
    )


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "t.db").connect()
    yield d
    d.close()


def machine(db, clock, notifier=None, controller=None):
    return StudySessionMachine(
        db, clock,
        policy=AllowlistPolicy(self_pid=999),
        closer=ProcessCloser(controller or FakeController(), graceful_timeout=6.0),
        notifier=notifier,
        away_pause_seconds=0,
        block_instead_of_close=False,
    )


# ----------------------------------------------------------- the wait itself
def test_a_sitting_whose_time_has_come_does_not_start_by_itself(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)

    tick = runner.tick(rogue_in_front())
    assert tick.phase is SessionPhase.READY
    assert tick.ready_started is True
    assert tick.active is not None and tick.active.ready is True
    # The clock has not started, nothing is closed, nothing is covered.
    assert tick.active.remaining_seconds == 3600
    assert tick.active.elapsed_seconds == 0
    assert controller.close_requests == []
    assert tick.block is None
    assert tick.to_close == ()
    assert tick.holding is False
    # And it does not turn into a run just because the clock moved on.
    clock.advance(600)
    still = runner.tick(rogue_in_front())
    assert still.phase is SessionPhase.READY
    assert still.active.remaining_seconds == 3600
    assert controller.close_requests == []


def test_the_press_starts_it_and_gives_it_the_full_length(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)
    runner.tick(rogue_in_front())

    clock.advance(20 * 60)  # he presses twenty minutes late
    assert runner.start_session() is True
    tick = runner.tick(rogue_in_front())
    assert tick.phase is SessionPhase.ACTIVE
    assert tick.started_now is True
    assert tick.active.remaining_seconds == 3600     # the whole sitting
    assert tick.active.ends.hour == 17 and tick.active.ends.minute == 20
    assert controller.close_requests == [10]         # and now the rule applies

    clock.advance(600)
    later = runner.tick(rogue_in_front())
    assert later.active.remaining_seconds == 3000


def test_the_announcement_is_the_reminder(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    notifier = RecordingNotifier()
    runner = machine(db, clock, notifier)
    runner.tick(rogue_in_front())
    assert len(notifier.messages) == 1
    title, body = notifier.messages[0][:2]
    assert title == tr("study.reminder_title")
    assert body == tr("study.reminder_body", subject="منطق", duration="1h")
    # The words say what the wait is, not only that a sitting exists.
    assert "Start" in body


def test_the_press_says_nothing_new(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    notifier = RecordingNotifier()
    runner = machine(db, clock, notifier)
    runner.tick(rogue_in_front())
    runner.start_session()
    runner.tick(rogue_in_front())
    assert len(notifier.messages) == 1


# ------------------------------------------------------------- the restart
def test_a_restart_during_the_wait_does_not_start_it(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 5))
    controller = FakeController()
    machine(db, clock, controller=controller).tick(rogue_in_front())

    clock.advance(600)  # a new process on the same database
    notifier = RecordingNotifier()
    restarted = machine(db, clock, notifier, controller)
    tick = restarted.tick(rogue_in_front())
    assert tick.phase is SessionPhase.READY
    assert tick.ready_started is False      # no second announcement
    assert notifier.messages == []
    assert controller.close_requests == []


def test_a_restart_after_the_press_comes_back_to_the_same_clock(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    first = machine(db, clock, controller=controller)
    first.tick(rogue_in_front())
    first.start_session()
    clock.advance(600)
    assert first.tick(rogue_in_front()).active.remaining_seconds == 3000

    notifier = RecordingNotifier()
    restarted = machine(db, clock, notifier, controller)
    tick = restarted.tick(rogue_in_front())
    assert tick.phase is SessionPhase.ACTIVE
    assert tick.started_now is False        # adopted, not started now
    assert tick.active.remaining_seconds == 3000
    assert notifier.messages == []          # and not announced again
    assert controller.close_requests  # the rule is back on with no press


def test_a_restart_long_into_the_wait_says_nothing_either(db):
    """A machine that starts late never saw the moment: it stays quiet."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 20))
    notifier = RecordingNotifier()
    tick = machine(db, clock, notifier).tick(rogue_in_front())
    assert tick.phase is SessionPhase.READY
    assert tick.ready_started is False
    assert notifier.messages == []


# ------------------------------------------------------ never pressed at all
def test_a_sitting_he_never_started_waits_until_the_day_is_over(db):
    """Late is late, not missed: it waits for his press until midnight."""
    db.add_study_session(session())
    plan = [session()]
    assert active_session(plan, datetime(2026, 12, 21, 16, 59).astimezone()) is not None
    late = active_session(plan, datetime(2026, 12, 21, 17, 0).astimezone())
    assert late is not None and late.ready is True
    assert late.remaining_seconds == 3600
    assert active_session(plan, datetime(2026, 12, 21, 23, 59).astimezone()) is not None
    # The next day it is behind him: nothing carries over, and it reads as a
    # sitting that never started.
    assert active_session(plan, datetime(2026, 12, 22, 0, 5).astimezone()) is None
    clock = FakeClock(datetime(2026, 12, 22, 9, 0))
    view = sessions_view(SimpleNamespace(
        study_sessions=[item.to_dict() for item in plan],
        study_activity={}, study_active=None, study_next=None,
    ), clock.local_now())
    assert [row.not_started for row in view.past] == [True]


def test_press_does_nothing_when_nothing_is_waiting(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 15, 0))   # an hour before it starts
    runner = machine(db, clock)
    assert runner.press() is False          # nothing running yet, and not ready
    clock.advance(3600)                     # 16:00: its time has come
    runner.tick(rogue_in_front())
    assert runner.press() is True           # the wait: it starts the sitting
    assert runner.press() is False          # and a second press does nothing


# --------------------------------------------------- the other direction stays
def test_the_break_end_wait_is_unchanged_and_press_continues_it(db):
    db.add_study_session(session())
    db.set_setting("study_pomodoro_work_seconds", 60)
    db.set_setting("study_pomodoro_break_seconds", 60)
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)
    runner.tick(rogue_in_front())
    runner.start_session()
    runner.tick(rogue_in_front())

    clock.advance(61)  # the work interval ends: the break starts by itself
    on_break = runner.tick(rogue_in_front())
    assert on_break.pomodoro is not None and on_break.pomodoro.is_work is False
    assert on_break.holding is False

    clock.advance(61)  # the break is over: it waits for him
    waiting = runner.tick(rogue_in_front())
    assert waiting.phase is SessionPhase.WAITING
    assert waiting.active.waiting is True
    assert runner.press() is True           # the same button continues it
    resumed = runner.tick(rogue_in_front())
    assert resumed.phase is SessionPhase.ACTIVE
    assert resumed.active.waiting is False


# --------------------------------------------------------------- the queue
def test_the_queue_holds_a_sitting_it_never_began(db):
    """A spent window is not a spent sitting: he was never offered it.

    This used to move the queue on at 17:00, which is the rule he reported as
    wrong on 28 Dec: a today sitting that never started waits for his press,
    and the queue waits behind it until he presses or skips.
    """
    db.set_setting("study_sessions_in_sequence", True)
    db.add_study_session(session())                                   # 16:00-17:00
    db.add_study_session(session(start_time="16:30", duration_seconds=1800,
                                 name="منطق · تسميع"))                # 30 minutes
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)

    first = runner.tick(rogue_in_front())
    assert first.phase is SessionPhase.READY
    assert first.active.session.start_time == "16:00"

    # The second sitting's own time comes and goes: the queue stays on the
    # first one, because its turn is not over until he starts or skips it.
    clock.advance(20 * 60)
    still = runner.tick(rogue_in_front())
    assert still.active.session.start_time == "16:00"

    # 17:00, an hour past its window, and it is still his to start.
    clock.advance(40 * 60)
    held = runner.tick(rogue_in_front())
    assert held.active.session.start_time == "16:00"
    assert held.phase is SessionPhase.READY

    # He skips it, and only then does the second one's turn come.
    assert runner.skip(session_key(held.active.session)) is True
    second = runner.tick(rogue_in_front())
    assert second.active.session.start_time == "16:30"
    assert second.phase is SessionPhase.READY
    assert second.active.remaining_seconds == 1800

    assert runner.start_session() is True
    running = runner.tick(rogue_in_front())
    assert running.phase is SessionPhase.ACTIVE
    assert running.active.remaining_seconds == 1800   # its whole half hour
    slots = day_chain(db.list_study_sessions(), clock.local_now().astimezone(),
                      db.list_study_states())
    assert [slot.begun for slot in slots] == [False, True]
    assert [slot.done for slot in slots] == [True, False]


def test_the_queue_shows_the_sitting_holding_for_the_press_as_today(db):
    db.set_setting("study_sessions_in_sequence", True)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 10))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())

    from app.service import _session_payload

    active = runner.current()
    snapshot_like = SimpleNamespace(
        study_sessions=[item.to_dict() for item in db.list_study_sessions()],
        study_activity={},
        study_active=_session_payload(active, None, runner.pomodoro_config()),
        study_next=None,
        study_sequential=True,
        study_sequence={str(active.session.id): {"starts_at": "16:00", "ends_at": "17:00",
                                                 "begun": False, "done": False,
                                                 "ready": True}},
    )
    view = sessions_view(snapshot_like, clock.local_now())
    assert [row.session_id for row in view.today] == [active.session.id]
    assert view.today[0].ready is True
    assert view.today[0].waiting_turn is False   # its turn has come
    assert tr("study.ready_head") in view.banner
    assert tr("study.ready_hint") in view.banner
    assert view.missed == ()


# ------------------------------------------------------------------ the ring
def test_the_ring_offers_start_while_the_sitting_waits(qapp):
    from app.ui.qt.sessions import SessionsPage

    page = SessionsPage()
    page.show()
    pressed: list[bool] = []
    page.continue_requested.connect(lambda: pressed.append(True))
    row = {"id": 1, "date": "2026-12-21", "start_time": "16:00",
           "duration_seconds": 3600, "subject": "منطق", "name": "منطق · صفحة 1",
           "allowed_apps": ["timemanagertray.exe"]}
    active = dict(row, remaining_seconds=3600, elapsed_seconds=0,
                  ends_at="2026-12-21T17:00:00", paused=False, waiting=False,
                  ready=True, pomodoro=None)
    page.refresh(SimpleNamespace(
        study_sessions=[row], study_activity={}, study_active=active,
        study_next=None,
    ), datetime(2026, 12, 21, 16, 5).astimezone())
    assert not page.ring.isHidden()
    assert page.ring._action == tr("study.start")
    assert page.ring._waiting is True
    page.ring.continue_requested.emit()
    assert pressed == [True]
    # And the row says so in words, not just on the ring.
    assert page.rows["today"][0].state_chip.text() == tr("study.ready_short")
