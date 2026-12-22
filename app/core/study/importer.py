"""Import a dated study plan (format ``instinct-study-plan/1``).

The document is the one Q's exam plan is written in: a top-level object with
``format`` and a ``sessions`` list, each entry one dated sitting. The importer
reads every entry before it writes anything, so a plan with one unreadable
entry imports nothing and names the entries it could not read. That is the same
promise the weekly schedule importer makes: a typo names the row instead of
half-applying a timetable.

Entry shape (every key is required except ``enabled``)::

    {"name": "منطق · صفحة 1 لصفحة 21 — الاثنين 21 ديسمبر",
     "subject": "منطق",
     "pdf_path": "المنطق.pdf",
     "start_time": "18:29",
     "duration_seconds": 3780,
     "recurrence": "ONCE",
     "one_time_date": "2026-12-21",
     "allowed_apps": ["TimeManagerTray.exe"],
     "allowed_domains": [],
     "counted_apps": ["TimeManagerTray.exe"],
     "counted_domains": [],
     "enabled": true}

A ``WEEKLY`` entry carries ``weekdays`` (ISO 1-7, Monday first) and its
``one_time_date`` is the first date it may fall on; it becomes a schedule and
its dated sittings for the next horizon. A ``ONCE`` entry is a single dated
sitting. ``allowed_domains``/``counted_domains`` are the sitting's website
allow-list, and what the entry declares decides the sitting's website setting:
an entry that lists sites imports with "Only the allowed websites", an entry
that lists none keeps the default every new sitting gets, "Block all
websites". Neither list is read as "no restriction": that is a third setting
the entry format has no spelling for, so it stays something he chooses per
sitting in the editor.

``excluded_dates`` is optional: a list of ``YYYY-MM-DD`` days the plan is off.
A file without it imports exactly as it always did, and a dated entry that
falls on an excluded day is skipped and counted rather than imported. Weekly
schedules consult the same list when they regenerate.

Top-level metadata (``app``, ``record``, ``note_ar``, ``note_en``, ``pace``) is
not imported and is not an error.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date as date_cls

from app.core.study.models import (
    DEFAULT_WEBSITE_POLICY,
    WEBSITE_ALLOWLIST,
    StudySchedule,
    StudySession,
)

FORMAT = "instinct-study-plan/1"

#: Keys an entry may carry. Anything else is reported, never dropped.
ENTRY_KEYS = frozenset({
    "name", "subject", "pdf_path", "start_time", "duration_seconds",
    "recurrence", "one_time_date", "weekdays", "end_date",
    "allowed_apps", "allowed_domains",
    "counted_apps", "counted_domains", "enabled",
})


@dataclass(frozen=True)
class PlanProblem:
    """One entry (or the document) the importer refused to read.

    `reason` is the precise English diagnostic (logs, tests, a bug report);
    `key` and `params` render the same fact in the user's language, so an
    Arabic screen does not answer an Arabic question in English.
    """

    index: int  # 1-based position in the document, 0 for a document problem
    name: str
    reason: str
    key: str = ""
    params: tuple[tuple[str, object], ...] = ()

    def text(self) -> str:
        """The reason in the current language (falls back to `reason`)."""
        if not self.key:
            return self.reason
        from app.i18n import tr

        return tr(self.key, **dict(self.params))

    def describe(self) -> str:
        if self.index <= 0:
            return self.text()
        label = f"{self.index}. {self.name}".strip()
        return f"{label}: {self.text()}"


@dataclass(frozen=True)
class PlanImport:
    """What the document contains, read in full before anything is written."""

    sessions: tuple[StudySession, ...] = ()
    schedules: tuple["StudySchedule", ...] = ()
    problems: tuple[PlanProblem, ...] = ()
    overlaps: tuple[str, ...] = ()  # readable, but two sittings share a minute
    #: Days the plan is off. Empty for every file that does not name them.
    excluded_dates: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def count(self) -> int:
        return len(self.sessions)


@dataclass(frozen=True)
class ImportResult:
    """What an import actually did."""

    total: int = 0
    imported: int = 0
    skipped_existing: int = 0
    #: Entries that fell on an excluded day: skipped, not a failure.
    skipped_excluded: int = 0
    problems: tuple[PlanProblem, ...] = ()
    #: Readable, imported, and worth saying: an unresolved book, for example.
    warnings: tuple[PlanProblem, ...] = ()
    overlaps: tuple[str, ...] = ()
    schedules_imported: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems


# --------------------------------------------------------------------- public
def parse_study_plan(text: str) -> PlanImport:
    """Read a plan document into sessions, or report what could not be read."""
    if text is None or not text.strip():
        return PlanImport(problems=(PlanProblem(
            0, "", "The file is empty.", key="study.problem.empty",
        ),))
    try:
        document = json.loads(text.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        return PlanImport(problems=(PlanProblem(
            0, "", f"Invalid JSON at line {exc.lineno}: {exc.msg}.",
            key="study.problem.json", params=(("line", exc.lineno), ("message", exc.msg)),
        ),))
    if not isinstance(document, dict):
        return PlanImport(problems=(PlanProblem(
            0, "", "The file must contain one JSON object.",
            key="study.problem.not_object",
        ),))

    found_format = document.get("format")
    if found_format != FORMAT:
        return PlanImport(problems=(PlanProblem(
            0, "",
            f"This is not a study plan: format is {found_format!r}, expected {FORMAT!r}.",
            key="study.problem.format",
            params=(("found", str(found_format)), ("expected", FORMAT)),
        ),))

    excluded, excluded_problem = _read_excluded_dates(document.get("excluded_dates"))
    if excluded_problem is not None:
        return PlanImport(problems=(excluded_problem,))

    raw_entries = document.get("sessions")
    if not isinstance(raw_entries, list):
        return PlanImport(problems=(PlanProblem(
            0, "", 'The file has no "sessions" list.',
            key="study.problem.no_sessions",
        ),))
    if not raw_entries:
        return PlanImport(problems=(PlanProblem(
            0, "", "The plan has no sessions.", key="study.problem.no_entries",
        ),))

    sessions: list[StudySession] = []
    schedules: list[StudySchedule] = []
    problems: list[PlanProblem] = []
    seen: dict[tuple, int] = {}
    for position, entry in enumerate(raw_entries, start=1):
        session, problem = _read_entry(position, entry)
        if problem is not None:
            problems.append(problem)
            continue
        assert session is not None
        if str(entry.get("recurrence") or "ONCE").upper() == "WEEKLY":
            schedule, schedule_problem = _read_schedule(position, entry, session)
            if schedule_problem is not None:
                problems.append(schedule_problem)
                continue
            assert schedule is not None
            schedules.append(schedule)
        identity = (session.date, session.start_time, session.subject, session.name)
        if identity in seen:
            problems.append(PlanProblem(
                position, session.name,
                f"the same sitting already appears at entry {seen[identity]}",
                key="study.problem.duplicate", params=(("first", seen[identity]),),
            ))
            continue
        seen[identity] = position
        sessions.append(session)

    overlaps = _overlaps(sessions)
    return PlanImport(
        sessions=tuple(sessions), schedules=tuple(schedules),
        problems=tuple(problems), overlaps=overlaps,
        excluded_dates=excluded,
    )


def import_study_plan(db, text: str) -> ImportResult:
    """Import a plan into the database; writes nothing if any entry failed."""
    plan = parse_study_plan(text)
    if not plan.ok:
        return ImportResult(
            total=plan.count, problems=plan.problems, overlaps=plan.overlaps,
        )

    imported = 0
    skipped = 0
    skipped_excluded = 0
    from app.database.db import StudySessionDuplicate  # local: avoids a cycle

    # The excluded days belong to the plan, so an import replaces them whole.
    db.set_study_excluded_dates(plan.excluded_dates)
    excluded = frozenset(plan.excluded_dates)

    for session in plan.sessions:
        if session.date in excluded:
            skipped_excluded += 1
            continue
        try:
            db.add_study_session(session)
        except StudySessionDuplicate:
            skipped += 1
            continue
        imported += 1

    # A weekly entry is stored as the rule, and its sittings are the rule's
    # output: the anchor date's sitting is already inserted above, and the
    # sync fills the horizon from there.
    schedules = 0
    warnings: list[PlanProblem] = []
    for schedule in plan.schedules:
        book, warning = _resolve_book(db, schedule.subject, schedule.pdf_path)
        schedule.pdf_path = book
        if warning is not None:
            warnings.append(warning)
        schedule_id = db.add_study_schedule(schedule)
        schedule.id = schedule_id
        anchor = schedule.start_date
        previous = tuple(item for item in (db.get_study_file(schedule.subject) or "",
                                           f"{schedule.subject}.pdf") if item)
        db.sync_study_schedule(
            schedule, today=anchor, horizon_days=56,
            pdf_path=(book or (previous[0] if previous else f"{schedule.subject}.pdf")),
            previous_paths=previous,
            excluded=excluded,
        )
        schedules += 1

    return ImportResult(
        total=plan.count,
        imported=imported,
        skipped_existing=skipped,
        skipped_excluded=skipped_excluded,
        overlaps=plan.overlaps,
        warnings=tuple(warnings),
        schedules_imported=schedules,
    )


# -------------------------------------------------------------------- helpers
def _read_excluded_dates(value: object) -> tuple[tuple[str, ...], PlanProblem | None]:
    """The plan's days off: absent means none, and a bad date is refused."""
    if value is None:
        return (), None
    if not isinstance(value, list):
        return (), PlanProblem(
            0, "", "excluded_dates must be a list of dates",
            key="study.problem.excluded_not_list",
        )
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        try:
            parsed = date_cls.fromisoformat(text)
        except (TypeError, ValueError):
            return (), PlanProblem(
                0, "", f"{text!r} is not a date",
                key="study.problem.excluded_bad_date", params=(("value", text),),
            )
        if parsed.isoformat() not in out:
            out.append(parsed.isoformat())
    return tuple(out), None


def _resolve_book(db, subject: str, declared: str | None):
    """The schedule's book, resolved once: a real file, the library, or none.

    A path that is not a file yet is not stored at the schedule level: the
    sittings still generate (the reader asks for the file when it needs it) and
    the import says so instead of dropping the subject.
    """
    from pathlib import Path

    text = str(declared or "").strip()
    if text and Path(text).is_file():
        return text, None
    library = db.get_study_file(subject) or ""
    if library:
        return library, None
    return None, PlanProblem(
        0, subject,
        f"{text or subject}: the book is not in the library yet",
        key="study.problem.book_not_resolved", params=(("subject", subject),),
    )


def _read_entry(position: int, entry: object) -> tuple[StudySession | None, PlanProblem | None]:
    """Turn one document entry into a StudySession, or say why it cannot."""
    if not isinstance(entry, dict):
        return None, PlanProblem(
            position, "", "the entry is not an object.",
            key="study.problem.entry_not_object",
        )
    name = str(entry.get("name") or "").strip()

    unknown = sorted(set(entry) - ENTRY_KEYS)
    if unknown:
        return None, PlanProblem(
            position, name, "unsupported field(s): " + ", ".join(unknown),
            key="study.problem.unknown_field", params=(("fields", ", ".join(unknown)),),
        )

    recurrence = str(entry.get("recurrence") or "").strip().upper()
    if recurrence not in ("ONCE", "WEEKLY"):
        shown = recurrence or "missing"
        return None, PlanProblem(
            position, name,
            f"recurrence is {shown}; a plan entry repeats ONCE or WEEKLY",
            key="study.problem.recurrence", params=(("value", shown),),
        )
    if recurrence == "WEEKLY" and not (entry.get("weekdays") or ()):
        return None, PlanProblem(
            position, name,
            "a WEEKLY entry needs weekdays (1-7, Monday first)",
            key="study.problem.weekdays",
        )

    missing = [key for key in ("subject", "pdf_path", "start_time",
                               "duration_seconds", "one_time_date") if not entry.get(key)]
    if missing:
        return None, PlanProblem(
            position, name, "missing " + ", ".join(missing),
            key="study.problem.missing", params=(("fields", ", ".join(missing)),),
        )

    # What the entry declares about websites decides the sitting's setting: an
    # entry that lists sites wants only those sites, and an entry that lists
    # none keeps the default a new sitting gets. Read from the document rather
    # than from the normalized tuple, so a list that normalizes to nothing
    # still counts as declared.
    declares_websites = bool(entry.get("allowed_domains") or entry.get("counted_domains"))
    try:
        session = StudySession(
            date=str(entry["one_time_date"]),
            start_time=str(entry["start_time"]),
            duration_seconds=entry["duration_seconds"],
            subject=str(entry["subject"]),
            name=name,
            pdf_path=str(entry["pdf_path"]),
            allowed_apps=tuple(entry.get("allowed_apps") or ()),
            counted_apps=tuple(entry.get("counted_apps") or ()),
            allowed_domains=tuple(entry.get("allowed_domains") or ()),
            counted_domains=tuple(entry.get("counted_domains") or ()),
            enabled=bool(entry.get("enabled", True)),
            website_policy=WEBSITE_ALLOWLIST if declares_websites else DEFAULT_WEBSITE_POLICY,
        )
        # Remember the plan entry this row came from, so an edit later can be
        # shown as a change from the plan rather than as a second sitting.
        session.plan_fingerprint = session.fingerprint()
    except (ValueError, TypeError) as exc:
        key, params = _model_problem(str(exc))
        return None, PlanProblem(
            position, name, str(exc), key=key, params=params,
        )
    return session, None


def _read_schedule(
    position: int, entry: dict, session: StudySession
) -> tuple[StudySchedule | None, PlanProblem | None]:
    """The weekly rule behind a WEEKLY entry, anchored on its first date."""
    try:
        schedule = StudySchedule(
            subject=session.subject,
            name=session.name,
            start_time=session.start_time,
            duration_seconds=session.duration_seconds,
            recurrence="WEEKLY",
            weekdays=tuple(entry.get("weekdays") or ()),
            start_date=session.date,
            end_date=str(entry["end_date"]) if entry.get("end_date") else None,
            allowed_apps=session.allowed_apps,
            counted_apps=session.counted_apps,
            allowed_domains=session.allowed_domains,
            counted_domains=session.counted_domains,
            enabled=session.enabled,
            # The rule carries the entry's book, resolved once on import: a real
            # file stays, an unresolved name becomes NULL plus a warning.
            pdf_path=session.pdf_path,
            # The rule carries the entry's website setting, and the sittings it
            # generates inherit it.
            website_policy=session.website_policy,
        )
    except (ValueError, TypeError) as exc:
        key, params = _model_problem(str(exc))
        return None, PlanProblem(position, session.name, str(exc), key=key, params=params)
    return schedule, None


#: The model's fixed validation messages, mapped to catalog keys so the
#: refusal reads in his language instead of half in English.
_MODEL_PROBLEMS: tuple[tuple[str, str], ...] = (
    ("Session duration must be between", "study.problem.bad_duration"),
    ("Start time must be HH:MM", "study.problem.bad_time"),
    ("Start time must use whole minutes", "study.problem.bad_time"),
    ("Session date must be YYYY-MM-DD", "study.problem.bad_date"),
    ("Choose the PDF this session opens", "study.problem.bad_pdf"),
    ("The session file must be a PDF", "study.problem.bad_pdf"),
    ("Session name must contain", "study.problem.bad_name"),
    ("Subject must contain", "study.problem.bad_subject"),
)


def _model_problem(message: str) -> tuple[str, tuple[tuple[str, object], ...]]:
    for prefix, key in _MODEL_PROBLEMS:
        if message.startswith(prefix):
            return key, ()
    if message.startswith("Studying apps must also be allowed:"):
        apps = message.split(":", 1)[1].strip()
        return "study.problem.counted_not_allowed", (("apps", apps),)
    return "study.problem.invalid", (("detail", message),)


def _overlaps(sessions: list[StudySession]) -> tuple[str, ...]:
    """Report same-day sittings that share a minute; they stay importable."""
    by_day: dict[str, list[StudySession]] = {}
    for session in sessions:
        by_day.setdefault(session.date, []).append(session)
    notes: list[str] = []
    for day in sorted(by_day):
        ordered = sorted(by_day[day], key=lambda s: s.start_minute())
        for earlier, later in zip(ordered, ordered[1:]):
            if earlier.overlaps(later):
                notes.append(
                    f"{day}: {earlier.subject} at {earlier.start_time} runs into "
                    f"{later.subject} at {later.start_time}"
                )
    return tuple(notes)
