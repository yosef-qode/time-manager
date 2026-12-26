"""Strict close vs Overlay, and what Away and a break do to the allow-list."""

from datetime import datetime

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.closer import ProcessCloser
from app.core.study.models import StudyMode, StudySession
from app.core.study.policy import AllowlistPolicy
from app.core.study.runner import SessionPhase, StudySessionMachine
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot
from app.database.db import Database
from app.testing.fakes import FakeProcessController


class FakeController:
    """Records what was asked to close; nothing is ever killed in a test."""

    def __init__(self) -> None:
        self.requests: list[int] = []
        self.dead: set[int] = set()

    def alive(self, pid: int) -> bool:
        # Everything the snapshot showed is running until it is closed.
        return pid not in self.dead

    def name_of(self, pid: int) -> str:
        return ""

    def request_close(self, pid: int) -> bool:
        self.requests.append(pid)
        return True

    def force_close(self, pid: int) -> bool:
        self.requests.append(pid)
        self.dead.add(pid)
        return True


def snapshot(*processes, foreground=None, idle_seconds=0.0) -> SystemSnapshot:
    infos = tuple(ProcessInfo(pid=pid, exe=exe) for pid, exe in processes)
    return SystemSnapshot(
        processes=infos, foreground_pid=foreground, idle_seconds=idle_seconds,
    )


def session(**overrides) -> StudySession:
    values = dict(
        date="2026-12-21", start_time="16:00", duration_seconds=3600,
        subject="منطق", name="logic", pdf_path="logic.pdf",
        allowed_apps=("timemanagertray.exe",), counted_apps=("timemanagertray.exe",),
        # The sessions in this file are about applications, not websites: open
        # internet is the setting that leaves the browser alone.
        website_policy="open",
    )
    values.update(overrides)
    return StudySession(**values)


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "t.db").connect()
    yield d
    d.close()


def machine(db, clock, **kwargs):
    # The shipped away rule is ten minutes; these tests exercise the mechanics
    # with a two-minute one, so they pin it rather than inherit a default.
    kwargs.setdefault("away_pause_seconds", 120)
    controller = kwargs.pop("controller", None) or FakeController()
    return StudySessionMachine(
        db, clock,
        policy=AllowlistPolicy(self_pid=999,
                               always_allowed=("TimeManagerTray.exe", "TimeManager.exe")),
        closer=ProcessCloser(controller, graceful_timeout=6.0),
        **kwargs,
    ), controller


def start(runner, snap):
    """The sitting's time has come: he presses Start, as he now must."""
    runner.tick(snap)
    assert runner.start_session() is True
    return runner.tick(snap)


# ------------------------------------------------------------- the two modes
def test_strict_close_is_the_default_for_a_stored_profile(db):
    """Absent setting = Strict close, including for a profile from before it."""
    db.add_study_session(session())
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)))
    assert runner.mode() is StudyMode.STRICT_CLOSE
    tick = start(runner, snapshot((10, "discord.exe"), foreground=10))
    assert tick.block is None                 # nothing covered...
    assert 10 in controller.requests          # ...the app was asked to close


def test_overlay_covers_instead_of_closing(db):
    db.set_setting("study_mode", "overlay")
    db.add_study_session(session())
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)))
    tick = start(runner, snapshot((10, "discord.exe"), foreground=10))
    assert tick.block is not None and tick.block.pid == 10
    assert controller.requests == []


def test_the_mode_change_takes_effect_on_the_next_tick(db):
    db.add_study_session(session())
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)))
    start(runner, snapshot((10, "discord.exe"), foreground=10))
    db.set_setting("study_mode", "overlay")
    tick = runner.tick(snapshot((10, "discord.exe"), foreground=10))
    assert tick.block is not None


def test_strict_close_closes_a_game_that_was_open_before_the_sitting(db):
    """No exception for games, and no exception for "it was already open"."""
    db.add_study_session(session())
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)))
    controller.dead = set()
    tick = start(runner, snapshot((20, "LeagueClient.exe"), foreground=20))
    assert 20 in controller.requests
    assert tick.block is None


def test_system_processes_and_time_manager_are_never_closed(db):
    db.add_study_session(session())
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)))
    start(runner, snapshot((4, "System"), (999, "TimeManagerTray.exe"), (10, "discord.exe"),
                           foreground=10))
    assert 4 not in controller.requests
    assert 999 not in controller.requests
    assert 10 in controller.requests


# -------------------------------------------------------------------- Away
def test_away_freezes_the_clock_and_keeps_the_rule(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner, controller = machine(db, clock)
    start(runner, snapshot((10, "discord.exe"), foreground=10))
    clock.advance(130)
    paused = runner.tick(snapshot((10, "discord.exe"), foreground=10, idle_seconds=900))
    assert paused.phase is SessionPhase.PAUSED
    # Frozen: the remaining time does not move while he is away.
    clock.advance(300)
    still = runner.tick(snapshot((10, "discord.exe"), foreground=10, idle_seconds=900))
    assert still.active.remaining_seconds == paused.active.remaining_seconds
    # ...and the allow-list still holds: strict close kept asking.
    assert controller.requests.count(10) >= 2


def test_coming_back_resumes_the_sitting(db):
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner, _ = machine(db, clock)
    start(runner, snapshot((10, "discord.exe"), foreground=10))
    clock.advance(130)
    runner.tick(snapshot((10, "discord.exe"), foreground=10, idle_seconds=900))
    clock.advance(5)
    back = runner.tick(snapshot((10, "timemanagertray.exe"), foreground=10))
    assert back.phase is SessionPhase.ACTIVE
    assert back.resumed is True


# ------------------------------------------------------------------ breaks
def test_a_break_releases_the_rule_and_says_so(db):
    db.set_setting("study_pomodoro_enabled", True)
    db.set_setting("study_pomodoro_work_seconds", 60)
    db.set_setting("study_pomodoro_break_seconds", 60)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner, controller = machine(db, clock)
    start(runner, snapshot((10, "discord.exe"), foreground=10))
    clock.advance(61)  # the work interval ends, the break begins
    on_break = runner.tick(snapshot((10, "discord.exe"), foreground=10))
    assert on_break.pomodoro is not None and on_break.pomodoro.is_work is False
    assert on_break.block is None
    assert controller.requests.count(10) == 1  # only the first tick asked


def test_the_wait_after_a_break_holds_until_he_presses_continue(db):
    db.set_setting("study_pomodoro_enabled", True)
    db.set_setting("study_pomodoro_work_seconds", 60)
    db.set_setting("study_pomodoro_break_seconds", 60)
    db.add_study_session(session())
    clock = FakeClock(datetime(2026, 12, 21, 16, 0))
    runner, controller = machine(db, clock)
    start(runner, snapshot((10, "discord.exe"), foreground=10))
    clock.advance(61)
    runner.tick(snapshot((10, "discord.exe"), foreground=10))
    clock.advance(61)  # the break is over: the sitting waits, nothing is closed
    waiting = runner.tick(snapshot((10, "discord.exe"), foreground=10))
    assert waiting.phase is SessionPhase.WAITING
    assert waiting.block is None
    # Continue re-arms the allow-list at once.
    assert runner.resume_break() is True
    resumed = runner.tick(snapshot((10, "discord.exe"), foreground=10))
    assert resumed.phase is SessionPhase.ACTIVE
    assert 10 in controller.requests


# ------------------------------------------------------- the three website settings
def test_block_all_closes_the_browser_when_the_extension_is_missing(db):
    """Block all needs the extension; without it the browser is closed.

    The browser is on the application allow-list here, which is the case that
    matters: he is allowed to use Chrome for the sitting, and with nothing able
    to enforce the site setting the browser has to close.
    """
    db.add_study_session(session(website_policy="block_all",
                                 allowed_apps=("timemanagertray.exe", "chrome.exe"),
                                 counted_apps=("timemanagertray.exe", "chrome.exe")))
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)),
                                 web_connected=lambda: False)
    start(runner, snapshot((10, "chrome.exe"), foreground=10))
    assert 10 in controller.requests


def test_only_the_allowed_websites_also_closes_the_browser_without_the_extension(db):
    db.add_study_session(session(website_policy="allowlist",
                                 allowed_domains=("khanacademy.org",),
                                 allowed_apps=("timemanagertray.exe", "chrome.exe"),
                                 counted_apps=("timemanagertray.exe", "chrome.exe")))
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)),
                                 web_connected=lambda: False)
    start(runner, snapshot((10, "chrome.exe"), foreground=10))
    assert 10 in controller.requests


def test_open_internet_leaves_the_browser_alone_without_the_extension(db):
    """Open internet adds no study restriction of its own, connected or not."""
    db.add_study_session(session(website_policy="open",
                                 allowed_apps=("timemanagertray.exe", "chrome.exe"),
                                 counted_apps=("timemanagertray.exe", "chrome.exe")))
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)),
                                 web_connected=lambda: False)
    start(runner, snapshot((10, "chrome.exe"), foreground=10))
    assert 10 not in controller.requests


def test_a_connected_extension_leaves_the_browser_to_do_its_job(db):
    db.add_study_session(session(website_policy="block_all",
                                 allowed_apps=("timemanagertray.exe", "chrome.exe"),
                                 counted_apps=("timemanagertray.exe", "chrome.exe")))
    runner, controller = machine(db, FakeClock(datetime(2026, 12, 21, 16, 0)),
                                 web_connected=lambda: True)
    start(runner, snapshot((10, "chrome.exe"), foreground=10))
    assert 10 not in controller.requests


def test_a_new_sitting_blocks_all_websites_by_default(db):
    from app.core.study.models import DEFAULT_WEBSITE_POLICY

    assert DEFAULT_WEBSITE_POLICY == "block_all"
    plain = StudySession(date="2026-12-21", start_time="16:00", duration_seconds=3600,
                         subject="منطق", name="A", pdf_path="logic.pdf")
    assert plain.website_policy == "block_all"


def test_the_policy_travels_to_the_browser_by_name(db):
    from app.ipc import protocol

    payload = protocol.study_state(active=True, website_policy="open")
    assert '"website_policy": "open"' in payload
    payload = protocol.study_state(active=True, website_policy="allowlist")
    assert '"website_policy": "allowlist"' in payload
    # An older extension only knows the two-state field; it still gets an
    # honest answer rather than a guess.
    assert '"website_mode": "allowlist"' in payload
