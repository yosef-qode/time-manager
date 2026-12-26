"""Pause-on-absence and Pomodoro intervals inside a study session."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.adapters import RecordingNotifier
from app.core.enforcement.closer import ProcessCloser
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot
from app.core.study.models import StudyPauseState, StudySession
from app.core.study.policy import AllowlistPolicy
from app.core.study.pomodoro import (
    IntervalKind,
    PomodoroConfig,
    interval_at,
    long_break_seconds,
    pomodoro_split,
    split_problems,
)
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


def snapshot(*exes_with_pids, idle_seconds=None):
    return SystemSnapshot(
        processes=tuple(ProcessInfo(pid=pid, exe=exe) for pid, exe in exes_with_pids),
        idle_seconds=idle_seconds,
    )


def present():
    """He is at the machine: a counted app in front, input not idle."""
    return SystemSnapshot(
        processes=(ProcessInfo(pid=11, exe="timemanagertray.exe"),),
        foreground_pid=11,
    )


def present_with_rogue():
    """He is there, and a rogue app is running behind the reader."""
    return SystemSnapshot(
        processes=(ProcessInfo(pid=10, exe="discord.exe"),
                   ProcessInfo(pid=11, exe="timemanagertray.exe")),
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
    yield d
    d.close()


def machine(db, clock, notifier=None, controller=None, away_seconds=120,
            block=False):
    """A machine with a two-minute away rule pinned for these tests.

    The shipped default is ten minutes now (app/core/study/idle_prompt), and
    these tests are about the pause mechanics rather than about the number, so
    they say which rule they are exercising instead of inheriting a default
    that can move under them.
    """
    return StudySessionMachine(
        db, clock,
        policy=AllowlistPolicy(self_pid=999),
        closer=ProcessCloser(controller or FakeController(), graceful_timeout=6.0),
        notifier=notifier,
        away_pause_seconds=away_seconds,
        block_instead_of_close=block,
    )


def audit_kinds(db):
    return [row["kind"] for row in db.list_audit(limit=50)]


def start(runner, snap=None):
    """The sitting's time has come: he presses Start, as he now must."""
    snap = snap or present()
    runner.tick(snap)
    assert runner.start_session() is True
    return runner.tick(snap)


# ------------------------------------------------------------------- pauses
def test_away_long_enough_pauses_and_the_time_stops(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)

    first = start(runner)
    assert first.active is not None and first.active.remaining_seconds == 3600

    clock.advance(60)
    runner.tick(present())
    clock.advance(130)  # nobody there past this machine's two-minute rule
    paused = runner.tick(away())
    assert paused.pause_started is True
    assert "STUDY_SESSION_PAUSED" in audit_kinds(db)

    clock.advance(60)
    held = runner.tick(away())
    assert held.active is not None and held.active.paused is True
    # 190s of the sitting had already run when the pause was noticed; from
    # then on the clock stands still instead of draining into an empty chair.
    assert held.active.remaining_seconds == 3410

    clock.advance(600)  # ten minutes gone
    still = runner.tick(away())
    assert still.active is not None and still.active.remaining_seconds == 3410


def test_short_absence_never_pauses(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(60)
    tick = runner.tick(away())  # one minute away, threshold is two
    assert tick.pause_started is False
    assert tick.active is not None and tick.active.paused is False


def test_zero_turns_the_pause_off(db):
    db.add_study_session(session())
    db.set_setting("study_away_pause_seconds", 0)
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(3600)
    tick = runner.tick(away())
    assert tick.pause_started is False
    assert "STUDY_SESSION_PAUSED" not in audit_kinds(db)


def test_a_paused_session_closes_nothing_while_he_is_gone(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)
    start(runner)
    clock.advance(130)
    runner.tick(away())
    controller.close_requests.clear()
    for _ in range(3):
        clock.advance(30)
        runner.tick(away())
    assert controller.close_requests == []
    assert controller.forced == []


def test_coming_back_resumes_without_a_click(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)
    start(runner)
    clock.advance(60)
    runner.tick(present())
    clock.advance(130)
    runner.tick(away())
    clock.advance(600)
    runner.tick(away())

    controller.close_requests.clear()
    controller.alive_pids.add(10)  # the rogue app is open again, as if reopened
    resumed = runner.tick(present_with_rogue())
    assert resumed.resumed is True
    assert resumed.active is not None and resumed.active.paused is False
    assert resumed.active.remaining_seconds == 3410
    assert "STUDY_SESSION_RESUMED" in audit_kinds(db)
    assert "STUDY_SESSION_PAUSED" in audit_kinds(db)
    # Back to work: the rogue app is closed again straight away.
    assert controller.close_requests == [10]


def test_the_pause_survives_a_restart(db):
    """The frozen clock is a stored fact, not a memory of the process."""
    db.add_study_session(session())
    key = session_key(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 10))
    # It began at 16:00 - a press, not the clock time - and paused ten
    # minutes in with ten minutes spent.
    db.set_study_state(key, StudyPauseState(
        started_at=datetime(2026, 12, 21, 16, 0).astimezone().isoformat(),
        paused_since=clock.local_now().isoformat()))
    db.set_study_activity(key, {"active_seconds": 600, "passive_seconds": 0,
                                "away_seconds": 0})

    later = FakeClock(datetime(2026, 12, 21, 16, 40))
    active = active_session(db.list_study_sessions(), later.local_now(),
                            db.list_study_states())
    assert active is not None and active.paused is True
    assert active.remaining_seconds == 3600 - 600


def test_normal_session_still_blocks_exactly_as_before(db):
    db.add_study_session(session())
    db.set_setting("study_pomodoro_enabled", False)
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    runner = machine(db, clock, controller=controller)
    start(runner)
    tick = runner.tick(away())  # away from the first second, no pause allowed yet
    assert tick.active is not None and tick.active.paused is False
    assert controller.close_requests == [10]
    assert tick.pomodoro is None


# ---------------------------------------------------------------- successor
def test_a_paused_sitting_keeps_the_screen_and_the_next_one_waits(db):
    """Nothing takes over by itself any more: the next sitting's turn comes,
    and it holds there until the paused one is finished or he presses."""
    db.add_study_session(session())                                   # 16:00-17:00
    db.add_study_session(session(start_time="16:30", duration_seconds=1800,
                                 name="منطق · صفحة 22 لصفحة 30"))
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(120)
    runner.tick(away())
    assert db.get_study_state(session_key(session())).paused_since is not None

    clock.advance(1800)  # 16:32, the second sitting's own time
    tick = runner.tick(away())
    # The paused sitting is still the one on the screen, and its clock has not
    # moved; the second one has not started by itself.
    assert tick.active is not None and tick.active.session.start_time == "16:00"
    assert tick.active.paused is True
    assert "STUDY_SESSION_SUPERSEDED" not in audit_kinds(db)


def test_a_paused_sitting_still_counts_as_todays(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 20))
    runner = machine(db, clock)
    start(runner)
    clock.advance(120)
    runner.tick(away())

    from app.service import _session_payload  # the shape the screen reads

    active = active_session(db.list_study_sessions(), clock.local_now(),
                            db.list_study_states())
    snapshot_like = SimpleNamespace(
        study_sessions=[item.to_dict() for item in db.list_study_sessions()],
        study_activity={},
        study_active=_session_payload(active),
        study_next=None,
    )
    view = sessions_view(snapshot_like, clock.local_now())
    assert [row.session_id for row in view.today] == [db.list_study_sessions()[0].id]
    assert view.today[0].paused is True
    assert tr("study.paused") in view.banner
    assert tr("study.paused_resume") in view.banner


# ---------------------------------------------------------------- pomodoro
def test_interval_map_includes_the_long_break_after_four():
    config = PomodoroConfig()  # 25/5, long break after four work intervals
    assert config.long_break_seconds == 900
    assert interval_at(0, config).kind is IntervalKind.WORK
    assert interval_at(1499, config).kind is IntervalKind.WORK
    assert interval_at(1500, config).kind is IntervalKind.BREAK
    assert interval_at(1800, config).kind is IntervalKind.WORK
    fourth_break = 4 * 1500 + 3 * 300
    assert interval_at(fourth_break, config).kind is IntervalKind.LONG_BREAK
    assert interval_at(fourth_break, config).remaining_seconds == 900
    assert interval_at(fourth_break + 900, config).kind is IntervalKind.WORK


def test_the_long_break_is_three_short_ones_capped_at_half_an_hour():
    assert long_break_seconds(5 * 60) == 15 * 60
    assert long_break_seconds(10 * 60) == 30 * 60
    assert long_break_seconds(15 * 60) == 30 * 60  # capped


def test_breaks_are_counted_inside_the_session_window():
    config = PomodoroConfig()
    work, rest = pomodoro_split(3600, config)
    assert work + rest == 3600
    assert work == 3000 and rest == 600  # 25+5, 25+5 with the window closing


def test_an_interval_never_outlives_the_session():
    config = PomodoroConfig()
    clipped = interval_at(0, config, session_remaining_seconds=1200)
    assert clipped.kind is IntervalKind.WORK and clipped.remaining_seconds == 1200
    assert pomodoro_split(1200, config) == (1200, 0)


def test_a_break_releases_the_allow_list_and_says_so(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    controller = FakeController()
    notifier = RecordingNotifier()
    runner = machine(db, clock, notifier, controller)

    start(runner)
    work = runner.tick(away())
    assert work.pomodoro is not None and work.pomodoro.kind is IntervalKind.WORK
    assert controller.close_requests == [10]

    controller.close_requests.clear()
    clock.advance(1500)  # 16:25, the first break
    brk = runner.tick(away())
    assert brk.pomodoro is not None and brk.pomodoro.kind is IntervalKind.BREAK
    assert brk.holding is False
    assert controller.close_requests == []
    assert notifier.messages[-1][0] == tr("study.pomodoro_break_title")

    clock.advance(300)  # 16:30, the break is over: it waits for him
    waiting = runner.tick(away())
    assert waiting.phase is SessionPhase.WAITING
    assert waiting.pomodoro is None
    assert waiting.holding is False
    assert controller.close_requests == []
    assert notifier.messages[-1][0] == tr("study.break_over_title")
    assert "STUDY_SESSION_WAITING" in audit_kinds(db)

    assert runner.resume_break() is True  # he presses كمل
    controller.alive_pids.add(10)
    clock.advance(1)
    again = runner.tick(away())
    assert again.phase is SessionPhase.ACTIVE
    assert again.pomodoro.kind is IntervalKind.WORK
    assert again.pomodoro.remaining_seconds >= 1499  # work starts full
    assert again.holding is True
    assert controller.close_requests == [10]


def test_a_break_does_not_pause_for_being_away(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(1500)
    runner.tick(away())  # on a break
    clock.advance(240)
    tick = runner.tick(away())
    assert tick.pause_started is False
    assert tick.active is not None and tick.active.paused is False
    assert "STUDY_SESSION_PAUSED" not in audit_kinds(db)


def test_a_pause_inside_work_freezes_the_interval(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(300)  # 16:05, five minutes into the first work interval
    runner.tick(present())
    clock.advance(130)
    runner.tick(away())
    clock.advance(600)
    held = runner.tick(away())
    assert held.active is not None and held.active.paused is True
    assert held.pomodoro is not None
    assert held.pomodoro.kind is IntervalKind.WORK
    # 430s of work had run when the pause was noticed; it stays exactly there.
    assert held.pomodoro.remaining_seconds == 1500 - 430


def test_the_screen_shows_the_split_and_the_interval(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock)
    start(runner)
    clock.advance(600)  # 16:10, ten minutes into the first work interval
    runner.tick(present())

    from app.service import _session_payload

    active = runner.current()
    assert active is not None
    payload = _session_payload(active, runner.interval(active),
                               runner.pomodoro_config())
    snapshot_like = SimpleNamespace(
        study_sessions=[item.to_dict() for item in db.list_study_sessions()],
        study_activity={}, study_active=payload, study_next=None,
    )
    view = sessions_view(snapshot_like, clock.local_now())
    assert tr("study.interval_work", duration="15m") in view.banner
    assert "50m" in view.banner and "10m" in view.banner  # work + break, inside
    assert payload["pomodoro_plan"] == {"work_seconds": 3000, "break_seconds": 600}


# -------------------------------------------------------------- validation
def test_a_split_must_be_sensible():
    assert split_problems(25, 5) == []
    assert split_problems(40, 10) == []
    assert split_problems(45, 15) == []
    assert split_problems(10, 30)[0] == ("break", "study.pomodoro.break_over_half")
    assert split_problems(4, 2)[0] == ("work", "study.pomodoro.work_min")
    assert split_problems(30, 0)[0] == ("break", "study.pomodoro.break_min")
    assert split_problems(30, 5, shortest_session_seconds=1200)[0] == (
        "work", "study.pomodoro.work_over_session")
    assert split_problems(30, 5, shortest_session_seconds=3600) == []


# ------------------------------------------------- the "still studying?" ask
def test_the_runner_asks_before_it_takes_the_time_away(db):
    """Ten minutes of quiet earns a question, not an instant pause."""
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock, away_seconds=600)
    asked: list[int] = []
    runner.quiet_asker = lambda active, quiet: asked.append(quiet)

    start(runner)
    clock.advance(60)
    runner.tick(present())
    clock.advance(610)
    asked_tick = runner.tick(away())
    assert asked == [600]
    assert asked_tick.pause_started is False
    assert asked_tick.active is not None and asked_tick.active.paused is False

    # No answer: the next full quiet stretch pauses, and he is not asked twice
    # for the same stretch.
    clock.advance(610)
    paused = runner.tick(away())
    assert paused.pause_started is True
    assert asked == [600]
    assert "STUDY_SESSION_PAUSED" in audit_kinds(db)


def test_coming_back_earns_a_fresh_question(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock, away_seconds=600)
    asked: list[int] = []
    runner.quiet_asker = lambda active, quiet: asked.append(quiet)

    start(runner)
    clock.advance(60)
    runner.tick(present())
    clock.advance(610)
    runner.tick(away())
    assert len(asked) == 1

    clock.advance(30)
    runner.tick(present())          # he is back
    clock.advance(610)
    runner.tick(away())
    assert len(asked) == 2


def test_answering_yes_gives_the_sitting_its_time_back(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock, away_seconds=600)
    start(runner)
    clock.advance(60)
    runner.tick(present())
    clock.advance(610)
    runner.tick(away())
    assert runner.quiet_answered(keep_going=True) is True
    held = runner.tick(away())
    assert held.pause_started is False


def test_answering_no_pauses_where_it_stands(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner = machine(db, clock, away_seconds=600)
    start(runner)
    clock.advance(60)
    runner.tick(present())
    assert runner.quiet_answered(keep_going=False) is True
    held = runner.tick(away())
    assert held.active is not None and held.active.paused is True
    assert "STUDY_SESSION_PAUSED" in audit_kinds(db)
