"""The prompt that waits for his press, and will not be missed.

He said the Start / Continue control has to be big, in a window with no
controls, above everything, because its job is to stop him losing time - not to
let him leave it on a screen he is not looking at. So this is a small window of
its own: undecorated, always on top, one large button, and nothing else.

What it is not: full screen (he asked for a window above everything, not a
cover over his work), closable (there is no close box, and clicking outside does
not dismiss it), focus-stealing (it is shown without activation and refuses
focus, so it never interrupts typing), and never more than one (the window
shows whichever sitting is waiting now).

It leaves by itself the moment nothing is waiting any more: he pressed it, the
sitting was skipped, or its day ended and it became passed. The main window
owns that decision and calls `clear()`.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QPushButton, QVBoxLayout, QWidget

from app.i18n import tr
from app.ui.qt.sizing import fit_and_centre
from app.ui.qt.widgets import label


class WaitingPrompt(QWidget):
    """One large Start / Continue button, above everything, until it is pressed."""

    pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        # Parented to the main window on purpose: an unparented top-level
        # window outlives the window that created it, and a connection to a
        # slot on a destroyed window is how a suite ends in a native crash.
        super().__init__(
            parent,
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setObjectName("WaitingPrompt")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("Card")
        self.card.setFixedWidth(520)
        card = QVBoxLayout(self.card)
        card.setContentsMargins(28, 24, 28, 24)
        card.setSpacing(14)

        self.title = label("", "CardTitle")
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignCenter)
        self.subject = label("", "CardSub")
        self.subject.setWordWrap(True)
        self.subject.setAlignment(Qt.AlignCenter)

        self.button = QPushButton("")
        self.button.setObjectName("Primary")
        self.button.setMinimumHeight(96)
        font = self.button.font()
        font.setPointSize(max(font.pointSize() + 10, 20))
        font.setBold(True)
        self.button.setFont(font)
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.clicked.connect(self.pressed.emit)

        self.hint = label("", "Hint")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignCenter)

        card.addWidget(self.title)
        card.addWidget(self.subject)
        card.addWidget(self.button)
        card.addWidget(self.hint)
        outer.addWidget(self.card)

        self.retranslate()

    # ------------------------------------------------------------------ text
    def retranslate(self) -> None:
        self.title.setText(tr("study.waiting_prompt_title"))
        self.hint.setText(tr("study.waiting_prompt_hint"))
        if self._continuing:
            self.button.setText(tr("study.waiting_prompt_continue"))
        else:
            self.button.setText(tr("study.waiting_prompt_start"))

    _continuing = False

    def show_for(self, payload: dict) -> None:
        """Show the sitting that is waiting now, or update the one on screen."""
        name = str(payload.get("name") or payload.get("subject") or "")
        self.subject.setText(name)
        continuing = bool(payload.get("waiting")) and not payload.get("ready")
        if continuing != self._continuing:
            self._continuing = continuing
            self.retranslate()
        if not self.isVisible():
            self.adjustSize()
            fit_and_centre(self)
            # show() is enough: the window is already WindowStaysOnTopHint, and
            # an explicit raise_() on the offscreen platform logs a line per
            # call, which floods a captured test run.
            self.show()

    def clear(self) -> None:
        """Nothing is waiting any more: leave no orphan on his desktop."""
        if self.isVisible():
            self.hide()
