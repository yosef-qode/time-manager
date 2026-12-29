"""The questions a sitting asks, in a window he can answer in.

Opened when a sitting ends, and from a sitting's row on the sessions page. It
asks the questions whose page range meets the sitting's own range, one answer
box each, and shows the model answer only after he has written something: the
point is to recall it himself first, and an answer printed above an empty box
takes that away.

Everything he writes is saved against the sitting that was running, so the
answers survive the plan being replaced and can be read back later. Nothing
here decides when to open; the window is told which sitting it belongs to.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.study.questions import page_range_from_text
from app.core.study.runner import session_key
from app.i18n import tr
from app.ui.qt.sizing import fit_and_centre

log = logging.getLogger(__name__)

__all__ = ["QuestionsWindow"]


class _AnswerRow(QWidget):
    """One question, its answer box, and the model answer behind a button."""

    def __init__(self, number: int, question, saved: str = "") -> None:
        super().__init__()
        self.question = question
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        asked = QLabel(f"{number}. {question.text}")
        asked.setWordWrap(True)
        outer.addWidget(asked)

        self.box = QPlainTextEdit()
        self.box.setPlaceholderText(tr("questions.answer_hint"))
        self.box.setPlainText(saved or "")
        self.box.setFixedHeight(84)
        outer.addWidget(self.box)

        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(6)
        self.reveal = QPushButton(tr("questions.show_model"))
        self.reveal.setObjectName("Ghost")
        self.reveal.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reveal.clicked.connect(self.show_model)
        # Nothing to reveal, and nothing to answer first: a question whose
        # model answer the file never carried says so instead of opening an
        # empty panel.
        self.reveal.setVisible(bool(question.answer))
        self.reveal.setEnabled(bool((saved or "").strip()))
        line.addWidget(self.reveal)
        line.addStretch(1)
        outer.addLayout(line)

        self.model = QLabel(question.answer)
        self.model.setWordWrap(True)
        self.model.setObjectName("CardSub")
        self.model.setVisible(False)
        outer.addWidget(self.model)

        self.box.textChanged.connect(self._typed)
        if (saved or "").strip():
            self.show_model()

    def _typed(self) -> None:
        self.reveal.setEnabled(bool(self.box.toPlainText().strip()))

    def show_model(self) -> None:
        if self.question.answer:
            self.model.setVisible(True)

    def answer(self) -> str:
        return self.box.toPlainText().strip()


class QuestionsWindow(QDialog):
    """The sitting's questions, answered in place and saved against it."""

    def __init__(self, service, session, parent=None) -> None:
        super().__init__(parent)
        self._service = service
        self.session = session
        self._key = session_key(session)
        self._rows: list[_AnswerRow] = []

        self.setWindowTitle(tr("questions.title"))
        self.resize(760, 720)
        fit_and_centre(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        span = page_range_from_text(getattr(session, "name", "") or "")
        heading = QLabel(getattr(session, "subject", "") or "")
        heading.setObjectName("CardTitle")
        root.addWidget(heading)
        detail = QLabel(getattr(session, "name", "") or "")
        detail.setObjectName("CardSub")
        root.addWidget(detail)
        if span is None:
            note = QLabel(tr("questions.no_pages"))
            note.setObjectName("Hint")
            note.setWordWrap(True)
            root.addWidget(note)

        questions = []
        matched = 0
        try:
            questions, matched = service.study_question_plan(session)
        except Exception:  # noqa: BLE001 - a missing bank must not block the window
            log.warning("Could not read the questions for this sitting.", exc_info=True)
        if matched > len(questions):
            # Say it plainly: a short set out of a bigger bank, not the whole
            # subject and not a missing chunk of it.
            subset = QLabel(tr("questions.subset", shown=len(questions), total=matched))
            subset.setObjectName("Hint")
            root.addWidget(subset)

        body = QScrollArea()
        body.setWidgetResizable(True)
        holder = QWidget()
        stack = QVBoxLayout(holder)
        stack.setContentsMargins(0, 0, 6, 0)
        stack.setSpacing(14)
        saved = {}
        try:
            saved = service.db.study_answers(self._key) if service.db is not None else {}
        except Exception:  # noqa: BLE001
            log.debug("Could not read the saved answers.", exc_info=True)

        for number, question in enumerate(questions, start=1):
            row = _AnswerRow(number, question, saved.get(question.id, ""))
            self._rows.append(row)
            stack.addWidget(row)
            rule = QFrame()
            rule.setObjectName("Separator")
            rule.setFixedHeight(1)
            stack.addWidget(rule)
        if not questions:
            empty = QLabel(tr("questions.empty"))
            empty.setObjectName("Hint")
            empty.setWordWrap(True)
            stack.addWidget(empty)
        stack.addStretch(1)
        body.setWidget(holder)
        root.addWidget(body, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.saved_label = QLabel("")
        self.saved_label.setObjectName("CardSub")
        footer.addWidget(self.saved_label, 1)
        self.save_button = QPushButton(tr("questions.save"))
        self.save_button.setObjectName("Primary")
        self.save_button.clicked.connect(self.save)
        self.save_button.setEnabled(bool(questions))
        footer.addWidget(self.save_button)
        close = QPushButton(tr("questions.done"))
        close.setObjectName("Ghost")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)

    # ------------------------------------------------------------------ data
    def save(self) -> int:
        """Write every non-empty answer against this sitting; returns the count."""
        written = 0
        if self._service.db is None:
            return 0
        for row in self._rows:
            answer = row.answer()
            if not answer or row.question.id is None:
                continue
            try:
                self._service.db.save_study_answer(
                    int(row.question.id),
                    self._key,
                    answer,
                    date=str(getattr(self.session, "date", "") or ""),
                    start=str(getattr(self.session, "start_time", "") or ""),
                    subject=str(getattr(self.session, "subject", "") or ""),
                    name=str(getattr(self.session, "name", "") or ""),
                )
                written += 1
            except Exception:  # noqa: BLE001 - one bad row must not lose the rest
                log.warning("Could not save one answer.", exc_info=True)
        self.saved_label.setText(
            tr("questions.saved", count=written) if written else tr("questions.nothing")
        )
        return written

    def accept(self) -> None:  # noqa: N802 - Qt API
        # Closing saves: the answers are the reason the window exists, and a
        # second button to keep them would only be one more thing to forget.
        self.save()
        super().accept()
