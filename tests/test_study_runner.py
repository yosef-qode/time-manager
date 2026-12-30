"""The allow-list policy and the study-session state machine."""

from datetime import datetime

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
    next_session,
    session_key,
)
from app.database.db import Database


class FakeController:
    """Records closes instead of touching a real process."""

    def __init__(self) -> None:
        self.alive_pids = {10, 11, 12, 20}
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


def snapshot(*exes_with_pids):
    return SystemSnapshot(
        processes=tuple(ProcessInfo(pid=pid, exe=exe) for pid, exe in exes_with_pids)
    )


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "t.db").connect()
    yield d
    d.close()


# ------------------------------------------------------------------- policy
def test_policy_closes_everything_outside_the_list():
    policy = AllowlistPolicy(self_pid=999)
    decision = policy.decide(
        snapshot((10, "discord.exe"), (11, "timemanagertray.exe"), (12, "chrome.exe")),
        allowed_apps=("TimeManagerTray.exe",),
    )
    assert sorted(decision.pids_to_close) == [10, 12]
    # Time Manager's own image is spared whatever the list says - now as a
    # protected image rather than only because the caller listed it, so a
    # caller that forgets `always_allowed` cannot close the app and the study
    # reader he is reading in.
    assert 11 not in decision.pids_to_close
    reasons = {p.pid: why for p, why in decision.protected}
    assert reasons[11] == "protected process"


def test_policy_never_touches_system_or_itself():
    policy = AllowlistPolicy(self_pid=20)
    decision = policy.decide(
        snapshot((4, "system"), (10, "explorer.exe"), (20, "python.exe")),
        allowed_apps=(),
    )
    assert decision.pids_to_close == ()
    reasons = {p.pid: why for p, why in decision.protected}
    assert "system" in reasons[4]
    assert "protected" in reasons[10]
    assert "Time Manager" in reasons[20]


def test_policy_extra_protected_and_always_allowed():
    policy = AllowlistPolicy(extra_protected=frozenset({"notepad.exe"}),
                             always_allowed=("reader.exe",))
    decision = policy.decide(
        snapshot((10, "notepad.exe"), (11, "reader.exe")),
        allowed_apps=(),
    )
    assert decision.pids_to_close == ()
    assert [p.exe for p in decision.allowed_running] == ["reader.exe"]


# ------------------------------------------------------------------ schedule
def pressed(at: str) -> dict:
    """The sitting's stored state once he has pressed Start at `at`."""
    return {session_key(session()): StudyPauseState(started_at=at)}


def test_active_session_window():
    """The window counts from his press, never from the clock time."""
    plan = [session()]
    assert active_session(plan, datetime(2026, 12, 21, 15, 59).astimezone()) is None
    started = pressed(datetime(2026, 12, 21, 16, 0).astimezone().isoformat())
    at_start = active_session(plan, datetime(2026, 12, 21, 16, 0).astimezone(), started)
    assert at_start is not None and at_start.remaining_seconds == 3600
    mid = active_session(plan, datetime(2026, 12, 21, 16, 30).astimezone(), started)
    assert mid.elapsed_seconds == 1800 and mid.remaining_seconds == 1800
    assert active_session(plan, datetime(2026, 12, 21, 17, 0).astimezone(), started) is None
    assert active_session(plan, datetime(2026, 12, 22, 16, 30).astimezone(), started) is None


def test_a_sitting_whose_time_came_is_ready_and_not_running():
    """No press, no run: it holds its own window with its whole length left."""
    plan = [session()]
    ready = active_session(plan, datetime(2026, 12, 21, 16, 30).astimezone())
    assert ready is not None and ready.ready is True
    assert ready.elapsed_seconds == 0 and ready.remaining_seconds == 3600
    # Past its own clock window it is still waiting, not spent: the press is
    # still his to give, and it still gets the whole length from it.
    still = active_session(plan, datetime(2026, 12, 21, 18, 30).astimezone())
    assert still is not None and still.ready is True
    assert still.remaining_seconds == 3600


def test_a_press_later_than_the_clock_time_still_gets_the_full_length():
    plan = [session()]
    late = pressed(datetime(2026, 12, 21, 16, 20).astimezone().isoformat())
    item = active_session(plan, datetime(2026, 12, 21, 16, 30).astimezone(), late)
    assert item is not None and item.ready is False
    assert item.remaining_seconds == 3000  # ten minutes spent of its own hour
    assert item.ends.hour == 17 and item.ends.minute == 20


def test_active_session_prefers_the_earlier_start_when_two_overlap():
    plan = [
        session(name="later", start_time="16:30"),
        session(name="earlier", start_time="16:00"),
    ]
    current = active_session(plan, datetime(2026, 12, 21, 16, 45).astimezone())
    assert current is not None and current.session.name == "earlier"


def test_next_session_is_the_nearest_future_one():
    plan = [session(date="2026-12-22", start_time="09:00"),
            session(date="2026-12-21", start_time="18:00")]
    upcoming = next_session(plan, datetime(2026, 12, 21, 12, 0).astimezone())
    assert upcoming is not None and upcoming.session.start_time == "18:00"
    assert next_session(plan, datetime(2026, 12, 23, 12, 0).astimezone()) is None


def test_disabled_session_never_runs():
    plan = [session(enabled=False)]
    assert active_session(plan, datetime(2026, 12, 21, 16, 30).astimezone()) is None


# ------------------------------------------------------------------- machine
def machine(db, clock, notifier=None, controller=None):
    return StudySessionMachine(
        db, clock,
        policy=AllowlistPolicy(self_pid=999),
        closer=ProcessCloser(controller or FakeController(), graceful_timeout=6.0),
        notifier=notifier,
        # These tests cover the closing path, which study sessions no longer
        # use by default (they cover the app instead); see the block tests.
        block_instead_of_close=False,
    )


def test_machine_announces_then_waits_for_the_press_before_closing(db):
    """The announcement is the reminder; nothing closes until he presses."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 15, 59))
    notifier = RecordingNotifier()
    controller = FakeController()
    runner = machine(db, clock, notifier, controller)

    assert runner.tick(snapshot((10, "discord.exe"))).phase is SessionPhase.IDLE
    assert notifier.messages == []

    clock.advance(60)  # 16:00: the sitting's time has come
    ready = runner.tick(snapshot((10, "discord.exe"), (11, "timemanagertray.exe")))
    assert ready.phase is SessionPhase.READY
    assert ready.ready_started is True
    assert len(notifier.messages) == 1
    assert "منطق" in notifier.messages[0][1]
    # Nothing is closed, and none of the sitting has been spent.
    assert controller.close_requests == []
    assert ready.active is not None and ready.active.remaining_seconds == 3600

    clock.advance(60)  # a second tick does not announce it again
    again = runner.tick(snapshot((10, "discord.exe")))
    assert again.ready_started is False
    assert len(notifier.messages) == 1
    assert controller.close_requests == []

    assert runner.start_session() is True
    tick = runner.tick(snapshot((10, "discord.exe"), (11, "timemanagertray.exe")))
    assert tick.phase is SessionPhase.ACTIVE
    assert tick.started_now is True
    assert controller.close_requests == [10]
    assert len(notifier.messages) == 1  # the press says nothing new

    clock.advance(60)  # and it is not reminded again on the next tick either
    tick = runner.tick(snapshot((11, "timemanagertray.exe")))
    assert tick.started_now is False
    assert len(notifier.messages) == 1


def test_machine_releases_at_the_end(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(snapshot())
    runner.start_session()  # a sitting only runs once he presses
    runner.tick(snapshot())
    clock.advance(3600)  # 17:00, the session is over
    tick = runner.tick(snapshot((10, "discord.exe")))
    assert tick.phase is SessionPhase.IDLE
    assert tick.ended_now is True
    assert tick.to_close == ()


def test_adopted_mid_session_enforces_without_reminding(db):
    """A restart inside a sitting enforces it, but does not re-announce it.

    The press is stored, which is what makes this a running sitting at all: a
    restart comes back to the same clock and says nothing.
    """
    db.add_study_session(session())
    db.set_study_state(session_key(session()), StudyPauseState(
        started_at=datetime(2026, 12, 21, 16, 0).astimezone().isoformat()))
    clock = FakeClock(datetime(2026, 12, 21, 16, 40))
    notifier = RecordingNotifier()
    controller = FakeController()
    runner = machine(db, clock, notifier, controller)
    tick = runner.tick(snapshot((10, "discord.exe")))
    assert tick.phase is SessionPhase.ACTIVE
    assert tick.started_now is False
    assert tick.active is not None and tick.active.remaining_seconds == 1200
    assert notifier.messages == []
    assert controller.close_requests == [10]


def test_a_restart_during_the_wait_does_not_start_the_sitting(db):
    """The wait survives a restart: nothing starts by itself."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 10))
    notifier = RecordingNotifier()
    controller = FakeController()
    runner = machine(db, clock, notifier, controller)
    tick = runner.tick(snapshot((10, "discord.exe")))
    assert tick.phase is SessionPhase.READY
    assert controller.close_requests == []
    # A new process on the same database, still inside the window.
    clock.advance(300)
    restarted = machine(db, clock, RecordingNotifier(), controller)
    tick = restarted.tick(snapshot((10, "discord.exe")))
    assert tick.phase is SessionPhase.READY
    assert tick.ready_started is False  # no second announcement
    assert controller.close_requests == []


def test_machine_writes_an_audit_trail(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(snapshot())
    kinds = [row["kind"] for row in db.list_audit(limit=10)]
    assert "STUDY_SESSION_READY" in kinds
    runner.start_session()
    runner.tick(snapshot())
    kinds = [row["kind"] for row in db.list_audit(limit=10)]
    assert "STUDY_SESSION_STARTED" in kinds


def test_machine_ignores_a_missing_session(db):
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    tick = runner.tick(snapshot((10, "discord.exe")))
    assert tick.phase is SessionPhase.IDLE
    assert tick.to_close == ()


# ------------------------------------------------------- his own pause button
def test_a_pause_he_asked_for_freezes_the_sitting(db):
    """The reader's pause button: time stops, and it does not creep on."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(snapshot())
    runner.start_session()
    clock.advance(60)
    tick = runner.tick(snapshot())
    assert tick.phase is SessionPhase.ACTIVE
    before = tick.active.remaining_seconds

    assert runner.pause_manually() is True
    clock.advance(120)                       # two minutes of his own time
    paused = runner.tick(snapshot())
    assert paused.phase is SessionPhase.PAUSED
    assert paused.active.paused_manual is True
    assert paused.active.remaining_seconds == before   # nothing spent

    assert runner.resume_manually() is True
    clock.advance(30)
    resumed = runner.tick(snapshot())
    assert resumed.phase is SessionPhase.ACTIVE
    assert resumed.active.remaining_seconds == before - 30
    assert resumed.active.paused_manual is False


def test_a_pause_he_asked_for_does_not_end_by_itself(db):
    """He is right there, at the machine, and it still stays paused."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(snapshot())
    runner.start_session()
    clock.advance(60)
    runner.tick(snapshot())
    runner.pause_manually()
    for _ in range(3):
        clock.advance(60)
        tick = runner.tick(snapshot())     # present, active, and still paused
        assert tick.phase is SessionPhase.PAUSED
    assert runner.resume_manually() is True


def test_a_finished_sitting_writes_its_day_for_the_stats(db):
    """The stats read this row, not the sittings table."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    runner.tick(snapshot())
    runner.start_session()
    runner.tick(snapshot())
    clock.advance(3600)                      # the sitting is over
    tick = runner.tick(snapshot((10, "discord.exe")))
    assert tick.ended_now is True
    days = db.study_days()
    # The row exists for the day and the subject: how many seconds it counted
    # is the sitting's own business, and a sitting he sat through is not zero.
    assert "2026-12-21" in days and "منطق" in days["2026-12-21"]
