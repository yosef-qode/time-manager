"""Centralized SQLite access. ALL SQL lives here (plus schema.sql).

Usage:
    db = Database(path)   # creates + migrates on connect
    rule_id = db.add_rule(rule)
    db.upsert_daily(rule_id, "2026-09-21", 60)
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
from datetime import date as _date
from datetime import datetime
from pathlib import Path

from app.core.rules.models import Rule
from app.config.settings import DEFAULT_FONT_KEY
from app.core.study.idle_prompt import IDLE_PROMPT_SECONDS
from app.core.study.models import StudyPauseState, StudySchedule, StudySession
from app.core.timeutils import local_day_str, monotonic, utcnow_iso
from app.core.types import RuleState

log = logging.getLogger(__name__)


def _shift_day(day: str, offset: int) -> str:
    """`day` (ISO) moved by `offset` days, as an ISO day."""
    from datetime import date as _date, timedelta as _timedelta

    return (_date.fromisoformat(str(day)) + _timedelta(days=int(offset))).isoformat()

SCHEMA_VERSION = 21
_SCHEMA_SQL = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")

# v4 (weekly limits): SQLite cannot relax a table CHECK in place, so an
# existing `rules` table is rebuilt once. Column order, defaults and indexes are
# identical to schema.sql; only `weekly_limit_seconds` and the "at least one
# limit" CHECK change. Foreign keys are switched off for the swap (the tables
# that reference rules keep their rows and re-point at the renamed table).
_RULES_V4_REBUILD = """
CREATE TABLE rules_v4 (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT NOT NULL,
    type                 TEXT NOT NULL CHECK (type IN ('APPLICATION','GAME','WEBSITE')),
    target               TEXT NOT NULL,
    executable           TEXT NULL,
    extra_executables    TEXT NOT NULL DEFAULT '[]',
    domain               TEXT NULL,
    daily_limit_seconds  INTEGER NULL CHECK (daily_limit_seconds IS NULL OR (daily_limit_seconds > 0 AND daily_limit_seconds <= 86400)),
    session_limit_seconds INTEGER NULL CHECK (session_limit_seconds IS NULL OR (session_limit_seconds > 0 AND session_limit_seconds <= 86400)),
    weekly_limit_seconds INTEGER NULL CHECK (weekly_limit_seconds IS NULL OR (weekly_limit_seconds > 0 AND weekly_limit_seconds <= 604800)),
    warning_seconds      TEXT NOT NULL DEFAULT '[600,300,60]',
    action               TEXT NOT NULL CHECK (action IN ('BLOCK','CLOSE','WAIT_FOR_SESSION_END','WARN_ONLY')),
    mode                 TEXT NOT NULL CHECK (mode IN ('NORMAL','STRICT')),
    schedule             TEXT NULL,
    enabled              INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    CHECK (daily_limit_seconds IS NOT NULL OR session_limit_seconds IS NOT NULL
           OR weekly_limit_seconds IS NOT NULL)
);
INSERT INTO rules_v4 (id, name, type, target, executable, extra_executables, domain,
                      daily_limit_seconds, session_limit_seconds, warning_seconds,
                      action, mode, schedule, enabled, created_at, updated_at)
     SELECT id, name, type, target, executable, extra_executables, domain,
            daily_limit_seconds, session_limit_seconds, warning_seconds,
            action, mode, schedule, enabled, created_at, updated_at FROM rules;
DROP TABLE rules;
ALTER TABLE rules_v4 RENAME TO rules;
CREATE INDEX IF NOT EXISTS idx_rules_type ON rules(type);
CREATE INDEX IF NOT EXISTS idx_rules_enabled ON rules(enabled);
"""

# v5 (study sessions): the same DDL schema.sql carries, repeated here for a
# profile created before the table existed. Additive only: nothing existing is
# rebuilt, so rules, usage and enforcement rows keep their ids and their rows.
_STUDY_SESSIONS_V5 = """
CREATE TABLE IF NOT EXISTS study_sessions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    date              TEXT NOT NULL,
    start_time        TEXT NOT NULL,
    duration_seconds  INTEGER NOT NULL CHECK (duration_seconds BETWEEN 60 AND 86400),
    subject           TEXT NOT NULL,
    name              TEXT NOT NULL,
    pdf_path          TEXT NOT NULL,
    allowed_apps_json TEXT NOT NULL DEFAULT '[]',
    counted_apps_json TEXT NOT NULL DEFAULT '[]',
    enabled           INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_study_sessions_date ON study_sessions(date, start_time);
CREATE UNIQUE INDEX IF NOT EXISTS idx_study_sessions_identity
    ON study_sessions(date, start_time, subject, name);
"""

# v6 (study progress): the same DDL schema.sql carries, for an older profile.
_STUDY_PROGRESS_V6 = """
CREATE TABLE IF NOT EXISTS study_file_paths (
    subject       TEXT PRIMARY KEY,
    resolved_path TEXT NOT NULL,
    label         TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS study_activity (
    session_key     TEXT PRIMARY KEY,
    active_seconds  INTEGER NOT NULL DEFAULT 0,
    passive_seconds INTEGER NOT NULL DEFAULT 0,
    away_seconds    INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS study_progress (
    pdf_path   TEXT PRIMARY KEY,
    subject    TEXT NOT NULL,
    last_page  INTEGER NOT NULL CHECK (last_page >= 1),
    updated_at TEXT NOT NULL
);
"""

# v7 (study pauses): the same DDL schema.sql carries, for an older profile.
_STUDY_PAUSES_V7 = """
CREATE TABLE IF NOT EXISTS study_pauses (
    session_key    TEXT PRIMARY KEY,
    paused_seconds INTEGER NOT NULL DEFAULT 0,
    paused_since   TEXT NULL,
    waited_seconds INTEGER NOT NULL DEFAULT 0,
    break_ends_at  TEXT NULL,
    started_at     TEXT NULL,
    seen_at        TEXT NULL,
    skipped_at     TEXT NULL,
    -- v20: the pause he asked for himself, which only he ends.
    paused_manual  INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL
);
"""

# v15 (excluded days): the days the plan is off. A date is its own key.
_STUDY_EXCLUSIONS_V15 = """
CREATE TABLE IF NOT EXISTS study_exclusions (
    date       TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
"""

# v19 (day log): what had focus, for how long, and what it was called. One row
# per uninterrupted stretch rather than one per tick, so a day is a few hundred
# rows and not a few thousand. `kind` is app, game or site; `domain` is set for
# a site and the title is the window title at the time.
_DAY_LOG_V19 = """
CREATE TABLE IF NOT EXISTS activity_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    day        TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at   TEXT NOT NULL,
    seconds    INTEGER NOT NULL CHECK (seconds > 0),
    kind       TEXT NOT NULL,
    name       TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    domain     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_activity_log_day ON activity_log(day, started_at);
"""

# v20 (a year of history): the detail of the last thirty days, and one row per
# day per item for everything older, so a year view is possible without keeping
# every stretch and every window title forever. `activity_daily` is what the
# older days become: the title and the domain are dropped there, because a day
# a month old only has to answer "which app, how long".
#
# `study_session_days` is the study side of the same idea: the seconds a sitting
# actually counted, written when it completes, keyed by the sitting's own key so
# a second completion rewrites rather than adds. Deleting a sitting therefore
# does not rewrite the stats.
_ACTIVITY_HISTORY_V20 = """
CREATE TABLE IF NOT EXISTS activity_daily (
    day     TEXT NOT NULL,
    kind    TEXT NOT NULL,
    name    TEXT NOT NULL,
    seconds INTEGER NOT NULL CHECK (seconds > 0),
    PRIMARY KEY (day, kind, name)
);
CREATE INDEX IF NOT EXISTS idx_activity_daily_day ON activity_daily(day);
CREATE TABLE IF NOT EXISTS study_session_days (
    session_key TEXT PRIMARY KEY,
    day         TEXT NOT NULL,
    subject     TEXT NOT NULL,
    seconds     INTEGER NOT NULL CHECK (seconds >= 0),
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_study_session_days_day ON study_session_days(day);
"""

# v18 (study questions): what a subject's self-test asks, and what he answered.
# A question carries its own page range, so the same table serves every subject
# without a second mapping table: the sitting's range picks the questions.
_STUDY_QUESTIONS_V18 = """
CREATE TABLE IF NOT EXISTS study_questions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    subject    TEXT NOT NULL,
    page_from  INTEGER NULL,
    page_to    INTEGER NULL,
    text       TEXT NOT NULL,
    answer     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_study_questions_subject
    ON study_questions(subject);
CREATE TABLE IF NOT EXISTS study_answers (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id    INTEGER NOT NULL REFERENCES study_questions(id) ON DELETE CASCADE,
    session_key    TEXT NOT NULL,
    session_date   TEXT NOT NULL DEFAULT '',
    session_start  TEXT NOT NULL DEFAULT '',
    session_subject TEXT NOT NULL DEFAULT '',
    session_name   TEXT NOT NULL DEFAULT '',
    answer         TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE(question_id, session_key)
);
CREATE INDEX IF NOT EXISTS idx_study_answers_session
    ON study_answers(session_key);
"""

# v9 (study schedules): the DDL schema.sql carries, for an older profile.
# Everything here is additive; see _migrate_study_schedules for why that makes
# the upgrade and a rollback both safe.
_STUDY_V9_DDL = """
CREATE TABLE IF NOT EXISTS study_schedules (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    subject              TEXT NOT NULL,
    name                 TEXT NOT NULL,
    start_time           TEXT NOT NULL,
    duration_seconds     INTEGER NOT NULL CHECK (duration_seconds BETWEEN 60 AND 86400),
    recurrence           TEXT NOT NULL CHECK (recurrence IN ('ONCE','WEEKLY')),
    weekdays_json        TEXT NOT NULL DEFAULT '[]',
    start_date           TEXT NOT NULL,
    end_date             TEXT NULL,
    allowed_apps_json    TEXT NOT NULL DEFAULT '[]',
    counted_apps_json    TEXT NOT NULL DEFAULT '[]',
    allowed_domains_json TEXT NOT NULL DEFAULT '[]',
    counted_domains_json TEXT NOT NULL DEFAULT '[]',
    website_policy       TEXT NOT NULL DEFAULT 'block_all',
    enabled              INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_study_sessions_schedule_day
    ON study_sessions(schedule_id, date) WHERE schedule_id IS NOT NULL;
"""

DEFAULT_SETTINGS: dict[str, object] = {
    "monitoring_interval": 1.0,
    "default_warning_seconds": [600, 300, 60],
    "strict_relaunch_guard_seconds": 300,
    "theme": "system",
    "language": "en",
    "launch_at_startup": True,
    "start_minimized": False,
    "notifications_enabled": True,
    "heartbeat_persist_seconds": 5,
    # --- Study mode --------------------------------------------------------
    # How a running sitting deals with an app outside its allow-list:
    # "strict_close" terminates it, "overlay" covers it. Strict close is the
    # default for every profile, including ones stored before the choice
    # existed: the setting is absent there, and absent reads as this.
    "study_mode": "strict_close",
    # --- Phase 3: monitoring & enforcement ---------------------------------
    # Count an app's time only while it is in the foreground (plus a short
    # grace for alt-tabbing). False = "running counts", for exotic setups.
    "enforce_foreground_only": True,
    "background_grace_seconds": 5,
    # Ignore idle time (walked away / watching a movie) after N seconds of no
    # user input. 0 = disabled (count everything).
    "idle_grace_seconds": 0,
    # CLOSE escalation: post WM_CLOSE, wait, then force-terminate.
    "graceful_close_timeout_seconds": 6,
    # Website accounting comes from the extension (Phase 4); grace/stale
    # windows used to debounce tab switching.
    "website_grace_seconds": 3,
    "website_stale_seconds": 15,
    # Extra exes that must never be terminated, on top of the built-in list.
    "protected_processes": [],
    # Correlate detector verdicts with enforcement.
    "game_detector_enabled": True,
    # --- Phase 6: game detectors -------------------------------------------
    # After the match process disappears, wait this long before trusting
    # "no match is running" (a reconnect attempt looks exactly like this).
    "game_settle_seconds": 30,
    # Budget for one detector probe; slower than this -> unknown -> WAIT.
    "game_probe_timeout_ms": 300,
    # Quarantine a detector after this many consecutive failures (fail-safe).
    "game_plugin_max_failures": 5,
    # Local, read-only evidence (never leaves the machine).
    "game_live_api_enabled": True,
    "game_live_api_port": 2999,
    "game_log_scan_enabled": True,
    "game_log_fresh_seconds": 90,
    # Explicit log locations; [] = auto-detect the standard Riot paths.
    "game_log_dirs": [],
    # Drop-in detector plugins; "" = <profile>/detectors
    "detector_plugins_dir": "",
    # --- Statistics ---------------------------------------------------------
    # What a bar on the statistics screen is measured against, besides the
    # longest bar on its own list. Both are switches in Settings.
    "stats_show_day_share": True,
    "stats_show_uptime_share": True,
    # --- Phase 4: browser extension link ------------------------------------
    "ipc_port": 17846,
    "ipc_rate_limit_count": 30,
    "ipc_rate_limit_window": 10.0,
    # Tab events only count while a browser owns the foreground window.
    "require_browser_foreground": True,
    # --- Study sessions ----------------------------------------------------
    # Away from the machine for this long during a session, and the session
    # pauses: its remaining time freezes and its allow-list releases. 0 = the
    # session runs straight through, whatever the focus signals say.
    # Ten minutes of real quiet before a sitting pauses, owned by
    # app.core.study.idle_prompt so the seeded default, the runner and the
    # "still studying?" question cannot drift apart.
    "study_away_pause_seconds": IDLE_PROMPT_SECONDS,
    # Pomodoro inside a session. A preset decides the split; `custom` reads the
    # two numbers he typed. Off means the session runs straight through.
    "study_pomodoro_enabled": True,
    "study_pomodoro_preset": "25/5",
    "study_pomodoro_work_seconds": 25 * 60,
    "study_pomodoro_break_seconds": 5 * 60,
    "study_pomodoro_cycles": 4,
    # Sessions run one after another instead of each against its own clock
    # window: a sitting that starts late still gets its full length, and the
    # next one begins when it ends. Off by default, and off is the fixed
    # windows every profile already has.
    "study_sessions_in_sequence": False,
    # --- Study sound -------------------------------------------------------
    # On by default: a session has rain without him choosing anything. The
    # path is "" while he is using the built-in loop.
    "study_sound_enabled": True,
    "study_sound_path": "",
}


class DatabaseError(RuntimeError):
    pass


class StudyOverlap(DatabaseError):
    """Two sittings would share a minute; the second one is refused."""


class StudySessionDuplicate(DatabaseError):
    """A sitting with the same date, start, subject and name already exists."""


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------- lifecycle
    def connect(self) -> "Database":
        with self._lock:
            if self._conn is not None:
                return self
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                # check_same_thread=False: the monitor loop ticks on a worker
                # thread while the CLI/UI thread reads status. Every access in
                # this class is serialized by self._lock, so this is safe and
                # is what SQLite documents as the correct pattern for a shared
                # connection.
                conn = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
            except sqlite3.Error as exc:
                raise DatabaseError(f"Cannot open database {self.path}: {exc}") from exc
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._conn = conn
            self._migrate()
            self._seed_settings()
            return self

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                finally:
                    self._conn.close()
                    self._conn = None

    def __enter__(self) -> "Database":
        return self.connect()

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise DatabaseError("Database not connected; call .connect() first.")
        return self._conn

    # -------------------------------------------------------------- migrate
    def _migrate(self) -> None:
        assert self._conn is not None
        self._conn.executescript(_SCHEMA_SQL)
        row = self._conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
        current = row["v"] if row and row["v"] is not None else 0
        if current < 4:
            self._migrate_rules_weekly()
        if current < 5:
            self._migrate_study_sessions()
        if current < 6:
            self._migrate_study_progress()
        if current < 7:
            self._migrate_study_pauses()
        if current < 8:
            self._migrate_study_plan_fingerprint()
        if current < 9:
            self._migrate_study_schedules()
        if current < 10:
            self._migrate_study_sequence()
        if current < 12:
            self._migrate_study_heartbeat()
        if current < 13:
            self._migrate_study_skip()
        if current < 14:
            self._migrate_study_schedule_book()
        if current < 15:
            self._migrate_study_exclusions()
        if current < 16:
            self._migrate_website_targets()
        if current < 17:
            self._migrate_game_executables()
        if current < 18:
            self._migrate_study_questions()
        if current < 19:
            self._migrate_day_log()
        if current < 20:
            self._migrate_activity_history()
        self._migrate_away_pause_default()
        self._migrate_default_font()
        self._migrate_startup_default()
        if current < SCHEMA_VERSION:
            self._conn.execute(
                "INSERT OR REPLACE INTO schema_version(version, applied_at) VALUES(?, ?)",
                (SCHEMA_VERSION, utcnow_iso()),
            )
        self._conn.commit()

    def _migrate_game_executables(self) -> None:
        """v16 -> v17: a game rule covers the whole game, not just one process.

        A rule made against `leagueclientux.exe` only ever limited the launcher;
        the match process slipped past it. Every GAME rule whose target is a
        known process gains the rest of that game's processes in
        `extra_executables`. Additive: nothing he added himself is removed.
        """
        assert self._conn is not None
        from app.core.detection.known import known_executables_for
        import json as _json

        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(rules)")}
        if "extra_executables" not in columns:
            return          # a schema older than v4 has no such column yet
        rows = self._conn.execute(
            "SELECT id,target,extra_executables FROM rules WHERE type='GAME'"
        ).fetchall()
        changed = 0
        for row in rows:
            target = str(row["target"] or "")
            known = known_executables_for(target)
            if not known:
                continue
            try:
                existing = list(_json.loads(row["extra_executables"] or "[]"))
            except (TypeError, ValueError):
                existing = []
            seen = {str(item).lower() for item in existing} | {target.lower()}
            added = [exe for exe in known if exe.lower() not in seen]
            if not added:
                continue
            merged = existing + added
            log.info("Rule %s: game processes now covered: %s", row["id"], merged)
            self._conn.execute(
                "UPDATE rules SET extra_executables=?, updated_at=? WHERE id=?",
                (_json.dumps(merged), utcnow_iso(), row["id"]),
            )
            changed += 1
        if changed:
            self._conn.commit()

    def _migrate_website_targets(self) -> None:
        """v15 -> v16: a website rule's target is its domain, not the URL typed.

        `Rule.validate()` normalizes `domain` and leaves `target` as it was
        typed, so a rule made from "https://www.reddit.com/" kept the URL in
        target. The card title and the favicon path are both built from target,
        which is why the icon asked for https://https://www.reddit.com/... and
        the card stayed on its letter. Only WEBSITE rules whose target parses as
        a URL and whose normalized form differs are touched; application and
        game rules are never rewritten. What it changed is logged line by line.
        """
        assert self._conn is not None
        from app.core.rules.matcher import normalize_domain

        rows = self._conn.execute(
            "SELECT id,name,target FROM rules WHERE type='WEBSITE'"
        ).fetchall()
        changes: list[tuple[int, str, str]] = []
        for row in rows:
            target = str(row["target"] or "")
            if "://" not in target and "/" not in target:
                continue          # already a bare domain: nothing to normalize
            try:
                normalized = normalize_domain(target)
            except ValueError:
                continue          # unparseable: leave it exactly as it is
            if normalized and normalized != target:
                changes.append((int(row["id"]), target, normalized))
        if not changes:
            return
        # This writes his data on disk, so the file is copied first, in the
        # same place the app's own Back up now puts it.
        try:
            self.backup(self.path.parent / "backups")
        except Exception:  # noqa: BLE001 - a backup failure must not block a fix
            log.warning("Could not back up before rewriting rule targets.",
                        exc_info=True)
        for rule_id, before, after in changes:
            log.info("Rule %s: target %r -> %r", rule_id, before, after)
            self._conn.execute(
                "UPDATE rules SET target=?, updated_at=? WHERE id=?",
                (after, utcnow_iso(), rule_id),
            )
        self._conn.commit()

    def _migrate_away_pause_default(self) -> None:
        """Move the old seeded two minutes to the ten the app now ships.

        Only when the stored value is still exactly the old seeded default of
        120 seconds: that number was never a choice, it was what the app wrote
        on the first run. Anything else is a value somebody set, and it is left
        alone. The marker setting makes it once per profile, and the log line
        says what happened, because a setting that changes itself should be
        visible.
        """
        assert self._conn is not None
        marker = "study_away_pause_default_migrated"
        try:
            if self.get_setting(marker):
                return
            stored = self.get_setting("study_away_pause_seconds")
            if stored is not None and int(stored) == 120:
                self.set_setting("study_away_pause_seconds", IDLE_PROMPT_SECONDS)
                log.info(
                    "Away pause moved from the old default of 120s to %ss "
                    "(the stored value was still the seeded default).",
                    IDLE_PROMPT_SECONDS,
                )
            self.set_setting(marker, "1")
        except Exception:  # noqa: BLE001 - a settings migration must not block startup
            log.debug("Could not migrate the away-pause default.", exc_info=True)

    def _migrate_startup_default(self) -> None:
        """Turn autostart on for a profile that still carries the old default.

        It shipped off, so a stored False is what the app wrote on the first
        run rather than a decision - and the app is only useful if it comes
        back after a login. Once per profile, with a marker, and logged: a
        setting that changes itself should be visible. Turning it off in
        Settings afterwards sticks, because the marker is already set.
        """
        assert self._conn is not None
        marker = "launch_at_startup_default_migrated"
        try:
            if self.get_setting(marker):
                return
            stored = self.get_setting("launch_at_startup")
            if stored is None or not bool(stored):
                self.set_setting("launch_at_startup", True)
                log.info("Autostart turned on: the stored value was still the "
                         "old default of off.")
            self.set_setting(marker, "1")
        except Exception:  # noqa: BLE001 - a settings migration must not block startup
            log.debug("Could not migrate the autostart default.", exc_info=True)

    def _migrate_default_font(self) -> None:
        """Make IBM Plex Sans Arabic the default face, once per profile.

        Only when nothing is stored at all: an absent `ui_font` means nobody
        ever opened that row, while a stored value - including the empty one
        that means "the system font" - is a choice, and it is left alone. The
        marker setting keeps it to one run, and the log line says what it did,
        because a default that changes itself should be visible.

        The face is bundled (assets/fonts/IBMPlexSansArabic-*.ttf) and applied
        to the whole application, so this is a default value and not an asset.
        """
        assert self._conn is not None
        marker = "ui_font_default_migrated"
        try:
            if self.get_setting(marker):
                return
            if self.get_setting("ui_font") is None:
                self.set_setting("ui_font", DEFAULT_FONT_KEY)
                log.info("Default typeface set to %s for a profile that never chose one.",
                         DEFAULT_FONT_KEY)
            self.set_setting(marker, "1")
        except Exception:  # noqa: BLE001 - a settings migration must not block startup
            log.debug("Could not set the default typeface.", exc_info=True)

    def _migrate_rules_weekly(self) -> None:
        """v3 -> v4: give `rules` its weekly limit and relax the limit CHECK.

        Idempotent: a fresh database already has the column, so this returns
        immediately. Existing rows keep their ids (usage and enforcement rows
        reference them), and a rebuild happens inside one transaction with
        foreign keys off, which is the order SQLite documents for this.
        """
        assert self._conn is not None
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(rules)")}
        if "weekly_limit_seconds" in columns:
            return
        log.info("Migrating the rules table to schema v4 (weekly limits).")
        self._conn.commit()
        self._conn.execute("PRAGMA foreign_keys=OFF")
        try:
            self._conn.executescript(_RULES_V4_REBUILD)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        finally:
            self._conn.execute("PRAGMA foreign_keys=ON")

    def _migrate_study_sessions(self) -> None:
        """v4 -> v5: add the dated study-session table.

        Additive: no existing table is touched, so every rule, usage row and
        enforcement row survives untouched. A fresh database already has the
        table from schema.sql, so this returns immediately; an older profile
        gets the same DDL here, which is why the version bump is honest rather
        than decorative.
        """
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='study_sessions'"
        ).fetchone()
        if row is not None:
            return
        log.info("Migrating the database to schema v5 (study sessions).")
        self._conn.executescript(_STUDY_SESSIONS_V5)
        self._conn.commit()

    def _migrate_study_progress(self) -> None:
        """v5 -> v6: remember the page he stopped at, per file."""
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='study_progress'"
        ).fetchone()
        if row is not None:
            return
        log.info("Migrating the database to schema v6 (study progress).")
        self._conn.executescript(_STUDY_PROGRESS_V6)
        self._conn.commit()

    def _migrate_study_pauses(self) -> None:
        """v6 -> v7: remember a sitting's frozen time across a restart.

        Idempotent both ways: a profile that never had the table gets it whole,
        and one that ran an earlier v7 (pause columns only) gains the wait
        columns in place.
        """
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='study_pauses'"
        ).fetchone()
        if row is None:
            log.info("Migrating the database to schema v7 (study pauses).")
            self._conn.executescript(_STUDY_PAUSES_V7)
            self._conn.commit()
            return
        columns = {item["name"] for item in self._conn.execute(
            "PRAGMA table_info(study_pauses)")}
        for name, ddl in (
            ("waited_seconds", "INTEGER NOT NULL DEFAULT 0"),
            ("break_ends_at", "TEXT NULL"),
        ):
            if name not in columns:
                log.info("Adding study_pauses.%s (schema v7).", name)
                self._conn.execute(
                    f"ALTER TABLE study_pauses ADD COLUMN {name} {ddl}"  # noqa: S608
                )
        self._conn.commit()

    def _migrate_study_sequence(self) -> None:
        """v9 -> v10: remember when a sitting actually began.

        Additive and idempotent: one nullable column, read only when sessions
        run in sequence. A profile that never turns the option on reads exactly
        as it did before, and an older build opens the same file and ignores
        the column.
        """
        assert self._conn is not None
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_pauses)")}
        if "started_at" in columns:
            return
        log.info("Migrating the study pauses table to schema v10 (actual start).")
        self._conn.execute("ALTER TABLE study_pauses ADD COLUMN started_at TEXT NULL")
        self._conn.commit()

    def _migrate_study_heartbeat(self) -> None:
        """v11 -> v12: remember when the agent last watched a sitting run.

        Additive and idempotent: one nullable column on a small table. A build
        that never writes it reads exactly as before, and the first tick after
        an upgrade starts the heartbeat without giving anything back.
        """
        assert self._conn is not None
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_pauses)")}
        if "seen_at" in columns:
            return
        log.info("Migrating the study pauses table to schema v12 (heartbeat).")
        self._conn.execute("ALTER TABLE study_pauses ADD COLUMN seen_at TEXT NULL")
        self._conn.commit()

    def _migrate_study_skip(self) -> None:
        """v12 -> v13: remember a sitting he chose to skip.

        Additive and idempotent: one nullable column. Absent means "not
        skipped", which is what every sitting in every existing profile is.
        """
        assert self._conn is not None
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_pauses)")}
        if "skipped_at" in columns:
            return
        log.info("Migrating the study pauses table to schema v13 (skip).")
        self._conn.execute("ALTER TABLE study_pauses ADD COLUMN skipped_at TEXT NULL")
        self._conn.commit()

    def _migrate_study_schedule_book(self) -> None:
        """v13 -> v14: a recurring schedule can carry the book it is for.

        Additive and idempotent: one nullable column on a small table. NULL
        means "no book chosen yet", which is what every schedule in every
        existing profile is, so a build that never reads the column behaves
        exactly as it did before and the scheduler can start reading it the
        moment a book is picked.
        """
        assert self._conn is not None
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_schedules)")}
        if "pdf_path" in columns:
            return
        log.info("Migrating the study schedules table to schema v14 (the book).")
        self._conn.execute("ALTER TABLE study_schedules ADD COLUMN pdf_path TEXT NULL")
        self._conn.commit()

    def _migrate_study_exclusions(self) -> None:
        """v14 -> v15: the days the plan is off.

        A table rather than a column: a date is its own key, and a day he
        excludes belongs to the plan, not to one schedule. Created only when
        missing, so an existing profile gains an empty table and behaves
        exactly as it did before.
        """
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='study_exclusions'"
        ).fetchone()
        if row is not None:
            return
        log.info("Migrating the database to schema v15 (excluded days).")
        self._conn.executescript(_STUDY_EXCLUSIONS_V15)
        self._conn.commit()

    def _migrate_day_log(self) -> None:
        """v18 -> v19: the day's activity, one row per stretch.

        Additive: an older build opens the same file and ignores the table. The
        retention is applied by the caller, not here, so an upgrade never
        deletes anything he might still want.
        """
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='activity_log'"
        ).fetchone()
        if row is not None:
            return
        log.info("Migrating the database to schema v19 (day log).")
        self._conn.executescript(_DAY_LOG_V19)
        self._conn.commit()

    def _migrate_activity_history(self) -> None:
        """v19 -> v20: a year of history, and the study days the stats read.

        Additive: an older build opens the same file and ignores both tables.
        Nothing is compacted here - that is the service's job on each launch,
        so an upgrade never folds anything before the new screen exists to
        show it.
        """
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='activity_daily'"
        ).fetchone()
        if row is not None:
            return
        log.info("Migrating the database to schema v20 (a year of history).")
        self._conn.executescript(_ACTIVITY_HISTORY_V20)
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_pauses)")}
        if "paused_manual" not in columns:
            # The reader's own pause lives beside the absence pause, in the
            # same row, so a restart comes back to the same state.
            self._conn.execute(
                "ALTER TABLE study_pauses ADD COLUMN paused_manual INTEGER NOT NULL DEFAULT 0"
            )
        self._conn.commit()
        self._backfill_study_session_days()

    def _backfill_study_session_days(self) -> None:
        """Give the stats the sittings he already has.

        Without this, the stats page would start empty on the day he updates,
        which reads as "it forgot my study history" even though every sitting
        is still there. One pass, once, from the sittings and their counted
        seconds; anything already written is left alone.
        """
        assert self._conn is not None
        try:
            rows = self._conn.execute(
                """SELECT s.date, s.start_time, s.subject, s.name,
                          a.active_seconds
                   FROM study_sessions s
                   LEFT JOIN study_activity a
                     ON a.session_key = s.date || '|' || s.start_time || '|'
                        || s.subject || '|' || s.name"""
            ).fetchall()
            written = 0
            for row in rows:
                seconds = int(row["active_seconds"] or 0)
                key = f"{row['date']}|{row['start_time']}|{row['subject']}|{row['name']}"
                self._conn.execute(
                    """INSERT OR IGNORE INTO study_session_days
                       (session_key, day, subject, seconds, updated_at)
                       VALUES(?,?,?,?,?)""",
                    (key, str(row["date"]), str(row["subject"]), seconds, utcnow_iso()),
                )
                written += 1
            self._conn.commit()
            if written:
                log.info("Filled the per-day study totals for %s existing sittings.", written)
        except Exception:  # noqa: BLE001 - a backfill must not block an upgrade
            log.warning("Could not fill the per-day study totals.", exc_info=True)

    def _migrate_study_questions(self) -> None:
        """v17 -> v18: the questions a subject asks, and his answers.

        Two new tables and nothing else: no existing row is read, rewritten or
        dropped, so an older build opens the same file and simply does not see
        them. The answers name the sitting they belong to by key, and carry a
        copy of its date, start, subject and name, so they still read correctly
        after the sitting itself is deleted or the plan is replaced.
        """
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='study_questions'"
        ).fetchone()
        if row is not None:
            return
        log.info("Migrating the database to schema v18 (study questions).")
        self._conn.executescript(_STUDY_QUESTIONS_V18)
        self._conn.commit()

    def _migrate_study_plan_fingerprint(self) -> None:
        """v7 -> v8: remember which plan entry a sitting came from."""
        assert self._conn is not None
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_sessions)")}
        if "plan_fingerprint" in columns:
            return
        log.info("Migrating the study sessions table to schema v8.")
        self._conn.execute("ALTER TABLE study_sessions ADD COLUMN plan_fingerprint TEXT NULL")
        self._conn.commit()

    def _migrate_study_schedules(self) -> None:
        """v8 -> v9: recurring schedules, per-session websites, library paths.

        Additive and idempotent, in both directions:

        * every new column has a default that means "no restriction" or "no
          schedule", so a profile that was written before v9 reads exactly as it
          did before: no sitting gains a website rule it never had,
        * the new tables are created if missing, and the partial unique index is
          created only when it does not exist,
        * a downgrade is safe because nothing is dropped or rewritten: an older
          build opens the same file, ignores the new columns (it selects the
          columns it knows) and keeps every row. The only thing an older build
          cannot do is see the schedules, which is expected.

        The one rewrite is a copy: `study_file_paths` gains library columns and
        keeps `resolved_path`, so an older build still finds the file.
        """
        assert self._conn is not None
        # Columns first, then the DDL that indexes them: on a v8 file the
        # partial index on (schedule_id, date) cannot be created before the
        # column exists, which is what schema.sql would otherwise try to do.
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_sessions)")}
        added_policy = False
        for name, ddl in (
            ("schedule_id", "INTEGER NULL REFERENCES study_schedules(id) ON DELETE SET NULL"),
            ("allowed_domains_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("counted_domains_json", "TEXT NOT NULL DEFAULT '[]'"),
            # The column default is BLOCK_ALL, which is right for a *new*
            # sitting and wrong for one stored before the setting existed:
            # those had no website restriction at all. They are set to OPEN
            # explicitly below, so the editor shows the choice they actually
            # had instead of a blank or a silent switch to Block all.
            ("website_policy", "TEXT NOT NULL DEFAULT 'block_all'"),
        ):
            if name not in columns:
                log.info("Adding study_sessions.%s (schema v9).", name)
                self._conn.execute(
                    f"ALTER TABLE study_sessions ADD COLUMN {name} {ddl}"  # noqa: S608
                )
                if name == "website_policy":
                    added_policy = True
        if added_policy:
            updated = self._conn.execute(
                "UPDATE study_sessions SET website_policy='open'"
            ).rowcount
            log.info("Schema v9: %s stored sitting(s) keep Open internet.", updated)
        file_columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(study_file_paths)")}
        for name, ddl in (
            ("library_path", "TEXT NULL"),
            ("source_path", "TEXT NULL"),
            ("digest", "TEXT NULL"),
        ):
            if name not in file_columns:
                log.info("Adding study_file_paths.%s (schema v9).", name)
                self._conn.execute(
                    f"ALTER TABLE study_file_paths ADD COLUMN {name} {ddl}"  # noqa: S608
                )
        self._conn.executescript(_STUDY_V9_DDL)
        self._conn.commit()

    def _seed_settings(self) -> None:
        assert self._conn is not None
        for key, value in DEFAULT_SETTINGS.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES(?, ?, ?)",
                (key, json.dumps(value), utcnow_iso()),
            )
        self._conn.commit()

    # ----------------------------------------------------------------- rules
    def add_rule(self, rule: Rule) -> int:
        rule.validate()
        with self._lock:
            row = rule.to_row()
            cur = self.conn.execute(
                """INSERT INTO rules(name,type,target,executable,extra_executables,domain,
                   daily_limit_seconds,session_limit_seconds,weekly_limit_seconds,
                   warning_seconds,action,mode,schedule,enabled,created_at,updated_at)
                   VALUES(:name,:type,:target,:executable,:extra_executables,:domain,
                   :daily_limit_seconds,:session_limit_seconds,:weekly_limit_seconds,
                   :warning_seconds,:action,:mode,:schedule,:enabled,:now,:now)""",
                {**row, "now": utcnow_iso()},
            )
            self.conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def update_rule(self, rule: Rule) -> None:
        if rule.id is None:
            raise DatabaseError("Cannot update a rule without id.")
        rule.validate()
        with self._lock:
            row = rule.to_row()
            cur = self.conn.execute(
                """UPDATE rules SET name=:name,type=:type,target=:target,executable=:executable,
                   extra_executables=:extra_executables,domain=:domain,
                   daily_limit_seconds=:daily_limit_seconds,session_limit_seconds=:session_limit_seconds,
                   weekly_limit_seconds=:weekly_limit_seconds,
                   warning_seconds=:warning_seconds,action=:action,mode=:mode,schedule=:schedule,
                   enabled=:enabled,updated_at=:now WHERE id=:id""",
                {**row, "now": utcnow_iso()},
            )
            self.conn.commit()
            if cur.rowcount == 0:
                raise DatabaseError(f"No rule with id={rule.id}.")

    def delete_rule(self, rule_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM rules WHERE id=?", (rule_id,))
            self.conn.commit()

    def get_rule(self, rule_id: int) -> Rule | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
            return Rule.from_row(row) if row else None

    def list_rules(self, *, enabled_only: bool = False) -> list[Rule]:
        with self._lock:
            sql = "SELECT * FROM rules"
            if enabled_only:
                sql += " WHERE enabled=1"
            sql += " ORDER BY name"
            return [Rule.from_row(r) for r in self.conn.execute(sql).fetchall()]

    # --------------------------------------------------------- study sessions
    def add_study_session(self, session: StudySession) -> int:
        """Insert one dated sitting; a repeated sitting raises instead of doubling."""
        values = session.to_db_values()
        values.pop("id", None)
        with self._lock:
            try:
                cur = self.conn.execute(
                    """INSERT INTO study_sessions(date,start_time,duration_seconds,subject,
                       name,pdf_path,allowed_apps_json,counted_apps_json,
                       allowed_domains_json,counted_domains_json,website_policy,
                       schedule_id,enabled,plan_fingerprint,created_at,updated_at)
                       VALUES(:date,:start_time,:duration_seconds,:subject,:name,:pdf_path,
                       :allowed_apps_json,:counted_apps_json,
                       :allowed_domains_json,:counted_domains_json,:website_policy,
                       :schedule_id,:enabled,:plan_fingerprint,:now,:now)""",
                    {**values, "now": utcnow_iso()},
                )
            except sqlite3.IntegrityError as exc:
                raise StudySessionDuplicate(
                    f"{session.date} {session.start_time} {session.subject} "
                    f"({session.name}) is already scheduled."
                ) from exc
            self.conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def update_study_session(self, session: StudySession) -> None:
        if session.id is None:
            raise DatabaseError("Cannot update a study session without id.")
        values = session.to_db_values()
        with self._lock:
            try:
                cur = self.conn.execute(
                    """UPDATE study_sessions SET date=:date,start_time=:start_time,
                       duration_seconds=:duration_seconds,subject=:subject,name=:name,
                       pdf_path=:pdf_path,allowed_apps_json=:allowed_apps_json,
                       counted_apps_json=:counted_apps_json,
                       allowed_domains_json=:allowed_domains_json,
                       counted_domains_json=:counted_domains_json,
                       website_policy=:website_policy,
                       schedule_id=:schedule_id,enabled=:enabled,
                       plan_fingerprint=:plan_fingerprint,
                       updated_at=:now WHERE id=:id""",
                    {**values, "now": utcnow_iso()},
                )
            except sqlite3.IntegrityError as exc:
                raise StudySessionDuplicate(
                    f"{session.date} {session.start_time} {session.subject} "
                    f"({session.name}) is already scheduled."
                ) from exc
            self.conn.commit()
            if cur.rowcount == 0:
                raise DatabaseError(f"No study session with id={session.id}.")

    # ------------------------------------------------- study data, all of it
    #: Everything a study plan is made of. Books (`study_file_paths`) and the
    #: page each book was left on (`study_progress`) are NOT study-plan data:
    #: he keeps his library and his place in it when the plans go.
    STUDY_PLAN_TABLES = ("study_sessions", "study_schedules", "study_pauses",
                         "study_activity", "study_exclusions")

    def study_plan_counts(self, today: str | None = None) -> dict[str, int]:
        """What a full wipe would take: plans, sittings ahead, sittings behind."""
        day = today or local_day_str()
        with self._lock:
            plans = self.conn.execute(
                "SELECT COUNT(*) FROM study_schedules").fetchone()[0]
            ahead = self.conn.execute(
                "SELECT COUNT(*) FROM study_sessions WHERE date > ?", (day,)).fetchone()[0]
            behind = self.conn.execute(
                "SELECT COUNT(*) FROM study_sessions WHERE date <= ?", (day,)).fetchone()[0]
            recorded = self.conn.execute(
                """SELECT COUNT(DISTINCT s.pdf_path) FROM study_sessions s
                   JOIN study_progress p ON p.pdf_path = s.pdf_path
                   WHERE s.date <= ?""", (day,)).fetchone()[0]
        return {"plans": int(plans), "ahead": int(ahead), "behind": int(behind),
                "recorded": int(recorded)}

    def delete_all_study_data(self) -> dict[str, int]:
        """Remove every plan and every sitting. Nothing outside study is touched.

        Returns what went, counted per table, so the caller can say it in
        numbers instead of "done".
        """
        removed: dict[str, int] = {}
        with self._lock:
            for table in self.STUDY_PLAN_TABLES:
                try:
                    cur = self.conn.execute(f"DELETE FROM {table}")
                except sqlite3.Error:
                    continue          # a profile older than that table
                removed[table] = int(cur.rowcount if cur.rowcount > 0 else 0)
            self.conn.commit()
        return removed

    def delete_study_session(self, session_id: int) -> bool:
        with self._lock:
            cur = self.conn.execute("DELETE FROM study_sessions WHERE id=?", (session_id,))
            self.conn.commit()
            return cur.rowcount > 0

    def get_study_session(self, session_id: int) -> StudySession | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM study_sessions WHERE id=?", (session_id,)
            ).fetchone()
        return StudySession.from_row(row) if row else None

    def list_study_sessions(
        self,
        *,
        first_day: str | None = None,
        last_day: str | None = None,
        enabled_only: bool = False,
    ) -> list[StudySession]:
        """Sessions in clock order, optionally limited to a range of local days."""
        sql = "SELECT * FROM study_sessions"
        clauses: list[str] = []
        params: list[object] = []
        if first_day is not None:
            clauses.append("date >= ?")
            params.append(first_day)
        if last_day is not None:
            clauses.append("date <= ?")
            params.append(last_day)
        if enabled_only:
            clauses.append("enabled=1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY date, start_time, id"
        with self._lock:
            rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [StudySession.from_row(row) for row in rows]

    def study_sessions_on(self, day: str, *, enabled_only: bool = True) -> list[StudySession]:
        return self.list_study_sessions(first_day=day, last_day=day, enabled_only=enabled_only)

    # -------------------------------------------------------- study schedules
    def add_study_schedule(self, schedule: StudySchedule) -> int:
        values = schedule.to_db_values()
        values.pop("id", None)
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO study_schedules(subject,name,start_time,duration_seconds,
                   recurrence,weekdays_json,start_date,end_date,allowed_apps_json,
                   counted_apps_json,allowed_domains_json,counted_domains_json,
                   website_policy,pdf_path,enabled,created_at,updated_at)
                   VALUES(:subject,:name,:start_time,:duration_seconds,:recurrence,
                   :weekdays_json,:start_date,:end_date,:allowed_apps_json,
                   :counted_apps_json,:allowed_domains_json,:counted_domains_json,
                   :website_policy,:pdf_path,:enabled,:now,:now)""",
                {**values, "now": utcnow_iso()},
            )
            self.conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def update_study_schedule(self, schedule: StudySchedule) -> None:
        if schedule.id is None:
            raise DatabaseError("Cannot update a study schedule without id.")
        values = schedule.to_db_values()
        with self._lock:
            cur = self.conn.execute(
                """UPDATE study_schedules SET subject=:subject,name=:name,
                   start_time=:start_time,duration_seconds=:duration_seconds,
                   recurrence=:recurrence,weekdays_json=:weekdays_json,
                   start_date=:start_date,end_date=:end_date,
                   allowed_apps_json=:allowed_apps_json,counted_apps_json=:counted_apps_json,
                   allowed_domains_json=:allowed_domains_json,
                   counted_domains_json=:counted_domains_json,
                   website_policy=:website_policy,pdf_path=:pdf_path,
                   enabled=:enabled,updated_at=:now WHERE id=:id""",
                {**values, "now": utcnow_iso()},
            )
            self.conn.commit()
            if cur.rowcount == 0:
                raise DatabaseError(f"No study schedule with id={schedule.id}.")

    def delete_study_schedule(self, schedule_id: int, *, keep_history: bool = True,
                              today: str | None = None) -> int:
        """Delete a schedule; returns how many future sittings went with it.

        Sittings that already started (today or earlier) are history and stay,
        unless `keep_history` is False. Their `schedule_id` is nulled by the
        foreign key, so nothing points at a row that no longer exists.

        `today` is the day the caller is acting on; it defaults to the machine's
        own day. `sync_study_schedule` already takes it as a parameter, and for
        the same reason: a caller (and a test) must be able to say which day it
        is instead of inheriting the wall clock, which made this path mean
        different things at midnight.
        """
        today = today or local_day_str(datetime.now().astimezone())
        with self._lock:
            if keep_history:
                cur = self.conn.execute(
                    "DELETE FROM study_sessions WHERE schedule_id=? AND date > ?",
                    (schedule_id, today),
                )
            else:
                cur = self.conn.execute(
                    "DELETE FROM study_sessions WHERE schedule_id=?", (schedule_id,)
                )
            removed = cur.rowcount
            self.conn.execute("DELETE FROM study_schedules WHERE id=?", (schedule_id,))
            self.conn.commit()
            return removed

    def get_study_schedule(self, schedule_id: int) -> StudySchedule | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM study_schedules WHERE id=?", (schedule_id,)
            ).fetchone()
        return StudySchedule.from_row(row) if row else None

    def list_study_schedules(self, *, enabled_only: bool = False) -> list[StudySchedule]:
        sql = "SELECT * FROM study_schedules"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY start_time, id"
        with self._lock:
            rows = self.conn.execute(sql).fetchall()
        return [StudySchedule.from_row(row) for row in rows]

    # ------------------------------------------------------- overlap guard
    def study_overlap(self, session: StudySession) -> StudySession | None:
        """The enabled sitting this one shares a minute with, or None.

        Two sittings over the same minutes cannot both hold the allow-list, so
        the app refuses to create one. This is the guard behind the editor and
        the generator; the plan importer still reports overlaps and imports
        them, because refusing a whole plan over one clash would lose the rest
        of it. See docs/STUDY.md.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM study_sessions WHERE date=? AND enabled=1",
                (session.date,),
            ).fetchall()
        for row in rows:
            other = StudySession.from_row(row)
            if session.id is not None and other.id == session.id:
                continue
            # The same sitting twice is a duplicate, not an overlap: the unique
            # identity index refuses it with the more precise message, so this
            # guard leaves that case to it.
            if (other.date, other.start_time, other.subject, other.name) == (
                session.date, session.start_time, session.subject, session.name
            ):
                continue
            if session.overlaps(other):
                return other
        return None

    def add_study_session_checked(self, session: StudySession) -> int:
        """Insert a sitting, refusing one that overlaps another."""
        clash = self.study_overlap(session)
        if clash is not None:
            raise StudyOverlap(
                f"{session.start_time} {session.subject} runs into "
                f"{clash.start_time} {clash.subject} on {session.date}."
            )
        return self.add_study_session(session)

    def update_study_session_checked(self, session: StudySession) -> None:
        clash = self.study_overlap(session)
        if clash is not None:
            raise StudyOverlap(
                f"{session.start_time} {session.subject} runs into "
                f"{clash.start_time} {clash.subject} on {session.date}."
            )
        self.update_study_session(session)

    # ------------------------------------------------- generated sittings
    def sync_study_schedule(
        self,
        schedule: StudySchedule,
        *,
        today: str,
        horizon_days: int = 56,
        pdf_path: str,
        previous_paths: tuple[str, ...] = (),
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[int, list[str]]:
        """Materialise `schedule` into dated sittings for the next horizon.

        Returns (created, notes). Idempotent: a date that already has this
        schedule's sitting is updated in place rather than duplicated, a future
        sitting whose date no longer matches the rule is removed, and a date
        that would overlap somebody else's sitting is skipped with a note
        instead of being forced in. Sittings that have already started are never
        touched: they are history, and the rule changing today cannot unsit
        yesterday's session.
        """
        assert schedule.id is not None
        from datetime import date as _date, timedelta as _td

        from app.core.study.schedule import sessions_for

        first = _date.fromisoformat(today)
        last = first + _td(days=max(1, int(horizon_days)))
        created = 0
        notes: list[str] = []

        with self._lock:
            existing_rows = self.conn.execute(
                "SELECT * FROM study_sessions WHERE schedule_id=? AND date >= ?",
                (schedule.id, today),
            ).fetchall()
        existing = [StudySession.from_row(row) for row in existing_rows]
        by_day = {session.date: session for session in existing}

        wanted = {
            session.date: session for session in sessions_for(
                schedule, start_day=first, end_day=last, pdf_path=pdf_path)
            if session.date not in excluded
        }
        keep = {str(path) for path in previous_paths if path}

        # 1. drop future generated sittings the rule no longer produces
        for session in existing:
            if session.date not in wanted and session.date > today and session.id is not None:
                self.delete_study_session(session.id)

        # 2. create or refresh the ones it does produce
        for day_text, candidate in wanted.items():
            current = by_day.get(day_text)
            if current is not None and current.id is not None:
                if current.date == today:
                    continue  # today's sitting may already be running
                current.start_time = candidate.start_time
                current.duration_seconds = candidate.duration_seconds
                current.subject = candidate.subject
                current.name = candidate.name
                current.allowed_apps = candidate.allowed_apps
                current.counted_apps = candidate.counted_apps
                current.allowed_domains = candidate.allowed_domains
                current.counted_domains = candidate.counted_domains
                current.website_policy = candidate.website_policy
                current.enabled = candidate.enabled
                if not current.pdf_path or current.pdf_path in keep:
                    current.pdf_path = candidate.pdf_path
                try:
                    self.update_study_session(current)
                except StudySessionDuplicate:
                    continue
                continue
            clash = self.study_overlap(candidate)
            if clash is not None:
                notes.append(
                    f"{day_text}: {candidate.start_time} {candidate.subject} "
                    f"clashes with {clash.start_time} {clash.subject}"
                )
                continue
            try:
                self.add_study_session(candidate)
                created += 1
            except StudySessionDuplicate:
                continue
        return created, notes

    def study_excluded_dates(self) -> frozenset[str]:
        """The days the plan is off, as YYYY-MM-DD strings."""
        with self._lock:
            rows = self.conn.execute("SELECT date FROM study_exclusions").fetchall()
        return frozenset(str(row["date"]) for row in rows)

    def set_study_excluded_dates(self, dates) -> int:
        """Replace the excluded days with `dates`; returns how many there are."""
        cleaned = sorted({str(item).strip() for item in dates or () if str(item).strip()})
        for item in cleaned:
            try:
                _date.fromisoformat(item)
            except ValueError as exc:
                raise ValueError("An excluded day must be YYYY-MM-DD.") from exc
        with self._lock:
            self.conn.execute("DELETE FROM study_exclusions")
            for item in cleaned:
                self.conn.execute(
                    "INSERT OR REPLACE INTO study_exclusions(date, created_at) VALUES(?,?)",
                    (item, utcnow_iso()),
                )
            self.conn.commit()
        return len(cleaned)

    def get_study_file(self, subject: str) -> str | None:
        """The file he pointed this subject at, or None if he never has."""
        with self._lock:
            row = self.conn.execute(
                "SELECT resolved_path FROM study_file_paths WHERE subject=?", (str(subject),)
            ).fetchone()
        return str(row["resolved_path"]) if row else None

    def set_study_file(
        self,
        subject: str,
        path: str,
        label: str = "",
        *,
        library_path: str | None = None,
        source_path: str | None = None,
        digest: str | None = None,
    ) -> None:
        """Remember one subject's file. The plan's own name rides along as a label.

        `path` is what the reader opens: the library copy when there is one.
        `library_path`, `source_path` and `digest` are additive v9 fields, so an
        older build still reads `resolved_path` and finds the same document.
        """
        with self._lock:
            self.conn.execute(
                """INSERT INTO study_file_paths(subject,resolved_path,label,
                   library_path,source_path,digest,updated_at)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT(subject) DO UPDATE SET
                   resolved_path=excluded.resolved_path, label=excluded.label,
                   library_path=COALESCE(excluded.library_path, study_file_paths.library_path),
                   source_path=COALESCE(excluded.source_path, study_file_paths.source_path),
                   digest=COALESCE(excluded.digest, study_file_paths.digest),
                   updated_at=excluded.updated_at""",
                (str(subject), str(path), str(label),
                 None if library_path is None else str(library_path),
                 None if source_path is None else str(source_path),
                 digest, utcnow_iso()),
            )
            self.conn.commit()

    def study_file_list(self) -> list[dict]:
        """Every subject's stored document, in subject order."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM study_file_paths ORDER BY subject"
            ).fetchall()
        return [dict(row) for row in rows]

    def study_subjects(self) -> list[str]:
        """Every subject that has a sitting, book or not."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT DISTINCT subject FROM study_sessions ORDER BY subject"
            ).fetchall()
        return [str(row["subject"]) for row in rows]

    def study_file_info(self, subject: str) -> dict | None:
        """Everything stored about one subject's document, or None."""
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM study_file_paths WHERE subject=?", (str(subject),)
            ).fetchone()
        return dict(row) if row else None

    def study_library_paths(self) -> list[str]:
        """Every library copy the database knows about."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT library_path FROM study_file_paths WHERE library_path IS NOT NULL"
            ).fetchall()
        return [str(row["library_path"]) for row in rows if row["library_path"]]

    # ------------------------------------------------------------- day log
    def add_activity_row(
        self,
        *,
        day: str,
        started: str,
        ended: str,
        seconds: int,
        kind: str,
        name: str,
        title: str = "",
        domain: str = "",
    ) -> None:
        """One stretch of focus, as the day log measured it."""
        with self._lock:
            self._conn.execute(
                """INSERT INTO activity_log(day,started_at,ended_at,seconds,kind,name,title,domain)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    str(day), str(started), str(ended), int(seconds),
                    str(kind), str(name), str(title), str(domain),
                ),
            )
            self._conn.commit()

    # ------------------------------------------------------ category overrides
    def list_category_overrides(self) -> dict[str, str]:
        """What he corrected by hand: `app:<exe>` / `site:<domain>` -> category."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, category FROM category_overrides"
            ).fetchall()
        return {str(row["key"]): str(row["category"]) for row in rows}

    def set_category_override(self, key: str, category: str) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO category_overrides(key, category, updated_at)
                   VALUES(?,?,?)
                   ON CONFLICT(key) DO UPDATE SET
                       category=excluded.category,
                       updated_at=excluded.updated_at""",
                (str(key), str(category), utcnow_iso()),
            )
            self._conn.commit()

    def clear_category_override(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM category_overrides WHERE key=?", (str(key),))
            self._conn.commit()

    def activity_for_day(self, day: str) -> list[dict]:
        """Every stretch recorded for one local day, earliest first.

        A day older than the detail window has no stretches left, only its
        folded totals: those come back as one row per item with no start or
        end, so the day still answers "what did I use" without inventing times.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM activity_log WHERE day=? ORDER BY started_at",
                (str(day),),
            ).fetchall()
            if rows:
                # Time Manager's own window and tray are never usage, not even
                # in rows recorded before it stopped sampling itself.
                from app.core.tracking.daylog import is_own_app

                return [dict(row) for row in rows if not is_own_app(row["name"])]
            folded = self._conn.execute(
                """SELECT day, kind, name, seconds FROM activity_daily
                   WHERE day=? ORDER BY seconds DESC""",
                (str(day),),
            ).fetchall()
        return [
            {"day": row["day"], "kind": row["kind"], "name": row["name"],
             "seconds": int(row["seconds"]), "started_at": "", "ended_at": "",
             "title": "", "domain": ""}
            for row in folded
        ]

    def activity_days(self, limit: int = 30) -> list[str]:
        """The days that have anything recorded, newest first (both stores)."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT day FROM (
                       SELECT DISTINCT day FROM activity_log
                       UNION SELECT day FROM activity_daily)
                   ORDER BY day DESC LIMIT ?""",
                (int(limit),),
            ).fetchall()
        return [str(row["day"]) for row in rows]

    def prune_activity(self, keep_days: int = 30) -> int:
        """Drop rows older than the newest `keep_days` days; returns the count.

        Counted in days that have rows, not calendar days, so a fortnight away
        from the machine does not silently delete everything on the first run
        back.
        """
        days = self.activity_days(limit=max(1, int(keep_days)) + 1)
        if len(days) <= keep_days:
            return 0
        cutoff = days[int(keep_days) - 1]
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM activity_log WHERE day < ?", (cutoff,),
            )
            self._conn.commit()
        return int(cursor.rowcount or 0)

    def compact_activity(self, detail_days: int = 30, keep_days: int = 400) -> dict:
        """Fold days older than `detail_days` into per-day totals.

        The detail of the last `detail_days` days stays exactly as recorded -
        stretches with their window titles and domains. Anything older is
        summed into `activity_daily`, one row per day per kind per name, and
        the detail rows are dropped: that is where a year of history stops
        costing a year of stretches. Days older than `keep_days` leave the
        totals too, so the horizon is rolling rather than endless.

        Idempotent, and safe to run on every launch: a day is only folded once,
        because folding deletes the rows it folded.
        """
        assert self._conn is not None
        counts = {"folded_days": 0, "rows": 0, "dropped_days": 0}
        detail_days = max(1, int(detail_days))
        keep_days = max(detail_days, int(keep_days))
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT day FROM activity_log ORDER BY day DESC"
            ).fetchall()
        days = [str(row["day"]) for row in rows]
        if not days:
            # Nothing in detail: there is nothing to fold, and the horizon still
            # has to roll, so the oldest folded day goes when a year is up.
            self._drop_folded_before(keep_days)
            return counts
        newest = days[0]
        detail_cutoff = _shift_day(newest, -(detail_days - 1))
        keep_cutoff = _shift_day(newest, -(keep_days - 1))
        with self._lock:
            old_days = [day for day in days if day < detail_cutoff]
            for day in old_days:
                rows = self._conn.execute(
                    """SELECT kind, name, SUM(seconds) AS seconds FROM activity_log
                       WHERE day=? GROUP BY kind, name""",
                    (day,),
                ).fetchall()
                for row in rows:
                    self._conn.execute(
                        """INSERT INTO activity_daily(day, kind, name, seconds)
                           VALUES(?,?,?,?)
                           ON CONFLICT(day, kind, name)
                           DO UPDATE SET seconds = seconds + excluded.seconds""",
                        (day, str(row["kind"]), str(row["name"]), int(row["seconds"])),
                    )
                self._conn.execute("DELETE FROM activity_log WHERE day=?", (day,))
                counts["folded_days"] += 1
                counts["rows"] += len(rows)
            dropped = self._conn.execute(
                "DELETE FROM activity_daily WHERE day < ?", (keep_cutoff,),
            )
            counts["dropped_days"] = int(dropped.rowcount or 0)
            self._conn.commit()
        if counts["folded_days"]:
            log.info("Folded %s day(s) of detail into per-day totals.",
                     counts["folded_days"])
        return counts

    def _drop_folded_before(self, keep_days: int) -> int:
        """Roll the horizon when there is no detail left to date it by."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(day) AS last FROM activity_daily"
            ).fetchone()
            if row is None or row["last"] is None:
                return 0
            cutoff = _shift_day(str(row["last"]), -(max(1, int(keep_days)) - 1))
            cursor = self._conn.execute(
                "DELETE FROM activity_daily WHERE day < ?", (cutoff,),
            )
            self._conn.commit()
        return int(cursor.rowcount or 0)

    def activity_totals(self, first_day: str, last_day: str) -> list[dict]:
        """Per-day, per-kind, per-name totals across a closed range of days.

        Both stores answer here - the detail for the recent days and the
        folded totals for the older ones - so a caller never has to know which
        side of the thirty-day line a day falls on.
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT day, kind, name, SUM(seconds) AS seconds FROM activity_log
                   WHERE day BETWEEN ? AND ? GROUP BY day, kind, name""",
                (str(first_day), str(last_day)),
            ).fetchall()
            old = self._conn.execute(
                """SELECT day, kind, name, seconds FROM activity_daily
                   WHERE day BETWEEN ? AND ?""",
                (str(first_day), str(last_day)),
            ).fetchall()
        from app.core.tracking.daylog import is_own_app

        return [dict(row) for row in rows + old if not is_own_app(row["name"])]

    def activity_year_bounds(self) -> tuple[str | None, str | None]:
        """The oldest and newest days with anything recorded, from both stores."""
        with self._lock:
            row = self._conn.execute(
                """SELECT MIN(day) AS first, MAX(day) AS last FROM (
                       SELECT day FROM activity_log
                       UNION ALL SELECT day FROM activity_daily)"""
            ).fetchone()
        if row is None or row["first"] is None:
            return None, None
        return str(row["first"]), str(row["last"])

    def record_session_day(self, session_key: str, *, day: str, subject: str,
                           seconds: int) -> None:
        """Store what one completed sitting counted, once per sitting.

        Keyed by the sitting, so a sitting that completes twice rewrites its
        row instead of adding to it, and deleting the sitting afterwards does
        not change the history the stats read.
        """
        with self._lock:
            self._conn.execute(
                """INSERT INTO study_session_days(session_key, day, subject, seconds, updated_at)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(session_key)
                   DO UPDATE SET day=excluded.day, subject=excluded.subject,
                                 seconds=excluded.seconds, updated_at=excluded.updated_at""",
                (str(session_key), str(day), str(subject), int(seconds), utcnow_iso()),
            )
            self._conn.commit()

    def study_days(self, first_day: str | None = None,
                   last_day: str | None = None) -> dict[str, dict[str, int]]:
        """Study seconds per day per subject, from the per-sitting rows."""
        query = "SELECT day, subject, SUM(seconds) AS seconds FROM study_session_days"
        args: list[str] = []
        if first_day and last_day:
            query += " WHERE day BETWEEN ? AND ?"
            args = [str(first_day), str(last_day)]
        query += " GROUP BY day, subject"
        with self._lock:
            rows = self._conn.execute(query, tuple(args)).fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            out.setdefault(str(row["day"]), {})[str(row["subject"])] = int(row["seconds"])
        return out

    def clear_activity(self) -> int:
        """Forget the whole day log; returns how many rows went.

        Both stores: the detail of the last thirty days and the folded totals
        behind it, so "clear" means the history is gone rather than only its
        recent part.
        """
        with self._lock:
            cursor = self._conn.execute("DELETE FROM activity_log")
            total = int(cursor.rowcount or 0)
            cursor = self._conn.execute("DELETE FROM activity_daily")
            total += int(cursor.rowcount or 0)
            self._conn.commit()
        return total

    # ------------------------------------------------------- study questions
    def study_questions(self, subject: str | None = None) -> list[dict]:
        """Every stored question, or one subject's, in file order."""
        with self._lock:
            if subject is None:
                rows = self._conn.execute(
                    "SELECT * FROM study_questions ORDER BY subject, id"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM study_questions WHERE subject=? ORDER BY id",
                    (str(subject),),
                ).fetchall()
        return [dict(row) for row in rows]

    def replace_study_questions(self, subject: str, rows: list[dict]) -> int:
        """Store one subject's questions, keeping the ids of the ones that stayed.

        A question is the same question when its range and its text are the
        same. That row is updated in place, so the answers already written
        against it stay where they are; a row the file no longer has is
        deleted, and its answers go with it.
        """
        subject = str(subject)
        with self._lock:
            existing = {
                (int(row["page_from"] or 0), int(row["page_to"] or 0), str(row["text"])): int(row["id"])
                for row in self._conn.execute(
                    "SELECT id, page_from, page_to, text FROM study_questions WHERE subject=?",
                    (subject,),
                ).fetchall()
            }
            kept: set[int] = set()
            now = utcnow_iso()
            for row in rows:
                key = (
                    int(row.get("page_from") or 0),
                    int(row.get("page_to") or 0),
                    str(row.get("text") or ""),
                )
                found = existing.get(key)
                if found is not None:
                    kept.add(found)
                    self._conn.execute(
                        "UPDATE study_questions SET answer=? WHERE id=?",
                        (str(row.get("answer") or ""), found),
                    )
                    continue
                cursor = self._conn.execute(
                    """INSERT INTO study_questions(subject,page_from,page_to,text,answer,created_at)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        subject,
                        row.get("page_from"),
                        row.get("page_to"),
                        str(row.get("text") or ""),
                        str(row.get("answer") or ""),
                        now,
                    ),
                )
                kept.add(int(cursor.lastrowid))
            gone = [row_id for row_id in existing.values() if row_id not in kept]
            for row_id in gone:
                self._conn.execute("DELETE FROM study_answers WHERE question_id=?", (row_id,))
                self._conn.execute("DELETE FROM study_questions WHERE id=?", (row_id,))
            self._conn.commit()
        return len(kept)

    def answered_question_ids(self, subject: str | None = None) -> set[int]:
        """Every question he has answered at least once, for one subject or all."""
        with self._lock:
            if subject is None:
                rows = self._conn.execute(
                    "SELECT DISTINCT question_id FROM study_answers"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT DISTINCT a.question_id FROM study_answers a
                       JOIN study_questions q ON q.id = a.question_id
                       WHERE q.subject=?""",
                    (str(subject),),
                ).fetchall()
        return {int(row["question_id"]) for row in rows}

    def study_answers(self, session_key: str) -> dict[int, str]:
        """What he answered in one sitting, keyed by question id."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT question_id, answer FROM study_answers WHERE session_key=?",
                (str(session_key),),
            ).fetchall()
        return {int(row["question_id"]): str(row["answer"]) for row in rows}

    def save_study_answer(
        self,
        question_id: int,
        session_key: str,
        answer: str,
        *,
        date: str = "",
        start: str = "",
        subject: str = "",
        name: str = "",
    ) -> None:
        """Remember one answer against the sitting that was running.

        The sitting's own fields are copied in beside the key: an answer stays
        readable after the sitting is deleted or the plan is replaced, which is
        the whole point of keeping it.
        """
        with self._lock:
            self._conn.execute(
                """INSERT INTO study_answers(question_id,session_key,session_date,
                   session_start,session_subject,session_name,answer,updated_at)
                   VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(question_id,session_key)
                   DO UPDATE SET answer=excluded.answer, updated_at=excluded.updated_at""",
                (
                    int(question_id), str(session_key), str(date), str(start),
                    str(subject), str(name), str(answer), utcnow_iso(),
                ),
            )
            self._conn.commit()

    def move_study_progress(self, old_path: str, new_path: str) -> bool:
        """Carry the page he stopped at from one copy of a file to another.

        Used when an older profile's picked path is copied into the library: the
        progress row follows the document instead of being orphaned.
        """
        if str(old_path) == str(new_path):
            return False
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM study_progress WHERE pdf_path=?", (str(old_path),)
            ).fetchone()
            if row is None:
                return False
            existing = self.conn.execute(
                "SELECT * FROM study_progress WHERE pdf_path=?", (str(new_path),)
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    "UPDATE study_progress SET pdf_path=? WHERE pdf_path=?",
                    (str(new_path), str(old_path)),
                )
            else:
                # Both exist: keep the furthest page, drop the duplicate row.
                keep = max(int(existing["last_page"]), int(row["last_page"]))
                self.conn.execute(
                    "UPDATE study_progress SET last_page=?, updated_at=? WHERE pdf_path=?",
                    (keep, utcnow_iso(), str(new_path)),
                )
                self.conn.execute(
                    "DELETE FROM study_progress WHERE pdf_path=?", (str(old_path),)
                )
            self.conn.commit()
            return True

    def get_study_activity(self, session_key: str) -> dict[str, int]:
        """Seconds per classification for one sitting (zeros when new)."""
        with self._lock:
            row = self.conn.execute(
                "SELECT active_seconds,passive_seconds,away_seconds FROM study_activity "
                "WHERE session_key=?", (str(session_key),)
            ).fetchone()
        if not row:
            return {"active_seconds": 0, "passive_seconds": 0, "away_seconds": 0}
        return {
            "active_seconds": int(row["active_seconds"]),
            "passive_seconds": int(row["passive_seconds"]),
            "away_seconds": int(row["away_seconds"]),
        }

    def list_study_activity(self) -> dict[str, dict[str, int]]:
        """Every stored sitting's totals, keyed the way sessions are keyed."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT session_key,active_seconds,passive_seconds,away_seconds "
                "FROM study_activity"
            ).fetchall()
        return {
            str(row["session_key"]): {
                "active_seconds": int(row["active_seconds"]),
                "passive_seconds": int(row["passive_seconds"]),
                "away_seconds": int(row["away_seconds"]),
            }
            for row in rows
        }

    def set_study_activity(self, session_key: str, totals: dict[str, int]) -> None:
        """Replace one sitting's totals (the machine holds the running sum)."""
        with self._lock:
            self.conn.execute(
                """INSERT INTO study_activity(session_key,active_seconds,passive_seconds,
                   away_seconds,updated_at) VALUES(?,?,?,?,?)
                   ON CONFLICT(session_key) DO UPDATE SET
                   active_seconds=excluded.active_seconds,
                   passive_seconds=excluded.passive_seconds,
                   away_seconds=excluded.away_seconds,
                   updated_at=excluded.updated_at""",
                (str(session_key), int(totals.get("active_seconds", 0)),
                 int(totals.get("passive_seconds", 0)),
                 int(totals.get("away_seconds", 0)), utcnow_iso()),
            )
            self.conn.commit()

    def move_study_history(self, old_key: str, new_key: str) -> bool:
        """Carry a sitting's totals and frozen time to its new key.

        An edit that moves a sitting from 16:00 to 16:20 is the same sitting,
        so its focus history and any pause or wait it carries belong to it, not
        to the clock time it used to have. The old key is left empty, and the
        caller audits the move.
        """
        if old_key == new_key:
            return False
        moved = False
        with self._lock:
            activity = self.conn.execute(
                """SELECT active_seconds,passive_seconds,away_seconds
                   FROM study_activity WHERE session_key=?""", (str(old_key),),
            ).fetchone()
            state = self.conn.execute(
                """SELECT paused_seconds,paused_since,waited_seconds,break_ends_at,
                          started_at,seen_at,skipped_at,paused_manual
                   FROM study_pauses WHERE session_key=?""", (str(old_key),),
            ).fetchone()
            if activity is not None:
                target = self.conn.execute(
                    """SELECT active_seconds,passive_seconds,away_seconds
                       FROM study_activity WHERE session_key=?""", (str(new_key),),
                ).fetchone()
                self.conn.execute(
                    """INSERT INTO study_activity(session_key,active_seconds,
                       passive_seconds,away_seconds,updated_at)
                       VALUES(?,?,?,?,?) ON CONFLICT(session_key) DO UPDATE SET
                       active_seconds=excluded.active_seconds,
                       passive_seconds=excluded.passive_seconds,
                       away_seconds=excluded.away_seconds,
                       updated_at=excluded.updated_at""",
                    (str(new_key),
                     int(activity["active_seconds"]) + (int(target["active_seconds"]) if target else 0),
                     int(activity["passive_seconds"]) + (int(target["passive_seconds"]) if target else 0),
                     int(activity["away_seconds"]) + (int(target["away_seconds"]) if target else 0),
                     utcnow_iso()),
                )
                self.conn.execute("DELETE FROM study_activity WHERE session_key=?",
                                  (str(old_key),))
                moved = True
            if state is not None:
                existing = self.conn.execute(
                    "SELECT 1 FROM study_pauses WHERE session_key=?", (str(new_key),)
                ).fetchone()
                if existing is None:
                    self.conn.execute(
                        """INSERT INTO study_pauses(session_key,paused_seconds,
                           paused_since,waited_seconds,break_ends_at,started_at,
                           seen_at,skipped_at,paused_manual,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (str(new_key), int(state["paused_seconds"]), state["paused_since"],
                         int(state["waited_seconds"]), state["break_ends_at"],
                         state["started_at"], state["seen_at"], state["skipped_at"],
                         int(state["paused_manual"] or 0), utcnow_iso()),
                    )
                self.conn.execute("DELETE FROM study_pauses WHERE session_key=?",
                                  (str(old_key),))
                moved = True
            self.conn.commit()
        return moved

    def get_study_state(self, session_key: str) -> StudyPauseState:
        """One sitting's frozen time (zeros when nothing was ever recorded)."""
        with self._lock:
            row = self.conn.execute(
                """SELECT paused_seconds,paused_since,waited_seconds,break_ends_at,
                          started_at,seen_at,skipped_at,paused_manual
                   FROM study_pauses WHERE session_key=?""",
                (str(session_key),),
            ).fetchone()
        if not row:
            return StudyPauseState()
        return _study_state(row)

    def set_study_state(self, session_key: str, state: StudyPauseState) -> None:
        """Write a sitting's frozen time whole: nothing here is partial."""
        with self._lock:
            self.conn.execute(
                """INSERT INTO study_pauses(session_key,paused_seconds,paused_since,
                                            waited_seconds,break_ends_at,started_at,
                                            seen_at,skipped_at,paused_manual,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_key) DO UPDATE SET
                   paused_seconds=excluded.paused_seconds,
                   paused_since=excluded.paused_since,
                   waited_seconds=excluded.waited_seconds,
                   break_ends_at=excluded.break_ends_at,
                   started_at=excluded.started_at,
                   seen_at=excluded.seen_at,
                   skipped_at=excluded.skipped_at,
                   paused_manual=excluded.paused_manual,
                   updated_at=excluded.updated_at""",
                (str(session_key), max(0, int(state.paused_seconds)), state.paused_since,
                 max(0, int(state.waited_seconds)), state.break_ends_at,
                 state.started_at, state.seen_at, state.skipped_at,
                 1 if state.paused_manual else 0, utcnow_iso()),
            )
            self.conn.commit()

    def clear_study_state(self, session_key: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM study_pauses WHERE session_key=?", (str(session_key),))
            self.conn.commit()

    def list_study_states(self) -> dict[str, StudyPauseState]:
        """Every stored sitting state, keyed the way sessions are keyed."""
        with self._lock:
            rows = self.conn.execute(
                """SELECT session_key,paused_seconds,paused_since,waited_seconds,
                          break_ends_at,started_at,seen_at,skipped_at,paused_manual
                   FROM study_pauses"""
            ).fetchall()
        return {str(row["session_key"]): _study_state(row) for row in rows}

    def get_study_page(self, pdf_path: str) -> int | None:
        """The page he last reached in this file, or None if he never opened it."""
        with self._lock:
            row = self.conn.execute(
                "SELECT last_page FROM study_progress WHERE pdf_path=?", (str(pdf_path),)
            ).fetchone()
        return int(row["last_page"]) if row else None

    def set_study_page(self, pdf_path: str, subject: str, page: int) -> None:
        """Remember one page. A reader reports often; this is an upsert."""
        page = int(page)
        if page < 1:
            raise DatabaseError("A page number starts at 1.")
        with self._lock:
            self.conn.execute(
                """INSERT INTO study_progress(pdf_path,subject,last_page,updated_at)
                   VALUES(?,?,?,?) ON CONFLICT(pdf_path) DO UPDATE SET
                   subject=excluded.subject, last_page=excluded.last_page,
                   updated_at=excluded.updated_at""",
                (str(pdf_path), str(subject), page, utcnow_iso()),
            )
            self.conn.commit()

    def count_study_sessions(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM study_sessions").fetchone()
        return int(row["n"] or 0) if row else 0

    # ---------------------------------------------------------------- sessions
    def open_session(
        self, rule_id: int, session_type: str = "FOREGROUND", started_at: str | None = None
    ) -> int:
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO usage_sessions(rule_id,started_at,monotonic_start,session_type,completed)
                   VALUES(?,?,?,?,0)""",
                (rule_id, started_at or utcnow_iso(), monotonic(), session_type),
            )
            self.conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def heartbeat_session(self, session_id: int, duration_seconds: int) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE usage_sessions SET duration_seconds=? WHERE id=? AND completed=0",
                (max(0, int(duration_seconds)), session_id),
            )
            self.conn.commit()

    def close_session(self, session_id: int, duration_seconds: int) -> None:
        """Idempotent close: second call is a no-op (no double counting)."""
        with self._lock:
            self.conn.execute(
                """UPDATE usage_sessions SET ended_at=?, duration_seconds=?, completed=1
                   WHERE id=? AND completed=0""",
                (utcnow_iso(), max(0, int(duration_seconds)), session_id),
            )
            self.conn.commit()

    def open_sessions(self) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM usage_sessions WHERE completed=0 ORDER BY started_at"
            ).fetchall()

    def recover_open_sessions(self, cutoff_iso: str | None = None) -> int:
        """Crash recovery: close rows left open by an unclean shutdown.

        Duration is capped at already-heartbeated value (never grows during
        recovery, so no double count). Returns number of rows recovered.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT id FROM usage_sessions WHERE completed=0"
            ).fetchall()
            ended = cutoff_iso or utcnow_iso()
            for r in rows:
                self.conn.execute(
                    """UPDATE usage_sessions SET ended_at=?, completed=1,
                       created_from_recovery=1 WHERE id=? AND completed=0""",
                    (ended, r["id"]),
                )
            self.conn.commit()
            return len(rows)

    # ------------------------------------------------------------ daily usage
    def add_daily(self, rule_id: int, day: str, seconds: int) -> int:
        """Increment today's aggregate; returns the new total."""
        with self._lock:
            self.conn.execute(
                """INSERT INTO daily_usage(rule_id,day,total_seconds,updated_at)
                   VALUES(?,?,?,?) ON CONFLICT(rule_id,day) DO UPDATE SET
                   total_seconds=daily_usage.total_seconds+excluded.total_seconds,
                   updated_at=excluded.updated_at""",
                (rule_id, day, max(0, int(seconds)), utcnow_iso()),
            )
            row = self.conn.execute(
                "SELECT total_seconds FROM daily_usage WHERE rule_id=? AND day=?",
                (rule_id, day),
            ).fetchone()
            self.conn.commit()
            return int(row["total_seconds"]) if row else 0

    def get_daily(self, rule_id: int, day: str) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT total_seconds FROM daily_usage WHERE rule_id=? AND day=?",
                (rule_id, day),
            ).fetchone()
            return int(row["total_seconds"]) if row else 0

    def usage_by_rule_on(self, day: str) -> dict[int, int]:
        """Seconds recorded per rule on one local day.

        Empty means no history for that day (a fresh install has no yesterday),
        which the UI must show as "nothing recorded", never as zero usage.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT rule_id, total_seconds FROM daily_usage WHERE day=?", (day,)
            ).fetchall()
        return {int(row["rule_id"]): int(row["total_seconds"]) for row in rows}

    def usage_by_rule_between(self, first_day: str, last_day: str) -> dict[int, int]:
        """Seconds per rule across a closed range of local days (inclusive)."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT rule_id, SUM(total_seconds) AS total FROM daily_usage "
                "WHERE day >= ? AND day <= ? GROUP BY rule_id",
                (first_day, last_day),
            ).fetchall()
        return {int(row["rule_id"]): int(row["total"] or 0) for row in rows}

    def usage_days(self, first_day: str, last_day: str) -> dict[str, int]:
        """Total seconds per local day across every rule.

        A day with no row is absent rather than zero: the reports screen has to
        tell "nothing was recorded" apart from "nothing was used".
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT day, SUM(total_seconds) AS total FROM daily_usage "
                "WHERE day >= ? AND day <= ? GROUP BY day",
                (first_day, last_day),
            ).fetchall()
        return {str(row["day"]): int(row["total"] or 0) for row in rows}

    def enforcement_by_rule_between(
        self, first_day: str, last_day: str
    ) -> dict[int, int]:
        """How many enforcement actions each rule took across a day range."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT rule_id, COUNT(*) AS n FROM enforcement_log "
                "WHERE day >= ? AND day <= ? GROUP BY rule_id",
                (first_day, last_day),
            ).fetchall()
        return {int(row["rule_id"]): int(row["n"] or 0) for row in rows}

    def rebuild_daily(self, rule_id: int, day: str) -> int:
        """Recompute one aggregate from sessions (self-heal)."""
        with self._lock:
            row = self.conn.execute(
                """SELECT COALESCE(SUM(duration_seconds),0) AS t FROM usage_sessions
                   WHERE rule_id=? AND substr(started_at,1,10)=substr(?,1,10)""",
                (rule_id, day),
            ).fetchone()
            # NOTE: sessions store UTC; day keys are local. Exact rebuild needs
            # local-day attribution at write time (Phase 2 tracker splits
            # midnight-spanning sessions). This is a coarse fallback.
            total = int(row["t"]) if row else 0
            self.conn.execute(
                """INSERT INTO daily_usage(rule_id,day,total_seconds,updated_at)
                   VALUES(?,?,?,?) ON CONFLICT(rule_id,day) DO UPDATE SET
                   total_seconds=excluded.total_seconds, updated_at=excluded.updated_at""",
                (rule_id, day, total, utcnow_iso()),
            )
            self.conn.commit()
            return total

    # ------------------------------------------------------------------ state
    def get_state(self, rule_id: int) -> tuple[str, RuleState, frozenset[int]] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT day,state,warned_thresholds FROM enforcement_state WHERE rule_id=?",
                (rule_id,),
            ).fetchone()
            if not row:
                return None
            return (
                row["day"],
                RuleState(row["state"]),
                frozenset(json.loads(row["warned_thresholds"] or "[]")),
            )

    def put_state(
        self, rule_id: int, day: str, state: RuleState, warned: frozenset[int] | set[int]
    ) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO enforcement_state(rule_id,day,state,warned_thresholds,updated_at)
                   VALUES(?,?,?,?,?) ON CONFLICT(rule_id) DO UPDATE SET day=excluded.day,
                   state=excluded.state, warned_thresholds=excluded.warned_thresholds,
                   updated_at=excluded.updated_at""",
                (rule_id, day, state.value, json.dumps(sorted(warned)), utcnow_iso()),
            )
            self.conn.commit()

    # --------------------------------------------------------------- settings
    def get_setting(self, key: str, default: object = None) -> object:
        with self._lock:
            row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: object) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, json.dumps(value), utcnow_iso()),
            )
            self.conn.commit()

    # ------------------------------------------------------------------ misc
    def log_browser_event(self, browser: str, domain: str, active: bool) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO browser_events(browser,domain,active,received_at,monotonic_at)
                   VALUES(?,?,?,?,?)""",
                (browser, domain, 1 if active else 0, utcnow_iso(), monotonic()),
            )
            self.conn.commit()

    def log_clock(self, note: str | None) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO clock_log(recorded_at,monotonic,note) VALUES(?,?,?)",
                (utcnow_iso(), monotonic(), note),
            )
            self.conn.commit()

    # ------------------------------------------------------ enforcement audit
    def log_enforcement(
        self,
        rule_id: int,
        day: str,
        action: str,
        mode: str,
        outcome: str,
        detail: str | None = None,
        created_at: str | None = None,
    ) -> int:
        """Record one enforcement action/attempt (see schema.sql v2).

        `created_at` may be supplied for imports, demos and tests that run on a
        fake clock; production callers omit it and get the real wall clock.
        """
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO enforcement_log(rule_id,day,action,mode,outcome,detail,
                   created_at,monotonic_at) VALUES(?,?,?,?,?,?,?,?)""",
                (rule_id, day, action, mode, outcome, detail,
                 created_at or utcnow_iso(), monotonic()),
            )
            self.conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def list_enforcement(self, day: str | None = None, limit: int = 200) -> list[sqlite3.Row]:
        with self._lock:
            if day is None:
                return self.conn.execute(
                    "SELECT * FROM enforcement_log ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return self.conn.execute(
                """SELECT * FROM enforcement_log WHERE day=? ORDER BY id DESC LIMIT ?""",
                (day, limit),
            ).fetchall()

    # ------------------------------------------------------------ agent audit
    def log_audit(
        self,
        kind: str,
        severity: str,
        detail: str | None = None,
        *,
        recorded_at: str | None = None,
        mono: float | None = None,
    ) -> int:
        """Record one security/lifecycle event (schema v3, Phase 7).

        Timestamps default to the real clock; tests and fake-clock callers may
        supply `recorded_at`/`mono` so audit rows line up with simulated time.
        """
        if severity not in ("info", "warning", "critical"):
            raise ValueError(f"unknown audit severity: {severity!r}")
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO agent_audit(recorded_at,monotonic,kind,severity,detail)
                   VALUES(?,?,?,?,?)""",
                (recorded_at or utcnow_iso(),
                 monotonic() if mono is None else mono,
                 kind, severity, detail),
            )
            self.conn.commit()
            return int(cur.lastrowid or 0)

    def list_audit(self, limit: int = 200, kind: str | None = None) -> list[sqlite3.Row]:
        with self._lock:
            if kind is None:
                return self.conn.execute(
                    "SELECT * FROM agent_audit ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return self.conn.execute(
                "SELECT * FROM agent_audit WHERE kind=? ORDER BY id DESC LIMIT ?",
                (kind, limit),
            ).fetchall()

    def last_audit_of(self, kinds: tuple[str, ...]) -> sqlite3.Row | None:
        """Most recent audit row whose kind is in `kinds` (lifecycle lookups)."""
        marks = ",".join("?" for _ in kinds)
        with self._lock:
            return self.conn.execute(
                f"SELECT * FROM agent_audit WHERE kind IN ({marks}) "  # noqa: S608
                "ORDER BY id DESC LIMIT 1",
                tuple(kinds),
            ).fetchone()


    def backup(self, dest_dir: str | Path, keep: int = 7) -> Path | None:
        """Copy the DB file to `dest_dir` (call when idle); prune old copies."""
        with self._lock:
            dest = Path(dest_dir)
            dest.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                return None
            # Checkpoint WAL so the backup is self-contained.
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                log.warning("WAL checkpoint failed; backing up anyway.", exc_info=True)
            stamp = utcnow_iso().replace(":", "-").split(".")[0]
            target = dest / f"timemanager-{stamp}.db"
            shutil.copy2(self.path, target)
            copies = sorted(dest.glob("timemanager-*.db"))
            for old in copies[:-keep]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return target


def _study_state(row) -> StudyPauseState:
    """A study_pauses row as the state model."""
    keys = row.keys() if hasattr(row, "keys") else ()
    return StudyPauseState(
        paused_seconds=int(row["paused_seconds"] or 0),
        paused_since=str(row["paused_since"]) if row["paused_since"] else None,
        waited_seconds=int(row["waited_seconds"] or 0),
        break_ends_at=str(row["break_ends_at"]) if row["break_ends_at"] else None,
        # A row read by an older query, or one written before schema v10, has
        # no start: the sitting has not begun under a sequence, which is what
        # an absent value means everywhere else.
        started_at=(str(row["started_at"]) if "started_at" in keys and row["started_at"]
                    else None),
        seen_at=(str(row["seen_at"]) if "seen_at" in keys and row["seen_at"] else None),
        skipped_at=(str(row["skipped_at"]) if "skipped_at" in keys and row["skipped_at"]
                    else None),
        paused_manual=bool(row["paused_manual"]) if "paused_manual" in keys
        and row["paused_manual"] else False,
    )
