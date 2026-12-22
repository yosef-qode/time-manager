"""Deleting a whole plan: what goes and what stays, said before it goes.

A schedule he spent an evening importing is one click away from gone, and the
database keeps the history it produced. So the dialog states both halves in
plain words, with his own numbers, before the button does anything:

* what goes - the sittings still ahead of him, and the schedule that makes
  them,
* what stays - the sittings already behind him with the time recorded for
  each, the book chosen for the subject, and the days he excluded from the
  plan.

The deletion itself is `Database.delete_study_schedule(keep_history=True)`,
which is the rule the database already had; this module only says it out loud
and never deletes on its own.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QVBoxLayout,
                               QWidget)

from app.i18n import tr
from app.ui.qt.confirm import DontAskBox
from app.ui.viewmodel import session_day_label

__all__ = ["DeletionFacts", "deletion_facts", "statement", "DeleteScheduleDialog"]


def _book_name(path: str) -> str:
    """The file's own name: the library path is a digest and means nothing."""
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1]


@dataclass(frozen=True)
class DeletionFacts:
    """What a delete would take and what it would leave, counted."""

    subject: str
    name: str
    future_dates: tuple[str, ...]
    past_sittings: int
    past_with_time: int
    book: str
    excluded_days: int

    @property
    def future(self) -> int:
        return len(self.future_dates)


def deletion_facts(db, schedule, *, today: str) -> DeletionFacts:
    """Count what this schedule would take with it, and what would survive.

    Read-only: nothing here deletes. `today` is the day the user is acting on,
    the same day `delete_study_schedule` compares against, so the number the
    dialog shows is the number of rows that will actually go.
    """
    subject = str(getattr(schedule, "subject", "") or "")
    name = str(getattr(schedule, "name", "") or "")
    schedule_id = getattr(schedule, "id", None)

    sittings = [s for s in db.list_study_sessions()
                if getattr(s, "schedule_id", None) == schedule_id]
    future = tuple(sorted(s.date for s in sittings if s.date > today))
    past = [s for s in sittings if s.date <= today]
    with_time = 0
    for sitting in past:
        try:
            page_or_time = db.get_study_page(str(getattr(sitting, "pdf_path", "") or ""))
        except Exception:  # noqa: BLE001 - a broken row is not a delete decision
            page_or_time = None
        if page_or_time is not None:
            with_time += 1

    # The plan's own book first, then the subject's: the same order the
    # scheduler uses, so the list cannot claim a plan has no book while its
    # sittings open one.
    book = str(getattr(schedule, "pdf_path", "") or "")
    if not book:
        try:
            book = str(db.get_study_file(subject) or "") if subject else ""
        except Exception:  # noqa: BLE001
            book = ""
    try:
        excluded = len(db.study_excluded_dates())
    except Exception:  # noqa: BLE001
        excluded = 0

    return DeletionFacts(
        subject=subject, name=name, future_dates=future,
        past_sittings=len(past), past_with_time=with_time,
        book=book, excluded_days=excluded,
    )


def statement(facts: DeletionFacts) -> str:
    """The sentence he reads before he decides: both halves, in his language."""
    if not facts.future_dates:
        goes = tr("study.delete_schedule_goes_none")
    elif facts.future == 1:
        goes = tr("study.delete_schedule_goes_one",
                  first=session_day_label(facts.future_dates[0]))
    else:
        goes = tr("study.delete_schedule_goes",
                  count=facts.future,
                  first=session_day_label(facts.future_dates[0]),
                  last=session_day_label(facts.future_dates[-1]))
    if facts.past_sittings:
        stays = tr("study.delete_schedule_stays", count=facts.past_sittings)
    else:
        stays = tr("study.delete_schedule_stays_none")
    if facts.book:
        keeps = tr("study.delete_schedule_keeps_book",
                   subject=facts.subject or tr("study.col_subject"),
                   book=_book_name(facts.book))
    else:
        keeps = tr("study.delete_schedule_keeps",
                   subject=facts.subject or tr("study.col_subject"))
    lines = [goes, stays, keeps]
    if facts.excluded_days:
        lines.append(tr("study.delete_schedule_excluded",
                        count=facts.excluded_days))
    return "\n\n".join(lines)


class DeleteScheduleDialog(QDialog):
    """The confirmation: the numbers first, then the button that acts."""

    def __init__(self, facts: DeletionFacts, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Dialog)
        self.facts = facts
        self.setWindowTitle(tr("study.delete_schedule_title"))
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        heading = QLabel(tr("study.delete_schedule_heading",
                            name=facts.name or facts.subject))
        heading.setObjectName("CardTitle")
        heading.setWordWrap(True)
        layout.addWidget(heading)

        body = QLabel(statement(facts))
        body.setObjectName("CardSub")
        body.setWordWrap(True)
        layout.addWidget(body)

        # The same sentence every time is noise once he knows what it says, so
        # the dialog offers to stop asking. What it told him is not lost: the
        # plans list says the same thing after the fact (see manage_plans).
        self.dont_ask = DontAskBox(self)
        layout.addWidget(self.dont_ask)

        buttons = QDialogButtonBox()
        self.delete_button = buttons.addButton(
            tr("study.delete_schedule_confirm"), QDialogButtonBox.ButtonRole.DestructiveRole)
        self.delete_button.setObjectName("Danger")
        self.cancel_button = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.cancel_button.setText(tr("study.cancel"))
        buttons.rejected.connect(self.reject)
        self.delete_button.clicked.connect(self.accept)
        layout.addWidget(buttons)

        # The safe answer is the default: Enter must not delete a plan.
        self.cancel_button.setDefault(True)
        self.delete_button.setAutoDefault(False)

    def wants_silence(self) -> bool:
        """Did he ask for this question to stop coming back?"""
        return bool(self.dont_ask.isChecked())
