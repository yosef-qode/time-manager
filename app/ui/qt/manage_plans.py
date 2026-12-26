"""Manage plans: the schedules themselves, and the two things he can do to one.

Everything the rows show comes from the same two sources the delete statement
uses - the schedule row and `deletion_facts` - so the list and the confirmation
cannot disagree about how many sittings a plan has ahead of it.

The dialog owns no database writes of its own beyond the two actions: choosing
a plan's book goes through the book picker and `service.save_study_schedule`,
and deleting goes through the confirmation built for it. It emits `changed`
after either one, because the screen behind it is showing dated sittings that
may now be gone.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from app.i18n import tr
from app.ui.qt.confirm import ASK_SCHEDULE_KEY, set_asking, should_ask
from app.ui.qt.schedule_delete import (DeleteScheduleDialog, deletion_facts,
                                       statement)
from app.ui.qt.session_editor import BookPicker
from app.ui.viewmodel import session_day_label

__all__ = ["ManagePlansDialog"]


def _book_name(path: str) -> str:
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1]


log = logging.getLogger(__name__)

class PlanRowWidget(QFrame):
    """One plan: what it is, what it has ahead, and the two buttons."""

    book_requested = Signal(int)
    delete_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._schedule_id: int | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.subject_label = QLabel("")
        self.subject_label.setObjectName("CardTitle")
        top.addWidget(self.subject_label)
        top.addStretch(1)
        self.book_button = QPushButton(tr("plans.choose_book"))
        self.book_button.setObjectName("Ghost")
        self.book_button.clicked.connect(self._ask_book)
        top.addWidget(self.book_button)
        self.delete_button = QPushButton(tr("plans.delete"))
        self.delete_button.setObjectName("Ghost")
        self.delete_button.clicked.connect(self._ask_delete)
        top.addWidget(self.delete_button)
        outer.addLayout(top)

        self.detail_label = QLabel("")
        self.detail_label.setObjectName("CardSub")
        self.detail_label.setWordWrap(True)
        outer.addWidget(self.detail_label)

        self.facts_label = QLabel("")
        self.facts_label.setObjectName("CardSub")
        self.facts_label.setWordWrap(True)
        outer.addWidget(self.facts_label)

    def set_plan(self, schedule, facts) -> None:
        self._schedule_id = getattr(schedule, "id", None)
        self.subject_label.setText(
            f"{schedule.subject} · {schedule.name}")
        first = session_day_label(schedule.start_date)
        if schedule.end_date:
            dates = tr("plans.dates", first=first, last=session_day_label(schedule.end_date))
        else:
            dates = tr("plans.dates_open", first=first)
        ahead = tr("plans.ahead", count=facts.future)
        self.detail_label.setText(f"{dates} · {schedule.start_time} · {ahead}")
        parts = []
        parts.append(tr("plans.book", book=_book_name(facts.book)) if facts.book
                     else tr("plans.no_book"))
        if facts.excluded_days:
            parts.append(tr("plans.excluded", count=facts.excluded_days))
        self.facts_label.setText(" · ".join(parts))

    def retranslate(self) -> None:
        self.book_button.setText(tr("plans.choose_book"))
        self.delete_button.setText(tr("plans.delete"))

    def _ask_book(self) -> None:
        if self._schedule_id is not None:
            self.book_requested.emit(self._schedule_id)

    def _ask_delete(self) -> None:
        if self._schedule_id is not None:
            self.delete_requested.emit(self._schedule_id)


class ManagePlansDialog(QDialog):
    """The plans, and the two actions a plan has."""

    changed = Signal()

    def __init__(self, service, *, today: str, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Dialog)
        self._service = service
        self._today = today
        self._picker = BookPicker(service)
        self.setWindowTitle(tr("plans.title"))
        self.setMinimumWidth(560)
        self.setMinimumHeight(320)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)

        self.heading = QLabel(tr("plans.heading"))
        self.heading.setObjectName("CardTitle")
        layout.addWidget(self.heading)

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        self.body_layout.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.setWidget(self.body)
        layout.addWidget(self.scroll, 1)

        self.empty_label = QLabel(tr("plans.empty"))
        self.empty_label.setObjectName("CardSub")
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)

        # When the confirmation is switched off, the dialog's own words are
        # shown here after the delete instead of being dropped: the plan is
        # gone, but what went and what stayed is still on screen.
        self.notice_label = QLabel("")
        self.notice_label.setObjectName("Hint")
        self.notice_label.setWordWrap(True)
        self.notice_label.setVisible(False)
        self.ask_again_button = QPushButton(tr("confirm.ask_again"))
        self.ask_again_button.setObjectName("Ghost")
        self.ask_again_button.setVisible(False)
        self.ask_again_button.clicked.connect(self._ask_again_for_plans)
        layout.addWidget(self.notice_label)
        layout.addWidget(self.ask_again_button)

        buttons = QDialogButtonBox()
        self.close_button = buttons.addButton(QDialogButtonBox.StandardButton.Close)
        self.close_button.setText(tr("plans.close"))
        self.close_button.clicked.connect(self.accept)
        layout.addWidget(buttons)

        self.reload()

    # ------------------------------------------------------------------ data
    def plans(self):
        """(schedule, facts) for every plan, in the order the database gives."""
        rows = []
        for schedule in self._service.study_schedules():
            rows.append((schedule, deletion_facts(self._service.db, schedule,
                                                  today=self._today)))
        return rows

    def reload(self) -> None:
        while self.body_layout.count() > 1:  # keep the trailing stretch
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows: list[PlanRowWidget] = []
        plans = self.plans()
        self.empty_label.setVisible(not plans)
        self.scroll.setVisible(bool(plans))
        for schedule, facts in plans:
            row = PlanRowWidget()
            row.set_plan(schedule, facts)
            row.book_requested.connect(self._choose_book)
            row.delete_requested.connect(self._delete)
            self.body_layout.insertWidget(self.body_layout.count() - 1, row)
            self._rows.append(row)

    # --------------------------------------------------------------- actions
    def _schedule(self, schedule_id: int):
        for schedule, _facts in self.plans():
            if schedule.id == schedule_id:
                return schedule
        return None

    def _ask_again_for_plans(self) -> None:
        """Turn the question back on for plan deletes, from the notice itself."""
        set_asking(self._service.db, ASK_SCHEDULE_KEY, True)
        self.ask_again_button.setVisible(False)
        self.notice_label.setText(tr("confirm.asking_again"))

    def _choose_book(self, schedule_id: int) -> None:
        schedule = self._schedule(schedule_id)
        if schedule is None:
            return
        updated = self._picker.choose_for_schedule(schedule, parent=self)
        if updated is None:
            return
        self._service.save_study_schedule(updated)
        self.reload()
        self.changed.emit()

    def _delete(self, schedule_id: int) -> None:
        schedule = self._schedule(schedule_id)
        if schedule is None:
            return
        facts = deletion_facts(self._service.db, schedule, today=self._today)
        db = self._service.db
        if should_ask(db, ASK_SCHEDULE_KEY):
            dialog = DeleteScheduleDialog(facts, parent=self)
            try:
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                silence = dialog.wants_silence()
            finally:
                dialog.close()
            if silence:
                set_asking(db, ASK_SCHEDULE_KEY, False)
            self.notice_label.setVisible(False)
        else:
            # No question, but not a silent disappearance: the same statement
            # the dialog would have shown stays in the list afterwards.
            name = facts.name or facts.subject
            self.notice_label.setText(
                tr("plans.deleted_notice", name=name) + "\n\n" + statement(facts))
            self.notice_label.setVisible(True)
            # The way back sits under the notice, where he would think of it.
            self.ask_again_button.setVisible(True)
        try:
            self._service.delete_study_schedule(schedule_id)
        except Exception as exc:  # noqa: BLE001 - a failed delete must be seen
            # The dialog acted on the service with nothing around the call: a
            # raise here vanished into the slot and the plan stayed, looking
            # exactly like a delete that worked.
            log.warning("Deleting a plan failed.", exc_info=True)
            self.notice_label.setText(tr("plans.delete_failed", error=str(exc)))
            self.notice_label.setVisible(True)
            self.reload()
            return
        self.reload()
        self.changed.emit()
