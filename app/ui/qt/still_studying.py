"""The question a long quiet stretch earns: are you still studying?

Shown inside a sitting when nothing has moved for ten minutes. Two answers,
and the safe one is the default: an unanswered question pauses the sitting,
which costs him nothing - the time stops and it resumes where it was - while
carrying on would quietly spend his study time on an empty chair.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QVBoxLayout,
                               QWidget)

from app.i18n import tr

__all__ = ["StillStudyingPrompt"]


class StillStudyingPrompt(QDialog):
    """Ask once. Unanswered means pause."""

    def __init__(self, *, quiet_minutes: int = 10, seconds_left: int = 60,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Dialog)
        self.setWindowTitle(tr("study.still_studying_title"))
        self.setMinimumWidth(420)
        self._seconds_left = max(1, int(seconds_left))
        self.accepted_by_user = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        heading = QLabel(tr("study.still_studying_title"))
        heading.setObjectName("CardTitle")
        layout.addWidget(heading)

        body = QLabel(tr("study.still_studying_body", minutes=int(quiet_minutes)))
        body.setObjectName("CardSub")
        body.setWordWrap(True)
        layout.addWidget(body)

        self.countdown = QLabel(tr("study.still_studying_auto", seconds=self._seconds_left))
        self.countdown.setObjectName("CardSub")
        layout.addWidget(self.countdown)

        buttons = QDialogButtonBox()
        self.still_button = buttons.addButton(
            tr("study.still_studying_yes"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.pause_button = buttons.addButton(
            tr("study.still_studying_pause"), QDialogButtonBox.ButtonRole.RejectRole)
        self.still_button.clicked.connect(self._answered_yes)
        self.pause_button.clicked.connect(self.reject)
        layout.addWidget(buttons)
        # The safe answer is the default: Enter must not keep a sitting running
        # for someone who walked away.
        self.pause_button.setDefault(True)
        self.still_button.setAutoDefault(False)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _answered_yes(self) -> None:
        self.accepted_by_user = True
        self.accept()

    def _tick(self) -> None:
        self._seconds_left -= 1
        if self._seconds_left <= 0:
            self._timer.stop()
            self.reject()
            return
        self.countdown.setText(
            tr("study.still_studying_auto", seconds=self._seconds_left))

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        super().closeEvent(event)
