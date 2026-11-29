"""Import a ready-made weekly schedule from a JSON or CSV file.

A schedule can be written once - in a text editor, a spreadsheet, or an
export from a timetable - and then applied to one rule or to many, instead of
clicking days and times into every rule by hand.

JSON, one entry per rule (the usual shape for a whole timetable)::

    {"version": 1,
     "rules": {
        "Instagram": {"days": ["MON", "WED"], "windows": [["08:00", "12:00"]]},
        "YouTube":   {"days": "EVERYDAY", "windows": []}
     }}

JSON, a single schedule (used by the rule editor; from the dashboard it means
"every rule")::

    {"days": "WEEKDAYS", "windows": [["08:00", "10:00"], ["16:00", "18:00"]]}

CSV, one row per window - `rule` may be `*` for every rule::

    rule,day,start,end
    Instagram,MON,08:00,12:00
    Instagram,MON,16:00,18:00
    YouTube,WED,18:00,22:00

Days accept MON..SUN, WEEKDAYS, WEEKENDS, EVERYDAY, a comma list
(`"MON,WED,FRI"`), or the Arabic day names. Times are 24-hour HH:MM; an empty
start and end means "all day". Windows may cross midnight (22:00-02:00).

Every entry is parsed by the same `parse_schedule` the database and the engine
use, so a file that imports is a schedule the engine can actually run.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass

from app.core.scheduling.schedule import Schedule, parse_schedule

#: A rule key that means "every rule in this install".
ALL_RULES = "*"

DAY_ALIASES: dict[str, str] = {
    # English, short and long.
    "mon": "MON", "monday": "MON",
    "tue": "TUE", "tues": "TUE", "tuesday": "TUE",
    "wed": "WED", "weds": "WED", "wednesday": "WED",
    "thu": "THU", "thur": "THU", "thurs": "THU", "thursday": "THU",
    "fri": "FRI", "friday": "FRI",
    "sat": "SAT", "saturday": "SAT",
    "sun": "SUN", "sunday": "SUN",
    # Arabic (a spreadsheet typed on an Arabic keyboard).
    "الاثنين": "MON", "الإثنين": "MON", "الاتنين": "MON",
    "الثلاثاء": "TUE",
    "الأربعاء": "WED", "الاربعاء": "WED",
    "الخميس": "THU",
    "الجمعة": "FRI",
    "السبت": "SAT",
    "الأحد": "SUN", "الاحد": "SUN",
}

EVERY_DAY_WORDS = {
    "everyday", "every day", "every_day", "all", "daily", "all days",
    "كل يوم", "يوميًا", "يوميا", "كل الأيام", "كل الايام",
}
WEEKDAY_WORDS = {
    "weekdays", "weekday", "workdays", "mon-fri", "mon to fri",
    "أيام الأسبوع", "ايام الاسبوع", "أيام العمل", "ايام العمل",
}
WEEKEND_WORDS = {
    "weekends", "weekend", "sat-sun", "sat to sun",
    "عطلة", "نهاية الأسبوع", "نهاية الاسبوع", "ويك اند",
}

#: Accepted column titles (lower-cased, stripped). Arabic included because a
#: schedule typed in Excel on an Arabic keyboard gets Arabic headers.
RULE_COLUMNS = ("rule", "rules", "name", "app", "rule name", "target",
                "القاعدة", "التطبيق", "الاسم", "اسم القاعدة")
DAY_COLUMNS = ("day", "days", "weekday", "اليوم", "الأيام", "الايام")
START_COLUMNS = ("start", "from", "start time", "بداية", "من", "وقت البداية")
END_COLUMNS = ("end", "to", "end time", "نهاية", "إلى", "الى", "وقت النهاية")

#: One label -> the values the field accepts, in the order errors mention them.
_FIELDS = (
    ("rule", RULE_COLUMNS),
    ("day", DAY_COLUMNS),
    ("start", START_COLUMNS),
    ("end", END_COLUMNS),
)


class ScheduleImportError(ValueError):
    """The file cannot be read as a schedule (message says where and why)."""


@dataclass(frozen=True)
class ImportPlan:
    """What an import would do, computed before anything is written."""

    applied: tuple[tuple[object, Schedule | None], ...]  # (Rule, schedule)
    unmatched: tuple[str, ...] = ()  # rule keys with no rule in this install
    every_rule: bool = False  # the file targeted "*"

    @property
    def count(self) -> int:
        return len(self.applied)


# --------------------------------------------------------------------- public
def parse_schedule_document(text: str, filename: str = "") -> dict[str, Schedule | None]:
    """Parse a JSON or CSV schedule file into `{rule key: Schedule | None}`.

    `None` means "always active" (a rule with no schedule). Raises
    `ScheduleImportError` with a message that names the line or rule at fault.
    """
    if text is None or not text.strip():
        raise ScheduleImportError("The file is empty.")
    stripped = text.lstrip("\ufeff").strip()
    if stripped[0] in "{[":
        return _parse_json(stripped)
    if filename.lower().endswith(".json"):
        # A .json file that does not start with { or [ is a broken JSON file,
        # not a CSV one - say so instead of complaining about columns.
        raise ScheduleImportError("The JSON file must start with { or [.")
    return _parse_csv(text.lstrip("\ufeff"))


def plan_import(rules, schedules: dict[str, Schedule | None]) -> ImportPlan:
    """Match the file's rule keys against real rules (no writes)."""
    if not schedules:
        raise ScheduleImportError("The file has no schedule entries.")

    if ALL_RULES in schedules:
        chosen = list(rules)
        if not chosen:
            return ImportPlan(applied=(), every_rule=True)
        return ImportPlan(
            applied=tuple((rule, schedules[ALL_RULES]) for rule in chosen),
            every_rule=True,
        )

    applied: dict[int, tuple[object, Schedule | None]] = {}
    unmatched: list[str] = []
    for key, schedule in schedules.items():
        rule = find_rule(rules, key)
        if rule is None:
            unmatched.append(key)
            continue
        applied[id(rule)] = (rule, schedule)
    return ImportPlan(applied=tuple(applied.values()), unmatched=tuple(unmatched))


def find_rule(rules, key: str):
    """Find the rule a file key names: by name, then target, domain or exe."""
    wanted = _norm(key)
    if not wanted:
        return None
    by_name = [r for r in rules if _norm(r.name) == wanted]
    if by_name:
        return by_name[0]
    for rule in rules:
        candidates = {rule.target, rule.domain, rule.executable, *rule.extra_executables}
        if any(c and _norm(c) == wanted for c in candidates):
            return rule
    return None


def describe(schedule: Schedule | None) -> str:
    """Plain-text summary of a schedule, for previews and logs."""
    if schedule is None:
        return "always"
    days = schedule.days
    if days is None or len(days) == 7:
        day_text = "every day"
    elif days == frozenset({"MON", "TUE", "WED", "THU", "FRI"}):
        day_text = "Mon-Fri"
    elif days == frozenset({"SAT", "SUN"}):
        day_text = "Sat-Sun"
    else:
        order = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
        day_text = ",".join(sorted(days, key=order.index))
    spans = ", ".join(f"{s:%H:%M}-{e:%H:%M}" for s, e in schedule.windows)
    return f"{day_text} {spans}".strip()


# ----------------------------------------------------------------------- JSON
def _parse_json(text: str) -> dict[str, Schedule | None]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ScheduleImportError(f"Invalid JSON at line {exc.lineno}: {exc.msg}") from exc

    if isinstance(data, dict) and isinstance(data.get("rules"), dict):
        entries = data["rules"]
    elif isinstance(data, dict) and isinstance(data.get("schedule"), (dict, str)):
        entries = {ALL_RULES: data["schedule"]}
    elif isinstance(data, dict) and ("days" in data or "windows" in data):
        entries = {ALL_RULES: data}
    elif isinstance(data, list):
        return _group_rows(data, source="JSON")
    else:
        raise ScheduleImportError(
            'Expected {"rules": {name: schedule}} or a schedule with "days"/"windows".'
        )

    result: dict[str, Schedule | None] = {}
    for key, payload in entries.items():
        name = str(key).strip()
        if not name:
            raise ScheduleImportError("A rule name in the file is empty.")
        if payload is not None and not isinstance(payload, (dict, list, str)):
            raise ScheduleImportError(f"{name}: expected an object with days/windows.")
        try:
            result[name] = _normalize(parse_schedule(_coerce_payload(payload)))
        except ValueError as exc:
            raise ScheduleImportError(f"{name}: {exc}") from exc
    if not result:
        raise ScheduleImportError("The file has no schedule entries.")
    return result


# ------------------------------------------------------------------------ CSV
def _parse_csv(text: str) -> dict[str, Schedule | None]:
    header_line = text.splitlines()[0] if text.splitlines() else ""
    delimiter = max((",", ";", "\t"), key=header_line.count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise ScheduleImportError("The file is empty.")

    header = [cell.strip().lower().lstrip("\ufeff") for cell in rows[0]]
    index: dict[str, int] = {}
    for field_name, aliases in _FIELDS:
        for position, title in enumerate(header):
            if title in aliases:
                index[field_name] = position
                break
    if "start" not in index and "end" not in index and "day" not in index:
        raise ScheduleImportError(
            "No usable columns found. The first row needs headers such as "
            "rule,day,start,end."
        )

    records: list[dict] = []
    for line_number, row in enumerate(rows[1:], start=2):
        record = {"line": line_number}
        for field_name in ("rule", "day", "start", "end"):
            position = index.get(field_name)
            record[field_name] = (
                row[position].strip() if position is not None and position < len(row) else ""
            )
        records.append(record)
    if not records:
        raise ScheduleImportError("The file has a header but no rows.")
    return _group_rows(records, source="CSV")


def _group_rows(rows: list, source: str) -> dict[str, Schedule | None]:
    """Fold rows (rule, day, start, end) into one schedule per rule key."""
    groups: dict[str, dict] = {}
    for position, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict):
            raise ScheduleImportError(f"{source} row {position} is not an object.")
        line = raw.get("line", position)
        key = str(_cell(raw, RULE_COLUMNS)).strip() or ALL_RULES
        day_text = str(_cell(raw, DAY_COLUMNS)).strip()
        start_text = str(_cell(raw, START_COLUMNS)).strip()
        end_text = str(_cell(raw, END_COLUMNS)).strip()

        entry = groups.setdefault(key, {"days": set(), "every": False, "windows": []})
        if day_text:
            days, every = _days_from_text(day_text, where=f"{key} (row {line})")
            if every:
                entry["every"] = True
            entry["days"].update(days)
        if bool(start_text) != bool(end_text):
            raise ScheduleImportError(
                f"{key} (row {line}): give both start and end, or leave both empty."
            )
        if start_text and end_text:
            entry["windows"].append((start_text, end_text))

    result: dict[str, Schedule | None] = {}
    for key, entry in groups.items():
        payload: dict = {}
        if entry["every"]:
            payload["days"] = "EVERYDAY"
        elif entry["days"]:
            payload["days"] = sorted(entry["days"])
        payload["windows"] = [list(window) for window in entry["windows"]]
        try:
            result[key] = _normalize(parse_schedule(payload))
        except ValueError as exc:
            raise ScheduleImportError(f"{key}: {exc}") from exc
    return result


# -------------------------------------------------------------------- helpers
def _days_from_text(text: str, where: str = "") -> tuple[set[str], bool]:
    """Split a day cell into day tokens. Returns (days, covers_every_day)."""
    lowered = text.strip().lower()
    if lowered in EVERY_DAY_WORDS:
        return set(), True
    if lowered in WEEKDAY_WORDS:
        return {"MON", "TUE", "WED", "THU", "FRI"}, False
    if lowered in WEEKEND_WORDS:
        return {"SAT", "SUN"}, False

    days: set[str] = set()
    for chunk in text.replace("|", ",").replace("/", ",").split(","):
        token = chunk.strip()
        if not token:
            continue
        lowered_token = token.lower()
        if lowered_token in EVERY_DAY_WORDS:
            return set(), True
        if lowered_token in WEEKDAY_WORDS:
            days.update({"MON", "TUE", "WED", "THU", "FRI"})
            continue
        if lowered_token in WEEKEND_WORDS:
            days.update({"SAT", "SUN"})
            continue
        mapped = DAY_ALIASES.get(lowered_token)
        if mapped is None:
            raise ScheduleImportError(
                f"{where}: unknown day {token!r} (use MON..SUN, WEEKDAYS, WEEKENDS "
                "or EVERYDAY)."
            )
        days.add(mapped)
    return days, False


def _coerce_payload(payload):
    """Accept `["08:00","12:00"]`-style lists and day strings like "MON"."""
    if isinstance(payload, list):
        return {"windows": payload}
    if isinstance(payload, dict) and isinstance(payload.get("days"), str):
        days_text = payload["days"].strip()
        if days_text.lower() not in {"everyday", "every_day", "all", "weekdays", "weekends"}:
            days, every = _days_from_text(days_text)
            payload = dict(payload)
            payload["days"] = "EVERYDAY" if every else sorted(days)
    return payload


def _cell(row: dict, aliases: tuple[str, ...]) -> str:
    """First non-empty value in a row under any accepted column title."""
    for title, value in row.items():
        if str(title).strip().lower() in aliases and str(value or "").strip():
            return str(value)
    return ""


def _normalize(schedule: Schedule | None) -> Schedule | None:
    """A schedule that covers everything is the same as no schedule."""
    if schedule is not None and schedule.days is None and not schedule.windows:
        return None
    return schedule


def _norm(value: str) -> str:
    text = str(value or "").strip().lower()
    if text.endswith(".exe"):
        text = text[:-4]
    return text
