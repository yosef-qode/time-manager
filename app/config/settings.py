"""App settings: JSON file in the user profile + well-known paths.

Windows: %APPDATA%\\TimeManager\\{config.json, agent_token, timemanager.db}
Other OS (dev/tests): $XDG_CONFIG_HOME or ~/.config/TimeManager/...

The secret IPC token lives in `agent_token` (created once, 32 random bytes
hex). It is NEVER logged.
"""

from __future__ import annotations

#: The face a profile that never chose one gets. Bundled in
#: assets/fonts; `app.ui.qt.fonts` owns applying it and this module owns
#: the name, so the database layer can set the default without importing Qt.
DEFAULT_FONT_KEY = "ibm_plex_sans_arabic"

import json
import logging
import os
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path

from app.i18n import normalize_language

log = logging.getLogger(__name__)

APP_NAME = "TimeManager"
IPC_DEFAULT_PORT = 17846

#: The three shipped themes. The value lives in config.json; the colours live
#: in app/ui/qt/theme.py, so the config layer stays Qt-free.
THEME_CHOICES = ("airy", "navy", "fluent")
DEFAULT_THEME = "navy"
#: Builds before the three themes stored these; map them once, on read.
_LEGACY_THEMES = {"light": "airy", "dark": "navy", "system": DEFAULT_THEME}


def migrate_theme(choice: object) -> str:
    """A stored theme, old or new, to one of the three shipped ones."""
    if isinstance(choice, str) and choice in THEME_CHOICES:
        return choice
    if isinstance(choice, str) and choice in _LEGACY_THEMES:
        return _LEGACY_THEMES[choice]
    return DEFAULT_THEME


def app_dir() -> Path:
    if os.name == "nt":
        # `os.environ.get(..., default)` would evaluate Path.home() even when
        # APPDATA is set: pointless, and it can raise on a profile with no
        # resolvable home directory.
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_NAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / APP_NAME


def profile_dir() -> Path:
    """Directory holding the database, token, config and backups."""
    return app_dir()


def default_db_path() -> Path:
    return app_dir() / "timemanager.db"


def token_path() -> Path:
    return app_dir() / "agent_token"


def config_path() -> Path:
    return app_dir() / "config.json"


@dataclass
class AppSettings:
    """Process-level choices: the ones needed before a profile is open.

    One live store per setting, and this file is the store for the few the
    first paint and the launcher need: theme and language (the first frame
    must already be right), start with Windows, start minimised, the IPC port
    (0 = let the OS choose, for the demo and the tests), the database path and
    the watchdog opt-in.

    Every *behavioural* knob the engine reads - monitoring interval, website
    grace and staleness, the idle and background graces, the close timeout,
    the allow-lists - lives in the database settings table, because that is
    where AgentService, the monitor and the rules read it. This class used to
    carry copies of several of them (monitoring_interval,
    website_grace_seconds, website_stale_seconds, strict_relaunch_guard_seconds,
    default_warning_seconds). Nothing read those copies, so editing config.json
    changed no behaviour while looking authoritative, and the Settings dialog
    wrote the monitoring interval into the dead copy: the control did nothing.
    The copies are gone. A knob belongs to exactly one store, and this
    docstring says which.
    """

    theme: str = DEFAULT_THEME  # airy|navy|fluent
    language: str = "en"
    #: On by default: he asked for the agent to come back after a login, and a
    #: limit that is not running is a limit that does not hold. The switch
    #: stays in Settings, and turning it off deletes the Run entry.
    launch_at_startup: bool = True
    #: The portable build adds itself to the Start menu on first run.
    #: Per-user only, and turning it off removes the shortcut.
    start_menu_shortcut: bool = True
    #: The desktop icon, kept by the app: rewritten on every launch so an
    #: update cannot leave it pointing at a folder that is gone, and put back
    #: if it was lost. Turning it off removes it.
    desktop_shortcut: bool = True
    start_minimized: bool = False
    notifications_enabled: bool = True
    ipc_port: int = IPC_DEFAULT_PORT
    db_path: str = ""  # empty = default_db_path()
    # Phase 7: opt-in Task Scheduler watchdog that revives a killed agent
    # (Windows-only; transparent named task, see app/windows/watchdog.py).
    strict_watchdog: bool = False

    def validate(self) -> None:
        # ipc_port 0 = "OS, pick a free port", for the demo and the tests,
        # so they never fight a real agent for 17846 (found when the first
        # Windows machine ran pytest while its own agent was running).
        # Migrated rather than validated, for the same reason as `language`: a
        # config written by an older build holds system|light|dark, and raising
        # here would throw away every other setting the user chose.
        self.theme = migrate_theme(self.theme)
        # `language` comes from a hand-editable config file, so it is *normalized*
        # rather than validated: raising here would send load_settings() down its
        # defaults path and silently discard every other setting the user chose.
        # Anything not shipped resolves to English (app/i18n.DEFAULT_LANGUAGE).
        self.language = normalize_language(self.language)
        if self.ipc_port != 0 and not 1024 <= self.ipc_port <= 65535:
            raise ValueError("ipc_port must be 1024..65535 (or 0: OS chooses).")

    @property
    def resolved_db_path(self) -> Path:
        """Where the profile lives: the stored path, or the default one.

        A stored path is honoured, with one exception: when its folder no
        longer exists, the app is not going to create a brand-new empty
        profile there. That is what an update used to look like - the stored
        path named the old extracted folder, the folder was replaced, and the
        app silently started empty, which reads as "it forgot everything".
        The default profile is used instead, and the log says so.
        """
        if not self.db_path:
            return default_db_path()
        stored = Path(self.db_path)
        try:
            parent_ok = stored.parent.exists()
        except OSError:
            parent_ok = False
        if not parent_ok:
            log.warning(
                "The stored database path %s is gone (its folder no longer "
                "exists); using the profile in %s instead.", stored, default_db_path(),
            )
            return default_db_path()
        return stored


def load_settings() -> AppSettings:
    path = config_path()
    if not path.exists():
        settings = AppSettings()
        save_settings(settings)
        return settings
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        settings = AppSettings(**{k: v for k, v in data.items() if k in AppSettings.__dataclass_fields__})
    except Exception as exc:
        log.warning("Config %s unreadable (%s); using defaults.", path, exc)
        return AppSettings()
    try:
        settings.validate()
    except ValueError as exc:
        log.warning("Config invalid (%s); using defaults.", exc)
        return AppSettings()
    if settings.ipc_port == 0:
        # 0 means "OS, pick any free port", which is right for the demo and the
        # tests and wrong for a real profile: the port changed every launch, the
        # extension had never seen the new one, and the settings page showed a
        # number nothing was listening on. A stored 0 is treated as the
        # documented default from here on.
        log.warning("Config had ipc_port 0 (OS-chosen); using %s instead.",
                    IPC_DEFAULT_PORT)
        settings.ipc_port = IPC_DEFAULT_PORT
    return settings


def save_settings(settings: AppSettings) -> None:
    settings.validate()
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")


def get_or_create_token() -> str:
    """Return the machine's IPC token, creating it once if missing."""
    path = token_path()
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
        log.warning("Token file too short; regenerating.")
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    path.write_text(token, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows ACLs differ; file is already in the user's profile.
    return token


def regenerate_token() -> str:
    path = token_path()
    if path.exists():
        path.unlink()
    return get_or_create_token()
