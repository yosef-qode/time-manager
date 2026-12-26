"""Blocking instead of closing: the surface decision and the machine."""

from datetime import datetime

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.adapters import RecordingNotifier
from app.core.enforcement.closer import ProcessCloser
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot
from app.core.study.blocker import blocked_target
from app.core.study.models import StudySession
from app.core.study.policy import AllowlistPolicy
from app.core.study.runner import SessionPhase, StudySessionMachine
from app.database.db import Database


class FakeController:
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
        self.close_requests.append(pid)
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


def snapshot(*procs, foreground=None, idle_seconds=None):
    return SystemSnapshot(
        processes=tuple(ProcessInfo(pid=pid, exe=exe) for pid, exe in procs),
        foreground_pid=foreground,
        idle_seconds=idle_seconds,
    )


def rogue_in_front():
    return snapshot((10, "discord.exe"), (11, "timemanagertray.exe"), foreground=10)


def reader_in_front():
    return snapshot((10, "discord.exe"), (11, "timemanagertray.exe"), foreground=11)


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "t.db").connect()
    yield d
    d.close()


def machine(db, clock, controller=None, block=True, away_seconds=120):
    # The shipped away rule is ten minutes; these tests exercise enforcement
    # with a two-minute one, so they pin it rather than inherit a default.
    return StudySessionMachine(
        db, clock,
        away_pause_seconds=away_seconds,
        policy=AllowlistPolicy(
            self_pid=999,
            # What the agent always allows: the way back must stay open.
            always_allowed=("TimeManagerTray.exe", "TimeManager.exe"),
        ),
        closer=ProcessCloser(controller or FakeController(), graceful_timeout=6.0),
        notifier=RecordingNotifier(),
        block_instead_of_close=block,
    )


def audit_kinds(db):
    return [row["kind"] for row in db.list_audit(limit=50)]


# ------------------------------------------------------------ the decision
def test_only_the_foreground_app_is_covered():
    policy = AllowlistPolicy(self_pid=999,
                             always_allowed=("TimeManagerTray.exe", "TimeManager.exe"))
    decision = policy.decide(rogue_in_front(), allowed_apps=("timemanagertray.exe",))
    target = blocked_target(rogue_in_front(), decision, subject="منطق",
                            remaining_seconds=600)
    assert target is not None and target.pid == 10 and target.exe == "discord.exe"

    allowed_front = policy.decide(reader_in_front(), allowed_apps=("timemanagertray.exe",))
    assert blocked_target(reader_in_front(), allowed_front, subject="منطق",
                          remaining_seconds=600) is None


def test_nothing_when_no_window_has_focus():
    policy = AllowlistPolicy(self_pid=999,
                             always_allowed=("TimeManagerTray.exe", "TimeManager.exe"))
    bare = snapshot((10, "discord.exe"), foreground=None)
    decision = policy.decide(bare, allowed_apps=())
    assert blocked_target(bare, decision, subject="منطق", remaining_seconds=60) is None


def test_time_manager_and_protected_apps_are_never_covered():
    policy = AllowlistPolicy(self_pid=999,
                             always_allowed=("TimeManagerTray.exe", "TimeManager.exe"))
    # A Windows image in front, and Time Manager's own tray window in front.
    for pid, exe in ((4, "system"), (11, "timemanagertray.exe")):
        snap = snapshot((pid, exe), foreground=pid)
        decision = policy.decide(snap, allowed_apps=())
        assert blocked_target(snap, decision, subject="منطق",
                              remaining_seconds=60) is None


def test_an_extra_protected_app_is_never_covered():
    policy = AllowlistPolicy(self_pid=999, extra_protected=frozenset({"discord.exe"}),
                             always_allowed=("TimeManagerTray.exe", "TimeManager.exe"))
    snap = rogue_in_front()
    decision = policy.decide(snap, allowed_apps=())
    assert blocked_target(snap, decision, subject="منطق", remaining_seconds=60) is None


def start(runner, snap):
    """The sitting's time has come: he presses Start, as he now must."""
    runner.tick(snap)
    assert runner.start_session() is True
    return runner.tick(snap)


# -------------------------------------------------------------- the machine
def test_a_session_covers_instead_of_closing(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller)

    tick = start(runner, rogue_in_front())
    assert tick.phase is SessionPhase.ACTIVE
    assert tick.block is not None and tick.block.pid == 10
    assert tick.to_close == ()
    assert controller.close_requests == []  # nothing was killed
    assert "STUDY_BLOCK_SHOWN" in audit_kinds(db)

    # Focus back on the reader: the cover comes off, and it is recorded.
    clear = runner.tick(reader_in_front())
    assert clear.block is None
    assert "STUDY_BLOCK_CLEARED" in audit_kinds(db)


def test_alt_tabbing_back_is_covered_again(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner, rogue_in_front())
    runner.tick(reader_in_front())
    again = runner.tick(rogue_in_front())
    assert again.block is not None and again.block.pid == 10
    assert audit_kinds(db).count("STUDY_BLOCK_SHOWN") == 2


def test_the_cover_lifts_on_a_break_and_on_the_session_end(db):
    db.add_study_session(session(duration_seconds=1800))
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)

    assert start(runner, rogue_in_front()).block is not None
    clock.advance(1500)  # 16:25, the first break: nothing is covered
    on_break = runner.tick(rogue_in_front())
    assert on_break.pomodoro is not None and not on_break.pomodoro.is_work
    assert on_break.block is None

    clock.advance(300)  # 16:30: the sitting itself is over
    ended = runner.tick(rogue_in_front())
    assert ended.phase is SessionPhase.IDLE
    assert ended.block is None
    assert runner.blocked() is None


def test_a_paused_session_keeps_enforcing(db):
    """Away freezes the clock, not the rule.

    The sitting used to release everything the moment it paused for absence,
    which meant walking away for two minutes reopened the whole machine. He
    asked for the opposite: the clock stops, the allow-list holds.
    """
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner, rogue_in_front())
    clock.advance(130)
    paused = runner.tick(snapshot((10, "discord.exe"), foreground=10, idle_seconds=900))
    assert paused.phase is SessionPhase.PAUSED
    assert paused.block is not None and paused.block.pid == 10
    # ...and the clock really did stop: the same remaining time two ticks on.
    clock.advance(60)
    still = runner.tick(snapshot((10, "discord.exe"), foreground=10, idle_seconds=900))
    assert still.active.remaining_seconds == paused.active.remaining_seconds


def test_the_cover_says_how_much_is_left(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner, rogue_in_front())
    clock.advance(600)  # 16:10, ten minutes in
    tick = runner.tick(rogue_in_front())
    payload = tick.block.to_dict()
    assert payload["remaining_seconds"] == 3000
    assert payload["interval_remaining_seconds"] == 900  # 25-minute work interval
    assert payload["subject"] == "منطق"
