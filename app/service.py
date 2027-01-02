"""AgentService: the one object that owns a running agent.

Everything that used to be wired by hand in `app/cli/monitor.py` (database,
tracker, engine, resolver, closer, executor, IPC server, monitor loop) lives
here, so the CLI (`--monitor`), the GUI (`--gui`) and the tests all start the
*same* thing with the same settings.

Responsibilities:
* own the profile: single-instance lock, DB open + crash recovery, IPC token,
* build and start the monitor loop and the browser link,
* expose a thread-safe `snapshot()` for the status surface (CLI JSON and GUI),
* offer the user-facing operations: pause/resume, backup, token rotation,
  rule CRUD (delegating to the DB and re-pushing rule updates to browsers),
* shut down cleanly (flush tracker, seal sessions, close sockets, release lock).

Nothing in here touches Qt: the GUI is a thin adapter over this class.
"""

from __future__ import annotations

import logging
import threading
import zipfile
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

from app import __version__
from app.config.lockfile import InstanceLock
from app.config.settings import (
    AppSettings,
    get_or_create_token,
    load_settings,
    profile_dir,
    regenerate_token,
    save_settings,
)
from app.core.clock import Clock, SystemClock
from app.core.detection.loader import host_from_settings
from app.core.enforcement.adapters import EnforcementExecutor, Notifier, RecordingNotifier
from app.core.enforcement.closer import ProcessCloser, SystemProcessController
from app.core.enforcement.game_guard import GameSessionGuard
from app.core.enforcement.policy import KillPolicy
from app.core.monitoring.activity import ActivityPolicy, ActivityResolver
from app.core.monitoring.monitor import MonitorLoop
from app.core.pause import PauseController
from app.core.rules.engine import RuleEngine
from app.core.study.questions import QuestionImport
from app.core.rules.matcher import normalize_executable
from app.core.rules.models import Rule
from app.core.study.idle_prompt import IDLE_PROMPT_SECONDS
from app.core.study.importer import ImportResult, import_study_plan
from app.core.study.library import LibraryError, StudyLibrary
from app.core.study.models import (
    RECURRENCE_WEEKLY,
    StudyMode,
    normalize_website_policy,
    StudySchedule,
    StudySession,
)
from app.core.study.policy import AllowlistPolicy
from app.core.study.pomodoro import (
    PomodoroConfig,
    interval_at,
    pomodoro_split,
    split_problems,
)
from app.core.study.runner import (
    ActiveSession,
    StudySessionMachine,
    active_session,
    day_chain,
    next_session,
    session_key,
)
from app.core.study.sounds import (
    ENABLED_KEY as STUDY_SOUND_ENABLED_KEY,
    SETTING_KEY as STUDY_SOUND_KEY,
    SoundLibrary,
    builtin_sound_path,
)
from app.core.security import BypassWatch, LifecycleAudit, UsageFloor, floor_path_for
from app.core.timeutils import local_day_str
from app.core.tracking.tracker import Tracker
from app.core.types import Mode, RuleState
from app.database.db import (
    Database,
    DatabaseError,
    StudyOverlap,
    StudySessionDuplicate,
)
from app.ipc.bridge import AgentBridge
from app.ipc.server import IpcServer, port_in_use, websockets_available
from app.windows.watchdog import WatchdogResult, WatchdogScheduler

log = logging.getLogger(__name__)

#: The setting that records which question bank is stored: the digest of the
#: shipped file it came from, or _QUESTIONS_BANK_OWN when he imported his own.
_QUESTIONS_BANK_SETTING = "study_questions_bank"
_QUESTIONS_BANK_OWN = "own"

#: How far ahead a weekly schedule is materialised into dated sittings. Eight
#: weeks: long enough that a holiday never leaves the plan empty, short enough
#: that editing a rule does not rewrite a year of rows.
STUDY_HORIZON_DAYS = 56
#: The sittings he has already been told went by without him: written once, so
#: the notice never repeats on a later launch.
PASSED_ANNOUNCED = "study.passed_announced"


@dataclass
class RuleStatus:
    """Everything the UI needs about one rule, computed from the live data."""

    rule: Rule
    used_seconds: int
    session_seconds: int
    state: RuleState
    remaining_today: int | None
    remaining_session: int | None
    #: Left in the rolling seven-day window; None when the rule has no weekly
    #: limit at all.
    remaining_week: int | None = None
    browsers_blocked: bool = False

    @property
    def name(self) -> str:
        return self.rule.name

    @property
    def used_ratio(self) -> float:
        limit = self.rule.daily_limit_seconds
        if not limit:
            return 0.0
        return min(1.0, self.used_seconds / limit)


@dataclass
class Snapshot:
    """Immutable view of the agent for the status surface."""

    agent_version: str = __version__
    day: str = ""
    running: bool = False
    read_only: bool = False
    paused: bool = False
    pause_remaining_seconds: int = 0
    pause_until: str = ""
    pause_exempt_rules: tuple[str, ...] = ()
    rules: list[RuleStatus] = field(default_factory=list)
    browsers_connected: int = 0
    browser_domains: list[str] = field(default_factory=list)
    ipc_running: bool = False
    ipc_port: int | None = None
    ipc_clients: list[dict] = field(default_factory=list)
    ipc_messages_in: int = 0
    ipc_messages_out: int = 0
    ipc_rate_limited: int = 0
    ipc_last_error: str = ""
    ipc_note: str = ""
    ticks: int = 0
    tick_errors: int = 0
    last_tick_error: str = ""
    closes: int = 0
    thread_running: bool = False
    last_sleep_gap: float = 0.0
    detectors: list[dict] = field(default_factory=list)
    detector_summary: dict = field(default_factory=dict)
    detector_rejected: list[dict] = field(default_factory=list)
    db_path: str = ""
    profile_dir: str = ""
    degraded: str = ""  # e.g. "foreground detection unavailable (non-Windows)"
    security: dict = field(default_factory=dict)  # Phase 7 anti-bypass status
    #: Per-rule seconds from stored history, for the tiles and the reports
    #: screen. Empty = nothing recorded, which is not the same as zero.
    usage_yesterday: dict[int, int] = field(default_factory=dict)
    usage_week: dict[int, int] = field(default_factory=dict)
    #: Per-day totals across all rules for the rolling week (day -> seconds).
    #: A day with no record is absent, not zero.
    usage_days: dict[str, int] = field(default_factory=dict)
    #: Enforcement actions per rule over the same week.
    enforcement_week: dict[int, int] = field(default_factory=dict)
    #: domain -> data URL of the page icon the browser reported ("" when the
    #: browser had none). The UI decides how to draw it.
    web_icons: dict[str, str] = field(default_factory=dict)
    #: Dated study sittings, in clock order, plus the one running now and the
    #: next one. Empty lists mean "nothing scheduled", which the screen says
    #: instead of drawing an empty table.
    study_sessions: list[dict] = field(default_factory=list)
    study_active: dict | None = None
    #: True when the study section was read successfully. A poll that
    #: failed says nothing about whether a sitting is running, and the
    #: reader must not be closed on the strength of a failed read.
    study_known: bool = True
    study_next: dict | None = None
    study_count: int = 0
    #: True when sittings run as a queue. The sessions screen needs it to know
    #: that a sitting whose clock time has passed is still ahead, not finished.
    study_sequential: bool = False
    #: Yesterday's unstarted sittings are still his to do (the catch-up
    #: setting). Off by default.
    study_catch_up: bool = False
    #: Per-sitting place in today's queue, keyed by the sitting's id: when it
    #: really starts and ends, and whether its time is spent. Empty when the
    #: queue is off, which is why the screen falls back to clock times.
    study_sequence: dict[str, dict] = field(default_factory=dict)
    #: The app a running session is covering right now, if any.
    study_block: dict | None = None
    #: Per-sitting focus totals, keyed "date|start|subject|name". Absent means
    #: the sitting has no recorded estimate yet, which is not the same as zero.
    study_activity: dict[str, dict] = field(default_factory=dict)
    #: The sittings he skipped today, by key. A skipped sitting keeps its place
    #: in the plan and is drawn as skipped instead of waiting for him.
    study_skipped: set[str] = field(default_factory=set)
    #: The sittings he has pressed Start on, by key. A sitting past its clock
    #: time that is not in here never ran: it is waiting, not finished.
    study_started: set[str] = field(default_factory=set)

    def to_dict(self) -> dict:
        """JSON-safe projection for `--status-json` and the GUI."""
        return {
            "agent_version": self.agent_version,
            "day": self.day,
            "running": self.running,
            "read_only": self.read_only,
            "paused": self.paused,
            "pause_remaining_seconds": self.pause_remaining_seconds,
            "pause_until": self.pause_until,
            "pause_exempt_rules": list(self.pause_exempt_rules),
            "browsers": {
                "connected": self.browsers_connected,
                "domains": list(self.browser_domains),
                "clients": list(self.ipc_clients),
            },
            "ipc": {
                "running": self.ipc_running,
                "port": self.ipc_port,
                "messages_in": self.ipc_messages_in,
                "messages_out": self.ipc_messages_out,
                "rate_limited": self.ipc_rate_limited,
                "last_error": self.ipc_last_error,
                "note": self.ipc_note,
            },
            "monitor": {
                "ticks": self.ticks,
                "errors": self.tick_errors,
                "last_error": self.last_tick_error,
                "closes": self.closes,
                "last_sleep_gap_seconds": round(self.last_sleep_gap, 1),
                "thread": self.thread_running,
                "degraded": self.degraded,
            },
            "detectors": {
                "enabled": self.detector_summary.get("enabled", True),
                "count": self.detector_summary.get("count", 0),
                "quarantined": self.detector_summary.get("quarantined", 0),
                "timeout_ms": self.detector_summary.get("timeout_ms", 0),
                "items": list(self.detectors),
                "rejected": list(self.detector_rejected),
            },
            "rules": [
                {
                    "id": r.rule.id,
                    "name": r.rule.name,
                    "type": r.rule.type.value,
                    "target": r.rule.target,
                    "mode": r.rule.mode.value,
                    "action": r.rule.action.value,
                    "enabled": r.rule.enabled,
                    "schedule": r.rule.schedule.to_json() if r.rule.schedule else None,
                    "used_seconds": r.used_seconds,
                    "session_seconds": r.session_seconds,
                    "daily_limit_seconds": r.rule.daily_limit_seconds,
                    "session_limit_seconds": r.rule.session_limit_seconds,
                    "remaining_today_seconds": r.remaining_today,
                    "remaining_session_seconds": r.remaining_session,
                    "state": r.state.value,
                    "used_ratio": round(r.used_ratio, 4),
                }
                for r in self.rules
            ],
            "study": {
                "count": self.study_count,
                "sessions": list(self.study_sessions),
                "active": dict(self.study_active) if self.study_active else None,
                "next": dict(self.study_next) if self.study_next else None,
                "block": dict(self.study_block) if self.study_block else None,
                "activity": {key: dict(value) for key, value in self.study_activity.items()},
                "sequential": bool(self.study_sequential),
                "sequence": {key: dict(value)
                             for key, value in self.study_sequence.items()},
            },
            "storage": {"db_path": self.db_path, "profile_dir": self.profile_dir},
            "security": dict(self.security),
        }


class AgentAlreadyRunning(RuntimeError):
    def __init__(self, pid: int | None, version: str = "") -> None:
        # The version matters: after an update the copy that answers is the one
        # he is looking at, and if it is older than this build that is exactly
        # what he needs told rather than a bare pid.
        if pid and version:
            text = (f"Time Manager {version} is still running (pid {pid}), and this "
                    f"copy is newer. Quit it from the tray, then start this one.")
        elif pid:
            text = (f"Another Time Manager instance is already running (pid {pid}). "
                    f"Quit it from the tray, then start this one.")
        else:
            text = "Another Time Manager instance is already running."
        super().__init__(text)
        self.pid = pid
        self.version = version


def _edit_problem_key(message: str) -> str:
    """The i18n key for a model refusal, so the dialog can speak Arabic."""
    text = str(message)
    if text.startswith("Start time"):
        return "study.problem.bad_time"
    if text.startswith("Session duration"):
        return "study.problem.bad_duration"
    if text.startswith("Session name"):
        return "study.problem.bad_name"
    if text.startswith("Studying apps"):
        return "study.problem.counted_not_allowed"
    if text.startswith("Subject"):
        return "study.problem.bad_subject"
    if text.startswith("The session file"):
        return "study.problem.bad_pdf"
    return "study.problem.invalid"


def _work_remaining(item: ActiveSession, config) -> int:
    """Study seconds left in a sitting, with its breaks taken out."""
    from app.core.study.pomodoro import work_remaining_seconds

    if config is None or not getattr(config, "enabled", False):
        return max(0, int(item.remaining_seconds))
    return work_remaining_seconds(
        int(item.elapsed_seconds), config, int(item.remaining_seconds)
    )


def _session_payload(
    item: ActiveSession | None,
    interval=None,
    config=None,
) -> dict | None:
    """One sitting as the status surface shows it (None when there is none)."""
    if item is None:
        return None
    payload = item.session.to_dict()
    payload.update({
        # A sitting he has not started has no start: the time it shows is the
        # one it will have if he presses now, and the screen says so.
        "started_at": None if item.ready else item.started.isoformat(),
        "ends_at": item.ends.isoformat(),
        "elapsed_seconds": item.elapsed_seconds,
        "remaining_seconds": item.remaining_seconds,
        "paused": item.paused,
        "paused_manual": item.paused_manual,
        "paused_seconds": item.paused_seconds,
        #: Study seconds still ahead of him, breaks excluded: the number the
        #: reader counts down. Equal to `remaining_seconds` with Pomodoro off.
        "work_remaining_seconds": _work_remaining(item, config),
        "waiting": item.waiting,
        "waited_seconds": item.waited_seconds,
        "ready": item.ready,
    })
    if interval is not None:
        payload["pomodoro"] = interval.to_dict()
    if config is not None and config.enabled:
        work, rest = pomodoro_split(item.session.duration_seconds, config)
        payload["pomodoro_plan"] = {
            "work_seconds": work,
            "break_seconds": rest,
        }
    return payload


def build_notifier() -> Notifier:
    """Default notifier for head-less runs (the GUI injects a tray one)."""
    return RecordingNotifier()


class AgentService:
    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        clock: Clock | None = None,
        settings: AppSettings | None = None,
        notifier: Notifier | None = None,
        source=None,
        controller=None,
        concurrency_guard: bool = True,
        bind_ipc: bool = True,
        read_only_note: str = "",
        agent_version: str = __version__,
        watchdog: "WatchdogScheduler | None" = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.clock = clock or SystemClock()
        # resolved_db_path is a property: attribute access, no parentheses
        # (calling it would try to call the returned Path object).
        self.db_path = Path(db_path) if db_path else self.settings.resolved_db_path
        self.agent_version = agent_version
        self._lock = InstanceLock(self.db_path.with_suffix(".lock"))
        self._guard = concurrency_guard
        self._bind_ipc = bind_ipc
        #: Why this instance is read-only (e.g. another agent is live).
        self.read_only_note = read_only_note

        self.db: Database | None = None
        self.tracker: Tracker | None = None
        #: What had focus all day, for the day screen (not a rule).
        self.day_log = None
        self.engine: RuleEngine | None = None
        self.monitor: MonitorLoop | None = None
        self.bridge: AgentBridge | None = None
        self.ipc: IpcServer | None = None
        self.pause_ctl: PauseController | None = None
        self.executor: EnforcementExecutor | None = None
        self.detectors = None  # DetectorHost, built on start()
        self.detector_report = None  # PluginReport from the last start()
        self.closer: ProcessCloser | None = None
        self.study: StudySessionMachine | None = None
        self.token: str = ""
        self.last_error: str = ""
        self.degraded: str = ""
        # Phase 7: security & anti-bypass hardening.
        self.lifecycle: LifecycleAudit | None = None
        self.floor: UsageFloor | None = None
        self.bypass: BypassWatch | None = None
        self.watchdog = watchdog or WatchdogScheduler()
        self._unclean_stop: dict | None = None
        self._clock_regressed_seconds: float | None = None
        self._startup_repaired = False
        self._watchdog_status: dict = {}
        self._ready = False
        self._notifier = notifier
        # The date the passed-sittings sweep last ran on: the tick calls the
        # sweep every second and it must cost a comparison, not a table read.
        self._passed_checked_on = ""
        self._source = source
        self._controller = controller
        self.started_mono: float | None = None
        self._snapshot_lock = threading.RLock()

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> bool:
        """Open the profile, start monitoring and the browser link.

        Returns True when the agent is running. Raises AgentAlreadyRunning when
        another live instance owns the profile. Never raises for a *missing*
        optional capability (e.g. no websockets), that is reported in
        `degraded`/`last_error` instead.
        """
        if self._ready:
            return True
        if self._guard and not self._lock.acquire():
            raise AgentAlreadyRunning(self._lock.held_by_other(),
                                      self._lock.holder_version())

        try:
            self.settings.validate()
            # Before anything opens the profile: a profile that ended up
            # outside the data folder (an old launcher, a stored path, a copy
            # next to an exe) is picked up rather than silently replaced by an
            # empty one. A copy, never a move, and only when there is nothing
            # there yet.
            if not self.read_only_note:
                try:
                    from app.config.adopt import adopt_stray_profile

                    adopted = adopt_stray_profile(Path(self.db_path))
                    if adopted is not None:
                        log.info("Picked up the profile from %s.", adopted)
                except Exception:  # noqa: BLE001 - adoption must not block a start
                    log.warning("Could not look for an older profile.", exc_info=True)
            self.db = Database(self.db_path).connect()
            recovered = self.db.recover_open_sessions()
            if recovered:
                log.warning("Crash recovery: sealed %s unfinished session row(s).", recovered)

            # Phase 7: security hardening. Read-only status views
            # (--status-json against a live agent) must never touch the audit
            # trail: no START/STOP rows, no tamper findings of their own.
            if self.read_only_note:
                self.floor = UsageFloor(floor_path_for(self.db_path), self.clock)
                self.floor.load()
            else:
                # Lifecycle audit: did the previous run die silently?
                # Detect BEFORE writing our own START row, then claim the run.
                self.lifecycle = LifecycleAudit(self.db, self.clock)
                finding = self.lifecycle.detect_unclean_stop()
                self.lifecycle.record_start(self.agent_version)
                if finding is not None:
                    self.lifecycle.report_unclean_stop(finding, self.agent_version)
                    self._unclean_stop = {
                        "last_start_at": finding.last_start_at,
                        "local": finding.started_local.isoformat(),
                    }

                # Usage floors live OUTSIDE the database on purpose: deleting
                # or rolling back the DB cannot erase them.
                self.floor = UsageFloor(
                    floor_path_for(self.db_path), self.clock, db=self.db
                )
                self.floor.load()
                regressed = self.floor.check_clock_regression()
                if regressed:
                    self._clock_regressed_seconds = round(regressed, 1)
                    detail = (
                        f"wall clock is {regressed:.0f}s before the last time the "
                        "agent was seen; daily limits may have been revived manually"
                    )
                    self.db.log_audit("CLOCK_REGRESSED", "critical", detail)
                    self.db.log_clock(f"startup: {detail}")
                    log.warning("Clock regression at startup: %s", detail)

            self.token = get_or_create_token()
            self.pause_ctl = PauseController(self.db, self.clock)
            self.tracker = Tracker(self.db, self.clock)
            # The day log is not a rule: it measures the whole day, and it is
            # what the day screen reads.
            try:
                from app.core.tracking.daylog import DayLog

                self.day_log = DayLog(self.db, self.clock)
                # Fold what is older than the detail window into per-day
                # totals, and let the horizon roll at a year. Runs once per
                # launch, is idempotent, and is what makes a year view possible
                # without keeping a year of window titles.
                self.db.compact_activity(30, 400)
            except Exception:  # noqa: BLE001 - a day log is not worth a failed start
                log.warning("Could not start the day log.", exc_info=True)
                self.day_log = None

            source = self._source or self._build_source()
            controller = self._controller or SystemProcessController()
            self.closer = ProcessCloser(
                controller,
                graceful_timeout=float(
                    self.db.get_setting("graceful_close_timeout_seconds", 6) or 6
                ),
            )
            self.bridge = AgentBridge(
                self.db, self.clock, self.token,
                tracker=self.tracker, agent_version=self.agent_version,
            )
            protected = frozenset(
                str(e).lower() for e in (self.db.get_setting("protected_processes", []) or [])
            )
            notifier = self._notifier or build_notifier()
            self.executor = EnforcementExecutor(
                self.db, self.closer, self.clock,
                policy=KillPolicy(extra_protected=protected),
                notifier=notifier,
                browser_sink=self.bridge.browser_sink,
            )
            self.executor.pause_provider = self.pause_ctl.suppresses  # type: ignore[attr-defined]

            # Game detectors (Phase 6): built-ins wired to the local signals,
            # plus any drop-in plugins. A broken plugin is reported, never fatal.
            self.detectors, self.detector_report = host_from_settings(
                self.db, profile_dir_getter=profile_dir
            )
            if self.detector_report.rejected:
                log.warning("Detector plugin(s) rejected: %s", self.detector_report.rejected)
                self.degraded = self.degraded or (
                    f"{len(self.detector_report.rejected)} detector plugin(s) rejected"
                )
            guard = GameSessionGuard(
                self.detectors.registry, enabled=bool(self.detectors.enabled)
            )
            resolver = ActivityResolver(
                guard=guard,
                policy=ActivityPolicy(
                    enforce_foreground_only=bool(
                        self.db.get_setting("enforce_foreground_only", True)
                    ),
                    background_grace_seconds=int(
                        self.db.get_setting("background_grace_seconds", 5) or 5
                    ),
                    idle_grace_seconds=int(self.db.get_setting("idle_grace_seconds", 0) or 0),
                    website_grace_seconds=int(
                        self.db.get_setting("website_grace_seconds", 3) or 3
                    ),
                    website_stale_seconds=int(
                        self.db.get_setting("website_stale_seconds", 15) or 15
                    ),
                    require_browser_foreground=bool(
                        self.db.get_setting("require_browser_foreground", True)
                    ),
                ),
            )
            self.engine = RuleEngine(self.db, self.tracker, self.clock, floor=self.floor)
            self.monitor = MonitorLoop(
                self.db, self.engine, self.tracker, resolver, self.executor, source,
                self.clock, closer=self.closer, guard=guard,
                interval=float(self.db.get_setting("monitoring_interval", 1.0) or 1.0),
            )
            # Dated study sessions. Their own closer keeps study closes out of
            # the rule enforcement log, whose rule_id is a foreign key.
            self.study = StudySessionMachine(
                self.db, self.clock,
                policy=AllowlistPolicy(
                    extra_protected=protected,
                    always_allowed=("TimeManagerTray.exe", "TimeManager.exe"),
                ),
                closer=ProcessCloser(
                    controller,
                    graceful_timeout=float(
                        self.db.get_setting("graceful_close_timeout_seconds", 6) or 6
                    ),
                ),
                notifier=notifier,
                web_connected=lambda: bool(
                    getattr(self.bridge.browsers, "connected_count", lambda: 0)()
                ),
            )
            # The runner asks "still studying?" through this hook when a long
            # quiet stretch earns it. The window sets it; with nobody to ask
            # (the CLI, a test), the runner pauses as it always did.
            self.study.quiet_asker = self._quiet_asker
            self.monitor.set_study_machine(self.study)
            # The browser learns the sitting's website list from the same tick
            # that drives everything else; it asks for a plain dict.
            self.bridge.set_study_provider(self.study_state)
            self.monitor.set_web_state_provider(self.bridge.web_state)
            self.monitor.set_tick_hook(lambda report: self.bridge.on_tick(report.outcomes))
            if self.day_log is not None:
                from app.windows.api import foreground_title

                self.monitor.set_day_log(
                    self.day_log,
                    active_domain_provider=lambda: (
                        self.bridge.browsers.active_domain(self.clock.mono())
                        if self.bridge else ""
                    ),
                    title_provider=foreground_title,
                )
            self.monitor.set_pause_provider(self.pause_ctl)
            # Keep every weekly rule's horizon full. Cheap and idempotent: it
            # only creates the dates that are missing.
            try:
                self.sync_study_schedules()
            except Exception:  # noqa: BLE001 - a broken schedule must not stop the agent
                log.warning("Could not refresh the study schedules.", exc_info=True)

            # Phase 7: runtime bypass observation (silent extension, etc.).
            silence_seconds = float(
                self.db.get_setting("extension_silence_seconds", 60) or 60
            )
            self.bypass = BypassWatch(self.db, self.clock, notifier,
                                      silence_seconds=silence_seconds)
            self.monitor.set_bypass_watch(
                self.bypass,
                browsers_connected_provider=lambda: (
                    self.bridge.browsers.summary()["connected"] if self.bridge else 0
                ),
            )

            # Port source of truth: the settings-table override (the UI's
            # Settings dialog writes it): EXCEPT an explicit ipc_port=0 in
            # AppSettings, which means "OS, choose a free port" and exists so
            # the demo and the tests never fight a live agent for 17846
            # (field-observed on the first Windows machine that ran pytest
            # while its own agent was running). Not an `or` chain: 0 is
            # falsy and would silently fall through to the DB value.
            requested = int(self.settings.ipc_port)
            self.ipc = IpcServer(
                self.bridge,
                port=requested if requested == 0
                else int(self.db.get_setting("ipc_port", requested) or requested),
                agent_version=self.agent_version,
                rate_limit_count=int(self.db.get_setting("ipc_rate_limit_count", 30) or 30),
                rate_limit_window=float(self.db.get_setting("ipc_rate_limit_window", 10.0) or 10.0),
                theme_provider=lambda: getattr(self.settings, "theme", ""),
            )
            if not self._bind_ipc:
                # Read-only view (see --status-json): the port belongs to the
                # live agent, so neither claim it nor report a fake failure.
                self.ipc.disabled_note = self.read_only_note or "read-only view"
            elif not self.ipc.start():
                # Not silent any more: a taken port after an update means an
                # older copy is still running, and that is worth saying with
                # the version in it rather than a bare OSError.
                holder = self._lock.holder_version()
                if holder:
                    self.last_error = (
                        f"port {self.settings.ipc_port} is held by Time Manager "
                        f"{holder}, which is still running; the update applies "
                        f"once it closes ({self.ipc.last_error})")
                else:
                    self.last_error = (
                        f"browser link unavailable: port {self.settings.ipc_port} "
                        f"is in use ({self.ipc.last_error})")
                log.error("%s", self.last_error)

            if not self.read_only_note:
                # Phase 7: STRICT hardening: a STRICT rule must not silently
                # lose its autostart entry, and (opt-in) a watchdog task can
                # revive a killed agent. Both are transparent and audited.
                notifier = self._notifier or build_notifier()
                self._startup_repaired = self._repair_startup_if_strict(notifier)
                self._ensure_watchdog()

            self.started_mono = self.clock.mono()
            self._ready = True
            return True
        except Exception:
            # Never leave a half-built agent holding the profile lock.
            self._teardown()
            raise

    def start_background(self) -> bool:
        """Start everything including the monitor thread."""
        started = self.start()
        if started and self.monitor is not None:
            self.monitor.start()
        return started

    def stop(self, *, backup: bool = True) -> None:
        if self.monitor is not None:
            self.monitor.stop()
        # Phase 7: a deliberate stop is recorded, so the NEXT start can tell a
        # clean shutdown from a kill/crash. Never called by read-only views.
        if self.lifecycle is not None and self.db is not None:
            try:
                self.lifecycle.record_stop("clean shutdown")
            except Exception:  # noqa: BLE001 - bookkeeping must not break stop()
                log.warning("Could not record the lifecycle STOP row.", exc_info=True)
        if self.floor is not None:
            try:
                self.floor.flush()
            except Exception:  # noqa: BLE001
                log.warning("Could not flush the usage floor.", exc_info=True)
        self._teardown(backup=backup)

    def _teardown(self, *, backup: bool = False) -> None:
        self._ready = False
        with self._snapshot_lock:
            if self.ipc is not None:
                try:
                    self.ipc.stop()
                except Exception:  # noqa: BLE001
                    log.debug("IPC stop failed.", exc_info=True)
                self.ipc = None
            if getattr(self, "day_log", None) is not None:
                try:
                    self.day_log.close()
                except Exception:  # noqa: BLE001
                    log.warning("Could not flush the day log.", exc_info=True)
                self.day_log = None
            if self.tracker is not None:
                try:
                    self.tracker.close_all()  # flush + seal open sessions
                except Exception:  # noqa: BLE001
                    log.exception("Failed to flush the tracker during shutdown.")
                self.tracker = None
            if self.db is not None:
                if backup:
                    try:
                        target = self.db.backup(profile_dir() / "backups")
                        if target:
                            log.info("Backup written to %s", target)
                    except Exception:  # noqa: BLE001
                        log.warning("Backup failed.", exc_info=True)
                try:
                    self.db.close()
                except Exception:  # noqa: BLE001
                    log.debug("DB close failed.", exc_info=True)
                self.db = None
            self.monitor = None
            self.bridge = None
            self.engine = None
            self.closer = None
            self.pause_ctl = None
            self.study = None
        self._lock.release()

    @property
    def running(self) -> bool:
        """The agent is up (database open, monitor + link built).

        Whether the worker *thread* is currently looping is separate, a CLI
        snapshot intentionally runs without it (`monitor["thread"]` in JSON).
        """
        return self._ready

    def _build_source(self):
        from app.windows.api import is_windows
        from app.windows.win_monitor import build_monitor_source

        if not is_windows():
            self.degraded = (
                "foreground detection unavailable on this OS "
                "(monitor runs, but app/website activity cannot be attributed)"
            )
        return build_monitor_source()

    # ------------------------------------------------------------ user actions
    def set_study_probe(self, probe) -> None:
        """The Qt reader's focus signals, once the GUI owns them."""
        if self.study is not None:
            self.study.set_probe(probe)

    def set_notifier(self, notifier: Notifier) -> None:
        """Swap the notifier (the GUI hands over the tray one at startup)."""
        self._notifier = notifier
        if self.executor is not None:
            self.executor.notifier = notifier
        if self.bypass is not None:
            self.bypass.notifier = notifier

    # ------------------------------------------------- Phase 7: anti-bypass
    def _repair_startup_if_strict(self, notifier: Notifier) -> bool:
        """Re-register autostart when STRICT rules are armed but the Run key
        is gone (deleted, or never set). Transparent: audited + notified.

        Returns True when a repair happened this start.
        """
        try:
            from app.windows import startup
            from app.windows.api import is_windows

            if not is_windows():
                return False
            strict_armed = any(
                r.enabled and r.mode == Mode.STRICT for r in self.db.list_rules()
            )
            if not strict_armed or startup.is_enabled():
                return False
            if not startup.enable():
                log.warning("Startup repair failed: could not write the Run key.")
                return False
            assert self.db is not None
            self.db.log_audit(
                "STARTUP_REPAIRED", "warning",
                "autostart entry restored because STRICT rules are active",
            )
            notifier.notify(
                "Time Manager",
                "Windows startup was re-enabled because STRICT rules are active. "
                "Switch those rules to Normal mode to unlock the setting.",
                urgent=True,
            )
            log.info("Startup entry repaired for armed STRICT rules.")
            return True
        except Exception:  # noqa: BLE001 - hardening must never break startup
            log.warning("Startup repair check failed.", exc_info=True)
            return False

    def _ensure_watchdog(self) -> None:
        """Match the Task Scheduler watchdog to the `strict_watchdog` setting."""
        assert self.db is not None
        if not self.settings.strict_watchdog:
            self._watchdog_status = self.watchdog.status() if self.watchdog.available \
                else {"available": False, "installed": None, "task_name": "", "command": ""}
            return
        result = self.watchdog.install()
        self._watchdog_status = self.watchdog.status() if self.watchdog.available \
            else {"available": False, "installed": None, "task_name": "", "command": ""}
        if result.ok and result.action == "INSTALLED":
            self.db.log_audit("WATCHDOG_INSTALLED", "info", result.detail)
        elif not result.ok and result.action != "UNAVAILABLE":
            log.warning("Watchdog install failed: %s", result.detail)
            self.degraded = self.degraded or f"watchdog unavailable: {result.detail}"
        elif result.action == "UNAVAILABLE":
            self.degraded = self.degraded or (
                "strict_watchdog is enabled but needs Windows Task Scheduler"
            )

    def set_watchdog_enabled(self, enabled: bool) -> WatchdogResult:
        """User-facing toggle (Settings): persist + install/remove + audit."""
        self.settings.strict_watchdog = bool(enabled)
        try:
            save_settings(self.settings)
        except ValueError:
            log.warning("Could not persist settings after watchdog toggle.")
        result = self.watchdog.ensure(bool(enabled))
        if self.db is not None:
            try:
                if result.ok and result.action == "INSTALLED":
                    self.db.log_audit("WATCHDOG_INSTALLED", "info", result.detail)
                elif result.ok and result.action == "REMOVED":
                    self.db.log_audit("WATCHDOG_REMOVED", "info", result.detail)
                elif not result.ok and result.action not in ("UNAVAILABLE", "NOT_PRESENT"):
                    self.db.log_audit(
                        "WATCHDOG_INSTALLED" if enabled else "WATCHDOG_REMOVED",
                        "warning", f"failed: {result.detail}",
                    )
            except Exception:  # noqa: BLE001
                log.warning("Could not audit the watchdog change.", exc_info=True)
        self._watchdog_status = self.watchdog.status() if self.watchdog.available \
            else {"available": False, "installed": None, "task_name": "", "command": ""}
        return result

    def security_audit(self, limit: int = 50) -> list[dict]:
        """Most recent security/lifecycle events (newest first)."""
        if self.db is None:
            return []
        return [dict(row) for row in self.db.list_audit(limit)]

    def pause(self, minutes: int) -> None:
        assert self.pause_ctl is not None
        self.pause_ctl.pause(minutes)

    def resume(self) -> None:
        assert self.pause_ctl is not None
        self.pause_ctl.resume()

    # ------------------------------------------------------------ study wipe
    def study_plan_counts(self, today: str | None = None) -> dict[str, int]:
        """Numbers for the confirmation: plans, sittings ahead, sittings behind."""
        assert self.db is not None
        return self.db.study_plan_counts(today)

    def wipe_study_data(self) -> tuple[Path | None, dict[str, int]]:
        """Back up, then delete every plan and sitting. Returns (backup, counts).

        The backup comes first and its path goes back to the caller, because it
        is the only way back: nothing else in the app can restore a plan. What
        is deleted is the study plan itself; the library books, the page each
        book was left on, usage history, rules and settings are untouched.
        """
        assert self.db is not None
        backup = None
        try:
            backup = self.backup()
        except Exception:  # noqa: BLE001 - a failed backup must stop the wipe
            log.warning("Backup before wiping study data failed.", exc_info=True)
            raise
        removed = self.db.delete_all_study_data()
        # The browser bridge holds the website rules it last pushed and the
        # study state it computed; recompute now so nothing keeps showing a
        # plan that no longer exists.
        if self.bridge is not None:
            try:
                self.bridge.on_tick(None)
            except Exception:  # noqa: BLE001 - a wipe must not fail on a push
                log.warning("Rule push after wiping study data failed.", exc_info=True)
        return backup, removed

    def backup(self) -> Path | None:
        """Snapshot the database, then the study documents beside it.

        The database alone is not a backup of a study plan: its rows point at
        PDFs in the library, and a restore that brings the rows back without the
        documents leaves every sitting unopenable. The snapshot is one zip
        holding the database copy and the library, so the two can never be
        restored a version apart.
        """
        assert self.db is not None
        target = self.db.backup(profile_dir() / "backups")
        if target is None:
            return None
        self._archive_study_documents(target)
        return target

    def _archive_study_documents(self, db_copy: Path) -> Path | None:
        """Write `timemanager-<stamp>-study.zip` next to the database copy."""
        library = self.study_library()
        files = library.files()
        if not files:
            return None
        stamp = db_copy.stem.replace("timemanager-", "")
        archive = db_copy.with_name(f"timemanager-{stamp}-study.zip")
        try:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.write(db_copy, db_copy.name)
                for path in files:
                    bundle.write(path, f"study/{path.name}")
        except OSError:
            log.warning("Could not write the study backup archive.", exc_info=True)
            return None
        # Keep the same number of snapshots as the database keeps.
        archives = sorted(archive.parent.glob("timemanager-*-study.zip"))
        for old in archives[:-7]:
            try:
                old.unlink()
            except OSError:
                pass
        return archive

    def uptime_seconds(self) -> float | None:
        """How long this machine has been up, or None when it cannot be read.

        The statistics screen offers each figure as a share of it, so it has to
        answer "unknown" rather than a zero that would divide by nothing.
        """
        try:
            import time

            import psutil

            return max(0.0, time.time() - float(psutil.boot_time()))
        except Exception:  # noqa: BLE001 - a missing answer is the answer
            return None

    def ipc_listening_port(self) -> int | None:
        """The port the browser link is actually on right now, or None."""
        if self.ipc is None:
            return None
        return getattr(self.ipc, "bound_port", None)

    def repair_browser_link(self) -> tuple[bool, str, int]:
        """Bring the browser link up from the UI. (ok, what happened, port).

        The realistic Windows failure is a port another copy of the app still
        holds - an older instance that did not exit, or the same build opened
        twice - and that one the app can fix on its own: the link moves to a
        free port and the extension is pointed at the new number. A build that
        is missing websockets cannot be repaired from here, so it comes back as
        "missing" and the panel says that instead of offering a dead button.
        """
        live = self.ipc_listening_port()
        if live:
            return True, "already", int(live)
        if self.ipc is None or self.bridge is None:
            return False, "not_running", 0
        available, _detail = websockets_available()
        if not available:
            return False, "missing", 0
        # First the port it was configured for: the extension is already
        # pointed there, so nothing has to be re-paired if it comes back.
        if self.ipc.start():
            self.last_error = ""
            return True, "same", int(self.ipc.bound_port or 0)
        port = self._pick_free_port()
        if not port:
            return False, "bind", 0
        ok, code = self.set_ipc_port(port)
        if not ok:
            return False, code or "bind", 0
        self.last_error = ""
        return True, "moved", port

    @staticmethod
    def _pick_free_port() -> int:
        """A port the OS says is free right now, or 0 if it cannot say."""
        import socket

        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                return int(probe.getsockname()[1])
        except OSError:
            return 0

    def set_ipc_port(self, port: int) -> tuple[bool, str]:
        """Listen on `port` now, not at the next start.

        The Settings dialog used to write the number and leave the running
        server where it was, so the extension was pointed at a port nothing
        listened on until the app restarted: the extension says "still
        connecting" and the app looks fine. The new server is started before
        the old one is stopped, so a port that cannot be bound leaves the
        working link alone and the caller can say why.
        """
        # The reason comes back as a code, not a raw exception: the dialog turns
        # it into one plain sentence, and the technical text goes in a tooltip.
        try:
            port = int(port)
        except (TypeError, ValueError):
            return False, "range"
        if not 1024 <= port <= 65535:
            return False, "range"
        if self.db is None:
            return False, "not_running"
        if self.ipc is None or self.bridge is None:
            self.db.set_setting("ipc_port", port)
            return False, "link_down"
        note = getattr(self.ipc, "disabled_note", "")
        if note:
            self.db.set_setting("ipc_port", port)
            return False, "link_down"
        current = getattr(self.ipc, "bound_port", None)
        if current == port:
            self.db.set_setting("ipc_port", port)
            return True, ""
        candidate = IpcServer(
            self.bridge,
            port=port,
            agent_version=self.agent_version,
            rate_limit_count=self.ipc.rate_limit_count,
            rate_limit_window=self.ipc.rate_limit_window,
            theme_provider=lambda: getattr(self.settings, "theme", ""),
        )
        if not candidate.start():
            reason = candidate.last_error or ""
            candidate.stop()
            # By code, not by message: Windows says "Only one usage of each
            # socket address..." where POSIX says "address already in use".
            code = "busy" if port_in_use(candidate.last_bind_error) else "bind"
            self._ipc_last_reason = reason
            return False, code
        previous, self.ipc = self.ipc, candidate
        previous.stop()
        self.db.set_setting("ipc_port", port)
        try:
            self.db.log_audit("IPC_PORT_CHANGED", "info", f"{current} -> {port}")
        except Exception:  # noqa: BLE001 - the audit must not undo the move
            log.debug("Could not audit the port change.", exc_info=True)
        return True, ""

    def regenerate_token(self) -> str:
        """Rotate the pairing token and restart the browser link with it.

        The restart is reported, not assumed: if the new server cannot bind
        (the old one still holding the port, a firewall change), the caller
        keeps the new token and the Agent link panel shows why browsers cannot
        connect, instead of a link that looks alive and answers nobody.
        """
        self.token = regenerate_token()
        if self.ipc is not None and self.bridge is not None:
            self.ipc.stop()
            self.bridge.token = self.token
            self.ipc = IpcServer(
                self.bridge,
                port=self.ipc.port,
                agent_version=self.agent_version,
                rate_limit_count=self.ipc.rate_limit_count,
                rate_limit_window=self.ipc.rate_limit_window,
                theme_provider=lambda: getattr(self.settings, "theme", ""),
            )
            if not self.ipc.start():
                log.error(
                    "Browser link did not restart after the token change: %s",
                    self.ipc.last_error or "unknown error",
                )
        return self.token

    # -------------------------------------------------------------- rule CRUD
    def list_rules(self) -> list[Rule]:
        assert self.db is not None
        return self.db.list_rules()

    def save_rule(self, rule: Rule) -> int:
        """Create or update a rule, then push the new state to browsers."""
        assert self.db is not None
        if rule.id is None:
            rule_id = self.db.add_rule(rule)
        else:
            self.db.update_rule(rule)
            rule_id = rule.id
        self._push_rules()
        return rule_id

    def delete_rule(self, rule_id: int) -> None:
        assert self.db is not None
        self.db.delete_rule(rule_id)
        self.bridge.browsers.forget_all() if self.bridge else None  # noqa: B018
        self._push_rules()

    # ------------------------------------------------ dated study sessions
    def study_sessions(self) -> list[StudySession]:
        """Every dated sitting, in clock order (empty means none imported)."""
        if self.db is None:
            return []
        return self.db.list_study_sessions()

    def import_study_plan(self, text: str) -> ImportResult:
        """Read an instinct-study-plan/1 document; writes nothing if any entry fails."""
        if self.db is None:
            raise RuntimeError("The agent is not running.")
        return import_study_plan(self.db, text)

    def save_study_session(self, session: StudySession) -> int:
        """Create or update one sitting; returns its id."""
        if self.db is None:
            raise RuntimeError("The agent is not running.")
        if session.id is None:
            return self.db.add_study_session(session)
        self.db.update_study_session(session)
        return session.id

    # ---------------------------------------------------- study pause + cycle
    def study_away_pause_seconds(self) -> int:
        """How long nobody at the machine pauses a session. 0 turns it off."""
        if self.db is None:
            return 0
        return max(0, int(self.db.get_setting(
            "study_away_pause_seconds", IDLE_PROMPT_SECONDS) or 0))

    def set_study_away_pause_seconds(self, seconds: int) -> None:
        if self.db is not None:
            self.db.set_setting("study_away_pause_seconds", max(0, int(seconds)))

    def announce_passed_sittings(self) -> list[str]:
        """Tell him once about sittings whose day ended before he started them.

        A sitting he never pressed, on a date that has gone, is closed as
        passed: it is not waiting for him any more. He hears about it once -
        one notification naming it, or one carrying the count when several went
        by while the app was closed - and never again, because the keys are
        written down in the same call that notifies. A sitting he skipped is his
        own decision and is not announced; neither is one with recorded time.

        Cheap to call on every tick: it looks at the date and returns at once
        when it has already checked that day.
        """
        if self.db is None:
            return []
        today = self.clock.local_now().astimezone().date().isoformat()
        if self._passed_checked_on == today:
            return []
        self._passed_checked_on = today
        # While catch-up is on, yesterday is still his to do: a sitting that
        # can still be caught up is not "passed", so it is not announced. It
        # becomes passed, and announced, on the first sweep after it is out of
        # reach - which is the day after tomorrow.
        catch_up = self.study_catch_up_yesterday()
        reachable = (
            self.clock.local_now().astimezone().date() - timedelta(days=1)
        ).isoformat() if catch_up else ""
        try:
            announced = set(self.db.get_setting(PASSED_ANNOUNCED, []) or [])
            pauses = self.db.list_study_states()
            activity = self.db.list_study_activity()
            fresh: list[tuple[str, StudySession]] = []
            for session in self.db.list_study_sessions():
                if session.date >= today or not session.enabled:
                    continue
                if reachable and session.date >= reachable:
                    # Still reachable through catch-up: not passed yet.
                    continue
                key = session_key(session)
                if key in announced:
                    continue
                state = pauses.get(key)
                if state is not None and (state.started_at or state.skipped_at):
                    continue
                if activity.get(key):
                    # Recorded time is proof it ran, whatever the row's state.
                    continue
                fresh.append((key, session))
        except Exception:  # noqa: BLE001 - a broken plan must not break the tick
            log.debug("Could not read the sittings that passed.", exc_info=True)
            return []
        if not fresh:
            return []
        keys = [key for key, _ in fresh]
        self.db.set_setting(PASSED_ANNOUNCED, sorted(announced | set(keys)))
        self._notify_passed([session for _, session in fresh])
        return keys

    def _notify_passed(self, passed: list[StudySession]) -> None:
        from app.i18n import tr

        notifier = self._notifier
        if notifier is None:
            return
        if len(passed) == 1:
            body = tr("study.passed_body_one", name=passed[0].name)
        else:
            body = tr("study.passed_body_many", count=len(passed))
        try:
            notifier.notify(tr("study.passed_title"), body, urgent=False)
        except Exception:  # noqa: BLE001 - a failed toast must not stop the app
            log.warning("Could not deliver the passed-sittings notice.", exc_info=True)

    def study_catch_up_yesterday(self) -> bool:
        """Whether yesterday's unstarted sittings are still his to do today.

        Off by default: a day that ends puts its sittings behind him, as it
        always has. On, yesterday is still reachable - one day, never further -
        and a sitting he never pressed can be started with the same press and
        its full length.
        """
        if self.db is None:
            return False
        return bool(self.db.get_setting("study_catch_up_yesterday", False))

    def set_study_catch_up_yesterday(self, enabled: bool) -> None:
        if self.db is not None:
            self.db.set_setting("study_catch_up_yesterday", bool(enabled))

    def study_sessions_in_sequence(self) -> bool:
        """Whether sittings run as a queue instead of against clock windows."""
        if self.db is None:
            return False
        return bool(self.db.get_setting("study_sessions_in_sequence", False))

    def set_study_sessions_in_sequence(self, enabled: bool) -> None:
        """Turn the queue on or off. Off is the fixed windows, unchanged."""
        if self.db is not None:
            self.db.set_setting("study_sessions_in_sequence", bool(enabled))

    def study_mode(self) -> StudyMode:
        """Strict close or Overlay. Absent setting reads as Strict close."""
        if self.db is None:
            return StudyMode.STRICT_CLOSE
        return StudyMode.parse(self.db.get_setting("study_mode", StudyMode.STRICT_CLOSE.value))

    def set_study_mode(self, mode: StudyMode | str) -> None:
        if self.db is not None:
            self.db.set_setting("study_mode", StudyMode.parse(mode).value)

    def study_library(self) -> StudyLibrary:
        """The private folder the study PDFs live in (inside the profile)."""
        return StudyLibrary(Path(profile_dir()) / "study")

    # ---------------------------------------------------- study questions
    def import_study_questions(
        self, text: str, *, mark_own: bool = True,
    ) -> "QuestionImport":
        """Read a questions file and store it; answers already given stay put.

        `mark_own` is what keeps a file he picked from being replaced by the
        next build's bank; the build seeding itself passes False.
        """
        from app.core.study.questions import parse_questions

        parsed = parse_questions(text)
        if self.db is None:
            return parsed
        by_subject: dict[str, list[dict]] = {}
        for question in parsed.questions:
            by_subject.setdefault(question.subject, []).append({
                "page_from": question.page_from,
                "page_to": question.page_to,
                "text": question.text,
                "answer": question.answer,
            })
        for subject, rows in by_subject.items():
            self.db.replace_study_questions(subject, rows)
        if parsed.count and mark_own:
            # His own file: the shipped bank must not replace it later.
            self.db.set_setting(_QUESTIONS_BANK_SETTING, _QUESTIONS_BANK_OWN)
        return parsed

    def import_study_questions_file(self, path: str) -> "QuestionImport":
        """The same, from a file he picked."""
        text = Path(path).read_text(encoding="utf-8")
        return self.import_study_questions(text)

    def ensure_study_questions(self) -> int:
        """Keep the stored bank in step with the one this build ships.

        The shipped file is the source. A profile seeded by an older build
        picks up a newer bank on the next start, and an answer stays with its
        question, because a question whose text and range did not change keeps
        its row. A bank he imported himself wins: that import marks the bank as
        his own, and this never overwrites it.
        """
        if self.db is None:
            return 0
        from app.core.study.library import digest_of
        from app.resources import study_questions_path

        path = study_questions_path()
        if not path.exists():
            return 0
        try:
            marker = str(self.db.get_setting(_QUESTIONS_BANK_SETTING, "") or "")
        except Exception:  # noqa: BLE001 - a settings row is not worth a crash
            marker = ""
        if marker == _QUESTIONS_BANK_OWN:
            return 0
        try:
            digest = digest_of(path)
        except Exception:  # noqa: BLE001
            log.warning("Could not read the shipped question bank.", exc_info=True)
            return 0
        if marker == digest:
            return 0
        try:
            parsed = self.import_study_questions(
                path.read_text(encoding="utf-8"), mark_own=False,
            )
        except Exception:  # noqa: BLE001
            log.warning("Could not seed the study questions.", exc_info=True)
            return 0
        if parsed.count:
            self.db.set_setting(_QUESTIONS_BANK_SETTING, digest)
        return parsed.count

    def study_question_plan(self, session) -> tuple[list, int]:
        """(the questions this sitting asks, how many matched it at all).

        A sitting asks a short set drawn from everything that matches: the
        bank is much larger than one sitting's pages, and asking all of it
        would turn a self-test into a wall. The second number is what the
        window shows beside it, so "8 of 27" is visible rather than implied.
        """
        questions = self.study_questions_for(session, _all=True)
        total = len(questions)
        from app.core.study.questions import select_for_sitting
        from app.core.study.runner import session_key

        answered = set()
        if self.db is not None:
            try:
                answered = self.db.answered_question_ids(
                    str(getattr(session, "subject", "") or "")
                )
            except Exception:  # noqa: BLE001 - rotation is a nicety, not a need
                answered = set()
        return (
            select_for_sitting(questions, key=session_key(session), answered=answered),
            total,
        )

    def study_questions_for(self, session, *, _all: bool = False) -> list:
        """The questions one sitting should ask, by subject and page range."""
        from app.core.study.questions import (
            Question, page_range_from_text, questions_for_range,
        )

        if self.db is None:
            return []
        stored = [
            Question(
                subject=str(row["subject"]),
                text=str(row["text"]),
                page_from=None if row["page_from"] is None else int(row["page_from"]),
                page_to=None if row["page_to"] is None else int(row["page_to"]),
                answer=str(row["answer"] or ""),
                id=int(row["id"]),
            )
            for row in self.db.study_questions()
        ]
        span = page_range_from_text(getattr(session, "name", "") or "")
        low, high = span if span else (None, None)
        matched = questions_for_range(
            stored, getattr(session, "subject", ""), low, high,
        )
        if _all:
            return matched
        from app.core.study.questions import select_for_sitting
        from app.core.study.runner import session_key

        answered = set()
        try:
            answered = self.db.answered_question_ids(
                str(getattr(session, "subject", "") or "")
            )
        except Exception:  # noqa: BLE001
            answered = set()
        return select_for_sitting(
            matched, key=session_key(session), answered=answered,
        )

    def study_books(self) -> list[tuple[str, str]]:
        """(subject, the file's name) for every subject that has a book.

        Subjects with sittings but no book come back with an empty name, so
        the settings list can offer a choice where there is nothing yet
        instead of staying silent about a subject he already studies.
        """
        if self.db is None:
            return []
        found: dict[str, str] = {}
        for info in self.db.study_file_list():
            path = str(info.get("resolved_path") or "")
            label = str(info.get("label") or "") or Path(path).name
            found[str(info["subject"])] = label
        for subject in self.db.study_subjects():
            found.setdefault(subject, "")
        return sorted(found.items())

    def set_study_file(self, subject: str, path: str, label: str = "") -> str:
        """Copy a chosen PDF into the library and remember it for the subject.

        Returns the path the reader should open (the library copy). Raises
        LibraryError with a readable sentence when the file cannot be used, so
        the caller can say why instead of opening nothing.
        """
        if self.db is None:
            raise RuntimeError("The agent is not running.")
        library = self.study_library()
        copy = library.import_pdf(path)
        previous = self.db.get_study_file(subject)
        self.db.set_study_file(
            subject, str(copy.path), label,
            library_path=str(copy.path),
            source_path=str(copy.source),
            digest=copy.digest,
        )
        if previous and str(previous) != str(copy.path):
            # The page he stopped at belongs to the document, not to the path.
            self.db.move_study_progress(str(previous), str(copy.path))
        self._sync_schedules_for_subject(subject, str(copy.path))
        return str(copy.path)

    def adopt_study_file(self, subject: str) -> str | None:
        """Make sure a subject's stored file is a library copy; returns its path.

        Older profiles hold the path the user picked. The first time such a
        path is needed it is copied in, and the stored path plus the page
        progress move to the copy. A file that is gone stays as it is: the
        reader reports it, and nothing is deleted behind his back.
        """
        if self.db is None:
            return None
        info = self.db.study_file_info(subject)
        if not info:
            return None
        if info.get("library_path"):
            return str(info["resolved_path"])
        path = str(info.get("resolved_path") or "")
        if not path or not Path(path).is_file():
            return path or None
        try:
            copy = self.study_library().import_pdf(path)
        except LibraryError:
            return path
        self.db.set_study_file(
            subject, str(copy.path), str(info.get("label") or ""),
            library_path=str(copy.path), source_path=str(copy.source),
            digest=copy.digest,
        )
        self.db.move_study_progress(path, str(copy.path))
        self._sync_schedules_for_subject(subject, str(copy.path))
        return str(copy.path)

    # ------------------------------------------------------ study schedules
    def save_study_schedule(self, schedule: StudySchedule) -> tuple[int, int, list[str]]:
        """Create or update a schedule and refresh the sittings it generates.

        Returns (schedule_id, sittings_created, notes). Nothing already started
        is touched: the rule changing today cannot unsit yesterday.
        """
        if self.db is None:
            raise RuntimeError("The agent is not running.")
        if schedule.id is None:
            schedule.id = self.db.add_study_schedule(schedule)
        else:
            self.db.update_study_schedule(schedule)
        created, notes = self.sync_study_schedule(schedule)
        return schedule.id, created, notes

    # ------------------------------------------------- the "still studying?" ask
    #: Set by the window: called with (active, quiet_seconds) from the monitor
    #: thread, so an implementation must hand off to the UI thread itself.
    on_quiet_prompt = None

    def _quiet_asker(self, active, quiet_seconds: int) -> None:
        hook = self.on_quiet_prompt
        if hook is None:
            return
        try:
            hook(active, quiet_seconds)
        except Exception:  # noqa: BLE001 - asking must never stop the tick
            log.exception("Could not ask whether he is still studying.")

    def quiet_answered(self, *, keep_going: bool) -> bool:
        """The answer to the question, from the window."""
        if self.study is None:
            return False
        return self.study.quiet_answered(keep_going=keep_going)

    def study_book_for(self, subject: str, chosen: str | None = None) -> tuple[str, tuple[str, ...]]:
        """The book a subject's sittings open, and what it may replace.

        The order is the schedule's own choice first, then the subject's copy in
        the library, then the placeholder the plan has always used (a document
        named after the subject). Resolution happens here, once per save or
        sync, and never on a tick: a path is a fact about the plan, not about
        the clock.

        The second value is every path the scheduler itself could have written
        before, so a sync can tell its own earlier answer from a sitting he
        pointed somewhere by hand.
        """
        assert self.db is not None
        library = self.db.get_study_file(subject) or ""
        fallback = f"{subject}.pdf"
        path = str(chosen or "").strip() or library or fallback
        return path, tuple(item for item in (library, fallback) if item)

    def sync_study_schedule(self, schedule: StudySchedule) -> tuple[int, list[str]]:
        assert self.db is not None and schedule.id is not None
        path, previous = self.study_book_for(schedule.subject, schedule.pdf_path)
        today = local_day_str(self.clock.local_now().astimezone())
        return self.db.sync_study_schedule(
            schedule, today=today, horizon_days=STUDY_HORIZON_DAYS, pdf_path=path,
            previous_paths=previous,
            excluded=self.db.study_excluded_dates(),
        )

    def _sync_schedules_for_subject(self, subject: str, pdf_path: str) -> None:
        """A subject's document changed: its generated sittings follow it."""
        if self.db is None:
            return
        today = local_day_str(self.clock.local_now().astimezone())
        for schedule in self.db.list_study_schedules(enabled_only=True):
            if schedule.subject != subject or schedule.id is None:
                continue
            path, previous = self.study_book_for(subject, schedule.pdf_path)
            self.db.sync_study_schedule(
                schedule, today=today, horizon_days=STUDY_HORIZON_DAYS, pdf_path=path,
                previous_paths=previous,
                excluded=self.db.study_excluded_dates(),
            )

    def sync_study_schedules(self) -> int:
        """Refresh every schedule's horizon; returns how many sittings it made."""
        if self.db is None:
            return 0
        created = 0
        for schedule in self.db.list_study_schedules(enabled_only=True):
            if schedule.id is None:
                continue
            made, _notes = self.sync_study_schedule(schedule)
            created += made
        return created

    def delete_study_schedule(self, schedule_id: int) -> int:
        if self.db is None:
            return 0
        return self.db.delete_study_schedule(schedule_id)

    def study_schedules(self) -> list[StudySchedule]:
        if self.db is None:
            return []
        return self.db.list_study_schedules()

    def pause_study_now(self) -> bool:
        """Pause the running sitting because he pressed the reader's button."""
        if self.study is None:
            return False
        return self.study.pause_manually()

    def resume_study_now(self) -> bool:
        """Resume a sitting he paused himself."""
        if self.study is None:
            return False
        return self.study.resume_manually()

    # ------------------------------------------------------------- categories
    def category_overrides(self) -> dict[str, str]:
        """What he corrected by hand, as `app:<exe>` / `site:<domain>` -> category."""
        if self.db is None:
            return {}
        try:
            return self.db.list_category_overrides()
        except Exception:  # noqa: BLE001 - a screen must still open
            log.warning("Could not read the category corrections.", exc_info=True)
            return {}

    def set_category_override(self, kind: str, name: str, category: str) -> bool:
        """Remember that this app or site is what he says it is."""
        from app.core.tracking.categories import CATEGORIES, category_key

        if self.db is None or category not in CATEGORIES:
            return False
        text = str(name or "").strip()
        if not text:
            return False
        try:
            self.db.set_category_override(category_key(kind, text), category)
        except Exception:  # noqa: BLE001 - a failed correction is not a crash
            log.warning("Could not store the category correction.", exc_info=True)
            return False
        return True

    def own_game_executables(self) -> frozenset[str]:
        """The games he registered himself, so they are categorised on install.

        His own rules are the only honest source for "this is a game": the
        published lists know Minecraft and little else of what he plays.
        """
        from app.core.rules.models import RuleType

        if self.db is None:
            return frozenset()
        try:
            rules = self.db.list_rules()
        except Exception:  # noqa: BLE001
            return frozenset()
        names: set[str] = set()
        for rule in rules:
            if getattr(rule, "type", None) != RuleType.GAME:
                continue
            for exe in rule.executables:
                if exe:
                    names.add(str(exe).strip().lower())
        return frozenset(names)

    def study_state(self) -> dict | None:
        """What the browser needs to know about the running sitting."""
        if self.study is None:
            return None
        active = self.study.current()
        if active is None:
            return {"active": False}
        interval = self.study.interval(active)
        on_break = interval is not None and not interval.is_work
        return {
            "active": True,
            "subject": active.session.subject,
            "allowed_domains": list(active.session.allowed_domains),
            "counted_domains": list(active.session.counted_domains),
            "on_break": on_break,
            "paused": active.paused,
            "paused_manual": active.paused_manual,
            # Named, never inferred from an empty list: the three-way setting
            # the sitting carries (block_all / allowlist / open).
            "website_policy": active.session.website_policy,
            "remaining_seconds": active.remaining_seconds,
        }

    def study_pomodoro(self) -> PomodoroConfig:
        if self.db is None:
            return PomodoroConfig()
        return PomodoroConfig.from_settings(self.db.get_setting)

    def set_study_pomodoro_enabled(self, enabled: bool) -> None:
        if self.db is not None:
            self.db.set_setting("study_pomodoro_enabled", bool(enabled))

    def shortest_study_session_seconds(self) -> int | None:
        """The shortest sitting in the plan: the window a work interval must fit."""
        if self.db is None:
            return None
        durations = [
            int(item.duration_seconds)
            for item in self.db.list_study_sessions(enabled_only=True)
        ]
        return min(durations) if durations else None

    def study_pomodoro_problems(self, work_minutes: int,
                                break_minutes: int) -> list[tuple[str, str]]:
        """(field, i18n key) for every reason a split cannot be saved."""
        return split_problems(
            work_minutes, break_minutes, self.shortest_study_session_seconds()
        )

    def set_study_pomodoro_split(self, work_minutes: int, break_minutes: int) -> None:
        """His own two numbers. Nonsense is refused, never quietly corrected."""
        problems = self.study_pomodoro_problems(work_minutes, break_minutes)
        if problems:
            raise ValueError(problems[0][1])
        if self.db is not None:
            self.db.set_setting("study_pomodoro_work_seconds", int(work_minutes) * 60)
            self.db.set_setting("study_pomodoro_break_seconds", int(break_minutes) * 60)

    # ------------------------------------------------------- study sound
    def study_sound_enabled(self) -> bool:
        """Whether a session plays a sound at all. On by default."""
        if self.db is None:
            return False
        return bool(self.db.get_setting(STUDY_SOUND_ENABLED_KEY, True))

    def set_study_sound_enabled(self, enabled: bool) -> None:
        """Turn the sound on or off. The choice sticks across sessions."""
        if self.db is not None:
            self.db.set_setting(STUDY_SOUND_ENABLED_KEY, bool(enabled))

    def study_sound_path(self) -> str:
        """The file a session should play: his choice, else the built-in rain.

        Empty means silence: either he turned it off, or the built-in file is
        missing from this build (which the packaged build must never do).
        """
        if self.db is None or not self.study_sound_enabled():
            return ""
        stored = str(self.db.get_setting(STUDY_SOUND_KEY, "") or "")
        if stored and Path(stored).is_file():
            return stored
        builtin = builtin_sound_path()
        return str(builtin) if builtin.is_file() else ""

    def study_sound_is_builtin(self) -> bool:
        """True while he has not picked a file of his own."""
        if self.db is None:
            return True
        stored = str(self.db.get_setting(STUDY_SOUND_KEY, "") or "")
        return not (stored and Path(stored).is_file())

    def import_study_sound(self, source: str) -> str:
        """Copy a sound he picked into the private library and use it."""
        if self.db is None:
            raise RuntimeError("The agent is not running.")
        library = SoundLibrary(Path(profile_dir()) / "sound-library")
        stored, _sha = library.import_sound(source)
        self.db.set_setting(STUDY_SOUND_KEY, str(stored))
        self.db.set_setting(STUDY_SOUND_ENABLED_KEY, True)
        return str(stored)

    def use_builtin_study_sound(self) -> None:
        """Drop his own file and go back to the bundled rain, sound on."""
        if self.db is not None:
            self.db.set_setting(STUDY_SOUND_KEY, "")
            self.db.set_setting(STUDY_SOUND_ENABLED_KEY, True)

    def clear_study_sound(self) -> None:
        """Silence, and it stays silent across sessions until he turns it on."""
        if self.db is not None:
            self.db.set_setting(STUDY_SOUND_ENABLED_KEY, False)

    def study_block(self) -> dict | None:
        """The app a running session is covering, or None."""
        if self.study is None:
            return None
        target = self.study.blocked()
        return target.to_dict() if target is not None else None

    def press_study(self) -> bool:
        """He pressed the ring's button: start the sitting, or continue.

        One control, and the sitting's own state says what the press means, so
        the page never has to guess which of three buttons to draw.
        """
        if self.study is None:
            return False
        return self.study.press()

    def resume_study_break(self) -> bool:
        """He pressed continue after a break. Work starts full, from where he was."""
        if self.study is None:
            return False
        return self.study.resume_break()

    def update_study_session(
        self,
        session_id: int,
        *,
        start_time: str | None = None,
        duration_minutes: int | None = None,
        name: str | None = None,
        allowed_apps: list[str] | tuple[str, ...] | None = None,
        allowed_domains: list[str] | tuple[str, ...] | None = None,
        website_policy: str | None = None,
    ) -> list[str]:
        """Edit one sitting in place; returns problem keys, empty when saved.

        The row keeps its id, so an edit never becomes a second sitting, and it
        keeps the plan fingerprint it was imported with, so the screen can say
        it no longer matches the plan. The subject and the date are not edited
        here: the subject names the file he reads, and the date is the plan's
        shape. Nothing is silently corrected — a refused value comes back as a
        key the dialog shows next to the field.
        """
        if self.db is None:
            return ["study.problem.missing"]
        session = next(
            (item for item in self.db.list_study_sessions() if item.id == session_id),
            None,
        )
        if session is None:
            return ["study.problem.missing"]

        changes: dict = {}
        if start_time is not None:
            changes["start_time"] = str(start_time)
        if duration_minutes is not None:
            changes["duration_seconds"] = int(duration_minutes) * 60
        if name is not None:
            changes["name"] = str(name)
        if allowed_apps is not None:
            allowed = tuple(allowed_apps)
            changes["allowed_apps"] = allowed
            # An app he removed cannot stay a "studying app": the model refuses
            # that pair, so the counted list is narrowed first, not after.
            keep = {normalize_executable(name) for name in allowed}
            changes["counted_apps"] = tuple(
                app for app in session.counted_apps
                if normalize_executable(app) in keep
            )
        if allowed_domains is not None:
            domains = tuple(allowed_domains)
            changes["allowed_domains"] = domains
            # Same rule as the applications: a counted site has to be allowed.
            changes["counted_domains"] = tuple(
                host for host in session.counted_domains if host in domains
            )
        if website_policy is not None:
            # The editor has the field, so the service takes it: a save that
            # silently dropped one of the dialog's own values is how editing
            # broke once already (a keyword the service did not accept).
            changes["website_policy"] = normalize_website_policy(website_policy)
        if not changes:
            return []

        try:
            updated = replace(session, **changes)
        except (TypeError, ValueError) as exc:
            return [_edit_problem_key(str(exc))]
        # An app he removed from the allow-list cannot stay a "studying app":
        # the model refuses that pair, and quietly dropping it is the honest
        # reading of his edit rather than refusing the whole change.
        updated = replace(
            updated,
            counted_apps=tuple(app for app in updated.counted_apps
                               if app in updated.allowed_apps),
        )
        try:
            # Overlap-checked: two sittings over the same minutes cannot both
            # hold the allow-list, so the editor refuses rather than letting the
            # runner pick one and leave the other invisible.
            self.db.update_study_session_checked(updated)
        except StudyOverlap:
            return ["study.edit_overlap"]
        except StudySessionDuplicate:
            return ["study.edit_duplicate"]
        except DatabaseError:
            return ["study.problem.missing"]
        # A moved sitting keeps its history: the focus totals and any pause or
        # wait it was carrying follow the row to its new key, so editing a time
        # never quietly wipes the record of the sitting he actually attended.
        old_key = session_key(session)
        new_key = session_key(updated)
        if old_key != new_key and self.db.move_study_history(old_key, new_key):
            self.db.log_audit(
                "STUDY_SESSION_MOVED", "info",
                f"{old_key} -> {new_key}: totals and frozen time followed the row",
            )
        return []

    def repeat_study_session(self, session_id: int, weekdays: list[int]) -> list[str]:
        """Make a weekly rule out of one sitting and fill the horizon.

        The sitting itself stays exactly as it is (it is history the moment it
        starts); the rule produces the following weeks, and the sitting it came
        from is adopted by the rule so editing the rule later updates it too.
        """
        if self.db is None:
            return ["study.problem.missing"]
        session = next(
            (item for item in self.db.list_study_sessions() if item.id == session_id),
            None,
        )
        if session is None:
            return ["study.problem.missing"]
        try:
            schedule = StudySchedule(
                subject=session.subject,
                name=session.name,
                start_time=session.start_time,
                duration_seconds=session.duration_seconds,
                recurrence=RECURRENCE_WEEKLY,
                weekdays=tuple(weekdays),
                start_date=session.date,
                allowed_apps=session.allowed_apps,
                counted_apps=session.counted_apps,
                allowed_domains=session.allowed_domains,
                counted_domains=session.counted_domains,
                enabled=session.enabled,
            )
        except ValueError:
            return ["study.repeat_weekdays"]
        _schedule_id, _created, notes = self.save_study_schedule(schedule)
        return ["study.repeat_clash"] if notes else []

    def delete_study_session(self, session_id: int) -> bool:
        if self.db is None:
            return False
        return self.db.delete_study_session(session_id)

    def skip_study_session(self, session_id: int) -> bool:
        """Skip one sitting in the queue: it will not run, the next one does."""
        if self.study is None:
            return False
        for session in self.study.sessions():
            if session.id == session_id:
                return self.study.skip(session_key(session))
        return False

    def set_rule_enabled(self, rule_id: int, enabled: bool) -> None:
        assert self.db is not None
        rule = self.db.get_rule(rule_id)
        if rule is None:
            return
        rule.enabled = enabled
        self.db.update_rule(rule)
        self._push_rules()

    def _push_rules(self) -> None:
        if self.bridge is not None:
            try:
                self.bridge.on_tick(None)  # recompute payloads + transitions
            except Exception:  # noqa: BLE001
                log.warning("Rule push after edit failed.", exc_info=True)

    # ------------------------------------------------------------------ status
    def snapshot(self) -> Snapshot:
        """Thread-safe view for the status surface. Never raises."""
        try:
            return self._snapshot()
        except Exception as exc:  # noqa: BLE001 - the UI must never crash
            log.exception("Snapshot failed.")
            return Snapshot(running=self.running, last_tick_error=repr(exc))

    def _snapshot(self) -> Snapshot:
        snap = Snapshot(
            agent_version=self.agent_version,
            day=local_day_str(self.clock.local_now()),
            running=self.running,
            read_only=bool(self.read_only_note),
            db_path=str(self.db_path),
            profile_dir=str(profile_dir()),
            degraded=self.degraded,
        )
        with self._snapshot_lock:
            if self.db is None:
                return snap
            rules = self.db.list_rules()
            day = snap.day
            # Stored history, read once per snapshot: yesterday's total and
            # the rolling seven days ending today (today included, because it
            # is the same `daily_usage` row the dashboard already shows). Read
            # before the rules loop so a weekly limit can report what is left.
            try:
                yesterday = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
                week_start = (date.fromisoformat(day) - timedelta(days=6)).isoformat()
                snap.usage_yesterday = self.db.usage_by_rule_on(yesterday)
                snap.usage_week = self.db.usage_by_rule_between(week_start, day)
                snap.usage_days = self.db.usage_days(week_start, day)
                snap.enforcement_week = self.db.enforcement_by_rule_between(
                    week_start, day
                )
            except Exception:  # noqa: BLE001 - history must never break status
                log.debug("Could not read usage history.", exc_info=True)
            for rule in rules:
                assert rule.id is not None
                used = (
                    self.tracker.today_total(rule.id, day) if self.tracker is not None
                    else self.db.get_daily(rule.id, day)
                )
                if self.floor is not None:
                    # Phase 7: the status surface reports the same clamped usage
                    # the engine enforces (erased rows never show as "free").
                    used = self.floor.raise_for(rule, day, used)
                session_used = (
                    self.tracker.session_seconds(rule.id) if self.tracker is not None else 0
                )
                stored = self.db.get_state(rule.id)
                state = stored[1] if stored and stored[0] == day else RuleState.NORMAL
                remaining_today = (
                    None if rule.daily_limit_seconds is None
                    else max(0, rule.daily_limit_seconds - used)
                )
                remaining_session = (
                    None if rule.session_limit_seconds is None
                    else max(0, rule.session_limit_seconds - session_used)
                )
                week_used = snap.usage_week.get(rule.id, 0)
                remaining_week = (
                    None if rule.weekly_limit_seconds is None
                    else max(0, rule.weekly_limit_seconds - week_used)
                )
                snap.rules.append(RuleStatus(
                    rule=rule, used_seconds=used, session_seconds=session_used,
                    state=state, remaining_today=remaining_today,
                    remaining_session=remaining_session,
                    remaining_week=remaining_week,
                ))

            if self.pause_ctl is not None:
                state = self.pause_ctl.state(rules)
                snap.paused = state.active
                snap.pause_remaining_seconds = state.remaining_seconds
                snap.pause_until = state.until_iso
                snap.pause_exempt_rules = state.exempt_rules

            if self.bridge is not None:
                summary = self.bridge.browsers.summary()
                snap.browsers_connected = summary["connected"]
                snap.browser_domains = summary["domains"]
                snap.web_icons = dict(summary.get("icons") or {})

            if self.ipc is not None:
                status = self.ipc.status()
                snap.ipc_running = bool(status["running"])
                snap.ipc_port = status["port"]
                snap.ipc_clients = list(status["clients"])
                snap.ipc_messages_in = status["messages_in"]
                snap.ipc_messages_out = status["messages_out"]
                snap.ipc_rate_limited = status.get("rate_limited", 0)
                snap.ipc_last_error = status["last_error"]
                snap.ipc_note = status.get("note", "")

            if self.detectors is not None:
                snap.detectors = self.detectors.status()
                snap.detector_summary = self.detectors.summary()
                if self.detector_report is not None:
                    snap.detector_rejected = self.detector_report.to_dict()["rejected"]

            if self.monitor is not None:
                stats = self.monitor.stats
                snap.ticks = stats.ticks
                snap.tick_errors = stats.errors
                snap.last_tick_error = stats.last_error
                snap.closes = stats.closes
                snap.thread_running = bool(self.monitor.running)
                snap.last_sleep_gap = stats.last_gap_seconds

            snap.study_known = False
            try:
                sessions = self.db.list_study_sessions()
                snap.study_count = len(sessions)
                snap.study_sessions = [item.to_dict() for item in sessions]
                enabled = [item for item in sessions if item.enabled]
                now_local = self.clock.local_now().astimezone()
                config = PomodoroConfig.from_settings(self.db.get_setting)
                pauses = self.db.list_study_states()
                sequential = self.study_sessions_in_sequence()
                catch_up = self.study_catch_up_yesterday()
                active = active_session(enabled, now_local, pauses,
                                        sequential=sequential, catch_up=catch_up)
                interval = None
                if active is not None and not active.waiting and not active.ready:
                    # A waiting sitting is between intervals: there is nothing
                    # running to show, and the ring says "continue" instead.
                    interval = interval_at(
                        active.elapsed_seconds, config,
                        session_remaining_seconds=active.remaining_seconds,
                    )
                snap.study_active = _session_payload(active, interval, config)
                snap.study_next = _session_payload(
                    next_session(enabled, now_local, pauses, sequential=sequential)
                )
                snap.study_sequential = sequential
                snap.study_catch_up = catch_up
                if sequential:
                    snap.study_sequence = {
                        str(slot.session.id): {
                            "starts_at": slot.starts.strftime("%H:%M"),
                            "ends_at": slot.ends.strftime("%H:%M"),
                            "begun": slot.begun,
                            "done": slot.done,
                            "skipped": slot.skipped,
                        }
                        for slot in day_chain(enabled, now_local, pauses)
                        if slot.session.id is not None
                    }
                snap.study_activity = self.db.list_study_activity()
                snap.study_skipped = {key for key, state in pauses.items()
                                      if state.skipped_at}
                snap.study_started = {key for key, state in pauses.items()
                                      if state.started_at}
                snap.study_known = True
            except Exception:  # noqa: BLE001 - a broken plan must not hide status
                log.debug("Could not read the study sessions.", exc_info=True)

            try:
                snap.study_block = self.study_block()
            except Exception:  # noqa: BLE001 - the status surface must survive
                log.debug("Could not read the study block.", exc_info=True)

            snap.security = self._security_section(day)
        return snap

    def _security_section(self, day: str) -> dict:
        """Phase 7 status surface: what the anti-bypass layer knows right now.

        Everything here is cheap and in-memory except the audit tail (one
        indexed query), so it is safe to call on every dashboard poll.
        """
        tamper: list[dict] = []
        if self.floor is not None and self.tracker is not None:
            for rule in self.db.list_rules():
                if rule.id is None:
                    continue
                stored = self.tracker.today_total(rule.id, day)
                alert = self.floor.tamper_check(rule, day, stored)
                if alert is not None:
                    tamper.append({
                        "rule": alert.rule_name,
                        "day": alert.day,
                        "stored_seconds": alert.stored_seconds,
                        "floor_seconds": alert.floor_seconds,
                    })
        return {
            "unclean_stop": self._unclean_stop,
            "clock_regressed_seconds": self._clock_regressed_seconds,
            "startup_repaired": self._startup_repaired,
            "watchdog": dict(self._watchdog_status) if self._watchdog_status else {
                "available": self.watchdog.available,
                "enabled": bool(self.settings.strict_watchdog),
                "installed": None,
            },
            "watchdog_enabled": bool(self.settings.strict_watchdog),
            "extension_silent_rules": list(
                self.bypass.silent_rule_names if self.bypass else ()
            ),
            "usage_tamper": tamper,
            "recent_audit": [
                {k: row[k] for k in ("recorded_at", "kind", "severity", "detail")}
                for row in self.db.list_audit(limit=10)
            ],
        }

    def enforcement_history(self, day: str | None = None, limit: int = 100) -> list[dict]:
        if self.db is None:
            return []
        return [dict(row) for row in self.db.list_enforcement(day, limit)]
