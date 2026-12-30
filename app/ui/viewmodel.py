"""Presentation logic for the status surface, Qt-free and fully tested.

Everything the GUI (and `--status-json`) shows is computed here from an
`AgentService.Snapshot`, so wording, colours and numbers can be unit-tested
without a display. The Qt layer in `app/ui/qt/` only paints these values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from app.core.types import Action, Mode, RuleState, RuleType
from app.i18n import tr

# --------------------------------------------------------------------- format
#: Shown where a duration does not exist at all (never inside a sentence).
NO_DURATION = "-"


def format_duration(seconds: int | None) -> str:
    """`3725 -> "1h 02m"`, `95 -> "1m 35s"`, `600 -> "10m"`, `0 -> "0m"`.

    A zero part is dropped instead of padded on: "6m 00s" and "0s" read like a
    clock, not like time left, and "6m" is what a person says.
    """
    if seconds is None:
        return NO_DURATION
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours and minutes:
        return tr("fmt.dur_hm", hours=hours, minutes=minutes)
    if hours:
        return tr("fmt.dur_h", hours=hours)
    if minutes and secs:
        return tr("fmt.dur_ms", minutes=minutes, secs=secs)
    if minutes:
        return tr("fmt.dur_m", minutes=minutes)
    if secs:
        return tr("fmt.dur_s", secs=secs)
    return tr("fmt.dur_zero")


def format_remaining(seconds: int | None) -> str:
    if seconds is None:
        return tr("fmt.unlimited")
    return tr("fmt.left", duration=format_duration(seconds))


def format_reset(now: datetime | None = None) -> str:
    now = now or datetime.now().astimezone()
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return tr("fmt.resets", duration=format_duration(int((midnight - now).total_seconds())))


WEEKDAYS = frozenset({"MON", "TUE", "WED", "THU", "FRI"})
WEEKENDS = frozenset({"SAT", "SUN"})
DAY_ORDER = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def schedule_text(schedule) -> str:
    """Readable summary of a `Schedule` (or None for "always")."""
    if schedule is None:
        return tr("schedule.always")
    days = schedule.days
    if days is None or days == frozenset(DAY_ORDER):
        label = tr("schedule.every_day")
    elif days == WEEKDAYS:
        label = tr("schedule.weekdays")
    elif days == WEEKENDS:
        label = tr("schedule.weekends")
    else:
        label = "/".join(
            tr(f"day.{token}") for token in sorted(days, key=DAY_ORDER.index)
        )
    spans = ", ".join(
        f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')}"
        for start, end in schedule.windows
    )
    return f"{label} {spans}".strip()


# ---------------------------------------------------------------------- roles
#: Colour roles the Qt theme maps to actual colours (kept as strings so the
#: viewmodel has no Qt dependency).
ROLE_OK = "ok"
ROLE_WARN = "warn"
ROLE_BAD = "bad"
ROLE_INFO = "info"
ROLE_MUTED = "muted"

#: Enum member -> catalog key (resolved at call time: language can change
#: while the app is running, so module-level strings would freeze one language).
ACTION_KEYS = {
    Action.CLOSE: "action.close_app",
    Action.BLOCK: "action.block",
    Action.WAIT_FOR_SESSION_END: "action.wait_session",
    Action.WARN_ONLY: "action.warn_only",
}

TYPE_KEYS = {
    RuleType.APPLICATION: "type.app",
    RuleType.GAME: "type.game",
    RuleType.WEBSITE: "type.website",
}

MODE_KEYS = {
    Mode.NORMAL: "re.mode_normal_short",
    Mode.STRICT: "re.mode_strict_short",
}

DETECTOR_SOURCE_KEYS = {
    "builtin": "detector.source_builtin",
    "plugin": "detector.source_plugin",
}


def mode_label(mode) -> str:
    """`Mode.STRICT` -> "Strict" / "صارم" (never the enum's own name)."""
    key = MODE_KEYS.get(mode)
    return tr(key) if key else str(getattr(mode, "value", mode))


def action_label(rule) -> str:
    if rule.type == RuleType.WEBSITE and rule.action == Action.BLOCK:
        return tr("action.block_site")
    if rule.type != RuleType.WEBSITE and rule.action == Action.BLOCK:
        return tr("action.prevent_launch")
    key = ACTION_KEYS.get(rule.action)
    return tr(key) if key else str(rule.action)


@dataclass(frozen=True)
class StatTile:
    """One header tile: a label, a number and a note that qualifies it."""

    key: str      # catalog key for the label
    value: str
    sub: str


@dataclass(frozen=True)
class RuleRow:
    rule_id: int
    name: str
    type_label: str
    target: str
    mode: str
    action: str
    schedule: str
    enabled: bool
    state: RuleState
    state_text: str
    state_role: str
    used_text: str
    limit_text: str
    remaining_text: str
    session_text: str
    progress: float  # 0..1 (daily)
    is_website: bool
    paused: bool = False
    #: The normalized domain for a website rule: what actually decides
    #: behaviour, and what the card title and the favicon path must use.
    domain: str = ""
    #: The row is titled by what is actually limited (the domain or the exe),
    #: with the rule's own name under it, the way the dashboard mockup reads.
    title: str = ""
    #: Stored history. None means "nothing recorded for that day", which is not
    #: the same as zero, so the delta line can stay honest on a fresh install.
    used_yesterday_seconds: int | None = None
    used_week_seconds: int = 0
    #: "3h 20m of 10h this week" when the rule has a weekly limit, else "".
    week_text: str = ""

    @property
    def subtitle(self) -> str:
        bits = [self.name, self.type_label, self.action, self.mode]
        if self.schedule != tr("schedule.always"):
            bits.append(self.schedule)
        return " · ".join(bits)


def state_text_and_role(status, paused_rule: bool = False) -> tuple[str, str]:
    """Human wording + colour role for one rule's current state."""
    rule = status.rule
    state = status.state
    if not rule.enabled:
        return tr("state.off"), ROLE_MUTED
    if paused_rule:
        return tr("state.paused"), ROLE_MUTED
    if rule.schedule is not None and state == RuleState.DISABLED:
        return tr("state.outside_schedule"), ROLE_MUTED
    if state == RuleState.ENFORCED:
        if rule.action == Action.WARN_ONLY:
            return tr("state.limit_warned"), ROLE_BAD
        if rule.type == RuleType.WEBSITE:
            return tr("state.blocked_browser"), ROLE_BAD
        if rule.action == Action.WAIT_FOR_SESSION_END:
            return tr("state.limit_after_match"), ROLE_WARN
        return tr("state.limit_closed"), ROLE_BAD
    if state == RuleState.WAITING_FOR_SESSION_END:
        return tr("state.in_match"), ROLE_WARN
    if state == RuleState.WARNING:
        return tr("state.warning", remaining=format_remaining(status.remaining_today)), ROLE_WARN
    if status.used_seconds > 0:
        return tr("state.in_use", remaining=format_remaining(status.remaining_today)), ROLE_INFO
    return tr("state.ready"), ROLE_OK


def rule_rows(snapshot, now: datetime | None = None) -> list[RuleRow]:
    rows: list[RuleRow] = []
    paused = snapshot.paused
    exempt = set(snapshot.pause_exempt_rules)
    yesterday = getattr(snapshot, "usage_yesterday", None) or {}
    week = getattr(snapshot, "usage_week", None) or {}
    for status in snapshot.rules:
        rule = status.rule
        paused_rule = paused and rule.name not in exempt
        text, role = state_text_and_role(status, paused_rule)
        rows.append(RuleRow(
            rule_id=rule.id or 0,
            name=rule.name,
            type_label=tr(TYPE_KEYS.get(rule.type, "")) if rule.type in TYPE_KEYS
            else str(rule.type.value),
            target=rule.target,
            mode=mode_label(rule.mode),
            action=action_label(rule),
            schedule=schedule_text(rule.schedule),
            enabled=rule.enabled,
            state=status.state,
            state_text=text,
            state_role=ROLE_MUTED if paused_rule else role,
            used_text=format_duration(status.used_seconds),
            limit_text=format_duration(rule.daily_limit_seconds),
            remaining_text=format_remaining(status.remaining_today),
            session_text=(
                tr("session.text", duration=format_duration(status.session_seconds))
                if status.session_seconds else tr("session.none")
            ),
            progress=status.used_ratio,
            is_website=rule.type == RuleType.WEBSITE,
            paused=paused_rule,
            domain=(rule.domain or "") if rule.type == RuleType.WEBSITE else "",
            title=((rule.domain or rule.target) if rule.type == RuleType.WEBSITE
                   else rule.target) or rule.name,
            used_yesterday_seconds=yesterday.get(rule.id),
            used_week_seconds=int(week.get(rule.id or 0, 0)),
            week_text=(
                tr("card.week",
                   used=format_duration(int(week.get(rule.id or 0, 0))),
                   limit=format_duration(rule.weekly_limit_seconds))
                if rule.weekly_limit_seconds is not None else ""
            ),
        ))
    rows.sort(key=lambda row: (not row.enabled, -row.progress, row.name.lower()))
    return rows


# --------------------------------------------------------------------- tiles
def _delta_text(today: int, yesterday: int | None) -> str:
    """Yesterday's change, or an honest "nothing recorded" when there is none."""
    if yesterday is None:
        return tr("stat.delta_none")
    if today == yesterday:
        return tr("stat.delta_same")
    if today > yesterday:
        return tr("stat.delta_up", duration=format_duration(today - yesterday))
    return tr("stat.delta_down", duration=format_duration(yesterday - today))


def stat_tiles(snapshot) -> list[StatTile]:
    """The three header tiles, every number read from stored data.

    No rule has a daily limit: the limit tile says so instead of showing 0.
    Nothing was recorded yesterday: the delta says so instead of showing a
    trend the app cannot know.
    """
    statuses = list(snapshot.rules)
    yesterday = getattr(snapshot, "usage_yesterday", None) or {}
    today = sum(status.used_seconds for status in statuses)
    yesterday_total = sum(yesterday.values()) if yesterday else None
    limited = [
        status.rule.daily_limit_seconds for status in statuses
        if status.rule.daily_limit_seconds is not None
    ]
    active = sum(1 for status in statuses if status.rule.enabled)
    tiles = [StatTile(
        key="stat.today",
        value=format_duration(today),
        sub=_delta_text(today, yesterday_total),
    )]
    if limited:
        allowed = sum(limited)
        tiles.append(StatTile(
            key="stat.limit",
            value=format_duration(allowed),
            sub=tr("stat.limit_sub", remaining=format_duration(max(0, allowed - today))),
        ))
    else:
        tiles.append(StatTile(key="stat.limit", value=NO_DURATION,
                              sub=tr("stat.limit_none")))
    tiles.append(StatTile(
        key="stat.rules",
        value=str(active),
        sub=tr("stat.rules_sub", total=len(statuses)),
    ))
    return tiles


# -------------------------------------------------------------------- reports
@dataclass
class ReportRow:
    """One rule on the reports screen, every figure read from stored history."""

    rule_id: int
    title: str
    name: str
    today_seconds: int
    #: None means nothing was recorded for that day, which is not zero.
    yesterday_seconds: int | None
    week_seconds: int
    limit_seconds: int | None
    enforced_count: int
    weekly_limit_seconds: int | None = None

    @property
    def week_text(self) -> str:
        """The seven-day total, with its weekly limit when the rule has one."""
        text = format_duration(self.week_seconds)
        if self.weekly_limit_seconds is None:
            return text
        return tr("report.week_of", used=text,
                  limit=format_duration(self.weekly_limit_seconds))

    @property
    def yesterday_text(self) -> str:
        if self.yesterday_seconds is None:
            return NO_DURATION
        return format_duration(self.yesterday_seconds)


@dataclass
class DayBar:
    """One of the last seven days: what it recorded, if anything."""

    day: str  # local YYYY-MM-DD
    label: str  # short weekday name, translated
    seconds: int
    recorded: bool  # a stored row exists for that day
    today: bool = False


@dataclass
class ReportSummary:
    week_total: int
    recorded_days: int
    average_seconds: int | None
    busiest_title: str
    busiest_seconds: int
    enforced_total: int

    @property
    def has_history(self) -> bool:
        return self.week_total > 0 or self.recorded_days > 0


def _history(snapshot) -> tuple[dict, dict, dict]:
    yesterday = getattr(snapshot, "usage_yesterday", None) or {}
    week = getattr(snapshot, "usage_week", None) or {}
    enforced = getattr(snapshot, "enforcement_week", None) or {}
    return yesterday, week, enforced


def report_rows(snapshot) -> list[ReportRow]:
    """Every rule with its today / yesterday / week totals, most used first."""
    yesterday, week, enforced = _history(snapshot)
    rows: list[ReportRow] = []
    for status in snapshot.rules:
        rule = status.rule
        rule_id = rule.id or 0
        rows.append(ReportRow(
            rule_id=rule_id,
            title=rule.target or rule.name,
            name=rule.name,
            today_seconds=status.used_seconds,
            yesterday_seconds=(yesterday.get(rule_id, 0) if yesterday else None),
            week_seconds=week.get(rule_id, 0),
            limit_seconds=rule.daily_limit_seconds,
            enforced_count=enforced.get(rule_id, 0),
            weekly_limit_seconds=rule.weekly_limit_seconds,
        ))
    rows.sort(key=lambda row: (-row.week_seconds, row.name.lower()))
    return rows


def week_bars(snapshot, now: datetime | None = None) -> list[DayBar]:
    """The last seven days, oldest first, with today's live total last.

    Today comes from the live rule state (the same number the dashboard shows);
    earlier days come from `daily_usage`, and a day with no row says so instead
    of pretending it was zero.
    """
    now = now or datetime.now().astimezone()
    stored = getattr(snapshot, "usage_days", None) or {}
    live_today = sum(status.used_seconds for status in snapshot.rules)
    bars: list[DayBar] = []
    for offset in range(6, -1, -1):
        day = (now - timedelta(days=offset)).date()
        key = day.isoformat()
        is_today = offset == 0
        if is_today:
            seconds = live_today
            recorded = key in stored or live_today > 0
        else:
            seconds = stored.get(key, 0)
            recorded = key in stored
        bars.append(DayBar(
            day=key,
            label=tr(f"day.{DAY_ORDER[day.weekday()]}"),
            seconds=seconds,
            recorded=recorded,
            today=is_today,
        ))
    return bars


def report_summary(snapshot, rows: list[ReportRow] | None = None,
                   bars: list[DayBar] | None = None) -> ReportSummary:
    rows = report_rows(snapshot) if rows is None else rows
    bars = week_bars(snapshot) if bars is None else bars
    week_total = sum(bar.seconds for bar in bars)
    recorded_days = sum(1 for bar in bars if bar.recorded)
    average = int(round(week_total / recorded_days)) if recorded_days else None
    busiest = max(rows, key=lambda row: row.week_seconds, default=None)
    return ReportSummary(
        week_total=week_total,
        recorded_days=recorded_days,
        average_seconds=average,
        busiest_title=(busiest.title if busiest and busiest.week_seconds else ""),
        busiest_seconds=(busiest.week_seconds if busiest else 0),
        enforced_total=sum(row.enforced_count for row in rows),
    )


def report_tiles(summary: ReportSummary) -> list[StatTile]:
    """The reports screen's three tiles, with an honest empty state each."""
    if summary.average_seconds is None:
        average_tile = StatTile(key="report.tile_average", value=NO_DURATION,
                                sub=tr("report.average_none"))
    else:
        average_tile = StatTile(
            key="report.tile_average",
            value=format_duration(summary.average_seconds),
            sub=tr("report.average_sub"),
        )
    if summary.enforced_total:
        enforced_tile = StatTile(
            key="report.tile_enforced",
            value=str(summary.enforced_total),
            sub=tr("report.enforced_sub"),
        )
    else:
        enforced_tile = StatTile(key="report.tile_enforced", value="0",
                                 sub=tr("report.enforced_none"))
    return [
        StatTile(key="report.tile_week", value=format_duration(summary.week_total),
                 sub=tr("report.week_sub", days=summary.recorded_days)),
        average_tile,
        enforced_tile,
    ]


# --------------------------------------------------------------------- header
def health(snapshot) -> tuple[str, str]:
    """(role, text) for the main status chip."""
    if not snapshot.running:
        return ROLE_MUTED, tr("health.stopped")
    if snapshot.paused:
        return ROLE_WARN, tr("health.paused",
                             duration=format_duration(snapshot.pause_remaining_seconds))
    if snapshot.tick_errors:
        return ROLE_BAD, tr("health.errors", count=snapshot.tick_errors)
    if snapshot.degraded:
        return ROLE_WARN, tr("health.degraded")
    return ROLE_OK, tr("health.monitoring")


def status_line(snapshot) -> str:
    bits = [tr("status.tick", ticks=f"{snapshot.ticks:,}")]
    if snapshot.browsers_connected:
        bits.append(tr("status.browsers", count=snapshot.browsers_connected))
    else:
        bits.append(tr("status.no_browser"))
    if snapshot.closes:
        bits.append(tr("status.closes", count=snapshot.closes))
    if snapshot.last_sleep_gap:
        bits.append(tr("status.sleep_gap",
                       duration=format_duration(int(snapshot.last_sleep_gap))))
    if snapshot.last_tick_error:
        bits.append(tr("status.last_error", text=snapshot.last_tick_error[:60]))
    return " · ".join(bits)


def pause_banner(snapshot) -> str | None:
    if not snapshot.paused:
        return None
    text = tr("pause.banner",
              duration=format_duration(snapshot.pause_remaining_seconds))
    if snapshot.pause_until:
        text += tr("pause.until", time=snapshot.pause_until[11:16])
    if snapshot.pause_exempt_rules:
        text += tr("pause.strict",
                   names=tr("fmt.list_sep").join(snapshot.pause_exempt_rules))
    return text


def security_notices(snapshot) -> list[tuple[str, str]]:
    """Phase 7: anti-bypass findings the user must see, as (role, text).

    Ordered worst-first. Empty list = nothing to report (the normal case).
    """
    sec = getattr(snapshot, "security", None) or {}
    notices: list[tuple[str, str]] = []

    unclean = sec.get("unclean_stop")
    if unclean:
        when = unclean.get("local") or unclean.get("last_start_at") or "earlier"
        notices.append((ROLE_BAD, tr("sec.unclean", when=when)))

    regressed = sec.get("clock_regressed_seconds")
    if regressed:
        notices.append((ROLE_BAD, tr(
            "sec.clock", duration=format_duration(int(regressed)),
        )))

    for item in sec.get("usage_tamper", []) or []:
        notices.append((ROLE_BAD, tr(
            "sec.tamper",
            rule=item.get("rule", "A rule"),
            day=item.get("day", "today"),
            duration=format_duration(int(item.get("floor_seconds", 0))),
        )))

    silent = sec.get("extension_silent_rules", []) or []
    if silent:
        notices.append((ROLE_WARN, tr("sec.silent",
                                      rules=tr("fmt.list_sep").join(silent))))

    if sec.get("startup_repaired"):
        notices.append((ROLE_INFO, tr("sec.startup_repaired")))
    return notices


def _shipped_extension_version() -> str:
    """The extension version this build ships, or "" when it cannot be read."""
    try:
        from app.resources import extension_version

        return extension_version()
    except Exception:  # noqa: BLE001 - the panel must render either way
        return ""


def browser_lines(snapshot) -> list[str]:
    if not snapshot.browsers_connected:
        return [tr("browser.none")]
    lines = []
    expected = _shipped_extension_version()
    stale = False
    for client in snapshot.ipc_clients:
        version = str(client.get("version", "?") or "?")
        lines.append(f"{client.get('browser', '?')} · {version}")
        # The extension reports its own version in HELLO. When it is not the
        # one this build ships, the copy Chrome loaded is an older one, and
        # that is worth saying with the folder to reload from.
        if expected and version not in ("?", expected):
            stale = True
    if snapshot.browser_domains:
        lines.append(tr("browser.active", domains=", ".join(snapshot.browser_domains)))
    else:
        lines.append(tr("browser.connected_idle"))
    # Last line: which extension is actually loaded, and where it came from.
    if expected and snapshot.ipc_clients:
        from app.resources import stable_extension_dir

        if stale:
            found = str(snapshot.ipc_clients[0].get("version", "?"))
            lines.append(tr("browser.extension_outdated", found=found,
                            expected=expected, folder=stable_extension_dir()))
        else:
            lines.append(tr("browser.extension_ok", version=expected,
                            folder=stable_extension_dir()))
    return lines


def detector_lines(snapshot) -> list[str]:
    """Game-detector panel: what is watching which games, and its health."""
    items = list(getattr(snapshot, "detectors", []) or [])
    summary = getattr(snapshot, "detector_summary", {}) or {}
    rejected = list(getattr(snapshot, "detector_rejected", []) or [])
    if not items:
        return [tr("detector.none")]

    lines: list[str] = []
    for item in items:
        name = item.get("name") or item.get("id", "?")
        source = item.get("source", "builtin")
        source_key = DETECTOR_SOURCE_KEYS.get(source)
        parts = [f"{name} · {tr(source_key) if source_key else source}"]
        if item.get("quarantined"):
            parts.append(tr("detector.quarantined"))
        elif item.get("last_detail"):
            key = ("detector.in_session" if item.get("last_in_session") else
                   "detector.no_session" if item.get("last_in_session") is False else
                   "detector.unknown")
            parts.append(tr(key, detail=item["last_detail"]))
        else:
            parts.append(tr("detector.waiting"))
        if item.get("timeouts") or item.get("errors"):
            parts.append(tr("detector.errors",
                            timeouts=item.get("timeouts", 0),
                            errors=item.get("errors", 0)))
        lines.append(" · ".join(parts))
    if summary.get("timeout_ms"):
        lines.append(tr("detector.budget", ms=summary["timeout_ms"],
                        quarantined=summary.get("quarantined", 0)))
    for failure in rejected:
        lines.append(tr("detector.rejected", origin=failure.get("origin", "?"),
                        reason=failure.get("reason", "")))
    return lines


#: Why the browser link is down, as far as the panel needs to know. The raw
#: reason is a Python exception or a Windows socket error in English, and that
#: is not something to put in front of him: it is classified here and the panel
#: says what it means and what it stops.
LINK_BUSY = "busy"        # another copy of the app holds the port
LINK_MISSING = "missing"  # this build has no websockets: nothing the UI can do
LINK_OTHER = "other"      # anything else: worth one retry, no diagnosis

_LINK_PORT = re.compile(r"port (\d{2,5})")


def link_failure(error: object) -> tuple[str, int]:
    """(kind, port) for the link's last error. Never the raw text."""
    text = str(error or "")
    match = _LINK_PORT.search(text)
    port = int(match.group(1)) if match else 0
    lowered = text.lower()
    if "no module named" in lowered or "websockets unavailable" in lowered:
        return LINK_MISSING, port
    if ("in use" in lowered or "address already in use" in lowered
            or "only one usage" in lowered or "held by time manager" in lowered):
        return LINK_BUSY, port
    return LINK_OTHER, port


def link_lines(snapshot) -> list[str]:
    if not snapshot.ipc_running:
        kind, port = link_failure(getattr(snapshot, "ipc_last_error", ""))
        if kind == LINK_BUSY:
            return [tr("link.port_busy", port=port) if port
                    else tr("link.port_busy_unknown")]
        if kind == LINK_MISSING:
            return [tr("link.missing_piece")]
        return [tr("link.down")]
    return [
        tr("link.listening", port=snapshot.ipc_port),
        tr("link.messages", in_count=f"{snapshot.ipc_messages_in:,}",
           out_count=f"{snapshot.ipc_messages_out:,}")
        + (tr("link.rate_limited", count=snapshot.ipc_rate_limited)
           if snapshot.ipc_rate_limited else ""),
    ]


#: Audit-log action strings (what the engine recorded) -> catalog keys.
AUDIT_ACTION_KEYS = {
    "CLOSE_APP": "audit.close_app",
    "BLOCK_WEBSITE": "audit.block_website",
    "WAIT_FOR_SESSION_END": "audit.wait_session",
    "WARN": "audit.warn",
    "NOTIFY_ONLY": "audit.notify",
}

#: Audit-log outcomes -> catalog keys. The stored values are codes (EXECUTED,
#: FAILED, ...); a person reads a word.
AUDIT_OUTCOME_KEYS = {
    "EXECUTED": "outcome.executed",
    "IN_PROGRESS": "outcome.in_progress",
    "FAILED": "outcome.failed",
    "SKIPPED": "outcome.skipped",
    "DEFERRED": "outcome.deferred",
    "PROTECTED": "outcome.protected",
}

#: The engine's own one-line detail notes. Anything it writes that is not
#: listed here is passed through unchanged rather than swallowed: a detail the
#: user cannot read is still better than a row with no reason at all.
AUDIT_DETAIL_KEYS = {
    "paused by the user": "detail.paused",
    "warning only": "detail.warn_only",
    "no browser extension connected": "detail.no_extension",
    "rule pushed to browser": "detail.pushed_to_browser",
    "target not running": "detail.target_not_running",
    "no candidates": "detail.no_candidates",
    "nothing to do": "detail.nothing_to_do",
    "unknown action": "detail.unknown_action",
    "already being closed (grace period running)": "detail.closing",
    "already-running instance left alone": "detail.grandfathered_note",
    "already-running instance left alone (NORMAL mode)": "detail.grandfathered_note",
    "match finished, then closed": "detail.match_finished",
}

_PIDS = re.compile(r"^pids=([0-9, ]+)$")
_GRANDFATHERED = re.compile(r"^grandfathered=([0-9, ]+)$")
_PID = re.compile(r"^pid=(\d+)\s+(\S+)")


def _count_ids(value: str) -> int:
    return len([part for part in value.split(",") if part.strip()])


def detail_text(detail: str) -> str:
    """An engine detail note as words, keeping the identifiers that matter."""
    if not detail:
        return ""
    parts = [part.strip() for part in detail.split(";") if part.strip()]
    return tr("fmt.detail_sep").join(_detail_part(part) for part in parts)


def _detail_part(part: str) -> str:
    key = AUDIT_DETAIL_KEYS.get(part)
    if key:
        return tr(key)
    match = _PIDS.match(part)
    if match:
        return tr("detail.pids", count=_count_ids(match.group(1)))
    match = _GRANDFATHERED.match(part)
    if match:
        return tr("detail.grandfathered", count=_count_ids(match.group(1)))
    match = _PID.match(part)
    if match:
        return tr("detail.pid", pid=match.group(1), method=match.group(2))
    return part


def timeline(records: list[dict], limit: int = 40) -> list[str]:
    """Enforcement audit rows -> readable one-liners (newest first)."""
    out = []
    for row in records[:limit]:
        created = str(row.get("created_at", ""))
        clock = created[11:19] if len(created) >= 19 else created
        raw_outcome = str(row.get("outcome", ""))
        outcome_key = AUDIT_OUTCOME_KEYS.get(raw_outcome)
        outcome = tr(outcome_key) if outcome_key else raw_outcome
        detail = detail_text(str(row.get("detail") or ""))
        raw_action = str(row.get("action", ""))
        action_key = AUDIT_ACTION_KEYS.get(raw_action)
        action = tr(action_key) if action_key else raw_action
        out.append(
            f"{clock}  {action}  {outcome}"
            + (f"  ({detail})" if detail else "")
        )
    return out


def window_title(snapshot) -> str:
    _role, text = health(snapshot)
    return tr("title.window", state=text)


# --------------------------------------------------------------- study sessions
@dataclass(frozen=True)
class SessionRow:
    """One dated sitting as the sessions screen shows it."""

    session_id: int | None
    date: str
    time_label: str
    day_label: str
    subject: str
    name: str
    duration_label: str
    allowed_label: str
    active: bool = False
    #: The running sitting is paused: it still owns its window, and its time
    #: is standing still until he comes back.
    paused: bool = False
    #: The sitting is waiting for him after a break: also standing still, and
    #: ended only by pressing continue.
    waiting: bool = False
    #: Its clock time has come and it has not begun: it waits for his Start.
    ready: bool = False
    #: True when the sitting no longer matches the plan entry it came from.
    edited: bool = False
    #: True when the queue moved this sitting off its clock time. The label then
    #: shows when it will really run, and `scheduled_label` keeps the plan's own
    #: time so the row can say both.
    shifted: bool = False
    scheduled_label: str = ""
    #: True when the queue has not reached this sitting yet. It is not missed
    #: and it is not late: it is waiting for the sitting before it to end.
    waiting_turn: bool = False
    #: The same wait without a queue: a sitting whose clock time has gone by,
    #: sitting behind one that is already waiting for his press.
    waiting_behind: bool = False
    #: True when he skipped this sitting: it will not run, and the queue has
    #: already moved past it.
    skipped: bool = False
    #: True when the queue is on and this sitting can still be skipped.
    can_skip: bool = False
    #: Where the time went, worded as an estimate. Empty when nothing is
    #: recorded yet: an unrecorded sitting is not a zero.
    focus_label: str = ""
    #: Its window has passed and nothing was ever recorded for it, so it never
    #: ran. It is shown as "not started", never under Finished: a sitting that
    #: did not happen is not a sitting that was done.
    not_started: bool = False


@dataclass(frozen=True)
class SessionsView:
    """The screen's content: today first, then what is coming, then history."""

    today: tuple[SessionRow, ...] = ()
    #: Today's sittings whose time has passed without ever starting.
    missed: tuple[SessionRow, ...] = ()
    #: Yesterday's sittings he never started, when catch-up is on: still his to
    #: do today, so they are offered rather than filed under history.
    catch_up: tuple[SessionRow, ...] = ()
    upcoming: tuple[SessionRow, ...] = ()
    past: tuple[SessionRow, ...] = ()
    banner: str = ""
    next_label: str = ""
    count_label: str = ""

    @property
    def empty(self) -> bool:
        return not (self.today or self.missed or self.upcoming or self.past)


def session_day_label(day: str) -> str:
    """`2026-12-21` -> `Mon 21/12`, with the weekday from the catalog."""
    try:
        parsed = datetime.fromisoformat(day).date()
    except ValueError:
        return day
    return f"{tr(f'day.{DAY_ORDER[parsed.weekday()]}')} {parsed.day}/{parsed.month}"


def sessions_view(snapshot, now: datetime | None = None) -> SessionsView:
    """Group the stored sittings around `now`: today, upcoming, finished.

    Today comes first because it is the only group that can be acted on right
    now. A sitting that already ended stays visible under Finished instead of
    disappearing, so the screen never looks like the plan was lost.
    """
    now = now or datetime.now().astimezone()
    today_key = now.date().isoformat()
    yesterday_key = (now.date() - timedelta(days=1)).isoformat()
    raw = getattr(snapshot, "study_sessions", None) or []
    totals_by_key = getattr(snapshot, "study_activity", None) or {}
    active = getattr(snapshot, "study_active", None)
    active_id = active.get("id") if isinstance(active, dict) else None
    # When sittings run as a queue, the snapshot carries where each one really
    # sits in the day. Without it the screen falls back to clock times, which is
    # the fixed-window behaviour every profile had before the option existed.
    sequence = getattr(snapshot, "study_sequence", None) or {}
    # Sittings he skipped today: they keep their place and say so, instead of
    # waiting for a press that is never coming.
    skipped_keys = getattr(snapshot, "study_skipped", None) or set()
    # Sittings he has pressed Start on. Without the queue, a sitting past its
    # clock time that is not here never ran: it is waiting, not finished.
    started_keys = getattr(snapshot, "study_started", None) or set()

    today: list[SessionRow] = []
    missed: list[SessionRow] = []
    catch_up: list[SessionRow] = []
    upcoming: list[SessionRow] = []
    past: list[SessionRow] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        day = str(item.get("date") or "")
        start = str(item.get("start_time") or "")
        duration = int(item.get("duration_seconds") or 0)
        row = SessionRow(
            session_id=item.get("id"),
            date=day,
            time_label=start,
            day_label=session_day_label(day),
            subject=str(item.get("subject") or ""),
            name=str(item.get("name") or ""),
            duration_label=format_duration(duration),
            allowed_label=", ".join(item.get("allowed_apps") or []) or tr("study.allowed_none"),
            active=bool(active_id is not None and item.get("id") == active_id),
            paused=bool(active_id is not None and item.get("id") == active_id
                        and isinstance(active, dict) and active.get("paused")),
            waiting=bool(active_id is not None and item.get("id") == active_id
                         and isinstance(active, dict) and active.get("waiting")),
            ready=bool(active_id is not None and item.get("id") == active_id
                       and isinstance(active, dict) and active.get("ready")),
            edited=bool(item.get("edited")),
            focus_label=focus_label(totals_by_key.get(session_key(item))),
        )
        slot = sequence.get(str(item.get("id"))) if sequence else None
        if slot:
            queue_start = str(slot.get("starts_at") or start)
            if queue_start != start:
                row = replace(row, time_label=queue_start, shifted=True,
                              scheduled_label=start)
            if not slot.get("begun") and not slot.get("done") and not slot.get("ready"):
                row = replace(row, waiting_turn=True)
            if slot.get("skipped"):
                row = replace(row, skipped=True)
            if not slot.get("done"):
                row = replace(row, can_skip=True)
        if not slot and session_key(item) in skipped_keys:
            row = replace(row, skipped=True)
        catch_up_on = bool(getattr(snapshot, "study_catch_up", False))
        if day < today_key:
            if catch_up_on and day == yesterday_key and not row.focus_label and not row.skipped:
                # Catch-up is on and this is yesterday: it is still his to do,
                # so it is offered with the same press and its full length
                # instead of being filed under history.
                catch_up.append(replace(row, waiting_turn=True, can_skip=True))
                continue
            # An older sitting that never ran keeps its place in history but
            # says so: "not started", never a finished sitting that did nothing.
            past.append(replace(row, not_started=True) if not row.focus_label else row)
        elif day == today_key:
            if slot:
                # In a queue a sitting whose clock time has passed is still
                # ahead of him: only the sitting the queue has spent is done.
                done = bool(slot.get("done"))
            else:
                done = _minutes(start) + duration // 60 <= now.hour * 60 + now.minute
            # Recorded time is proof it ran; the stored press is the precise
            # answer. Either one means the sitting is not waiting for a press.
            ran = session_key(item) in started_keys or bool(row.focus_label)
            late_and_unstarted = (
                not slot and not row.active and not row.skipped and done and not ran
            )
            if late_and_unstarted:
                # Its clock time has gone by and it has not started: it is not
                # missed, it is waiting behind the one that is. Late is still
                # late, and the press still gives it its whole length.
                today.append(replace(row, waiting_turn=True, waiting_behind=True,
                                     can_skip=True))
            elif row.active or row.skipped or not done:
                if row.active and row.ready:
                    # The one holding for his press is the one he may want to
                    # pass: skipping it is how the next one gets its turn.
                    row = replace(row, can_skip=True)
                today.append(row)
            elif ran:
                past.append(row)
            else:
                # It ran and nothing was recorded: under Finished it read as a
                # sitting that did nothing, so it says "not started" instead.
                missed.append(replace(row, not_started=True))
        else:
            upcoming.append(row)

    # A row that is not today has to say which day it is: a weekly rule puts
    # four sittings in the upcoming list with the same time and the same name,
    # and without the date they read as four copies of one row.
    def _with_day(row):
        return replace(row, time_label=f"{row.day_label} · {row.time_label}")

    upcoming = [_with_day(row) for row in upcoming]
    past = [_with_day(row) for row in past]

    past.reverse()  # most recent first: history reads backwards
    catch_up = [_with_day(row) for row in catch_up]
    view = SessionsView(
        today=tuple(today),
        missed=tuple(missed),
        catch_up=tuple(catch_up),
        upcoming=tuple(upcoming),
        past=tuple(past),
        count_label=tr("study.count", count=len(raw)),
    )
    if isinstance(active, dict):
        if active.get("ready"):
            head = tr("study.ready_head")
        elif active.get("waiting"):
            head = tr("study.waiting")
        elif active.get("paused"):
            head = tr("study.paused")
        else:
            head = tr("study.now")
        if active.get("ready"):
            # Nothing has begun, so there is no end to promise: the sitting
            # shows its length, and when it will end is his press's business.
            lines = [
                head + f" · {active.get('subject', '')} · "
                + tr("study.ready_length",
                     duration=format_duration(int(active.get("duration_seconds") or 0)))
            ]
        else:
            lines = [
                head
                + f" · {active.get('subject', '')} · "
                + tr("study.left", duration=format_duration(
                    int(active.get("remaining_seconds") or 0)))
                + " · " + tr("study.ends_at", time=str(active.get("ends_at") or "")[11:16])
            ]
        interval = active.get("pomodoro")
        if isinstance(interval, dict):
            key = {
                "WORK": "study.interval_work",
                "BREAK": "study.interval_break",
                "LONG_BREAK": "study.interval_long_break",
            }.get(str(interval.get("kind") or ""), "study.interval_work")
            lines.append(tr(key, duration=format_duration(
                int(interval.get("remaining_seconds") or 0))))
        plan = active.get("pomodoro_plan")
        if isinstance(plan, dict):
            lines.append(tr(
                "study.plan_split",
                work=format_duration(int(plan.get("work_seconds") or 0)),
                rest=format_duration(int(plan.get("break_seconds") or 0)),
            ))
        if active.get("ready"):
            lines.append(tr("study.ready_hint"))
        elif active.get("waiting"):
            lines.append(tr("study.waiting_hint"))
        elif active.get("paused"):
            lines.append(tr("study.paused_reason") + " " + tr("study.paused_resume"))
        elif isinstance(interval, dict) and interval.get("kind") != "WORK":
            lines.append(tr("study.break_release"))
        view = replace(view, banner="\n".join(lines))
    else:
        upcoming_next = getattr(snapshot, "study_next", None)
        if isinstance(upcoming_next, dict):
            view = replace(view, next_label=(
                tr("study.next", subject=upcoming_next.get("subject", "")) + " · "
                + tr("study.next_at",
                     date=session_day_label(str(upcoming_next.get("date") or "")),
                     time=str(upcoming_next.get("start_time") or ""))
            ))
    return view


def session_key(item: dict) -> str:
    """The key a sitting's focus totals are stored under."""
    return "|".join(str(item.get(field) or "") for field in
                    ("date", "start_time", "subject", "name"))


def focus_label(totals: dict | None) -> str:
    """`Estimate: 40m active, 5m reading, 2m away`, or "" when nothing recorded."""
    if not isinstance(totals, dict):
        return ""
    active = int(totals.get("active_seconds") or 0)
    passive = int(totals.get("passive_seconds") or 0)
    away = int(totals.get("away_seconds") or 0)
    if active + passive + away <= 0:
        return ""
    return tr(
        "study.focus_estimate",
        active=format_duration(active),
        passive=format_duration(passive),
        away=format_duration(away),
    )


def _minutes(hhmm: str) -> int:
    try:
        hour, minute = (int(part) for part in hhmm.split(":")[:2])
    except (ValueError, TypeError):
        return 0
    return hour * 60 + minute
