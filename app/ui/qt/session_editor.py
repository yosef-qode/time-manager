"""Editing one sitting: the dialog he opens from the sessions screen.

Everything here is his to change except the date and the subject: the subject
names the file he reads, and the date is the plan's shape. The row keeps its id
and its plan fingerprint, so an edit is a change to the same sitting, and the
screen can say it no longer matches the plan.
"""

from __future__ import annotations

import logging
from typing import Callable

from pathlib import Path

from PySide6.QtCore import Qt
logger = logging.getLogger(__name__)

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.study.models import (
    WEBSITE_ALLOWLIST,
    WEBSITE_BLOCK_ALL,
    WEBSITE_OPEN,
    StudySession,
)
from app.i18n import tr
from app.ui.qt.app_picker import AppChips
from app.ui.qt.widgets import ComboBox, SegmentedControl, plain_field


class BookPicker:
    """The subject's book, as the editor shows it and changes it.

    One behaviour with the reader's first-run prompt: choosing here calls the
    same `service.set_study_file`, so the file is copied into the library and
    remembered for the subject - a book chosen while planning is exactly the
    book the sitting opens, page progress and all. Nothing here makes a book
    required: a sitting whose subject has none still starts.
    """

    def __init__(self, service) -> None:
        self._service = service

    def current(self, subject: str) -> tuple[str, str]:
        """(the stored path, the name to show); both empty when there is none."""
        db = getattr(self._service, "db", None)
        info = db.study_file_info(subject) if db is not None and subject else None
        if not info:
            return "", ""
        path = str(info.get("resolved_path") or "")
        label = str(info.get("label") or "") or (Path(path).name if path else "")
        return path, label

    def choose(self, subject: str, parent=None) -> str:
        """Ask for a PDF and remember it for the subject; "" when cancelled."""
        path, _ = QFileDialog.getOpenFileName(
            parent, tr("study.title"), str(Path.home()), "PDF (*.pdf)",
        )
        if not path:
            return ""
        return self._service.set_study_file(subject, path, "")

    def choose_copy(self, parent=None) -> str:
        """Ask for a PDF and put it in the library; "" when cancelled.

        The copy, not the subject's book: a plan's book belongs to the plan.
        Two subjects may share one plan's book, and picking a book for a plan
        must not silently become every sitting's book for that subject. The
        file is copied into the library all the same, so the plan keeps working
        if he moves or deletes the original.
        """
        path, _ = QFileDialog.getOpenFileName(
            parent, tr("study.title"), str(Path.home()), "PDF (*.pdf)",
        )
        if not path:
            return ""
        copy = self._service.study_library().import_pdf(path)
        return str(copy.path)

    def choose_for_schedule(self, schedule, parent=None):
        """The same schedule with its book chosen; None when he cancelled.

        Returns a new `StudySchedule` rather than saving it: the caller owns the
        save, so this stays a dialog helper and not a hidden write.
        """
        from dataclasses import replace

        chosen = self.choose_copy(parent=parent)
        if not chosen:
            return None
        return replace(schedule, pdf_path=chosen)


class SessionEditDialog(QDialog):
    """Time, length, name and allowed apps of one imported sitting."""

    def __init__(
        self,
        session: StudySession,
        on_save: Callable[[dict], list[str]],
        parent: QWidget | None = None,
        books: "BookPicker | None" = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("study.edit_title"))
        self._session = session
        self._on_save = on_save
        self.problems: list[str] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(10)
        form = QFormLayout()
        form.setSpacing(8)

        self.subject_label = QLabel()
        form.addRow(tr("study.edit_subject"), self.subject_label)

        # The book, chosen while he prepares the plan instead of at the first
        # sitting, when the prompt used to arrive. It belongs to the subject, so
        # one choice covers every sitting of that subject - the note under the
        # row says so rather than letting the row imply it is per sitting.
        self.books = books
        self.book_row: QWidget | None = None
        self.book_name: QLabel | None = None
        self.book_button: QPushButton | None = None
        self.book_note: QLabel | None = None
        self._book_label: QLabel | None = None
        if books is not None:
            self.book_row = QWidget()
            row = QHBoxLayout(self.book_row)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            self.book_name = QLabel()
            self.book_name.setObjectName("CardSub")
            self.book_name.setWordWrap(True)
            self.book_button = QPushButton()
            self.book_button.setObjectName("Ghost")
            self.book_button.clicked.connect(self._choose_book)
            row.addWidget(self.book_name, 1)
            row.addWidget(self.book_button)
            self._book_label = QLabel()
            form.addRow(self._book_label, self.book_row)
            self.book_note = QLabel()
            self.book_note.setObjectName("Hint")
            self.book_note.setWordWrap(True)
            form.addRow("", self.book_note)

        # A plain text field, not a clock widget: a QTimeEdit inside an Arabic
        # window draws its segments right to left, so 16:20 came out as 20:16.
        # The service validates the value and refuses nonsense with a reason.
        self.time = QLineEdit(session.start_time)
        self.time.setLayoutDirection(Qt.LeftToRight)
        self.time.setPlaceholderText("HH:MM")
        self.time.setMaximumWidth(96)
        self._time_label = QLabel()
        form.addRow(self._time_label, self.time)

        self.duration = plain_field(QSpinBox())
        self.duration.setRange(1, 24 * 60)
        self.duration.setValue(max(1, session.duration_seconds // 60))
        self._duration_label = QLabel()
        form.addRow(self._duration_label, self.duration)

        self.name = QLineEdit(session.name)
        self._name_label = QLabel()
        form.addRow(self._name_label, self.name)

        self.allowed = AppChips(session.allowed_apps)
        self._allowed_label = QLabel()
        form.addRow(self._allowed_label, self.allowed)

        # The websites this sitting allows. This list is only read under "Only
        # the allowed websites": an empty list then allows nothing, which is
        # not the same as "Open internet". The choice itself lives in the
        # combo box below.
        self.domains = QLineEdit(", ".join(session.allowed_domains))
        self._domains_label = QLabel()
        form.addRow(self._domains_label, self.domains)
        # What the sitting does about websites: three explicit choices, all
        # three visible at once. Block all is the default for a new sitting;
        # Open internet is only ever picked on purpose.
        self.website_policy = SegmentedControl((
            (tr("study.websites_block_all"), WEBSITE_BLOCK_ALL),
            (tr("study.websites_allowlist"), WEBSITE_ALLOWLIST),
            (tr("study.websites_open"), WEBSITE_OPEN),
        ))
        self.website_policy.setCurrentData(session.website_policy)
        self._policy_label = QLabel()
        form.addRow(self._policy_label, self.website_policy)
        self.domains_note = QLabel()
        self.domains_note.setObjectName("Hint")
        self.domains_note.setWordWrap(True)
        form.addRow("", self.domains_note)
        self.website_policy._group.buttonClicked.connect(
            lambda *_: self._policy_changed()
        )

        # Repeating the sitting. Off = this one date only (what an imported
        # plan is); on = a weekly rule, with the day chips below.
        self.repeat = ComboBox()
        self.repeat.addItem("", "once")
        self.repeat.addItem("", "weekly")
        self._repeat_label = QLabel()
        form.addRow(self._repeat_label, self.repeat)

        self.weekday_row = QWidget()
        weekday_layout = QHBoxLayout(self.weekday_row)
        weekday_layout.setContentsMargins(0, 0, 0, 0)
        weekday_layout.setSpacing(4)
        self.weekday_chips: list[QPushButton] = []
        own_day = session.day.isoweekday()
        for day in range(1, 8):
            chip = QPushButton()
            chip.setObjectName("DayChip")
            chip.setCheckable(True)
            chip.setChecked(day == own_day)
            self.weekday_chips.append(chip)
            weekday_layout.addWidget(chip)
        form.addRow("", self.weekday_row)
        self.repeat.currentIndexChanged.connect(self._repeat_changed)

        outer.addLayout(form)

        self.note = QLabel()
        self.note.setObjectName("Hint")
        self.note.setWordWrap(True)
        outer.addWidget(self.note)

        self.message = QLabel()
        self.message.setObjectName("Hint")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        # Named before the first polish: an object name set after a widget has
        # been styled does not re-apply the stylesheet, which is how the Save
        # button rendered as a plain grey one in the packaged build.
        self.buttons.button(QDialogButtonBox.Save).setObjectName("Primary")
        self.buttons.button(QDialogButtonBox.Cancel).setObjectName("Ghost")
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)

        self.retranslate()
        # A floor the platform's font metrics cannot move: three chips in one
        # row plus a long wrapped note need the room, and below this the note
        # collapses into a column of words and the chips crowd each other.
        # Windows' own hint for this dialog came back at 349px and rendered
        # there, against 592 here, so the natural size alone is not a promise.
        self.setMinimumWidth(max(520, self.minimumSizeHint().width()))

    # ------------------------------------------------------------------- book
    def _refresh_book(self) -> None:
        """Show the subject's book, and the button that sets or replaces it."""
        if self.books is None or self.book_name is None or self.book_button is None:
            return
        path, name = self.books.current(self._session.subject)
        self.book_name.setText(name or tr("study.edit_book_none"))
        self.book_button.setText(
            tr("study.edit_book_replace") if path else tr("study.edit_book_choose")
        )

    def _choose_book(self) -> None:
        if self.books is None:
            return
        try:
            chosen = self.books.choose(self._session.subject, self)
        except Exception as exc:  # noqa: BLE001 - LibraryError reads as a sentence
            self.message.setText(str(exc))
            return
        if not chosen:
            return
        self.message.setText(tr("study.edit_book_saved"))
        self._refresh_book()

    # ------------------------------------------------------------------ words
    def _policy_changed(self) -> None:
        """The list only matters under "Only allowed websites"."""
        self.domains.setEnabled(self.website_policy.currentData() == "allowlist")

    def _repeat_changed(self) -> None:
        self.weekday_row.setVisible(self.repeat.currentData() == "weekly")

    def weekdays(self) -> list[int]:
        return [index + 1 for index, chip in enumerate(self.weekday_chips)
                if chip.isChecked()]

    def retranslate(self) -> None:
        self.setWindowTitle(tr("study.edit_title"))
        self._domains_label.setText(tr("study.edit_domains"))
        self.domains.setPlaceholderText(tr("study.edit_domains_hint"))
        if self._book_label is not None:
            self._book_label.setText(tr("study.edit_book"))
        if self.book_note is not None:
            self.book_note.setText(tr("study.edit_book_note"))
        self._refresh_book()
        self._policy_label.setText(tr("study.edit_websites"))
        self.website_policy.set_labels([
            tr("study.websites_block_all"),
            tr("study.websites_allowlist"),
            tr("study.websites_open"),
        ])
        self.domains_note.setText(tr("study.edit_websites_note"))
        self._policy_changed()
        self._repeat_label.setText(tr("study.edit_repeat"))
        self.repeat.setItemText(0, tr("study.repeat_once"))
        self.repeat.setItemText(1, tr("study.repeat_weekly"))
        day_keys = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
        for index, chip in enumerate(self.weekday_chips):
            chip.setText(tr(f"day.{day_keys[index]}"))
        self._repeat_changed()
        self.subject_label.setText(self._session.subject)
        self._time_label.setText(tr("study.edit_time"))
        self._duration_label.setText(tr("study.edit_duration"))
        self._name_label.setText(tr("study.edit_name"))
        self._allowed_label.setText(tr("study.edit_allowed"))
        self.note.setText(tr("study.edit_note"))
        self.buttons.button(QDialogButtonBox.Save).setText(tr("study.edit_save"))
        self.buttons.button(QDialogButtonBox.Save).setText(tr("study.edit_save"))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr("study.cancel"))

    # ------------------------------------------------------------------- save
    def values(self) -> dict:
        apps = list(self.allowed.values())
        domains = [part.strip() for part in self.domains.text().split(",")]
        return {
            "start_time": self.time.text().strip(),
            "duration_minutes": int(self.duration.value()),
            "name": self.name.text().strip(),
            "allowed_apps": [app for app in apps if app],
            "allowed_domains": [host for host in domains if host],
            "website_policy": self.website_policy.currentData() or "block_all",
            "repeat": self.repeat.currentData() or "once",
            "weekdays": self.weekdays(),
        }

    def _save(self) -> None:
        try:
            problems = self._on_save(self.values())
        except Exception:  # a crash in the save must never look like "nothing happened"
            logger.exception("saving the sitting failed")
            self.problems = ["study.problem.save_failed"]
            self.message.setText(tr(self.problems[0]))
            return
        self.problems = list(problems or [])
        if self.problems:
            self.message.setText(tr(self.problems[0]))
            return
        self.accept()
