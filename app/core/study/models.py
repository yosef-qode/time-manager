"""Dated study sessions: one row per real sitting, not a weekly rule.

A study session is deliberately separate from a usage Rule. A Rule answers
"how much of this app is allowed today"; a session answers "on this date, at
this time, study this subject, with these apps allowed and nothing else".
Nothing here touches Qt or the database, so the model validates the same way
in the importer, the UI and the tests.
"""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from dataclasses import dataclass
from datetime import date as date_cls
from datetime import time as time_cls

from app.core.rules.matcher import normalize_domain, normalize_executable

MIN_DURATION_SECONDS = 60
MAX_DURATION_SECONDS = 24 * 3600


def _parse_start_time(value: str) -> time_cls:
    """Accept ``H:MM`` or ``HH:MM`` and return a whole-minute time.

    Written out rather than handed to ``time.fromisoformat`` because that
    parser's tolerance differs between Python versions (3.11 accepts ``9:05``,
    3.10 does not), and a plan written by hand should not import on one machine
    and fail on another.
    """
    text = str(value).strip()
    parts = text.split(":")
    if len(parts) not in (2, 3):
        raise ValueError("Start time must be HH:MM.")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError as exc:
        raise ValueError("Start time must be HH:MM.") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("Start time must be HH:MM.")
    if second:
        raise ValueError("Start time must use whole minutes.")
    return time_cls(hour, minute)


def _parse_date(value: str) -> date_cls:
    try:
        return date_cls.fromisoformat(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Session date must be YYYY-MM-DD.") from exc


def _normalize_apps(values) -> tuple[str, ...]:
    """Executable names, lowercased and de-duplicated, order kept."""
    out: list[str] = []
    for item in values or ():
        text = str(item).strip()
        if not text:
            continue
        name = normalize_executable(text)
        if name not in out:
            out.append(name)
    return tuple(out)


def _normalize_domains(values) -> tuple[str, ...]:
    """Hosts, lowercased and de-duplicated, order kept.

    A study session may name the sites that are allowed (and the subset that
    counts as studying) exactly the way it names applications. An empty list
    allows nothing under "Only the allowed websites"; it is not a way to say
    "no website restriction" - that is the third setting, Open internet.
    """
    out: list[str] = []
    for item in values or ():
        text = str(item).strip()
        if not text:
            continue
        host = normalize_domain(text)
        if host not in out:
            out.append(host)
    return tuple(out)


#: What a sitting does about websites. Three explicit choices, stored per
#: schedule and per sitting, chosen in the editor, and sent to the browser on
#: every STUDY_STATE. Nothing is ever inferred from an empty list: an empty
#: allow-list under ALLOWLIST means "no site is allowed", which is a different
#: thing from OPEN, and the two are never confused.
#:
#: BLOCK_ALL is the default for a new sitting. OPEN is only ever an explicit
#: choice. A sitting stored before this setting existed keeps the behaviour it
#: actually had, which was OPEN, and the migration stores that explicitly so
#: the editor shows it rather than leaving it blank.
WEBSITE_BLOCK_ALL = "block_all"
WEBSITE_ALLOWLIST = "allowlist"
WEBSITE_OPEN = "open"
WEBSITE_POLICIES = (WEBSITE_BLOCK_ALL, WEBSITE_ALLOWLIST, WEBSITE_OPEN)
DEFAULT_WEBSITE_POLICY = WEBSITE_BLOCK_ALL


def normalize_website_policy(value: object) -> str:
    """A stored value to one of the three; anything unknown means the default."""
    text = str(value or "").strip().lower()
    return text if text in WEBSITE_POLICIES else DEFAULT_WEBSITE_POLICY


class StudyMode(str, Enum):
    """How a running sitting deals with an application outside its allow-list.

    STRICT_CLOSE terminates it, OVERLAY covers it with the study surface. Both
    are choices in Settings now; Strict close is the default, including for
    profiles stored before the choice existed.
    """

    STRICT_CLOSE = "strict_close"
    OVERLAY = "overlay"

    @classmethod
    def parse(cls, value: object) -> "StudyMode":
        """A stored setting (or the enum itself) to a mode; unknown = default."""
        if isinstance(value, cls):
            return value
        text = str(value or "").strip().lower()
        for mode in cls:
            if text == mode.value:
                return mode
        return cls.STRICT_CLOSE


@dataclass
class StudySession:
    """One dated study sitting.

    `date` and `start_time` are local wall clock, like a rule's schedule
    window: the machine's own day and its own clock decide when a session
    starts, and a travel or DST change moves the session with the machine
    instead of silently firing an hour off.

    `allowed_apps` is the allow-list enforced during the session; every other
    user application is asked to close. `counted_apps` is the subset whose
    foreground time counts as studying, and must be inside the allow-list.
    """

    date: str
    start_time: str
    duration_seconds: int
    subject: str
    name: str
    pdf_path: str
    allowed_apps: tuple[str, ...] = ()
    counted_apps: tuple[str, ...] = ()
    allowed_domains: tuple[str, ...] = ()
    counted_domains: tuple[str, ...] = ()
    #: BLOCK_ALL, ALLOWLIST or OPEN. New sittings default to BLOCK_ALL.
    website_policy: str = DEFAULT_WEBSITE_POLICY
    enabled: bool = True
    id: int | None = None
    #: The recurring schedule this sitting was generated from, when it was.
    schedule_id: int | None = None

    def __post_init__(self) -> None:
        self.date = _parse_date(self.date).isoformat()
        self.start_time = _parse_start_time(self.start_time).strftime("%H:%M")
        self.subject = str(self.subject).strip()
        self.name = str(self.name).strip()
        self.pdf_path = str(self.pdf_path).strip()
        if self.id is not None and self.id <= 0:
            raise ValueError("Study session id must be positive.")
        if not self.name or len(self.name) > 120:
            raise ValueError("Session name must contain 1-120 characters.")
        if not self.subject or len(self.subject) > 120:
            raise ValueError("Subject must contain 1-120 characters.")
        if not self.pdf_path:
            raise ValueError("Choose the PDF this session opens.")
        if not self.pdf_path.lower().endswith(".pdf"):
            raise ValueError("The session file must be a PDF.")
        if isinstance(self.duration_seconds, bool):
            raise ValueError("Session duration must be a whole number of seconds.")
        try:
            duration = int(self.duration_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError("Session duration must be a whole number of seconds.") from exc
        if not MIN_DURATION_SECONDS <= duration <= MAX_DURATION_SECONDS:
            raise ValueError("Session duration must be between 1 minute and 24 hours.")
        self.duration_seconds = duration

        allowed = _normalize_apps(self.allowed_apps)
        counted = _normalize_apps(self.counted_apps)
        extra = [app for app in counted if app not in allowed]
        if extra:
            raise ValueError(
                "Studying apps must also be allowed: " + ", ".join(extra)
            )
        self.allowed_apps = allowed
        self.counted_apps = counted

        allowed_domains = _normalize_domains(self.allowed_domains)
        counted_domains = _normalize_domains(self.counted_domains)
        outside = [host for host in counted_domains if host not in allowed_domains]
        if outside:
            raise ValueError(
                "Counted websites must also be allowed: " + ", ".join(outside)
            )
        self.allowed_domains = allowed_domains
        self.counted_domains = counted_domains
        self.website_policy = normalize_website_policy(self.website_policy)
        self.enabled = bool(self.enabled)

    #: The plan entry this sitting came from, as a fingerprint of its own
    #: fields at import time. Editing the sitting keeps the fingerprint, so the
    #: screen can say it no longer matches the plan without storing a copy of
    #: the plan or inventing a second row.
    plan_fingerprint: str | None = None

    # ------------------------------------------------------------------ shape
    def fingerprint(self) -> str:
        """A stable digest of the fields a plan entry carries."""
        material = json.dumps({
            "date": self.date,
            "start_time": self.start_time,
            "duration_seconds": int(self.duration_seconds),
            "subject": self.subject,
            "name": self.name,
            "pdf_path": self.pdf_path,
            "allowed_apps": list(self.allowed_apps),
            "counted_apps": list(self.counted_apps),
        }, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    @property
    def edited(self) -> bool:
        """True when this sitting no longer matches the plan it came from."""
        return self.plan_fingerprint is not None and self.plan_fingerprint != self.fingerprint()

    @property
    def start(self) -> time_cls:
        return _parse_start_time(self.start_time)

    @property
    def day(self) -> date_cls:
        return _parse_date(self.date)

    def start_minute(self) -> int:
        """Minutes after local midnight, for sorting and overlap checks."""
        start = self.start
        return start.hour * 60 + start.minute

    def end_minute(self) -> int:
        return self.start_minute() + self.duration_seconds // 60

    def overlaps(self, other: "StudySession") -> bool:
        """True when two sessions on the same date share any minute."""
        if self.date != other.date:
            return False
        return self.start_minute() < other.end_minute() and other.start_minute() < self.end_minute()

    # ------------------------------------------------------------ ser/deser
    def to_db_values(self) -> dict:
        return {
            "id": self.id,
            "date": self.date,
            "start_time": self.start_time,
            "duration_seconds": self.duration_seconds,
            "subject": self.subject,
            "name": self.name,
            "pdf_path": self.pdf_path,
            "allowed_apps_json": json.dumps(list(self.allowed_apps)),
            "counted_apps_json": json.dumps(list(self.counted_apps)),
            "allowed_domains_json": json.dumps(list(self.allowed_domains)),
            "counted_domains_json": json.dumps(list(self.counted_domains)),
            "website_policy": self.website_policy,
            "schedule_id": self.schedule_id,
            "enabled": 1 if self.enabled else 0,
            "plan_fingerprint": self.plan_fingerprint,
        }

    @classmethod
    def from_row(cls, row) -> "StudySession":
        data = dict(row)
        return cls(
            id=data.get("id"),
            date=data["date"],
            start_time=data["start_time"],
            duration_seconds=data["duration_seconds"],
            subject=data["subject"],
            name=data["name"],
            pdf_path=data["pdf_path"],
            allowed_apps=tuple(json.loads(data.get("allowed_apps_json") or "[]")),
            counted_apps=tuple(json.loads(data.get("counted_apps_json") or "[]")),
            allowed_domains=tuple(json.loads(data.get("allowed_domains_json") or "[]")),
            counted_domains=tuple(json.loads(data.get("counted_domains_json") or "[]")),
            website_policy=data.get("website_policy") or DEFAULT_WEBSITE_POLICY,
            enabled=bool(data.get("enabled", 1)),
            schedule_id=data.get("schedule_id"),
            plan_fingerprint=data.get("plan_fingerprint"),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "date": self.date,
            "start_time": self.start_time,
            "duration_seconds": self.duration_seconds,
            "subject": self.subject,
            "name": self.name,
            "pdf_path": self.pdf_path,
            "allowed_apps": list(self.allowed_apps),
            "counted_apps": list(self.counted_apps),
            "allowed_domains": list(self.allowed_domains),
            "counted_domains": list(self.counted_domains),
            "website_policy": self.website_policy,
            "enabled": self.enabled,
            "schedule_id": self.schedule_id,
            "edited": self.edited,
        }


@dataclass(frozen=True)
class StudyPauseState:
    """One sitting's frozen time, and the moment it actually began.

    Both freeze the sitting's own clock, for the same reason: the time he is
    not studying is not spent study time. They differ in how they end.

    * `paused_since` is an absence pause: it ends by itself when he is back.
    * `break_ends_at` is the moment the break he is on finishes. Past that
      moment the session waits for him: it does not resume, and nothing is
      closed, until he presses continue. The wait time is not stored as it
      happens; it is derived from this moment, so a restart during the wait
      changes nothing.

    `paused_seconds` and `waited_seconds` are the totals already given back.

    `started_at` is when the sitting actually began: the moment he pressed
    Start, never its scheduled time. Every sitting now waits for that press, so
    a sitting with no recorded start has not begun, whatever the clock says -
    that is how the wait is told apart from a run, how a restart comes back to
    the same clock instead of restarting the sitting with its full length, and
    how a sitting he never started is known to have never run.

    `skipped_at` is when he decided not to do this sitting. It is not a
    deletion: the sitting stays in the plan, its time is simply spent, and the
    queue carries on from that moment. Without it one sitting he does not want
    would hold the whole day.

    `seen_at` is the last moment the agent was watching this sitting run. It is
    a heartbeat, not a pause: on the first tick after a restart it is how the
    app learns that hours passed with nobody watching, and gives that time back
    instead of spending it. Sleeping is the same gap, which is why a machine
    that slept through a sitting does not come back to a finished one.
    """

    paused_seconds: int = 0
    paused_since: str | None = None
    #: A pause he asked for with the reader's pause button. Same freeze as the
    #: absence pause, different ending: this one waits for him to press resume,
    #: and never ends by itself when he is back at the machine.
    paused_manual: bool = False
    waited_seconds: int = 0
    break_ends_at: str | None = None
    started_at: str | None = None
    seen_at: str | None = None
    skipped_at: str | None = None


# --------------------------------------------------------------- recurrence
RECURRENCE_ONCE = "ONCE"
RECURRENCE_WEEKLY = "WEEKLY"
RECURRENCES = (RECURRENCE_ONCE, RECURRENCE_WEEKLY)

#: ISO weekday numbers, Monday first, which is how the app's own day chips read.
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _normalize_weekdays(values) -> tuple[int, ...]:
    out: list[int] = []
    for item in values or ():
        try:
            day = int(item)
        except (TypeError, ValueError) as exc:
            raise ValueError("Weekdays must be numbers 1-7 (Monday is 1).") from exc
        if not 1 <= day <= 7:
            raise ValueError("Weekdays must be numbers 1-7 (Monday is 1).")
        if day not in out:
            out.append(day)
    return tuple(sorted(out))


@dataclass
class StudySchedule:
    """A repeating study sitting: the rule a dated session is generated from.

    A schedule answers "every Tuesday and Thursday at 18:00, for an hour, this
    subject, these apps and these websites". It is kept separate from the
    dated sittings it generates for the same reason a rule is separate from a
    usage row: the history of a sitting must survive an edit to its rule, and
    one sitting must be editable without rewriting the rule.

    `recurrence` is ONCE (a single dated sitting, which is what a plain session
    is) or WEEKLY (`weekdays` apply). `start_date` anchors both: a ONCE
    schedule's sitting is on that date, and a WEEKLY schedule generates nothing
    before it. `end_date` is optional and inclusive.
    """

    subject: str
    name: str
    start_time: str
    duration_seconds: int
    recurrence: str = RECURRENCE_WEEKLY
    weekdays: tuple[int, ...] = ()
    start_date: str = ""
    end_date: str | None = None
    allowed_apps: tuple[str, ...] = ()
    counted_apps: tuple[str, ...] = ()
    allowed_domains: tuple[str, ...] = ()
    counted_domains: tuple[str, ...] = ()
    website_policy: str = DEFAULT_WEBSITE_POLICY
    #: The book this schedule is for, chosen once when the plan is prepared.
    #: None means "no book chosen at the schedule level", and the sittings it
    #: generates fall back to the subject's library copy and then to the
    #: subject's own name. A path does not have to exist on disk: the reader
    #: asks for the real file when it first needs it.
    pdf_path: str | None = None
    enabled: bool = True
    id: int | None = None

    def __post_init__(self) -> None:
        self.recurrence = str(self.recurrence or RECURRENCE_WEEKLY).strip().upper()
        if self.recurrence not in RECURRENCES:
            raise ValueError("A schedule repeats ONCE or WEEKLY.")
        self.start_time = _parse_start_time(self.start_time).strftime("%H:%M")
        self.subject = str(self.subject).strip()
        self.name = str(self.name).strip()
        if not self.name or len(self.name) > 120:
            raise ValueError("Session name must contain 1-120 characters.")
        if not self.subject or len(self.subject) > 120:
            raise ValueError("Subject must contain 1-120 characters.")
        if isinstance(self.duration_seconds, bool):
            raise ValueError("Session duration must be a whole number of seconds.")
        try:
            duration = int(self.duration_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError("Session duration must be a whole number of seconds.") from exc
        if not MIN_DURATION_SECONDS <= duration <= MAX_DURATION_SECONDS:
            raise ValueError("Session duration must be between 1 minute and 24 hours.")
        self.duration_seconds = duration
        if not self.start_date:
            raise ValueError("A schedule needs a first date.")
        self.start_date = _parse_date(self.start_date).isoformat()
        if self.end_date:
            self.end_date = _parse_date(self.end_date).isoformat()
            if self.end_date < self.start_date:
                raise ValueError("The last date cannot be before the first one.")

        self.weekdays = _normalize_weekdays(self.weekdays)
        if self.recurrence == RECURRENCE_WEEKLY and not self.weekdays:
            raise ValueError("A weekly schedule needs at least one weekday.")
        if self.recurrence == RECURRENCE_ONCE and self.weekdays:
            raise ValueError("A one-time session has no weekdays.")

        allowed = _normalize_apps(self.allowed_apps)
        counted = _normalize_apps(self.counted_apps)
        outside = [app for app in counted if app not in allowed]
        if outside:
            raise ValueError("Studying apps must also be allowed: " + ", ".join(outside))
        self.allowed_apps = allowed
        self.counted_apps = counted

        allowed_domains = _normalize_domains(self.allowed_domains)
        counted_domains = _normalize_domains(self.counted_domains)
        outside_domains = [host for host in counted_domains if host not in allowed_domains]
        if outside_domains:
            raise ValueError(
                "Counted websites must also be allowed: " + ", ".join(outside_domains)
            )
        self.allowed_domains = allowed_domains
        self.counted_domains = counted_domains
        self.website_policy = normalize_website_policy(self.website_policy)
        book = str(self.pdf_path or "").strip()
        if book and not book.lower().endswith(".pdf"):
            raise ValueError("The schedule's book must be a PDF.")
        self.pdf_path = book or None
        self.enabled = bool(self.enabled)

    # ------------------------------------------------------------------ shape
    def to_db_values(self) -> dict:
        return {
            "id": self.id,
            "pdf_path": self.pdf_path,
            "subject": self.subject,
            "name": self.name,
            "start_time": self.start_time,
            "duration_seconds": self.duration_seconds,
            "recurrence": self.recurrence,
            "weekdays_json": json.dumps(list(self.weekdays)),
            "start_date": self.start_date,
            "end_date": self.end_date,
            "allowed_apps_json": json.dumps(list(self.allowed_apps)),
            "counted_apps_json": json.dumps(list(self.counted_apps)),
            "allowed_domains_json": json.dumps(list(self.allowed_domains)),
            "counted_domains_json": json.dumps(list(self.counted_domains)),
            "website_policy": self.website_policy,
            "enabled": 1 if self.enabled else 0,
        }

    @classmethod
    def from_row(cls, row) -> "StudySchedule":
        data = dict(row)
        return cls(
            id=data.get("id"),
            subject=data["subject"],
            name=data["name"],
            start_time=data["start_time"],
            duration_seconds=data["duration_seconds"],
            recurrence=data.get("recurrence") or RECURRENCE_WEEKLY,
            weekdays=tuple(json.loads(data.get("weekdays_json") or "[]")),
            start_date=data.get("start_date") or "",
            end_date=data.get("end_date"),
            allowed_apps=tuple(json.loads(data.get("allowed_apps_json") or "[]")),
            counted_apps=tuple(json.loads(data.get("counted_apps_json") or "[]")),
            allowed_domains=tuple(json.loads(data.get("allowed_domains_json") or "[]")),
            counted_domains=tuple(json.loads(data.get("counted_domains_json") or "[]")),
            website_policy=data.get("website_policy") or DEFAULT_WEBSITE_POLICY,
            pdf_path=data.get("pdf_path"),
            enabled=bool(data.get("enabled", 1)),
        )

    def occurs_on(self, day: date_cls) -> bool:
        """True when this schedule produces a sitting on `day`."""
        text = day.isoformat()
        if text < self.start_date:
            return False
        if self.end_date and text > self.end_date:
            return False
        if self.recurrence == RECURRENCE_ONCE:
            return text == self.start_date
        return day.isoweekday() in self.weekdays

    def describe_repeat(self) -> str:
        """A short, language-free description of the repeat rule."""
        if self.recurrence == RECURRENCE_ONCE:
            return "once"
        names = ",".join(WEEKDAY_NAMES[day - 1] for day in self.weekdays)
        return f"weekly:{names}"
