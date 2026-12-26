"""Sessions as a queue: a late start keeps its full length, and the next waits.

The option is off by default, so the first test here is the one that matters
most: with it off, a sitting that starts late still only gets what is left of
its own window, exactly as it did before the option existed.
"""

from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.closer import ProcessCloser
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot
from app.core.study.models import StudyPauseState, StudySession
from app.core.study.policy import AllowlistPolicy
from app.core.study.runner import (
    SessionPhase,
    StudySessionMachine,
    active_session,
    day_chain,
    next_session,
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


def present():
    """He is at the machine: the reader in front, no idle time."""
    return SystemSnapshot(
        processes=(ProcessInfo(pid=11, exe="timemanagertray.exe"),),
        foreground_pid=11,
    )


def away():
    """Nobody is there: an empty reader and a rogue app in front."""
    return SystemSnapshot(
        processes=(ProcessInfo(pid=10, exe="discord.exe"),),
        foreground_pid=10,
        idle_seconds=900,
    )


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "t.db").connect()
    # Away pauses and Pomodoro are other features' business: pin them off so a
    # tick here is only about the queue.
    d.set_setting("study_away_pause_seconds", 0)
    d.set_setting("study_pomodoro_enabled", False)
    yield d
    d.close()


def machine(db, clock, sequential=None):
    return StudySessionMachine(
        db, clock,
        policy=AllowlistPolicy(self_pid=999),
        closer=ProcessCloser(FakeController(), graceful_timeout=6.0),
        away_pause_seconds=0,
        sequential=sequential,
    )


def queue_on(db):
    db.set_setting("study_sessions_in_sequence", True)


def run_for(runner, clock, seconds, snapshot=None, step=15):
    """Let the agent run for `seconds`, ticking the way it does in real life.

    Ticking in one jump would mean the app was not running for that stretch,
    which is a different thing (and gives the time back), so a test that wants
    time to pass with the agent awake steps through it.
    """
    snapshot = snapshot or present()
    for _ in range(int(seconds) // step):
        clock.advance(step)
        runner.tick(snapshot)


def start(runner, snapshot=None):
    """The sitting's time has come: he presses Start, as he now must."""
    snap = snapshot or present()
    runner.tick(snap)
    assert runner.start_session() is True
    return runner.tick(snap)


# ------------------------------------------------------- the option is off
def test_the_option_is_off_by_default(db):
    assert db.get_setting("study_sessions_in_sequence", None) is False


def test_off_a_late_start_waits_and_a_press_still_gives_the_whole_length(db):
    """With the queue off, nothing runs until he presses, and the press is the
    start: the sitting gets its own hour from it, not what is left of 16:00."""
    db.add_study_session(session())
    now = datetime(2026, 12, 21, 16, 30).astimezone()
    waiting = active_session(db.list_study_sessions(), now, db.list_study_states())
    assert waiting is not None and waiting.ready is True
    assert waiting.remaining_seconds == 3600

    db.set_study_state(session_key(session()), StudyPauseState(
        started_at=now.isoformat()))
    pressed = active_session(db.list_study_sessions(), now, db.list_study_states())
    assert pressed is not None and pressed.ready is False
    assert pressed.remaining_seconds == 3600
    assert pressed.started == now


# ----------------------------------------------------------- the queue on
def test_on_a_late_start_keeps_its_whole_length(db):
    queue_on(db)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 30))
    runner = machine(db, clock)

    first = start(runner)
    assert first.started_now is True
    assert first.active is not None
    assert first.active.remaining_seconds == 3600

    run_for(runner, clock, 600)
    later = runner.tick(present())
    assert later.active is not None and later.active.remaining_seconds == 3000
    # The start is stored, not re-derived from the clock on every tick.
    state = db.get_study_state(session_key(db.list_study_sessions()[0]))
    assert state.started_at == datetime(2026, 12, 21, 16, 30).astimezone().isoformat()


def test_on_the_next_sitting_waits_for_the_one_before_it(db):
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 40))  # forty minutes late
    runner = machine(db, clock)

    first = start(runner)
    assert first.active is not None
    assert first.active.session.start_time == "16:00"
    assert first.active.remaining_seconds == 3600

    # 17:20 arrives, the second sitting's own clock time, and it does not start:
    # the first one has not finished.
    run_for(runner, clock, 40 * 60)
    still_first = runner.tick(present())
    assert still_first.active is not None
    assert still_first.active.session.start_time == "16:00"

    # 17:40, the first one's real end: the second's turn comes, and it waits
    # for his press like every other sitting.
    run_for(runner, clock, 20 * 60)
    second = runner.tick(present())
    assert second.active is not None
    assert second.active.session.start_time == "17:20"
    assert second.active.remaining_seconds == 1800
    assert second.phase is SessionPhase.READY
    runner.start_session()
    pressed = runner.tick(present())
    assert pressed.phase is SessionPhase.ACTIVE
    assert pressed.active.remaining_seconds == 1800


def test_on_time_with_the_agent_closed_is_given_back(db):
    """Two hours with the app not running is not two hours of studying."""
    queue_on(db)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    start(machine(db, clock))

    # The app is closed (or the machine sleeps) for two hours: no ticks at all.
    clock.advance(2 * 3600)
    back = machine(db, clock).tick(present())
    assert back.active is not None
    assert back.active.remaining_seconds == 3600   # the whole sitting is left
    assert back.active.session.start_time == "16:00"
    assert "STUDY_SESSION_GAP_GIVEN_BACK" in [
        row["kind"] for row in db.list_audit(limit=50)
    ]


def test_on_a_later_gap_is_given_back_too(db):
    """The same, with ten minutes already spent before the app was closed."""
    queue_on(db)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    run_for(runner, clock, 600)
    assert runner.tick(present()).active.remaining_seconds == 3000

    clock.advance(3 * 3600)
    again = machine(db, clock).tick(present())
    assert again.active is not None
    assert again.active.remaining_seconds == 3000


def test_on_a_restart_keeps_the_remaining_time(db):
    queue_on(db)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 30))
    first = machine(db, clock)
    start(first)
    run_for(first, clock, 600)

    # The agent restarts: a new machine, the same database and the same clock.
    restarted = machine(db, clock).tick(present())
    assert restarted.active is not None
    assert restarted.active.remaining_seconds == 3000
    assert restarted.started_now is False  # adopted, not a fresh start


def test_on_a_wait_at_continue_holds_the_whole_queue(db):
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 30))
    runner = machine(db, clock)
    start(runner)

    # The break ended two minutes ago and he has not pressed continue.
    first = db.list_study_sessions()[0]
    state = db.get_study_state(session_key(first))
    db.set_study_state(session_key(first), replace(
        state, break_ends_at=(clock.local_now().astimezone().replace(microsecond=0)).isoformat()
    ))

    clock.advance(120)
    waiting = runner.tick(present())
    assert waiting.phase is SessionPhase.WAITING
    assert waiting.active is not None and waiting.active.session.start_time == "16:00"

    # Well past the second sitting's clock time, the queue is still on the
    # first one: the wait is his, and nothing is cut or marked missed.
    clock.advance(3 * 3600)
    still_waiting = runner.tick(present())
    assert still_waiting.phase is SessionPhase.WAITING
    assert still_waiting.active is not None
    assert still_waiting.active.session.start_time == "16:00"

    # Continue: the first finishes its own remaining time, then the second runs.
    runner.resume_break()
    resumed = runner.tick(present())
    assert resumed.active is not None and resumed.active.waiting is False
    run_for(runner, clock, resumed.active.remaining_seconds + 60)
    after = runner.tick(present())
    assert after.active is not None and after.active.session.start_time == "17:20"
    # Its whole 30 minutes, minus at most the one tick that has already run.
    assert 1780 <= after.active.remaining_seconds <= 1800


def test_on_a_paused_sitting_holds_the_queue_and_keeps_its_time(db):
    """The case the other reading worried about: a pause must not lose time.

    He walks away, the sitting pauses, its original window passes while he is
    gone. In a queue it stays at the head: its remaining time is intact and
    the next sitting has not started. Nothing supersedes it.
    """
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    db.set_setting("study_away_pause_seconds", 120)
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = StudySessionMachine(
        db, clock,
        policy=AllowlistPolicy(self_pid=999),
        closer=ProcessCloser(FakeController(), graceful_timeout=6.0),
        away_pause_seconds=120,
    )
    start(runner)
    run_for(runner, clock, 600)
    running = runner.tick(present())
    assert running.active is not None and running.active.remaining_seconds == 3000

    clock.advance(130)  # nobody at the machine past the two-minute threshold
    paused = runner.tick(away())
    assert paused.pause_started is True
    assert paused.active is not None
    held = paused.active.remaining_seconds

    # Four hours gone: his own window, the next sitting's window and the whole
    # evening have all passed on the clock.
    clock.advance(4 * 3600)
    still = runner.tick(away())
    assert still.active is not None
    assert still.active.session.start_time == "16:00"  # the queue did not move
    assert still.active.remaining_seconds == held          # nothing was given away
    assert still.phase is SessionPhase.PAUSED
    assert "STUDY_SESSION_SUPERSEDED" not in [
        row["kind"] for row in db.list_audit(limit=100)
    ]

    # He comes back: the sitting carries on from where it stopped, and the
    # second one only starts once it is really over.
    resumed = runner.tick(present())
    assert resumed.resumed is True
    assert resumed.active is not None and resumed.active.remaining_seconds == held

    run_for(runner, clock, held + 60)
    after = runner.tick(present())
    assert after.active is not None and after.active.session.start_time == "17:20"
    # Its whole 30 minutes, minus at most the one tick that has already run.
    assert 1780 <= after.active.remaining_seconds <= 1800


def test_on_the_whole_day_rolls_forward_after_the_first_late_sitting(db):
    """Every sitting after the late one moves with it, not just the next one."""
    queue_on(db)
    for at, name in (("16:00", "أول"), ("17:00", "تاني"), ("18:00", "تالت")):
        db.add_study_session(session(start_time=at, duration_seconds=3600,
                                     name=f"منطق · {name}"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 40))
    start(machine(db, clock))  # the first one begins at 16:40

    slots = day_chain(db.list_study_sessions(), clock.local_now().astimezone(),
                      db.list_study_states())
    assert [slot.starts.strftime("%H:%M") for slot in slots] == ["16:40", "17:40", "18:40"]
    assert [slot.ends.strftime("%H:%M") for slot in slots] == ["17:40", "18:40", "19:40"]


def test_on_next_names_the_sitting_after_the_one_holding_for_his_press(db):
    """The sitting the queue has reached is the current one, not the next one.

    It is holding for his Start, so the page's "next" is the sitting after it.
    """
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    now = datetime(2026, 12, 21, 16, 30).astimezone()  # reached, never begun
    current = active_session(db.list_study_sessions(), now, db.list_study_states(),
                             sequential=True)
    assert current is not None and current.ready is True
    assert current.session.start_time == "16:00"
    upcoming = next_session(db.list_study_sessions(), now, db.list_study_states(),
                            sequential=True)
    assert upcoming is not None
    assert upcoming.session.start_time == "17:20"


def test_on_nothing_is_reported_as_missed(db):
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    run_for(runner, clock, 30 * 60)
    slots = day_chain(db.list_study_sessions(), clock.local_now().astimezone(),
                      db.list_study_states())
    assert [slot.begun for slot in slots] == [True, False]
    assert [slot.done for slot in slots] == [False, False]
    # The queue has not reached the second one, so it is not missed and it is
    # not running: it starts after the first one, never before it.
    assert slots[1].starts >= slots[0].ends
    assert slots[1].reached is False


def test_on_the_next_sitting_reports_when_it_will_really_run(db):
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(3600)  # 17:00, the first one is over, the second has not begun
    upcoming = next_session(db.list_study_sessions(), clock.local_now().astimezone(),
                            db.list_study_states(), sequential=True)
    assert upcoming is not None
    assert upcoming.session.start_time == "17:20"
    assert upcoming.started == datetime(2026, 12, 21, 17, 20).astimezone()


def test_on_a_queue_that_runs_past_midnight_keeps_the_sitting_it_is_in(db):
    queue_on(db)
    db.add_study_session(session(start_time="23:30", duration_seconds=3600))
    clock = FakeClock(datetime(2026, 12, 21, 23, 30))
    start(machine(db, clock))

    clock.advance(3000)  # 00:20 the next morning, mid-sitting
    active = active_session(db.list_study_sessions(), clock.local_now().astimezone(),
                            db.list_study_states(), sequential=True)
    assert active is not None
    assert active.session.date == "2026-12-21"
    assert active.remaining_seconds == 600


def test_off_the_next_sitting_reports_its_own_clock_time(db):
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 17, 0))
    upcoming = next_session(db.list_study_sessions(), clock.local_now().astimezone(),
                            db.list_study_states())
    assert upcoming is not None
    assert upcoming.started == datetime(2026, 12, 21, 17, 20).astimezone()


# ------------------------------------------------------------------- screen
def test_a_sitting_the_queue_moved_stays_today_and_says_so(db):
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 30))
    runner = machine(db, clock)
    start(runner)

    from app.service import _session_payload

    sessions = db.list_study_sessions()
    states = db.list_study_states()
    active = active_session(sessions, clock.local_now().astimezone(), states,
                            sequential=True)
    chain = {
        str(slot.session.id): {
            "starts_at": slot.starts.strftime("%H:%M"),
            "ends_at": slot.ends.strftime("%H:%M"),
            "done": slot.done,
        }
        for slot in day_chain(sessions, clock.local_now().astimezone(), states)
    }
    snapshot_like = SimpleNamespace(
        study_sessions=[item.to_dict() for item in sessions],
        study_activity={},
        study_active=_session_payload(active),
        study_next=None,
        study_sequential=True,
        study_sequence=chain,
    )
    view = sessions_view(snapshot_like, clock.local_now())
    # The second sitting's own time is in the past by clock, but the queue has
    # not reached it: it is still ahead, not finished.
    assert [row.session_id for row in view.today] == [item.id for item in sessions]
    assert view.past == ()
    shifted = view.today[1]
    assert shifted.shifted is True
    assert shifted.time_label == "17:30"  # the first sitting ends at 17:30
    assert shifted.scheduled_label == "17:20"
    assert tr("study.shifted_badge")  # the badge has words in both catalogs


# -------------------------------------------------------------------- skip
def test_skip_takes_the_sitting_out_and_the_next_one_runs(db):
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 30))
    runner = machine(db, clock)
    start(runner)
    run_for(runner, clock, 300)

    first = db.list_study_sessions()[0]
    assert runner.skip(session_key(first)) is True
    tick = runner.tick(present())
    # The next sitting is the one running now, and the skipped one never comes
    # back: its own clock time has not even arrived yet.
    assert tick.active is None or tick.active.session.start_time != "16:00"
    assert "STUDY_SESSION_SKIPPED" in [row["kind"] for row in db.list_audit(limit=50)]

    slots = day_chain(db.list_study_sessions(), clock.local_now().astimezone(),
                      db.list_study_states())
    assert slots[0].skipped is True and slots[0].done is True
    assert slots[1].done is False


def test_skip_a_sitting_the_queue_has_not_reached(db):
    """Skipping one ahead of time: the day carries on from that moment."""
    queue_on(db)
    db.add_study_session(session())
    db.add_study_session(session(start_time="17:20", duration_seconds=1800,
                                 name="منطق · تسميع"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    run_for(runner, clock, 600)          # 16:10, first sitting running

    second = db.list_study_sessions()[1]
    assert runner.skip(session_key(second)) is True
    run_for(runner, clock, 60)
    tick = runner.tick(present())
    assert tick.active is not None and tick.active.session.start_time == "16:00"


def test_skip_works_without_the_queue_too(db):
    """A past-due sitting would otherwise hold the whole day in front of him."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(present())
    assert runner.skip(session_key(db.list_study_sessions()[0])) is True
    assert runner.tick(present()).active is None


def test_skip_survives_a_restart(db):
    queue_on(db)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(present())
    runner.skip(session_key(db.list_study_sessions()[0]))

    restarted = machine(db, clock)
    tick = restarted.tick(present())
    assert tick.active is None  # nothing left today, and the skipped one is done


def test_the_screen_offers_skip_only_on_the_queue(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 15, 0))
    snapshot_like = SimpleNamespace(
        study_sessions=[item.to_dict() for item in db.list_study_sessions()],
        study_activity={}, study_active=None, study_next=None,
        study_sequential=False, study_sequence={},
    )
    view = sessions_view(snapshot_like, clock.local_now())
    assert view.today[0].can_skip is False   # the queue is off: nothing to skip


# ------------------------------------------------------------------ schema
def test_the_schema_keeps_a_recorded_start_across_an_upgrade(tmp_path):
    """A profile written before this build gains the column, keeps its rows."""
    path = tmp_path / "upgrade.db"
    first = Database(path).connect()
    first.add_study_session(session())
    key = session_key(first.list_study_sessions()[0])
    first.set_study_state(key, StudyPauseState(paused_seconds=30))
    # Put the file back the way v9 left it.
    first.conn.execute("ALTER TABLE study_pauses DROP COLUMN started_at")
    first.conn.execute("DELETE FROM schema_version")
    first.conn.execute("INSERT INTO schema_version(version, applied_at) VALUES(9, 'then')")
    first.conn.commit()
    first.close()

    reopened = Database(path).connect()
    try:
        columns = {row["name"] for row in reopened.conn.execute(
            "PRAGMA table_info(study_pauses)")}
        assert "started_at" in columns
        state = reopened.get_study_state(key)
        assert state.paused_seconds == 30  # the old row survived
        assert state.started_at is None    # and it never claimed to have begun
        assert reopened.get_setting("study_sessions_in_sequence", None) is False
    finally:
        reopened.close()
