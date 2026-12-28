"""A sitting whose clock time has gone by is late, not missed (1.8.15).

He imported the plan at 8 PM, saw that day's 13:00 and 14:10 sittings reading
«لم تبدأ», and asked why they would not start just because the time had passed.
So with the queue off - which is what he runs - a sitting that has not started
keeps waiting after its own hour: it is the current sitting, announced and
holding, and the press still gives it its whole length. It only becomes missed
when the date moves on. Nothing else about the press changes.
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

    def alive(self, pid: int) -> bool:
        return pid in self.alive_pids

    def name_of(self, pid: int) -> str:
        return f"pid{pid}"

    def request_close(self, pid: int) -> bool:
        self.close_requests.append(pid)
        self.alive_pids.discard(pid)
        return True

    def force_close(self, pid: int) -> bool:
        self.alive_pids.discard(pid)
        return True


def session(**overrides):
    values = dict(
        date="2026-12-26",
        start_time="13:00",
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


def view_of(db, now):
    """The sessions screen as it would be drawn at `now`."""
    from app.service import _session_payload

    sessions = db.list_study_sessions()
    states = db.list_study_states()
    active = active_session(sessions, now, states)
    return sessions_view(SimpleNamespace(
        study_sessions=[item.to_dict() for item in sessions],
        study_activity={},
        study_active=_session_payload(active),
        study_next=None,
        study_sequential=False,
        study_sequence={},
        study_skipped={key for key, state in states.items() if state.skipped_at},
    ), now)


# ------------------------------------------------------------------- the wait
def test_a_past_due_sitting_is_current_and_waiting(db):
    """Eight in the evening, a one o'clock sitting: it is late, not missed."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)

    tick = runner.tick(rogue_in_front())
    assert tick.phase is SessionPhase.READY
    assert tick.active is not None and tick.active.ready is True
    assert tick.active.session.start_time == "13:00"
    # Nothing is running, nothing is closed, and no time has been spent.
    assert tick.active.remaining_seconds == 3600
    assert tick.active.elapsed_seconds == 0
    assert controller.close_requests == []
    assert tick.holding is False


def test_the_press_gives_a_past_due_sitting_its_whole_length(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())

    assert runner.press() is True
    tick = runner.tick(rogue_in_front())
    assert tick.phase is SessionPhase.ACTIVE
    assert tick.active.remaining_seconds == 3600
    assert (tick.active.ends.hour, tick.active.ends.minute) == (21, 0)


def test_several_past_due_sittings_resolve_in_their_own_order(db):
    db.add_study_session(session())                                    # 13:00
    db.add_study_session(session(start_time="14:10", duration_seconds=3600,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)

    first = runner.tick(rogue_in_front())
    assert first.active.session.start_time == "13:00"

    # The earliest is the one on the screen; the other waits behind it.
    view = view_of(db, clock.local_now().astimezone())
    assert [row.time_label for row in view.today] == ["13:00", "14:10"]
    assert view.today[0].ready is True
    assert view.today[1].waiting_turn is True and view.today[1].waiting_behind is True
    assert view.missed == ()

    # He passes the first: the second takes its turn, still waiting for a press.
    assert runner.skip(session_key(db.list_study_sessions()[0])) is True
    second = runner.tick(rogue_in_front())
    assert second.active.session.start_time == "14:10"
    assert second.phase is SessionPhase.READY
    assert second.active.remaining_seconds == 3600


def test_a_later_clock_time_does_not_take_over_from_a_waiting_one(db):
    db.add_study_session(session())                                     # 13:00
    db.add_study_session(session(start_time="20:30", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    assert runner.tick(rogue_in_front()).active.session.start_time == "13:00"

    clock.advance(40 * 60)  # 20:40, the second one's own time has arrived
    tick = runner.tick(rogue_in_front())
    assert tick.active.session.start_time == "13:00"   # the wait holds the screen
    assert tick.phase is SessionPhase.READY


def test_a_running_sitting_keeps_the_screen_while_a_past_due_one_waits(db):
    db.add_study_session(session())                                     # 13:00
    db.add_study_session(session(start_time="20:00", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())
    assert runner.skip(session_key(db.list_study_sessions()[0])) is True

    runner.tick(rogue_in_front())
    runner.start_session()                       # he starts the 20:00 one
    running = runner.tick(rogue_in_front())
    assert running.phase is SessionPhase.ACTIVE
    assert running.active.session.start_time == "20:00"

    # Nothing takes it over: it finishes its own length.
    clock.advance(60)
    still = runner.tick(rogue_in_front())
    assert still.active.session.start_time == "20:00"
    assert still.active.remaining_seconds == 1740


# ------------------------------------------------------------------- the skip
def test_skip_works_with_the_queue_off(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())
    assert runner.sequential() is False
    assert runner.skip(session_key(db.list_study_sessions()[0])) is True
    assert runner.tick(rogue_in_front()).active is None
    # Its record stays, and it says so rather than waiting.
    state = db.get_study_state(session_key(db.list_study_sessions()[0]))
    assert state.skipped_at
    view = view_of(db, clock.local_now().astimezone())
    assert view.today[0].skipped is True
    assert view.today[0].can_skip is False


def test_the_waiting_row_offers_skip(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())
    view = view_of(db, clock.local_now().astimezone())
    assert view.today[0].ready is True and view.today[0].can_skip is True


# ----------------------------------------------------------------- midnight
def test_midnight_makes_a_sitting_he_never_started_missed(db):
    db.add_study_session(session())
    plan = [session()]
    late = datetime(2026, 12, 26, 23, 59).astimezone()
    assert active_session(plan, late) is not None

    after = datetime(2026, 12, 27, 0, 5).astimezone()
    assert active_session(plan, after) is None
    view = view_of(db, after)
    assert view.today == ()
    assert view.missed == ()
    assert [row.not_started for row in view.past] == [True]


# --------------------------------------------------------------- the screen
def test_the_waiting_row_reads_as_waiting_not_as_missed(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())
    view = view_of(db, clock.local_now().astimezone())
    assert [row.session_id for row in view.today] == [db.list_study_sessions()[0].id]
    assert view.today[0].ready is True
    assert view.today[0].not_started is False
    assert view.missed == ()
    assert tr("study.ready_head") in view.banner


def test_the_header_says_the_wait_and_not_a_next_sitting(db):
    """While one waits the header is that sitting; "next up" is not shown."""
    db.add_study_session(session())
    db.add_study_session(session(start_time="21:00", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 26, 20, 0))
    runner = machine(db, clock)
    runner.tick(rogue_in_front())
    view = view_of(db, clock.local_now().astimezone())
    assert tr("study.ready_hint") in view.banner
    assert view.next_label == ""


# ------------------------------------------------------- several at once (1.8.22)
def test_three_past_due_sittings_are_all_offered_in_order(db):
    """He photographed four spent sittings, two of them filed as passed.

    The normal mode already offered them all; the queue did not, because it
    called a sitting spent when its window ran out even though he had never
    begun it. Both modes now hold them, earliest first, until he presses or
    skips.
    """
    from app.core.study.runner import day_chain
    from app.service import Snapshot

    for start, minutes in (("13:00", 30), ("13:50", 20), ("14:30", 10)):
        db.add_study_session(session(start_time=start, duration_seconds=minutes * 60))
    clock = FakeClock(datetime(2026, 12, 26, 16, 38))

    for sequential in (False, True):
        db.set_setting("study_sessions_in_sequence", sequential)
        states = db.list_study_states()
        first = active_session(db.list_study_sessions(), clock.local_now().astimezone(),
                               states, sequential=sequential)
        assert first is not None, sequential
        assert first.session.start_time == "13:00", sequential
        assert first.ready is True, sequential
        # The ones behind it are still today's, not passed.
        snapshot = Snapshot(study_sessions=[item.to_dict() for item in db.list_study_sessions()],
                            study_count=3,
                            study_sequential=sequential)
        view = sessions_view(snapshot, clock.local_now().astimezone())
        assert view.missed == (), (sequential, [r.time_label for r in view.missed])
        assert [row.time_label for row in view.today][:3] == ["13:00", "13:50", "14:30"]
        # In the queue only the first one holds; the rest wait their turn.
        if sequential:
            slots = day_chain(db.list_study_sessions(), clock.local_now().astimezone(), states)
            assert [slot.done for slot in slots] == [False, False, False]
            assert [slot.ready for slot in slots] == [True, False, False]
            continue
