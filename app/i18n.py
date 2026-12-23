"""Translations for the desktop app (English + العربية).

One tiny, Qt-free catalog layer so every surface (the dashboard, the tray
menu, the dialogs, the onboarding tour and the `--status` text) can be
translated from a single place and unit-tested without a display.

Design rules (kept deliberately boring):

- **English is the source of truth.** `EN` holds the canonical wording; a
  missing key in another catalog falls back to `EN`, then to the key itself,
  so a half-finished translation never crashes a dialog.
- **Keys are dotted** (`rule.state.ready`), values use `str.format`
  placeholders (`fmt.left` -> `"{duration} left"`). Nothing else.
- The catalog is checked for completeness by `missing_keys()` in the test
  suite, so adding an English string without a translation fails CI instead
  of quietly shipping a half-Arabic screen.
- No external files: translations ship inside the bundle, nothing is loaded
  from disk or the network (the app is offline-first by design).

Arabic is written right-to-left; `is_rtl()` is what the Qt layer uses to flip
the layout direction, and every string below is kept in logical order so the
flip is the only mirroring that has to happen.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

__all__ = [
    "LANGUAGES",
    "DEFAULT_LANGUAGE",
    "Language",
    "available_languages",
    "current_language",
    "is_rtl",
    "language_name",
    "missing_keys",
    "normalize_language",
    "set_language",
    "tr",
]


@dataclass(frozen=True)
class Language:
    """Metadata for one shipped language."""

    code: str
    native_name: str   # how the language calls itself ("العربية")
    english_name: str
    rtl: bool = False


LANGUAGES: dict[str, Language] = {
    "en": Language(code="en", native_name="English", english_name="English"),
    "ar": Language(code="ar", native_name="العربية", english_name="Arabic", rtl=True),
}

DEFAULT_LANGUAGE = "en"

_lock = threading.Lock()
_current = DEFAULT_LANGUAGE


# --------------------------------------------------------------- public API
def available_languages() -> list[Language]:
    """Shipped languages, in the order the UI should offer them."""
    return [LANGUAGES["en"], LANGUAGES["ar"]]


def normalize_language(code: str | None) -> str:
    """Map any user/config value onto a shipped language code."""
    if not code:
        return DEFAULT_LANGUAGE
    token = str(code).strip().lower().replace("_", "-")
    if token in LANGUAGES:
        return token
    base = token.split("-")[0]          # "ar-EG" and "ar-SA" are both Arabic
    return base if base in LANGUAGES else DEFAULT_LANGUAGE


def set_language(code: str | None) -> str:
    """Select the active language; returns the code actually applied."""
    global _current
    resolved = normalize_language(code)
    with _lock:
        _current = resolved
    return resolved


def current_language() -> str:
    with _lock:
        return _current


def is_rtl(code: str | None = None) -> bool:
    """True when the language is written right-to-left."""
    return LANGUAGES[normalize_language(code or current_language())].rtl


def language_name(code: str, *, native: bool = True) -> str:
    lang = LANGUAGES[normalize_language(code)]
    return lang.native_name if native else lang.english_name


def tr(key: str, **kwargs) -> str:
    """Translate `key`, interpolating `kwargs`.

    Falls back to English and finally to the key itself, so a missing entry
    is visible but never fatal. A bad placeholder in one language logs nothing
    and returns the unformatted template rather than raising inside paint().
    """
    text = CATALOGS.get(current_language(), {}).get(key)
    if text is None:
        text = EN.get(key, key)
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return text


def missing_keys(code: str) -> list[str]:
    """Keys present in English but absent from `code` (empty = complete)."""
    if normalize_language(code) == DEFAULT_LANGUAGE:
        return []
    return sorted(k for k in EN if k not in CATALOGS.get(normalize_language(code), {}))


def unknown_keys(code: str) -> list[str]:
    """Keys translated in `code` that no longer exist in English (dead entries)."""
    return sorted(k for k in CATALOGS.get(normalize_language(code), {}) if k not in EN)


# ---------------------------------------------------------------- catalogues
EN: dict[str, str] = {
    # ---------------------------------------------------------------- format
    "fmt.unlimited": "unlimited",
    "fmt.left": "{duration} left",
    "fmt.resets": "resets at midnight ({duration})",
    "fmt.and": "and",
    "fmt.list_sep": ", ",
    # Durations stay compact and keep Western digits in both languages (that
    # is what Arabic software UIs do); only the unit letters are translated.
    # A zero part is dropped (see viewmodel.format_duration): "10m", not
    # "10m 00s", and "0m" rather than "0s".
    "fmt.dur_hm": "{hours}h {minutes:02d}m",
    "fmt.dur_ms": "{minutes}m {secs:02d}s",
    "fmt.dur_s": "{secs}s",
    "fmt.dur_h": "{hours}h",
    "fmt.dur_m": "{minutes}m",
    "fmt.dur_zero": "0m",
    "fmt.detail_sep": "; ",
    # -------------------------------------------------------------- schedules
    "schedule.always": "Always",
    "schedule.every_day": "Every day",
    "schedule.weekdays": "Mon–Fri",
    "schedule.weekends": "Sat–Sun",
    "schedule.custom": "Custom…",
    "day.MON": "Mon",
    "day.TUE": "Tue",
    "day.WED": "Wed",
    "day.THU": "Thu",
    "day.FRI": "Fri",
    "day.SAT": "Sat",
    "day.SUN": "Sun",
    # ------------------------------------------------------- rule vocabulary
    "action.close_app": "Close app",
    "action.block": "Block",
    "action.wait_session": "Wait for match to end",
    "action.warn_only": "Warn only",
    "action.block_site": "Block site",
    "action.prevent_launch": "Prevent launch",
    "type.app": "App",
    "type.game": "Game",
    "type.website": "Website",
    "state.off": "Off",
    "state.paused": "Paused (not counting)",
    "state.outside_schedule": "Outside schedule",
    "state.limit_warned": "Limit reached (warned)",
    "state.blocked_browser": "Blocked in browser",
    "state.limit_after_match": "Limit reached: closes after the match",
    "state.limit_closed": "Limit reached: closed",
    "state.in_match": "In a match: waits for it to end",
    "state.warning": "Warning: {remaining}",
    "state.in_use": "In use: {remaining}",
    "state.ready": "Ready",
    "session.text": "session {duration}",
    "session.none": "no open session",
    "card.week": "{used} of {limit} this week",
    # ------------------------------------------------------------------ health
    "health.stopped": "Stopped",
    "health.paused": "Paused: {duration} left",
    "health.errors": "Running with {count} monitor error(s)",
    "health.degraded": "Running (limited OS support)",
    "health.monitoring": "Monitoring",
    "status.tick": "Tick {ticks}",
    "status.browsers": "{count} browser(s) connected",
    "status.no_browser": "no browser connected",
    "status.closes": "{count} app close(s) today",
    "status.sleep_gap": "last sleep gap {duration}",
    "status.last_error": "last error: {text}",
    "pause.banner": "Tracking paused for {duration}",
    "pause.until": " (until {time})",
    "pause.strict": ". Strict rules keep running: {names}",
    # ---------------------------------------------------------------- security
    "sec.unclean": "Time Manager stopped unexpectedly (last run started {when}). "
                   "Limits were not enforced until this start.",
    "sec.clock": "The system clock is {duration} behind the last time the agent ran. "
                 "Daily limits may have been rolled back.",
    "sec.tamper": "{rule}: recorded usage for {day} was erased or rolled back, so the "
                  "limit counts from the remembered {duration} instead.",
    "sec.silent": "No browser extension connected, so website limits are NOT enforced "
                  "for: {rules}.",
    "sec.startup_repaired": "Windows startup was re-enabled because STRICT rules are active.",
    # ------------------------------------------------------------- side panels
    "browser.none": "No browser connected. Open the extension options and paste the "
                    "token (python -m app.main --show-token).",
    "browser.active": "Active: {domains}",
    "browser.connected_idle": "Connected: no tracked site in focus",
    "detector.none": "No game detectors loaded, so games count like any other app.",
    "detector.quarantined": "quarantined: matches will not be closed",
    "detector.in_session": "in session: {detail}",
    "detector.no_session": "no session: {detail}",
    "detector.unknown": "unknown: {detail}",
    "detector.waiting": "waiting for a game",
    "detector.budget": "Budget {ms} ms per probe; {quarantined} quarantined",
    "detector.rejected": "Rejected plugin: {origin} ({reason})",
    "link.unavailable": "Browser link unavailable",
    "link.listening": "Listening on 127.0.0.1:{port}",
    "link.messages": "in {in_count} / out {out_count} messages",
    "link.rate_limited": ", {count} rate-limited",
    "audit.close_app": "Close app",
    "audit.block_website": "Block site",
    "audit.wait_session": "Wait for match",
    "audit.warn": "Warning",
    "audit.notify": "Notified",
    # What the engine recorded, in words: the codes stay in the database.
    "outcome.executed": "Done",
    "outcome.in_progress": "In progress",
    "outcome.failed": "Failed",
    "outcome.skipped": "Skipped",
    "outcome.deferred": "Deferred",
    "outcome.protected": "Protected",
    "detail.paused": "paused by you",
    "detail.warn_only": "warning only",
    "detail.no_extension": "no browser extension connected",
    "detail.pushed_to_browser": "sent to the browser",
    "detail.target_not_running": "it was not running",
    "detail.no_candidates": "no process to close",
    "detail.nothing_to_do": "nothing to do",
    "detail.unknown_action": "unknown action",
    "detail.closing": "already closing (grace period running)",
    "detail.grandfathered_note": "an instance that was already running was left alone",
    "detail.pids": "{count} process(es)",
    "detail.grandfathered": "{count} left running (Normal mode)",
    "detail.pid": "process {pid} ({method})",
    "detail.match_finished": "the match finished, then it closed",
    "detector.source_builtin": "built-in",
    "detector.source_plugin": "plugin",
    "detector.errors": "{timeouts} timeout(s), {errors} error(s)",
    "title.window": "Time Manager: {state}",
    # ---------------------------------------------------------------- widgets
    "card.edit": "Edit",
    "card.disable": "Disable",
    "card.enable": "Enable",
    "card.delete": "Delete rule",
    "card.more": "More actions",
    "card.delete_confirm": "Delete the rule for {target}?",
    "card.deleted": "Rule deleted",
    "card.paused_suffix": " · paused",
    # ------------------------------------------------------------ main window
    "mw.title": "Time Manager",
    # ------------------------------------------------------------------ sidebar
    "nav.dashboard": "Dashboard",
    "nav.rules": "Rules",
    "nav.settings": "Settings",
    # -------------------------------------------------------------- stat tiles
    "stat.today": "Used today",
    "stat.limit": "Daily limits",
    "stat.limit_sub": "{remaining} left",
    "stat.limit_none": "no daily limits set",
    "stat.rules": "Active rules",
    "stat.rules_sub": "of {total}",
    "stat.delta_up": "{duration} more than yesterday",
    "stat.delta_down": "{duration} less than yesterday",
    "stat.delta_same": "same as yesterday",
    "stat.delta_none": "nothing recorded yesterday",
    "stat.week": "This week",
    # --- reports -----------------------------------------------------------
    "nav.reports": "Reports",
    "dlg.save": "Save",
    "dlg.cancel": "Cancel",
    "dlg.close": "Close",
    "dlg.ok": "OK",
    "dlg.delete": "Delete",
    "report.title": "Reports",
    "report.subtitle": "The last seven days, read from stored history",
    "report.panel_week": "Last seven days",
    "report.panel_rules": "Per rule",
    "report.col_rule": "Rule",
    "report.col_today": "Today",
    "report.col_yesterday": "Yesterday",
    "report.col_week": "Seven days",
    "report.col_enforced": "Enforced",
    "report.no_record": "no record",
    "report.empty": "No rules yet, so there is nothing to report.\n\n"
                    "Once a rule is tracking something, its days show up here.",
    "report.empty_action": "Create your first rule",
    "report.tile_week": "Seven days",
    "report.week_sub": "recorded days: {days}",
    "report.tile_average": "Daily average",
    "report.average_sub": "per recorded day",
    "report.average_none": "no recorded days",
    "report.tile_enforced": "Enforced",
    "report.enforced_sub": "actions this week",
    "report.enforced_none": "nothing enforced",
    "report.rules_none": "Nothing recorded in the last seven days yet.",
    "report.week_of": "{used} of {limit}",
    "mw.starting": "starting…",
    "mw.chip_starting": "Starting",
    "mw.pause": "Pause",
    "mw.pause_for": "Pause for {minutes} minutes",
    "mw.pause_until_tomorrow": "Pause until tomorrow (max {hours}h)",
    "mw.resume": "Resume tracking",
    "mw.new_rule": "New rule",
    "mw.import_schedule": "Import schedule…",
    "mw.settings": "Settings",
    "mw.guide": "Guide",
    "mw.rules_title": "Your rules",
    "mw.rules_meta": "{count} rule(s) · {active} active",
    "mw.panel_browser": "Browser extension",
    "mw.panel_link": "Agent link",
    "mw.panel_detectors": "Game detectors",
    "mw.panel_timeline": "Recent enforcement",
    "mw.panel_help": "Help",
    "help.title": "Add the browser extension",
    "help.intro": "Website rules are enforced by a small Chrome or Edge extension. "
                  "This is the whole job: three steps, about two minutes. Nothing "
                  "leaves this machine: the extension talks to 127.0.0.1 only.",
    "help.step1": "Open chrome://extensions in Chrome (edge://extensions in Edge), "
                  "turn on Developer mode, and press \u201cLoad unpacked\u201d.",
    "help.step2": "Select this folder \u2014 the one that contains manifest.json:",
    "help.path_note": "In a packaged install it sits inside the app folder, next to "
                      "TimeManagerTray.exe; TimeManager.exe --show-extension-path "
                      "prints the same path.",
    "help.path_missing": "manifest.json is not in this folder \u2014 this build is "
                         "missing its extension data. Reinstall the app (or run from "
                         "source) to get it back.",
    "help.step3": "Open the extension\u2019s Options, paste the pairing token, and "
                  "press \u201cSave & test\u201d:",
    "help.token_note": "Host 127.0.0.1 \u00b7 Port {port}. The token is a machine "
                       "secret: regenerating it in Settings \u25b8 Browser extension "
                       "disconnects every browser until it is re-paired.",
    "help.copy_path": "Copy path",
    "help.copy_token": "Copy token",
    "help.path_copied": "Folder path copied to the clipboard.",
    "help.token_copied": "Pairing token copied to the clipboard.",
    "help.open_folder": "Open the folder",
    "help.close": "Close",
    "help.footer": "Once it pairs, the Browser extension panel shows the browser and "
                   "the message counters. The extension\u2019s own Guide page "
                   "(its Settings \u25b8 Guide) has screenshots and a troubleshooting "
                   "table.",
    "mw.empty": "No rules yet.\n\nTrack an app, a game or a website to give it a "
                "daily or per-session limit.",
    "mw.empty_action": "Create your first rule",
    "mw.nothing_enforced": "Nothing enforced yet today.",
    "mw.quit_title": "Quit Time Manager",
    "mw.quit_body": "Quit the agent?\n\nMonitoring and enforcement stop until you "
                    "start it again.",
    "mw.paused_chip": "Paused · {duration}",
    "mw.tooltip_profile": "profile: {path}",
    # -------------------------------------------------------------------- tray
    "tray.open_dashboard": "Open dashboard",
    "tray.usage_today": "Today's usage",
    "tray.total_line": "{total} today · {limit} allowed",
    "tray.total_none": "{total} today · no daily limit",
    "tray.no_rules": "No rules yet",
    "tray.pause_tracking": "Pause tracking",
    "tray.minutes": "{minutes} minutes",
    "tray.resume": "Resume",
    "tray.rules": "Rules and usage…",
    "tray.show_guide": "Show guide",
    "tray.language": "Language",
    "tray.quit": "Quit Time Manager",
    "tray.tooltip": "Time Manager: {status}\n{line}",
    # ------------------------------------------------------- settings dialog
    "set.title": "Time Manager settings",
    "set.group_language": "Language",
    "set.language": "Language",
    "set.language_hint": "Applies immediately to the dashboard and the tray menu. "
                         "Arabic switches the whole app to right-to-left.",
    "set.group_appearance": "Appearance",
    "set.theme": "Theme",
    "set.theme_airy": "Light and airy",
    "set.theme_navy": "Windows dark",
    "set.theme_fluent": "Windows Fluent (light)",
    "set.theme_hint": "Three complete themes, applied to every window at once. "
                      "Windows dark follows the Windows 11 dark greys and keeps the "
                      "violet for selection, focus and the active state. Each theme "
                      "is checked for readable contrast on every screen. The choice "
                      "is fixed here; it does not follow the Windows light/dark "
                      "setting.",
    "set.group_monitoring": "Monitoring",
    "set.check_every": "Check every",
    "set.foreground_only": "Count an app only while it is in the foreground",
    "set.grace": "Grace after losing focus",
    "set.idle": "Ignore idle time after",
    "set.idle_off": "off",
    "set.browser_foreground": "Website time requires a browser in the foreground",
    "set.close_timeout": "Graceful close timeout",
    "set.group_browser": "Browser extension",
    "set.port_busy": "Port {port} is used by another program. Pick a different one.",
    "set.port_range": "The port must be between 1024 and 65535.",
    "set.port_no_agent": "The agent is not running, so there is nothing to listen with.",
    "set.port_link_down": "The browser link is not running in this copy.",
    "set.port_bind_failed": "Port {port} could not be opened. Pick a different one.",
    "set.port_listening": "Listening on 127.0.0.1:{port}",
    "set.port_not_listening": "Nothing is listening: {error}",
    "set.copy_pairing": "Copy pairing details",
    "set.pairing_copied": "Host, port and token copied. Paste them into the extension's settings page.",
    "set.pairing_hint": "The extension needs all three: the host, the port and the pairing token. They must match this page exactly.",
    "set.pair_host": "Host",
    "set.pair_port": "Port",
    "set.pair_token": "Token",
    "set.agent_port": "Agent port",
    "set.token": "Pairing token",
    "set.show": "Show",
    "set.hide": "Hide",
    "set.copy": "Copy",
    "set.regen": "Regenerate token",
    "set.hint": "Paste this token into the extension's Options page. Regenerating "
                "invalidates the old one and restarts the browser link, so you must "
                "re-pair every browser.",
    "set.group_general": "General",
    "set.startup": "Start Time Manager with Windows",
    "set.start_menu_shortcut": "Add Time Manager to the Start menu",
    "set.start_menu_shortcut_hint": "A shortcut for this Windows user only. Turning it off removes it. Nothing here asks for an administrator password.",
    "set.font": "Font",
    "set.font_default": "Default (unchanged)",
    "set.notifications": "Show desktop notifications for warnings and limits",
    "set.backup_now": "Back up now",
    "set.data": "Data",
    "set.group_strict": "Strict-mode protection",
    "set.watchdog": "Restart the agent if it stops (Task Scheduler watchdog, "
                    "checks every minute)",
    "set.protect_hint": "Everything Time Manager does against bypassing is visible in "
                        "the audit trail: STRICT rules keep their Windows startup entry "
                        "(it is re-added if removed), usage cannot be reset by editing "
                        "the database, and an agent that was killed reports the gap at "
                        "the next start. The watchdog registers a task named “Time "
                        "Manager Watchdog” that you can inspect or delete in Task "
                        "Scheduler.",
    "set.protect_hint_nonwindows": " (The watchdog needs Windows and is unavailable on "
                                    "this OS.)",
    "set.saved": "Saved. The browser link is on the port shown above; monitoring "
                 "changes apply on the next agent start.",
    "set.autostart_windows_only": " (autostart is only available on Windows)",
    "set.autostart_failed": " (autostart not configured: {error})",
    "set.watchdog_note": " (watchdog: {action}, {detail})",
    "set.token_copied": "Token copied to the clipboard.",
    "set.regen_title": "Regenerate token",
    "set.regen_body": "Browsers connected with the current token will be disconnected "
                      "and must be re-paired.\n\nContinue?",
    "set.new_token": "New token issued; the browser link restarted. Re-paste it in the "
                     "extension options.",
    "set.backup_failed": "Backup failed: {error}",
    "set.backup_written": "Backup written to {target}",
    "set.nothing_to_backup": "Nothing to back up yet.",
    # ---------------------------------------------------------- rule editor
    "re.title_edit": "Edit rule",
    "re.title_new": "New rule",
    "re.group_basics": "What to limit",
    "re.name": "Name",
    "re.name_placeholder": "e.g. Discord, League of Legends, YouTube",
    "re.type": "Type",
    "re.type_app": "Application (exe)",
    "re.type_game": "Game",
    "re.type_website": "Website (domain)",
    "re.known_game": "Known game",
    "re.pick_game": "Choose a known game…",
    "re.target": "Target",
    "re.target_placeholder": "discord.exe  •  league of legends.exe  •  youtube.com",
    "re.placeholder_site": "youtube.com",
    "re.placeholder_game": "league of legends.exe",
    "re.placeholder_app": "discord.exe",
    "re.browse": "Browse…",
    "re.also_match": "Also match",
    "re.also_match_placeholder": "optional: extra exes, comma-separated (launcher, "
                                 "helper processes)",
    "re.group_limits": "Limits",
    "re.daily": "Daily limit",
    "re.session": "Per-session limit",
    "re.weekly": "Weekly limit",
    "re.suffix_hours": " h",
    "re.warn_me": "Warn me",
    "re.warn_placeholder": "minutes before the limit, comma-separated",
    "re.when_limit": "When the limit is reached",
    "re.mode": "Mode",
    "re.mode_normal_hint": "Instances that are already running may finish their session.",
    "re.mode_strict_hint": "The limit applies at once: relaunches are prevented and the clock cannot be talked out of it.",
    "re.mode_normal": "Normal: instances already running may finish",
    "re.mode_strict": "Strict: close or block immediately, and on relaunch",
    "re.group_schedule": "Schedule",
    "re.always": "Always active",
    "re.days": "Days",
    "re.only_between": "Only between",
    "re.action_block_site": "Block the site in the browser",
    "re.action_warn": "Only warn me",
    "re.action_wait": "Wait for the match to end, then close",
    "re.action_close": "Close the app",
    "re.action_prevent": "Prevent launching it",
    "re.hint_website": "Domains only, e.g. youtube.com (subdomains count too). Blocks "
                       "are enforced by the browser extension.",
    "re.hint_app": "The process name as Task Manager shows it, e.g. discord.exe. "
                   "Closing is graceful first (WM_CLOSE).",
    "re.hint_game": "The game's main executable. Limits can wait for a match to finish "
                    "when the game detector knows the session state.",
    "re.preset_hint": "{name} is watched by the '{id}' game detector: the limit can "
                      "wait for a match to end instead of interrupting it.",
    "re.caveat.valorant": " VALORANT's menu and match share one process, so 'wait' "
                          "means the limit applies once the game is closed. Pick Close "
                          "or Block instead if you want the limit immediately.",
    "re.caveat.repo": " R.E.P.O. has no local menu/match signal, so 'wait' means the "
                      "limit applies once the game is closed. Pick Close or Block "
                      "instead if you want the limit immediately.",
    "re.caveat.teamfight_tactics": " TFT shares its match process with League of "
                                   "Legends, so the limit waits while any League match "
                                   "is running (it never closes the wrong game).",
    "re.mode_normal_short": "Normal",
    "re.mode_strict_short": "Strict",
    "re.saved_title": "Rule saved",
    "re.saved_body": "{name}\n\n{type} · {target}\nDaily: {daily} · Session: {session}"
                     " · Weekly: {weekly}\nAction: {action} · Mode: {mode}",
    "re.minutes": "{minutes} min",
    "re.suffix_minutes": " min",
    "set.suffix_seconds": " s",
    "re.none": "none",
    "re.err_need_name": "Give the rule a name.",
    "re.err_need_limits": "Set a daily limit, a session limit, a weekly limit, "
                          "or any of them together.",
    "re.err_need_target": "Give the rule a target (exe name or domain).",
    "re.err_need_days": "Pick at least one day.",
    "re.err_window_order": "The window start and end must differ.",
    "re.err_need_day": "Pick at least one day.",
    "re.add_window": "Add time window",
    "re.remove_window": "Remove this window",
    "re.import_schedule": "Import from file…",
    "re.import_title": "Choose a schedule file",
    "re.import_multiple": "This file describes several rules ({names}). Import it from "
                          "the dashboard, or keep one rule per file.",
    "import.filter": "Schedule files (*.json *.csv *.txt);;All files (*)",
    "import.none_matched": "No rule here matches: {names}",
    "import.confirm_body": "Apply this schedule to {count} rule(s)?",
    "import.unmatched": "Skipped, no such rule: {names}",
    "import.done": "Schedule applied to {count} rule(s).",
    "re.pick_app_title": "Pick the application",
    "re.pick_app_filter": "Executables (*.exe);;All files (*)",
    # --------------------------------------------------------- onboarding tour
    "tour.step_counter": "Step {current} of {total}",
    "tour.next": "Next",
    "tour.back": "Back",
    "tour.skip": "Skip",
    "tour.done": "Got it",
    "tour.replay": "Show the guided tour again",
    "tour.welcome.title": "Welcome to Time Manager",
    "tour.welcome.body": "A 30-second tour of the dashboard. Use Next to move on, "
                         "Back to return, or Esc to close at any time.",
    "tour.rules.title": "Your rules live here",
    "tour.rules.body": "Each card is one app, game or website. The bar shows how much "
                       "of today's limit it has used; the chip tells you what the agent "
                       "is doing right now.",
    "tour.new_rule.title": "Create your first rule",
    "tour.new_rule.body": "Press “New rule” to pick an app, a website domain or a known "
                          "game from the presets, then set a daily limit, a per-session "
                          "limit, or both.",
    "tour.pause.title": "Pausing is time-boxed",
    "tour.pause.body": "Pause stops counting for 15–120 minutes. STRICT rules keep "
                       "running while paused. That is deliberate, and the banner will "
                       "say so.",
    "tour.extension.title": "Website limits need the browser extension",
    "tour.extension.body": "Website rules are enforced by a small Chrome/Edge extension "
                           "that reports the active tab. Until it is paired this panel "
                           "says “no browser connected”. Press Help right here: it "
                           "shows the folder to load and the token to paste, both "
                           "copyable. The long version is docs/INSTALL-EXTENSION.md.",
    "tour.detectors.title": "Games are never interrupted",
    "tour.detectors.body": "The detector panel shows what is watching which game. A "
                           "limit that lands mid-match waits for the match to end, and "
                           "an unknown answer always means “wait”.",
    "tour.timeline.title": "Every enforcement is on the record",
    "tour.timeline.body": "Closes, blocks and skips appear here with the reason. "
                          "Anti-bypass findings (a killed agent, an erased counter, a "
                          "rolled-back clock) are shown above the rule list in red.",
    "tour.language.title": "العربية / English",
    "tour.language.body": "Click the globe in the header (or Settings ▸ Language) to "
                          "switch the whole app to Arabic. The layout flips to "
                          "right-to-left instantly and the choice is remembered.",
    "tour.finish.title": "That is the whole dashboard",
    "tour.finish.body": "Re-open this tour any time from the Guide button, the tray menu "
                        "or Settings. Everything stays on this machine: no account, no "
                        "cloud, no telemetry.",
    "update.available": "A newer version is available: {version}",
    "update.download": "Download",
    "update.downloading": "Downloading the update...",
    "update.ready": "Version {version} is ready. It opens the next time you start Time Manager.",
    "update.restart": "Restart to finish",
    "update.restart_hint": "Closes this build and opens the one already downloaded.",
    "update.restart_wait": "A sitting is running. Restarting now would end it where it stands, so this waits until it finishes.",
    "update.failed": "The update could not be downloaded. Try again later.",
    # ------------------------------------------------------- study sessions
    "nav.sessions": "Study sessions",
    "set.study_sound_filter": "Audio or video (*.mp3 *.wav *.ogg *.oga *.flac *.m4a *.aac *.opus *.mp4 *.m4v *.mov *.mkv *.webm *.avi)",
    "set.study_sound_no_audio": "{name} has no audio track, so there would be nothing to play. Pick a file with sound in it.",
    "set.study_sound_unreadable": "{name} could not be opened as audio. Pick a file this build can play (mp3, wav, m4a, mp4 or mkv, for example).",
    "set.group_study_cycle": "Study session behaviour",
    "set.study_pause_after": "Pause when away for (minutes)",
    "set.study_pause_off": "0 keeps the session running while you are away. At any other number the session pauses after that long with nobody at the machine: its time stops, the apps it closes stay closed, and it resumes by itself when you are back.",
    "set.study_sequence": "Run sessions one after another",
    "set.study_sequence_hint": "A sitting that starts late still gets its full length, counted from when it actually starts, and the next one begins when it ends instead of at its own clock time. The day can finish later, and nothing is cut short or counted as missed. With this off, every sitting keeps its fixed window and a late start only gets what is left of it.",
    "set.study_pomodoro": "Split the session into work and break",
    "set.study_pomodoro_work": "Work (minutes)",
    "set.study_pomodoro_break": "Break (minutes)",
    "set.study_pomodoro_quick": "Quick start",
    "set.study_pomodoro_hint": "Breaks are counted inside the session's own time, not added to it. The long break after every four work intervals is three times the short break, up to 30 minutes. Work is at least 5 minutes, and a break is at most half the work time. If a work interval is as long as the sitting itself, the sitting has no break: a 45-minute sitting on 45/15 is one 45-minute work interval.",
    "set.group_study_sound": "Study sound",
    "set.study_sound": "Sound",
    "set.study_sound_choose": "Choose...",
    "set.study_sound_enabled": "Play a sound during study sessions",
    "set.study_sound_builtin": "Built-in rain",
    "set.study_sound_restore": "Back to built-in",
    "set.study_sound_hint": "Plays the built-in rain loop while a session runs. Choose a file to replace it — an audio file or an ordinary video, whose sound is played and whose picture is never shown — or untick to study in silence.",
    "study.problem.empty": "The file is empty.",
    "study.problem.json": "Invalid JSON at line {line}: {message}.",
    "study.problem.not_object": "The file must contain one JSON object.",
    "study.problem.format": "This is not a study plan: the format is {found}, expected {expected}.",
    "study.problem.no_sessions": "The file has no sessions list.",
    "study.problem.no_entries": "The plan has no sessions.",
    "study.problem.excluded_not_list": "excluded_dates must be a list of dates.",
    "study.problem.excluded_bad_date": "{value} is not a date. Use YYYY-MM-DD.",
    "study.problem.book_not_resolved": "{subject}: the book is not in the library yet, so its sessions open the subject's own file until you choose one.",
    "study.problem.entry_not_object": "The entry is not a JSON object.",
    "study.problem.unknown_field": "Unsupported field: {fields}.",
    "study.problem.recurrence": "Recurrence is {value}. This build stores dated sessions, so only ONCE can be imported.",
    "study.problem.domains": "{field} lists websites, and a session here has no website list yet.",
    "study.problem.missing": "Missing {fields}.",
    "study.problem.duplicate": "The same sitting already appears at entry {first}.",
    "study.problem.invalid": "Not a usable value: {detail}",
    "study.problem.bad_duration": "The length must be between 1 minute and 24 hours.",
    "study.problem.bad_time": "The start time must be HH:MM.",
    "study.problem.bad_date": "The date must be YYYY-MM-DD.",
    "study.problem.bad_pdf": "The session needs a PDF file.",
    "study.problem.bad_name": "The session name must be 1 to 120 characters.",
    "study.problem.bad_subject": "The subject must be 1 to 120 characters.",
    "study.problem.counted_not_allowed": "The studying apps must also be allowed: {apps}",
    "study.title": "Study sessions",
    "study.subtitle": "Dated sittings: each one reminds you when it starts, then holds its allow-list until it ends.",
    "study.count": "{count} scheduled",
    "study.empty": "No study sessions yet.",
    "study.empty_hint": "Import a study plan file (instinct-study-plan/1) to fill this screen.",
    "study.group_today": "Today",
    "study.group_upcoming": "Next up",
    "study.group_past": "Finished",
    "study.group_missed": "Not started",
    "study.not_started_short": "Not started",
    "study.now": "Studying now",
    "study.left": "{duration} left",
    "study.ends_at": "ends {time}",
    "study.next": "Next: {subject}",
    "study.next_at": "{date} · {time}",
    "study.focus_estimate": "Estimate: {active} active, {passive} reading, {away} away",
    "study.focus_note": "An estimate from the reader and keyboard activity, not a measurement.",
    "study.reader_unavailable": "The study reader cannot open in this build: {detail}. Sessions still run and their allowed apps still apply.",
    "study.reminder_title": "Study session starting",
    "study.reminder_body": "{subject} for {duration}. Only the apps on its list stay open.",
    "study.block_title": "Study time",
    "study.block_left_session": "{duration} left in the session",
    "study.block_interval": "{duration} left in this focus interval",
    "study.block_reason": "{app} is not on this session's list. It is still running, not closed.",
    "study.block_return": "Back to studying",
    "study.block_release": "This goes away by itself when the focus interval ends.",
    "study.waiting": "Waiting for you",
    "study.waiting_short": "Waiting",
    "study.waiting_hint": "The break is over. Nothing is running or closing until you press Continue, and the session's time is standing still.",
    "study.continue": "Continue",
    "study.break_over_title": "The break is over",
    "study.break_over_body": "Press Continue when you are ready: the session's time is stopped until you do.",
    "study.interval_work_name": "Focus",
    "study.interval_break_name": "Break",
    "study.interval_long_break_name": "Long break",
    "study.paused": "Session paused",
    "study.paused_short": "Paused",
    "study.paused_reason": "Nobody was at the machine, so the time stopped.",
    "study.paused_resume": "It resumes by itself when you are back.",
    "study.break_release": "Break: the apps are open until it ends.",
    "study.interval_work": "Focus · {duration} left",
    "study.interval_break": "Break · {duration} left",
    "study.interval_long_break": "Long break · {duration} left",
    "study.plan_split": "Inside the session: {work} work + {rest} break",
    "study.pomodoro_work_title": "Focus time",
    "study.pomodoro_work_body": "{subject} · focus for {duration}.",
    "study.pomodoro_break_title": "Break started",
    "study.pomodoro_break_body": "{duration}. Your apps are open until it ends.",
    "study.pomodoro.work_number": "Work must be a whole number of minutes.",
    "study.pomodoro.break_number": "Break must be a whole number of minutes.",
    "study.pomodoro.work_min": "Work must be at least 5 minutes.",
    "study.pomodoro.work_max": "Work cannot be longer than 24 hours.",
    "study.pomodoro.break_min": "A break must be at least 1 minute.",
    "study.pomodoro.break_over_half": "A break cannot be longer than half the work time.",
    "study.pomodoro.work_over_session": "Work cannot be longer than the shortest session in the plan ({duration}).",
    "study.allowed": "Allowed",
    "study.allowed_none": "nothing else",
    "study.col_time": "Time",
    "study.col_subject": "Subject",
    "study.col_name": "Session",
    "study.col_duration": "Length",
    "study.import": "Import plan...",
    "study.import_ok": "Imported {count} sessions.",
    "study.import_skipped": "Imported {count}, skipped {skipped} already scheduled.",
    "study.import_excluded": "Imported {count}. {skipped} fell on an excluded day and were skipped.",
    "study.import_warnings": "Also worth knowing:",
    "study.import_failed": "Nothing imported: {count} entries could not be read.",
    "study.edit": "Edit",
    "study.edited_badge": "Changed",
    "study.edited_hint": "This sitting no longer matches the plan it came from.",
    "study.shifted_badge": "Moved",
    "study.shifted_hint": "The sitting before this one ran over, so this one starts when that one ends. Its own time was {time}.",
    "study.skip": "Skip",
    "study.skip_hint": "Skip this sitting: it keeps its place in the plan but will not run, and the queue moves on to the next one.",
    "study.skip_confirm": "Skip this sitting? Its time is spent and the queue moves on to the next one. The sitting stays in the plan.",
    "study.skipped": "Skipped",
    "study.waiting_turn": "Waiting its turn",
    "study.waiting_turn_hint": "The queue has not reached this sitting yet. It is not missed and it is not late: it starts when the sitting before it ends.",
    "study.edit_title": "Edit session",
    "study.edit_subject": "Subject",
    "study.edit_time": "Start time",
    "study.edit_duration": "Length (minutes)",
    "study.edit_name": "Session name",
    "study.edit_allowed": "Allowed apps (comma separated)",
    "study.edit_note": "Saving changes this sitting, not the plan file, and does not create a second one. The subject and the date stay as the plan set them.",
    "study.edit_domains": "Allowed websites",
    "study.edit_domains_hint": "Separate with commas, for example khanacademy.org.",
    "study.edit_book": "Book",
    "study.edit_book_none": "No book chosen for this subject yet",
    "study.edit_book_choose": "Choose a PDF…",
    "study.edit_book_replace": "Replace…",
    "study.edit_book_saved": "Saved for the subject.",
    "study.edit_book_note": "The book belongs to the subject, not to this sitting: every sitting of this subject opens it.",
    "study.edit_websites": "Websites during this sitting",
    "study.websites_block_all": "Block all websites",
    "study.websites_allowlist": "Only the allowed websites",
    "study.websites_open": "Open internet",
    "study.edit_websites_note": "Block all and Only the allowed websites need the browser extension connected; without it the browser is closed for the sitting. Open internet adds no study restriction of its own: an ordinary site rule still blocks what it blocks.",
    "study.edit_repeat": "Repeats",
    "study.repeat_once": "This date only",
    "study.repeat_weekly": "Every week",
    "study.repeat_weekdays": "Pick at least one day for a weekly sitting.",
    "study.repeat_clash": "Some weeks already have another sitting at that time, so those were left out.",
    "study.edit_overlap": "Another sitting already covers that time.",
    "study.weekly_chip": "Weekly",
    "set.study_mode": "When an app is not allowed",
    "set.study_mode_strict": "Close it (Strict close)",
    "set.study_mode_overlay": "Cover it (Overlay)",
    "set.study_mode_hint": "Strict close ends the app, including one that was already open. Overlay covers the screen with the sitting instead. System processes and Time Manager itself are never touched.",
    "study.edit_save": "Save",
    "study.cancel": "Cancel",
    "study.edit_duplicate": "Another sitting already has this time, subject and name.",
    "study.delete": "Delete",
    "study.delete_schedule_title": "Delete this schedule",
    "study.delete_schedule_heading": "Delete \u201c{name}\u201d?",
    "study.delete_schedule_goes": "Gone: {count} sittings still ahead, {first} to {last}, and the schedule that makes them.",
    "study.delete_schedule_goes_none": "Gone: nothing is scheduled ahead, and the schedule itself goes.",
    "study.delete_schedule_stays": "Kept: {count} sittings already behind you, with the time recorded for each one.",
    "study.delete_schedule_stays_none": "Kept: nothing yet, there are no sittings behind you.",
    "study.delete_schedule_keeps": "Also kept: the book chosen for {subject}.",
    "study.delete_schedule_keeps_book": "Also kept: the book for {subject} ({book}).",
    "study.delete_schedule_goes_one": "Gone: one sitting still ahead, on {first}, and the schedule that makes it.",
    "study.delete_schedule_excluded": "{count} excluded days in the plan stay as they are.",
    "study.delete_schedule_confirm": "Delete the schedule",
    "plans.title": "Plans",
    "plans.heading": "The plans that make your sittings",
    "plans.empty": "No plans yet. Import a plan and it will appear here, with the sittings it makes.",
    "plans.dates": "{first} to {last}",
    "plans.dates_open": "from {first}, no last day",
    "plans.ahead": "{count} ahead",
    "plans.no_book": "No book chosen",
    "plans.book": "Book: {book}",
    "plans.excluded": "{count} excluded days",
    "plans.choose_book": "Choose a book",
    "plans.delete": "Delete plan",
    "plans.close": "Close",
    "study.still_studying_title": "Still studying?",
    "study.still_studying_body": "Nothing has moved for {minutes} minutes. If you are still working, say so and the sitting keeps running. If not, it pauses where it is and picks up when you are back.",
    "study.still_studying_yes": "Yes, still studying",
    "study.still_studying_pause": "Pause now",
    "study.still_studying_auto": "Pausing in {seconds}s",
    "study.deleted": "Session deleted.",
    "study.no_pdf": "No file set",
    "study.reader.zoom_out": "Zoom out",
    "study.reader.zoom_in": "Zoom in",
    "study.reader.fit": "Fit width",
    "study.reader.page": "Page",
    "study.reader.go": "Go",
    "study.reader.search_placeholder": "Search in document…",
    "study.reader.prev": "Previous",
    "study.reader.next": "Next",
    "study.reader.match_count": "{current} of {total}",
    "study.reader.no_matches": "No matches",
    "study.reader.copy": "Copy",
    "study.reader.of": "of {total}",
    "set.port_applied": "Now listening on 127.0.0.1:{port}. Copy the pairing block again if the extension is already set up.",
    "set.back_to_dashboard": "Back to dashboard",
    "set.study_sound_test": "Play",
    "set.study_sound_test_stop": "Stop",
    "set.study_sound_no_audio": "That file has no sound in it to play.",
    "browser.extension_outdated": "The browser extension is out of date (it reports {found}, this build ships {expected}). Open chrome://extensions, press Reload on Time Manager, and make sure it is loaded from: {folder}",
    "browser.extension_ok": "Browser extension {version}, loaded from {folder}",
    "re.covers_processes": "This rule covers {count} processes: {list}",
    "re.store_failed": "Could not save the rule: {error}",
    "handover.title": "Update ready",
    "handover.sitting": "Time Manager {version} is ready, but a sitting is running in the copy that is open. Nothing was interrupted: the update applies as soon as the sitting ends, or the next time you open the app.",
    "handover.refused": "An older Time Manager would not close, so the update cannot take over yet. Quit it from the tray icon (Quit, not the window close button), then open the app again.",
    "confirm.dont_ask": "Don't ask me again",
    "plans.deleted_notice": "Deleted \u201c{name}\u201d.",
    "set.group_confirm": "Confirmations",
    "set.confirm_rule_delete": "Ask before deleting a rule",
    "set.confirm_schedule_delete": "Ask before deleting a plan",
    "set.confirm_hint": "Untick one and that delete stops asking. The \u201cDon't ask me again\u201d box on a delete does the same.",
    "set.group_updates": "Updates",
    "set.update_check_label": "Check for updates",
    "set.update_check": "Check now",
    "set.update_hint": "You are running {version}. Time Manager asks GitHub for a newer build and says so when there is one.",
    "set.update_checking": "Checking for updates\u2026",
    "set.update_current": "You are on the latest version ({version}).",
    "set.update_available": "Version {version} is available.",
    "set.update_failed": "Could not check for updates. Try again in a moment.",

}

AR: dict[str, str] = {
    # ---------------------------------------------------------------- format
    "fmt.unlimited": "غير محدود",
    "fmt.left": "متبقٍ \u200f{duration}",
    "fmt.resets": "يُعاد التعيين عند منتصف الليل ({duration})",
    "fmt.and": "و",
    "fmt.list_sep": "، ",
    "fmt.dur_hm": "{hours}س {minutes:02d}د",
    "fmt.dur_ms": "{minutes}د {secs:02d}ث",
    "fmt.dur_s": "{secs}ث",
    "fmt.dur_h": "{hours}س",
    "fmt.dur_m": "{minutes}د",
    "fmt.dur_zero": "0د",
    "fmt.detail_sep": "؛ ",
    # -------------------------------------------------------------- schedules
    "schedule.always": "دائمًا",
    "schedule.every_day": "كل يوم",
    "schedule.weekdays": "الاثنين–الجمعة",
    "schedule.weekends": "السبت–الأحد",
    "schedule.custom": "مخصّص…",
    "day.MON": "اثنين",
    "day.TUE": "ثلاثاء",
    "day.WED": "أربعاء",
    "day.THU": "خميس",
    "day.FRI": "جمعة",
    "day.SAT": "سبت",
    "day.SUN": "أحد",
    # ------------------------------------------------------- rule vocabulary
    "action.close_app": "إغلاق التطبيق",
    "action.block": "حجب",
    "action.wait_session": "الانتظار حتى انتهاء المباراة",
    "action.warn_only": "تحذير فقط",
    "action.block_site": "حجب الموقع",
    "action.prevent_launch": "منع التشغيل",
    "type.app": "تطبيق",
    "type.game": "لعبة",
    "type.website": "موقع",
    "state.off": "مُعطّلة",
    "state.paused": "متوقّفة مؤقتًا (لا تُحتسب)",
    "state.outside_schedule": "خارج الجدول الزمني",
    "state.limit_warned": "انتهى الحد (تم التحذير)",
    "state.blocked_browser": "محجوب في المتصفح",
    "state.limit_after_match": "انتهى الحد: يُغلق بعد انتهاء المباراة",
    "state.limit_closed": "انتهى الحد: تم الإغلاق",
    "state.in_match": "داخل مباراة: يُنتظر انتهاؤها",
    "state.warning": "تحذير: متبقٍ {remaining}",
    "state.in_use": "قيد الاستخدام: متبقٍ {remaining}",
    "state.ready": "جاهزة",
    "session.text": "الجلسة {duration}",
    "session.none": "لا توجد جلسة مفتوحة",
    "card.week": "{used} من {limit} هذا الأسبوع",
    # ------------------------------------------------------------------ health
    "health.stopped": "متوقّف",
    "health.paused": "متوقّف مؤقتًا: متبقٍ {duration}",
    "health.errors": "يعمل مع {count} خطأ في المراقبة",
    "health.degraded": "يعمل (دعم محدود للنظام)",
    "health.monitoring": "المراقبة جارية",
    "status.tick": "نبضة {ticks}",
    "status.browsers": "{count} متصفح متصل",
    "status.no_browser": "لا يوجد متصفح متصل",
    "status.closes": "{count} إغلاق تطبيق اليوم",
    "status.sleep_gap": "آخر فجوة سكون {duration}",
    "status.last_error": "آخر خطأ: {text}",
    "pause.banner": "التتبع متوقّف مؤقتًا لمدة {duration}",
    "pause.until": " (حتى {time})",
    "pause.strict": ". القواعد الصارمة تبقى فعّالة: {names}",
    # ---------------------------------------------------------------- security
    "sec.unclean": "توقّف مدير الوقت بشكل غير متوقّع (بدأت آخر جلسة في {when}). لم "
                   "تُطبَّق الحدود حتى هذه المرة.",
    "sec.clock": "ساعة النظام متأخّرة بمقدار {duration} عن آخر تشغيل للوكيل، وربما تم "
                 "التراجع عن الحدود اليومية.",
    "sec.tamper": "{rule}: مُسح الاستخدام المسجَّل ليوم {day} أو تم التراجع عنه، لذا "
                  "يُحتسب الحد من {duration} المحفوظة بدلًا من ذلك.",
    "sec.silent": "لا توجد إضافة متصفح متصلة، لذا حدود المواقع غير مُفعَّلة لـ: {rules}.",
    "sec.startup_repaired": "أُعيد تفعيل بدء التشغيل مع ويندوز لأن قواعد صارمة مُفعَّلة.",
    # ------------------------------------------------------------- side panels
    "browser.none": "لا يوجد متصفح متصل. افتح إعدادات الإضافة والصق الرمز "
                    "(python -m app.main --show-token).",
    "browser.active": "النشط: {domains}",
    "browser.connected_idle": "متصل: لا موقع متتبَّع في المقدمة",
    "detector.none": "لا توجد كاشفات ألعاب محمَّلة، لذا تُحتسب الألعاب مثل أي تطبيق آخر.",
    "detector.quarantined": "معزول: لن تُغلق المباريات",
    "detector.in_session": "داخل جلسة: {detail}",
    "detector.no_session": "لا جلسة: {detail}",
    "detector.unknown": "غير معروف: {detail}",
    "detector.waiting": "في انتظار لعبة",
    "detector.budget": "الميزانية {ms} ملي ثانية لكل فحص؛ {quarantined} معزول",
    "detector.rejected": "إضافة مرفوضة: {origin} ({reason})",
    "link.unavailable": "رابط المتصفح غير متاح",
    "link.listening": "يستمع على 127.0.0.1:{port}",
    "link.messages": "وارد {in_count} / صادر {out_count} رسالة",
    "link.rate_limited": "، {count} محدود المعدّل",
    "audit.close_app": "إغلاق تطبيق",
    "audit.block_website": "حجب موقع",
    "audit.wait_session": "انتظار المباراة",
    "audit.warn": "تحذير",
    "audit.notify": "إشعار",
    "outcome.executed": "تم",
    "outcome.in_progress": "جارٍ التنفيذ",
    "outcome.failed": "فشل",
    "outcome.skipped": "تم التخطي",
    "outcome.deferred": "مؤجّل",
    "outcome.protected": "محمي",
    "detail.paused": "أوقفتها مؤقتًا",
    "detail.warn_only": "تحذير فقط",
    "detail.no_extension": "لا توجد إضافة متصفح متصلة",
    "detail.pushed_to_browser": "أُرسل إلى المتصفح",
    "detail.target_not_running": "لم تكن قيد التشغيل",
    "detail.no_candidates": "لا توجد عملية لإغلاقها",
    "detail.nothing_to_do": "لا شيء لفعله",
    "detail.unknown_action": "إجراء غير معروف",
    "detail.closing": "قيد الإغلاق بالفعل (مهلة الإغلاق جارية)",
    "detail.grandfathered_note": "تُركت النسخة العاملة دون إغلاق (الوضع العادي)",
    "detail.match_finished": "انتهت المباراة ثم أُغلق",
    "detail.pids": "{count} عملية",
    "detail.grandfathered": "{count} تُركت قيد التشغيل (الوضع العادي)",
    "detail.pid": "العملية {pid} ({method})",
    "detector.source_builtin": "مدمج",
    "detector.source_plugin": "إضافة",
    "detector.errors": "{timeouts} مهلة و{errors} خطأ",
    "title.window": "مدير الوقت: {state}",
    # ---------------------------------------------------------------- widgets
    "card.edit": "تعديل",
    "card.disable": "تعطيل",
    "card.enable": "تفعيل",
    "card.delete": "حذف القاعدة",
    "card.more": "إجراءات أخرى",
    "card.delete_confirm": "حذف قاعدة {target}؟",
    "card.deleted": "تم حذف القاعدة",
    "card.paused_suffix": " · متوقّفة مؤقتًا",
    # ------------------------------------------------------------ main window
    "mw.title": "مدير الوقت",
    "nav.dashboard": "لوحة التحكم",
    "nav.rules": "القواعد",
    "nav.settings": "الإعدادات",
    "stat.today": "وقت الاستخدام اليوم",
    "stat.limit": "الحدود اليومية",
    "stat.limit_sub": "متبقٍ {remaining}",
    "stat.limit_none": "لا توجد حدود يومية",
    "stat.rules": "القواعد النشطة",
    "stat.rules_sub": "من {total}",
    "stat.delta_up": "أكثر من أمس بمقدار {duration}",
    "stat.delta_down": "أقل من أمس بمقدار {duration}",
    "stat.delta_same": "مثل أمس",
    "stat.delta_none": "لا يوجد استخدام مسجل أمس",
    "stat.week": "هذا الأسبوع",
    # --- reports -----------------------------------------------------------
    "nav.reports": "التقارير",
    "dlg.save": "حفظ",
    "dlg.cancel": "إلغاء",
    "dlg.close": "إغلاق",
    "dlg.ok": "تمام",
    "dlg.delete": "حذف",
    "report.title": "التقارير",
    "report.subtitle": "آخر سبعة أيام من السجل المحفوظ",
    "report.panel_week": "آخر سبعة أيام",
    "report.panel_rules": "لكل قاعدة",
    "report.col_rule": "القاعدة",
    "report.col_today": "اليوم",
    "report.col_yesterday": "أمس",
    "report.col_week": "سبعة أيام",
    "report.col_enforced": "نُفِّذ",
    "report.no_record": "لا سجل",
    "report.empty": "لا توجد قواعد بعد، فلا يوجد ما تعرضه التقارير.\n\n"
                    "حين تبدأ قاعدة بتتبع شيء، تظهر أيامها هنا.",
    "report.empty_action": "أنشئ قاعدتك الأولى",
    "report.tile_week": "سبعة أيام",
    "report.week_sub": "أيام مسجّلة: {days}",
    "report.tile_average": "المتوسط اليومي",
    "report.average_sub": "لكل يوم مسجّل",
    "report.average_none": "لا أيام مسجّلة",
    "report.tile_enforced": "ما نُفِّذ",
    "report.enforced_sub": "إجراء خلال الأسبوع",
    "report.enforced_none": "لم يُنفَّذ شيء",
    "report.rules_none": "لا شيء مسجل في آخر سبعة أيام بعد.",
    "report.week_of": "{used} من {limit}",
    "mw.starting": "جارٍ البدء…",
    "mw.chip_starting": "يبدأ",
    "mw.pause": "إيقاف مؤقت",
    "mw.pause_for": "إيقاف مؤقت لمدة {minutes} دقيقة",
    "mw.pause_until_tomorrow": "إيقاف حتى الغد (بحد أقصى {hours} ساعة)",
    "mw.resume": "استئناف التتبع",
    "mw.new_rule": "قاعدة جديدة",
    "mw.import_schedule": "استيراد جدول…",
    "mw.settings": "الإعدادات",
    "mw.guide": "الدليل",
    "mw.rules_title": "قواعدك",
    "mw.rules_meta": "{count} قاعدة · {active} مُفعَّلة",
    "mw.panel_browser": "إضافة المتصفح",
    "mw.panel_link": "رابط الوكيل",
    "mw.panel_detectors": "كاشفات الألعاب",
    "mw.panel_timeline": "آخر عمليات التنفيذ",
    "mw.panel_help": "مساعدة",
    "help.title": "تثبيت إضافة المتصفح",
    "help.intro": "قواعد المواقع ينفّذها امتداد صغير لمتصفح Chrome أو Edge. المهمة كلها "
                  "ثلاث خطوات وتستغرق دقيقتين تقريبًا. ولا شيء يغادر هذا الجهاز: "
                  "الإضافة تتحدث مع 127.0.0.1 فقط.",
    "help.step1": "افتح ‎chrome://extensions‎ في Chrome (و‎edge://extensions‎ في Edge)، "
                  "وشغّل «وضع المطوّر» (Developer mode)، ثم اضغط «Load unpacked».",
    "help.step2": "اختر هذا المجلد، أي المجلد الذي يحتوي على ‎manifest.json‎:",
    "help.path_note": "في التثبيت المحزوم يوجد داخل مجلد التطبيق بجوار "
                      "TimeManagerTray.exe؛ ويطبعه الأمر "
                      "TimeManager.exe --show-extension-path.",
    "help.path_missing": "ملف ‎manifest.json‎ غير موجود في هذا المجلد، أي أن هذه النسخة "
                         "تنقصها بيانات الإضافة. أعد تثبيت التطبيق (أو شغّله من "
                         "المصدر) لاستعادتها.",
    "help.step3": "افتح «إعدادات» الإضافة، والصق رمز الاقتران، ثم اضغط "
                  "«Save & test»:",
    "help.token_note": "المضيف 127.0.0.1 · المنفذ {port}. الرمز سرّ خاص بهذا الجهاز: "
                       "تجديده من الإعدادات ▸ إضافة المتصفح يفصل كل المتصفحات حتى "
                       "تُعيد الاقتران.",
    "help.copy_path": "نسخ المسار",
    "help.copy_token": "نسخ الرمز",
    "help.path_copied": "تم نسخ مسار المجلد إلى الحافظة.",
    "help.token_copied": "تم نسخ رمز الاقتران إلى الحافظة.",
    "help.open_folder": "فتح المجلد",
    "help.close": "إغلاق",
    "help.footer": "بعد الاقتران تعرض لوحة «إضافة المتصفح» اسم المتصفح وعدّادات "
                   "الرسائل. وفي صفحة «الدليل» داخل الإضافة (الإعدادات ▸ Guide) صور "
                   "وجدول لاستكشاف الأخطاء.",
    "mw.empty": "لا توجد قواعد بعد.\n\nتتبّع تطبيقًا أو لعبة أو موقعًا لتحديد حد يومي "
                "أو حد لكل جلسة.",
    "mw.empty_action": "أنشئ قاعدتك الأولى",
    "mw.nothing_enforced": "لم يُنفَّذ أي إجراء اليوم بعد.",
    "mw.quit_title": "إغلاق مدير الوقت",
    "mw.quit_body": "هل تريد إغلاق الوكيل؟\n\nستتوقف المراقبة والتنفيذ حتى تعيد "
                    "تشغيله.",
    "mw.paused_chip": "متوقّف مؤقتًا · {duration}",
    "mw.tooltip_profile": "الملف الشخصي: {path}",
    # -------------------------------------------------------------------- tray
    "tray.open_dashboard": "فتح لوحة التحكم",
    "tray.usage_today": "استخدام اليوم",
    "tray.total_line": "إجمالي الوقت: {total} · الحد اليومي: {limit}",
    "tray.total_none": "إجمالي الوقت: {total} · بدون حد يومي",
    "tray.no_rules": "لا توجد قواعد بعد",
    "tray.pause_tracking": "إيقاف التتبع مؤقتًا",
    "tray.minutes": "{minutes} دقيقة",
    "tray.resume": "استئناف",
    "tray.rules": "القواعد والاستخدام…",
    "tray.show_guide": "عرض الدليل",
    "tray.language": "اللغة",
    "tray.quit": "إغلاق مدير الوقت",
    "tray.tooltip": "مدير الوقت: {status}\n{line}",
    # ------------------------------------------------------- settings dialog
    "set.title": "إعدادات مدير الوقت",
    "set.group_language": "اللغة",
    "set.language": "اللغة",
    "set.language_hint": "يُطبَّق فورًا على لوحة التحكم وقائمة أيقونة النظام. اختيار "
                         "العربية يحوّل التطبيق بالكامل إلى الاتجاه من اليمين إلى "
                         "اليسار.",
    "set.group_appearance": "المظهر",
    "set.theme": "المظهر",
    "set.theme_airy": "فاتح وخفيف",
    "set.theme_navy": "داكن ويندوز",
    "set.theme_fluent": "ويندوز فلوينت (فاتح)",
    "set.theme_hint": "ثلاثة مظاهر كاملة، تُطبَّق على كل النوافذ دفعة واحدة. ومظهر "
                      "داكن ويندوز يتبع تدرّج ويندوز 11 الداكن ويحتفظ بالبنفسجي "
                      "للتحديد والتركيز والحالة النشطة فقط. وكل مظهر مفحوص لتباين "
                      "مقروء في كل الشاشات. الاختيار ثابت من هنا، ولا يتبع إعداد "
                      "الوضع الفاتح/الداكن في ويندوز.",
    "set.group_monitoring": "المراقبة",
    "set.check_every": "الفحص كل",
    "set.foreground_only": "احتسب التطبيق فقط أثناء وجوده في المقدمة",
    "set.grace": "مهلة بعد فقدان التركيز",
    "set.idle": "تجاهل وقت الخمول بعد",
    "set.idle_off": "معطّل",
    "set.browser_foreground": "اشترط وجود المتصفح في المقدمة لاحتساب وقت المواقع",
    "set.close_timeout": "مهلة الإغلاق التدريجي",
    "set.group_browser": "إضافة المتصفح",
    "set.port_busy": "البورت {port} مشغول ببرنامج تاني. اختار بورت غيره.",
    "set.port_range": "البورت لازم يكون بين 1024 و 65535.",
    "set.port_no_agent": "الوكيل مش شغال، فمفيش حاجة تسمع.",
    "set.port_link_down": "الاتصال بالمتصفح مش شغال في النسخة دي.",
    "set.port_bind_failed": "البورت {port} مفتحش. اختار بورت غيره.",
    "set.port_listening": "بيسمع على 127.0.0.1:{port}",
    "set.port_not_listening": "مفيش حاجة بتسمع: {error}",
    "set.copy_pairing": "انسخ بيانات الربط",
    "set.pairing_copied": "المضيف والبورت والرمز اتنسخوا. الصقهم في صفحة إعدادات الإضافة.",
    "set.pairing_hint": "الإضافة محتاجة التلاتة: المضيف والبورت ورمز الربط، ولازم يكونوا مطابقين للصفحة دي بالظبط.",
    "set.pair_host": "المضيف",
    "set.pair_port": "البورت",
    "set.pair_token": "الرمز",
    "set.agent_port": "منفذ الوكيل",
    "set.token": "رمز الاقتران",
    "set.show": "إظهار",
    "set.hide": "إخفاء",
    "set.copy": "نسخ",
    "set.regen": "تجديد الرمز",
    "set.hint": "الصق هذا الرمز في صفحة إعدادات الإضافة. تجديد الرمز يُلغي الرمز "
                "القديم ويعيد تشغيل رابط المتصفح، وستحتاج إلى إعادة اقتران كل متصفح.",
    "set.group_general": "عام",
    "set.startup": "تشغيل مدير الوقت مع ويندوز",
    "set.start_menu_shortcut": "ضيف Time Manager في قائمة ابدأ",
    "set.start_menu_shortcut_hint": "اختصار للمستخدم ده بس. لو قفلته هيتشال. ومفيش حاجة هنا بتطلب كلمة سر المدير.",
    "set.font": "الخط",
    "set.font_default": "الافتراضي (زي ما هو)",
    "set.notifications": "إظهار إشعارات سطح المكتب للتحذيرات والحدود",
    "set.backup_now": "إنشاء نسخة احتياطية الآن",
    "set.data": "البيانات",
    "set.group_strict": "حماية الوضع الصارم",
    "set.watchdog": "أعد تشغيل الوكيل إذا توقف (مهمة مجدولة تفحص كل دقيقة)",
    "set.protect_hint": "كل ما يفعله مدير الوقت لمنع التحايل ظاهر في سجل التدقيق: "
                        "القواعد الصارمة تحتفظ بمدخل بدء التشغيل في ويندوز (ويُعاد "
                        "إضافته إذا حُذف)، ولا يمكن تصفير الاستخدام بتعديل قاعدة "
                        "البيانات، والوكيل الذي أُغلق قسرًا يُبلّغ عن الفجوة في "
                        "التشغيل التالي. المهمة المجدولة تُنشئ مهمة باسم «Time "
                        "Manager Watchdog» يمكنك فحصها أو حذفها من مجدول المهام.",
    "set.protect_hint_nonwindows": " (تحتاج المهمة المجدولة إلى ويندوز وهي غير متاحة "
                                    "على هذا النظام.)",
    "set.saved": "تم الحفظ. الاتصال بالمتصفح شغال على البورت اللي فوق، وتغييرات "
                 "المراقبة تُطبَّق عند بدء الوكيل في المرة القادمة.",
    "set.autostart_windows_only": " (بدء التشغيل التلقائي متاح على ويندوز فقط)",
    "set.autostart_failed": " (لم يُضبط بدء التشغيل التلقائي: {error})",
    "set.watchdog_note": " (المهمة المجدولة: {action}, {detail})",
    "set.token_copied": "تم نسخ الرمز إلى الحافظة.",
    "set.regen_title": "تجديد الرمز",
    "set.regen_body": "سيتم فصل المتصفحات المتصلة بالرمز الحالي ويلزم إعادة "
                      "اقترانها.\n\nهل تريد المتابعة؟",
    "set.new_token": "تم إصدار رمز جديد؛ أُعيد تشغيل رابط المتصفح. الصقه مرة أخرى في "
                     "إعدادات الإضافة.",
    "set.backup_failed": "فشل النسخ الاحتياطي: {error}",
    "set.backup_written": "تم إنشاء نسخة احتياطية في {target}",
    "set.nothing_to_backup": "لا يوجد ما يمكن نسخه بعد.",
    # ---------------------------------------------------------- rule editor
    "re.title_edit": "تعديل قاعدة",
    "re.title_new": "قاعدة جديدة",
    "re.group_basics": "ما الذي تريد تحديده",
    "re.name": "الاسم",
    "re.name_placeholder": "مثال: Discord أو League of Legends أو YouTube",
    "re.type": "النوع",
    "re.type_app": "تطبيق (exe)",
    "re.type_game": "لعبة",
    "re.type_website": "موقع (نطاق)",
    "re.known_game": "لعبة معروفة",
    "re.pick_game": "اختر لعبة معروفة…",
    "re.target": "الهدف",
    "re.target_placeholder": "discord.exe  •  league of legends.exe  •  youtube.com",
    "re.placeholder_site": "youtube.com",
    "re.placeholder_game": "league of legends.exe",
    "re.placeholder_app": "discord.exe",
    "re.browse": "استعراض…",
    "re.also_match": "مطابقة أيضًا",
    "re.also_match_placeholder": "اختياري: ملفات تنفيذية إضافية مفصولة بفواصل "
                                 "(المشغّل، العمليات المساعدة)",
    "re.group_limits": "الحدود",
    "re.daily": "حد يومي",
    "re.session": "حد لكل جلسة",
    "re.weekly": "حد أسبوعي",
    "re.suffix_hours": " ساعة",
    "re.warn_me": "نبّهني",
    "re.warn_placeholder": "دقائق قبل انتهاء الحد، مفصولة بفواصل",
    "re.when_limit": "عند بلوغ الحد",
    "re.mode": "الوضع",
    "re.mode_normal_hint": "يمكن للنسخ التي تعمل بالفعل أن تكمل جلستها.",
    "re.mode_strict_hint": "يُطبَّق الحد فورًا: يُمنع إعادة التشغيل ولا يمكن التحايل على العداد.",
    "re.mode_normal": "عادي: يُترك للنُسخ العاملة حاليًا أن تُكمل",
    "re.mode_strict": "صارم: الإغلاق أو الحجب فورًا وعند إعادة التشغيل",
    "re.group_schedule": "الجدول الزمني",
    "re.always": "فعّالة دائمًا",
    "re.days": "الأيام",
    "re.only_between": "فقط بين",
    "re.action_block_site": "حجب الموقع في المتصفح",
    "re.action_warn": "تحذيري فقط",
    "re.action_wait": "الانتظار حتى انتهاء المباراة ثم الإغلاق",
    "re.action_close": "إغلاق التطبيق",
    "re.action_prevent": "منع تشغيله",
    "re.hint_website": "النطاقات فقط، مثل youtube.com (وتُحتسب النطاقات الفرعية "
                       "أيضًا. الحجب تنفّذه إضافة المتصفح.",
    "re.hint_app": "اسم العملية كما يظهر في «إدارة المهام»، مثل discord.exe. "
                   "الإغلاق يتم بلطف أولًا (WM_CLOSE).",
    "re.hint_game": "الملف التنفيذي الرئيسي للعبة. يمكن للحد أن ينتظر انتهاء المباراة "
                    "عندما تعرف كاشفة اللعبة حالة الجلسة.",
    "re.preset_hint": "{name} يتابعها كاشف اللعبة '{id}': يمكن للحد أن ينتظر انتهاء "
                      "المباراة بدل أن يقطعها.",
    "re.caveat.valorant": " قائمة VALORANT والمباراة يعملان في عملية واحدة، لذا يعني "
                          "«الانتظار» أن يُطبَّق الحد بعد إغلاق اللعبة. اختر «إغلاق» أو "
                          "«حجب» إن أردت الحد فورًا.",
    "re.caveat.repo": " لا يوفّر R.E.P.O. أي إشارة محلية للقائمة أو المباراة، لذا يعني "
                      "«الانتظار» أن يُطبَّق الحد بعد إغلاق اللعبة. اختر «إغلاق» أو "
                      "«حجب» إن أردت الحد فورًا.",
    "re.caveat.teamfight_tactics": " تشترك TFT في عملية المباراة مع League of Legends، "
                                   "لذا ينتظر الحد ما دامت أي مباراة في League جارية "
                                   "(ولا يُغلق اللعبة الخطأ أبدًا).",
    "re.mode_normal_short": "عادي",
    "re.mode_strict_short": "صارم",
    "re.saved_title": "تم حفظ القاعدة",
    "re.saved_body": "{name}\n\n{type} · {target}\nيومي: {daily} · لكل جلسة: {session}"
                     " · أسبوعي: {weekly}\nالإجراء: {action} · الوضع: {mode}",
    "re.minutes": "{minutes} دقيقة",
    "re.suffix_minutes": " دقيقة",
    "set.suffix_seconds": " ث",
    "re.none": "لا شيء",
    "re.err_need_name": "أعطِ القاعدة اسمًا.",
    "re.err_need_limits": "حدّد حدًّا يوميًّا أو لكل جلسة أو أسبوعيًّا، "
                          "أو أيًّا منها معًا.",
    "re.err_need_target": "حدّد هدفًا للقاعدة (اسم ملف تنفيذي أو نطاق).",
    "re.err_need_days": "اختر يومًا واحدًا على الأقل.",
    "re.err_window_order": "يجب أن يختلف وقت بداية النافذة عن نهايتها.",
    "re.err_need_day": "اختر يومًا واحدًا على الأقل.",
    "re.add_window": "إضافة فترة زمنية",
    "re.remove_window": "حذف هذه الفترة",
    "re.import_schedule": "استيراد من ملف…",
    "re.import_title": "اختر ملف الجدول",
    "re.import_multiple": "هذا الملف يصف أكثر من قاعدة ({names}). استورده من الشاشة "
                          "الرئيسية، أو اجعل لكل قاعدة ملفًا.",
    "import.filter": "ملفات الجداول (*.json *.csv *.txt);;كل الملفات (*)",
    "import.none_matched": "لا توجد قاعدة مطابقة: {names}",
    "import.confirm_body": "أطبّق هذا الجدول على {count} قاعدة؟",
    "import.unmatched": "تم تجاهلها لعدم وجود قاعدة بهذا الاسم: {names}",
    "import.done": "تم تطبيق الجدول على {count} قاعدة.",
    "re.pick_app_title": "اختر التطبيق",
    "re.pick_app_filter": "الملفات التنفيذية (*.exe);;كل الملفات (*)",
    # --------------------------------------------------------- onboarding tour
    "tour.step_counter": "الخطوة {current} من {total}",
    "tour.next": "التالي",
    "tour.back": "السابق",
    "tour.skip": "تخطّي",
    "tour.done": "فهمت",
    "tour.replay": "إعادة عرض الجولة التعريفية",
    "tour.welcome.title": "مرحبًا بك في مدير الوقت",
    "tour.welcome.body": "جولة سريعة مدتها ٣٠ ثانية في لوحة التحكم. استخدم «التالي» "
                         "للمتابعة و«السابق» للرجوع، أو Esc للإغلاق في أي وقت.",
    "tour.rules.title": "قواعدك هنا",
    "tour.rules.body": "كل بطاقة تخصّ تطبيقًا أو لعبة أو موقعًا. الشريط يوضح ما "
                       "استُهلك من حد اليوم، والشارة تخبرك بما يفعله الوكيل الآن.",
    "tour.new_rule.title": "أنشئ قاعدتك الأولى",
    "tour.new_rule.body": "اضغط «قاعدة جديدة» لاختيار تطبيق أو نطاق موقع أو لعبة من "
                          "القوالب الجاهزة، ثم حدّد حدًّا يوميًّا أو حدًّا لكل جلسة أو "
                          "كليهما.",
    "tour.pause.title": "الإيقاف المؤقت محدود بوقت",
    "tour.pause.body": "الإيقاف المؤقت يوقف الاحتساب من ١٥ إلى ١٢٠ دقيقة. القواعد "
                       "الصارمة تبقى فعّالة أثناء الإيقاف. وهذا مقصود، وسيظهر تنبيه "
                       "بذلك.",
    "tour.extension.title": "حدود المواقع تحتاج إضافة المتصفح",
    "tour.extension.body": "قواعد المواقع تنفّذها إضافة صغيرة لمتصفح Chrome أو Edge "
                           "تُبلّغ عن علامة التبويب النشطة. إلى أن يتم الاقتران ستقول "
                           "هذه اللوحة «لا يوجد متصفح متصل». اضغط «مساعدة» هنا: تعرض "
                           "المجلد المطلوب تحميله والرمز المطلوب لصقه، وكلاهما قابل "
                           "للنسخ. والشرح الكامل في docs/INSTALL-EXTENSION.md.",
    "tour.detectors.title": "لا تُقاطَع الألعاب أبدًا",
    "tour.detectors.body": "لوحة الكاشفات توضح من يراقب أي لعبة. الحد الذي ينتهي في "
                           "منتصف مباراة ينتظر انتهاءها، والجواب المجهول يعني دائمًا "
                           "«الانتظار».",
    "tour.timeline.title": "كل إجراء مُسجَّل",
    "tour.timeline.body": "الإغلاق والحجب والتخطّي تظهر هنا مع السبب. ونتائج مكافحة "
                          "التحايل (وكيل أُغلق، عدّاد مُمحى، ساعة متراجعة) تظهر بالأحمر "
                          "أعلى قائمة القواعد.",
    "tour.language.title": "العربية / English",
    "tour.language.body": "اضغط أيقونة الكرة الأرضية في الأعلى (أو الإعدادات ▸ اللغة) "
                          "لتحويل التطبيق بالكامل إلى العربية. ينقلب الاتجاه إلى "
                          "اليمين‑إلى‑اليسار فورًا ويُحفظ اختيارك.",
    "tour.finish.title": "هذه هي لوحة التحكم كاملة",
    "tour.finish.body": "يمكنك إعادة هذه الجولة في أي وقت من زر «الدليل» أو قائمة أيقونة "
                        "النظام أو الإعدادات. كل شيء يبقى على هذا الجهاز: بلا حساب ولا "
                        "سحابة ولا تتبّع.",
    "update.available": "يتوفر إصدار أحدث: {version}",
    "update.download": "تنزيل",
    "update.downloading": "جارٍ تنزيل التحديث...",
    "update.ready": "الإصدار {version} جاهز، وسيعمل في المرة القادمة التي تفتح فيها التطبيق.",
    "update.restart": "أعد التشغيل عشان تخلص",
    "update.restart_hint": "بيقفل النسخة دي ويفتح النسخة اللي اتنزلت خلاص.",
    "update.restart_wait": "فيه جلسة شغالة. إعادة التشغيل دلوقتي هتوقفها مكانها، فده مستني لحد ما تخلص.",
    "update.failed": "تعذّر تنزيل التحديث. حاول مرة أخرى لاحقًا.",
    # ------------------------------------------------------- study sessions
    "nav.sessions": "جلسات المذاكرة",
    "set.study_sound_filter": "صوت أو فيديو (*.mp3 *.wav *.ogg *.oga *.flac *.m4a *.aac *.opus *.mp4 *.m4v *.mov *.mkv *.webm *.avi)",
    "set.study_sound_no_audio": "{name} مفيهوش مسار صوت، فمش هيكون فيه حاجة تتشغل. اختار ملف فيه صوت.",
    "set.study_sound_unreadable": "{name} مفتحش كصوت. اختار ملف النسخة دي تقدر تشغله (زي mp3 أو wav أو m4a أو mp4 أو mkv).",
    "set.group_study_cycle": "سلوك جلسة المذاكرة",
    "set.study_pause_after": "توقف لو مفيش حد قدام الشاشة (دقايق)",
    "set.study_pause_off": "0 معناها الجلسة تكمل حتى لو مش موجود. أي رقم تاني: الجلسة تتوقف بعد المدة دي من غير ما يكون فيه حد قدام الشاشة، فالوقت يقف، والبرامج اللي الجلسة بتقفلها تفضل مقفولة، وترجع لوحدها أول ما ترجع.",
    "set.study_sequence": "شغّل الجلسات ورا بعض",
    "set.study_sequence_hint": "الجلسة اللي تبدأ متأخرة تاخد وقتها كامل من لحظة ما تبدأ فعلاً، واللي بعدها تبدأ لما تخلص هي بدل ميعادها الثابت. اليوم ممكن يخلص متأخر، ومفيش جلسة تتقص ولا تتحسب فايتة. ولو الخيار مقفول، كل جلسة تفضل مربوطة بنافذتها والبداية المتأخرة تاخد اللي فاضل بس.",
    "set.study_pomodoro": "قسّم الجلسة لوقت تركيز واستراحة",
    "set.study_pomodoro_work": "وقت التركيز (دقايق)",
    "set.study_pomodoro_break": "وقت الاستراحة (دقايق)",
    "set.study_pomodoro_quick": "بداية سريعة",
    "set.study_pomodoro_hint": "الاستراحات محسوبة جوه وقت الجلسة، مش زيادة عليه. الاستراحة الطويلة بعد كل ٤ فترات تركيز بتساوي تلات أضعاف الاستراحة القصيرة، وبحد أقصى ٣٠ دقيقة. وقت التركيز ٥ دقايق على الأقل، والاستراحة نص وقت التركيز كحد أقصى. ولو وقت التركيز قد الجلسة نفسها، الجلسة ملهاش استراحة: جلسة ٤٥ دقيقة على ٤٥/١٥ معناها فترة تركيز واحدة ٤٥ دقيقة.",
    "set.group_study_sound": "صوت المذاكرة",
    "set.study_sound": "الصوت",
    "set.study_sound_choose": "اختيار...",
    "set.study_sound_enabled": "شغّل صوت وقت جلسات المذاكرة",
    "set.study_sound_builtin": "مطر جاهز",
    "set.study_sound_restore": "رجوع للمطر الجاهز",
    "set.study_sound_hint": "بيشتغل مطر جاهز وقت الجلسة. اختار ملف لو عايز تغيّره — ملف صوت أو فيديو عادي، بيتشغل صوته ومش بيتعرض شكله — أو شيل العلامة لو عايز تذاكر في هدوء.",
    "study.problem.empty": "الملف فاضي.",
    "study.problem.json": "JSON غير صالح في السطر {line}: {message}.",
    "study.problem.not_object": "الملف لازم يكون كائن JSON واحد.",
    "study.problem.format": "ده مش ملف خطة مذاكرة: الصيغة {found} والمتوقع {expected}.",
    "study.problem.no_sessions": "الملف مفيهوش قائمة جلسات.",
    "study.problem.no_entries": "الخطة مفيهاش جلسات.",
    "study.problem.excluded_not_list": "excluded_dates لازم تكون قائمة تواريخ.",
    "study.problem.excluded_bad_date": "{value} مش تاريخ. اكتبه بالشكل YYYY-MM-DD.",
    "study.problem.book_not_resolved": "{subject}: الكتاب لسه مش في المكتبة، فجلساته هتفتح ملف المادة نفسه لحد ما تختار كتاب.",
    "study.problem.entry_not_object": "العنصر مش كائن JSON.",
    "study.problem.unknown_field": "فيه حقل مش مدعوم: {fields}.",
    "study.problem.recurrence": "التكرار {value}. النسخة دي بتخزن جلسات بتاريخها، فبنسورد ONCE بس.",
    "study.problem.domains": "{field} فيه مواقع، والجلسة هنا مفيهاش قائمة مواقع لسه.",
    "study.problem.missing": "ناقص {fields}.",
    "study.problem.duplicate": "نفس الجلسة موجودة قبل كده في العنصر {first}.",
    "study.problem.invalid": "قيمة مش صالحة: {detail}",
    "study.problem.bad_duration": "المدة لازم تكون بين دقيقة و٢٤ ساعة.",
    "study.problem.bad_time": "وقت البداية لازم يكون HH:MM.",
    "study.problem.bad_date": "التاريخ لازم يكون YYYY-MM-DD.",
    "study.problem.bad_pdf": "الجلسة محتاجة ملف PDF.",
    "study.problem.bad_name": "اسم الجلسة لازم يكون من ١ لـ ١٢٠ حرف.",
    "study.problem.bad_subject": "اسم المادة لازم يكون من ١ لـ ١٢٠ حرف.",
    "study.problem.counted_not_allowed": "برامج المذاكرة لازم تكون مسموحة كمان: {apps}",
    "study.title": "جلسات المذاكرة",
    "study.subtitle": "جلسات بتاريخها: كل واحدة تنبّهك في وقتها، وتقفل كل حاجة مش في قائمتها لحد ما تخلص.",
    "study.count": "{count} جلسة",
    "study.empty": "مفيش جلسات مذاكرة لسه.",
    "study.empty_hint": "استورد ملف خطة المذاكرة (instinct-study-plan/1) عشان الشاشة تتملي.",
    "study.group_today": "النهاردة",
    "study.group_upcoming": "الجاي",
    "study.group_past": "خلصت",
    "study.group_missed": "لم تبدأ",
    "study.not_started_short": "لم تبدأ",
    "study.now": "بتذاكر دلوقتي",
    "study.left": "فاضل {duration}",
    "study.ends_at": "بتخلص {time}",
    "study.next": "الجاي: {subject}",
    "study.next_at": "{date} الساعة {time}",
    "study.focus_estimate": "تقدير: {active} تركيز، {passive} قراءة، {away} بعيد",
    "study.focus_note": "ده تقدير من نشاط القارئ والكيبورد، مش قياس.",
    "study.reader_unavailable": "قارئ الملفات مش شغال في النسخة دي: {detail}. الجلسات لسه بتشتغل والبرامج المسموحة لسه بتتطبق.",
    "study.reminder_title": "بدأت جلسة المذاكرة",
    "study.reminder_body": "{subject} لمدة {duration}. البرامج اللي في قائمتها بس هتفضل مفتوحة.",
    "study.block_title": "وقت المذاكرة",
    "study.block_left_session": "فاضل {duration} في الجلسة",
    "study.block_interval": "فاضل {duration} في فترة التركيز",
    "study.block_reason": "{app} مش في قائمة الجلسة. البرنامج شغال زي ما هو، مش بيتقفل.",
    "study.block_return": "ارجع للمذاكرة",
    "study.block_release": "ده بيتشال لوحده أول ما فترة التركيز تخلص.",
    "study.waiting": "مستنية منك",
    "study.waiting_short": "مستنية",
    "study.waiting_hint": "خلصت الاستراحة. مفيش حاجة شغالة ولا بتتقفل لحد ما تدوس كمل، ووقت الجلسة واقف.",
    "study.continue": "كمل",
    "study.break_over_title": "خلصت الاستراحة",
    "study.break_over_body": "دوس كمل لما تكون جاهز: وقت الجلسة واقف لحد ما تدوس.",
    "study.interval_work_name": "تركيز",
    "study.interval_break_name": "استراحة",
    "study.interval_long_break_name": "استراحة طويلة",
    "study.paused": "الجلسة متوقفة",
    "study.paused_short": "متوقفة",
    "study.paused_reason": "مفيش حد قدام الشاشة، فالوقت وقف.",
    "study.paused_resume": "بترجع لوحدها أول ما ترجع.",
    "study.break_release": "استراحة: البرامج مفتوحة لحد ما تخلص.",
    "study.interval_work": "تركيز · فاضل {duration}",
    "study.interval_break": "استراحة · فاضل {duration}",
    "study.interval_long_break": "استراحة طويلة · فاضل {duration}",
    "study.plan_split": "جوه الجلسة: {work} تركيز + {rest} استراحة",
    "study.pomodoro_work_title": "وقت التركيز",
    "study.pomodoro_work_body": "{subject} · تركيز لمدة {duration}.",
    "study.pomodoro_break_title": "بدأت الاستراحة",
    "study.pomodoro_break_body": "{duration}. البرامج مفتوحة لحد ما تخلص.",
    "study.pomodoro.work_number": "وقت التركيز لازم يكون عدد دقايق صحيح.",
    "study.pomodoro.break_number": "وقت الاستراحة لازم يكون عدد دقايق صحيح.",
    "study.pomodoro.work_min": "وقت التركيز لازم ٥ دقايق على الأقل.",
    "study.pomodoro.work_max": "وقت التركيز مينفعش يعدي ٢٤ ساعة.",
    "study.pomodoro.break_min": "الاستراحة لازم دقيقة على الأقل.",
    "study.pomodoro.break_over_half": "الاستراحة مينفعش تزيد عن نص وقت التركيز.",
    "study.pomodoro.work_over_session": "وقت التركيز أطول من أقصر جلسة في الخطة ({duration}).",
    "study.allowed": "المسموح",
    "study.allowed_none": "مفيش حاجة تانية",
    "study.col_time": "الوقت",
    "study.col_subject": "المادة",
    "study.col_name": "الجلسة",
    "study.col_duration": "المدة",
    "study.import": "استيراد خطة...",
    "study.import_ok": "تم استيراد {count} جلسة.",
    "study.import_skipped": "تم استيراد {count}، واتخطّت {skipped} موجودة بالفعل.",
    "study.import_excluded": "تم استيراد {count}. و{skipped} كانوا في أيام مستثناة فاتخطّوا.",
    "study.import_warnings": "وكمان خد بالك:",
    "study.import_failed": "مفيش حاجة اتستوردت: {count} عنصر مش مقروء.",
    "study.edit": "تعديل",
    "study.edited_badge": "معدّلة",
    "study.edited_hint": "الجلسة دي مابقتش مطابقة للخطة اللي جت منها.",
    "study.shifted_badge": "مؤجلة",
    "study.shifted_hint": "الجلسة اللي قبلها اتأخرت، فدي بتبدأ لما تخلص. ميعادها الأصلي {time}.",
    "study.skip": "تخطي",
    "study.skip_hint": "تخطي الجلسة دي: تفضل في الخطة بس مش هتشتغل، والطابور يروح للي بعدها.",
    "study.skip_confirm": "تتخطى الجلسة دي؟ وقتها يتحسب خلص والطابور يروح للي بعدها، والجلسة تفضل في الخطة.",
    "study.skipped": "متخطاة",
    "study.waiting_turn": "مستنية دورها",
    "study.waiting_turn_hint": "الطابور لسه ما وصلش للجلسة دي. مش فايتة ومش متأخرة: بتبدأ لما اللي قبلها تخلص.",
    "study.edit_title": "تعديل الجلسة",
    "study.edit_subject": "المادة",
    "study.edit_time": "وقت البداية",
    "study.edit_duration": "المدة (دقايق)",
    "study.edit_name": "اسم الجلسة",
    "study.edit_allowed": "البرامج المسموحة (بفاصلة)",
    "study.edit_note": "الحفظ بيعدّل الجلسة دي بس، مش ملف الخطة، ومش بيعمل جلسة تانية. المادة والتاريخ بيفضلوا زي ما الخطة حددتهم.",
    "study.edit_domains": "المواقع المسموحة",
    "study.edit_domains_hint": "افصل بينهم بفاصلة، مثلاً khanacademy.org.",
    "study.edit_book": "الكتاب",
    "study.edit_book_none": "لسه مفيش كتاب متسجل للمادة دي",
    "study.edit_book_choose": "اختار ملف PDF…",
    "study.edit_book_replace": "غيّر الملف…",
    "study.edit_book_saved": "اتسجل للمادة.",
    "study.edit_book_note": "الكتاب بيتسجل للمادة مش للجلسة: كل جلسات المادة دي بتفتح نفس الملف.",
    "study.edit_websites": "المواقع أثناء الجلسة",
    "study.websites_block_all": "قفل كل المواقع",
    "study.websites_allowlist": "المواقع المسموحة بس",
    "study.websites_open": "النت مفتوح",
    "study.edit_websites_note": "قفل كل المواقع والمواقع المسموحة بس محتاجين إضافة المتصفح متصلة؛ من غيرها المتصفح بيتقفل أثناء الجلسة. النت المفتوح مبيضيفش قيد من الجلسة: قواعد المواقع العادية بتفضل شغالة زي ما هي.",
    "study.edit_repeat": "التكرار",
    "study.repeat_once": "التاريخ ده بس",
    "study.repeat_weekly": "كل أسبوع",
    "study.repeat_weekdays": "اختار يوم واحد على الأقل لو الجلسة أسبوعية.",
    "study.repeat_clash": "في أسابيع فيها جلسة تانية في نفس الوقت، فاتسابت بره.",
    "study.edit_overlap": "في جلسة تانية واخدة الوقت ده.",
    "study.weekly_chip": "أسبوعي",
    "set.study_mode": "لما برنامج مش مسموح",
    "set.study_mode_strict": "يتقفل (إغلاق صارم)",
    "set.study_mode_overlay": "يتغطى (طبقة فوقه)",
    "set.study_mode_hint": "الإغلاق الصارم بيقفل البرنامج، حتى لو كان مفتوح قبل الجلسة. الطبقة بتغطي الشاشة بالجلسة بدل ما تقفله. برامج النظام ومدير الوقت نفسه مش بيتلمسوا.",
    "study.edit_save": "حفظ",
    "study.cancel": "إلغاء",
    "study.edit_duplicate": "فيه جلسة تانية بنفس الوقت والمادة والاسم.",
    "study.delete": "حذف",
    "study.delete_schedule_title": "حذف الخطة",
    "study.delete_schedule_heading": "تحذف \u201c{name}\u201d؟",
    "study.delete_schedule_goes": "هيروح: {count} جلسة لسه جاية، من {first} لـ {last}، والخطة اللي بتولّدها.",
    "study.delete_schedule_goes_none": "هيروح: مفيش جلسات جاية، والخطة نفسها.",
    "study.delete_schedule_stays": "هيفضل: {count} جلسة عدت خلاص، والوقت المسجل لكل واحدة فيهم.",
    "study.delete_schedule_stays_none": "هيفضل: لسه مفيش، مفيش جلسات عدت.",
    "study.delete_schedule_keeps": "وهيفضل كمان: الكتاب المختار لمادة {subject}.",
    "study.delete_schedule_keeps_book": "وهيفضل كمان: كتاب مادة {subject} ({book}).",
    "study.delete_schedule_goes_one": "هيروح: جلسة واحدة لسه جاية، يوم {first}، والخطة اللي بتولّدها.",
    "study.delete_schedule_excluded": "{count} يوم مستثنى في الخطة هيفضلوا زي ما هما.",
    "study.delete_schedule_confirm": "احذف الخطة",
    "plans.title": "الخطط",
    "plans.heading": "الخطط اللي بتولّد جلساتك",
    "plans.empty": "مفيش خطط لسه. استورد خطة وهتظهر هنا، ومعاها الجلسات اللي بتولّدها.",
    "plans.dates": "من {first} لـ {last}",
    "plans.dates_open": "من {first}، من غير آخر يوم",
    "plans.ahead": "{count} جاية",
    "plans.no_book": "مفيش كتاب متختار",
    "plans.book": "الكتاب: {book}",
    "plans.excluded": "{count} يوم مستثنى",
    "plans.choose_book": "اختار كتاب",
    "plans.delete": "احذف الخطة",
    "plans.close": "إغلاق",
    "study.still_studying_title": "لسه بتذاكر؟",
    "study.still_studying_body": "مفيش حاجة اتحركت من {minutes} دقيقة. لو لسه شغال، قول كده والجلسة تكمل. ولو لأ، هتتوقف مكانها وترجع تكمل أول ما ترجع.",
    "study.still_studying_yes": "أيوه، لسه بذاكر",
    "study.still_studying_pause": "وقف دلوقتي",
    "study.still_studying_auto": "هتتوقف بعد {seconds} ثانية",
    "study.deleted": "الجلسة اتحذفت.",
    "study.no_pdf": "مفيش ملف",
    "study.reader.zoom_out": "تصغير",
    "study.reader.zoom_in": "تكبير",
    "study.reader.fit": "ملى العرض",
    "study.reader.page": "صفحة",
    "study.reader.go": "اذهب",
    "study.reader.search_placeholder": "ابحث في الملف…",
    "study.reader.prev": "السابق",
    "study.reader.next": "التالي",
    "study.reader.match_count": "{current} من {total}",
    "study.reader.no_matches": "مفيش نتائج",
    "study.reader.copy": "نسخ",
    "study.reader.of": "من {total}",
    "set.port_applied": "بيسمع دلوقتي على 127.0.0.1:{port}. لو الإضافة متظبطة قبل كده، انسخ بلوك الاقتران تاني.",
    "set.back_to_dashboard": "رجوع للوحة",
    "set.study_sound_test": "اسمع",
    "set.study_sound_test_stop": "وقّف",
    "set.study_sound_no_audio": "الملف ده مفيش فيه صوت يتسمع.",
    "browser.extension_outdated": "إضافة المتصفح قديمة (بتقول {found}، والتطبيق ده فيه {expected}). افتح chrome://extensions، اضغط Reload على Time Manager، وتأكد إنها متحملة من: {folder}",
    "browser.extension_ok": "إضافة المتصفح {version}، متحملة من {folder}",
    "re.covers_processes": "القاعدة دي بتغطي {count} عمليات: {list}",
    "re.store_failed": "مقدرتش أحفظ القاعدة: {error}",
    "handover.title": "التحديث جاهز",
    "handover.sitting": "نسخة {version} جاهزة، بس في جلسة شغالة في النسخة المفتوحة. مفيش حاجة اتقطعت: التحديث هيتطبق أول ما الجلسة تخلص، أو أول ما تفتح التطبيق تاني.",
    "handover.refused": "في نسخة قديمة من التطبيق ماقفلتش، فالتحديث مش قادر ياخد مكانها. اقفلها من أيقونة التراي (Quit، مش زرار قفل الشباك)، وبعدين افتح التطبيق تاني.",
    "confirm.dont_ask": "متسألنيش تاني",
    "plans.deleted_notice": "اتحذفت \u201c{name}\u201d.",
    "set.group_confirm": "التأكيدات",
    "set.confirm_rule_delete": "اسأل قبل حذف قاعدة",
    "set.confirm_schedule_delete": "اسأل قبل حذف خطة",
    "set.confirm_hint": "لو شلت العلامة، الحذف ده مش هيسأل تاني. وصندوق \u201cمتسألنيش تاني\u201d في نافذة الحذف بيعمل نفس الحاجة.",
    "set.group_updates": "التحديثات",
    "set.update_check_label": "اتأكد من التحديث",
    "set.update_check": "اتأكد دلوقتي",
    "set.update_hint": "انت شغال على {version}. التطبيق بيسأل GitHub لو في نسخة أحدث ويقولك.",
    "set.update_checking": "بيتأكد من التحديث\u2026",
    "set.update_current": "انت على أحدث نسخة ({version}).",
    "set.update_available": "نسخة {version} متاحة.",
    "set.update_failed": "مقدرتش أتأكد من التحديث. جرّب تاني بعد شوية.",

}

CATALOGS: dict[str, dict[str, str]] = {"en": EN, "ar": AR}
