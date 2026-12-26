"""The block surface: a plain cover over the app a session does not allow.

Preventing is enough, so nothing is killed. When a disallowed app is in the
foreground during work time, this window covers the screen with one calm card:
what the session is, how much of it is left, and that the app is untouched.
Focus is put back on the reader (or the main window), so alt-tabbing to the
blocked app bounces back instead of staying there.

It never covers Time Manager: the surface only exists while the *offending*
app is in the foreground, and the moment focus lands on our own window the
next tick clears it. It goes away by itself when the interval ends, when the
session pauses, waits, or finishes.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QFrame, QPushButton, QVBoxLayout, QWidget

from app.i18n import tr
from app.ui import viewmodel
from app.ui.qt.widgets import label


class BlockSurface(QWidget):
    """Full-screen, frameless, always on top, and impossible to ignore."""

    return_requested = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setObjectName("BlockSurface")
        self._subject = ""
        self._session_left = 0
        self._interval_left: int | None = None
        self._app = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(80, 80, 80, 80)
        outer.addStretch(1)

        # The app's own card look: same surface, hairline border, same radius,
        # so the block reads as part of Time Manager and not as a system dialog.
        self.card = QFrame()
        self.card.setObjectName("Card")
        # A fixed width, not a maximum: a wrapping QLabel only reports the
        # height it needs once its width is known, and a card that shrinks
        # after layout gives every wrapped line a one-line height and prints
        # the next one straight through it.
        self.card.setFixedWidth(560)
        card = QVBoxLayout(self.card)
        card.setContentsMargins(32, 26, 32, 26)
        card.setSpacing(12)

        self.title = label(tr("study.block_title"), "Title", wrap=True)
        self.title.setAlignment(Qt.AlignCenter)
        card.addWidget(self.title)

        # The subject gets its own line: a mixed Arabic/Latin line reorders
        # itself under the bidi algorithm and reads wrongly in either language.
        self.subject_label = label("", "CardTitle", wrap=True)
        self.subject_label.setAlignment(Qt.AlignCenter)
        card.addWidget(self.subject_label)

        self.line = label("", "CardSub", wrap=True)
        self.line.setAlignment(Qt.AlignCenter)
        card.addWidget(self.line)

        self.interval = label("", "CardSub", wrap=True)
        self.interval.setAlignment(Qt.AlignCenter)
        card.addWidget(self.interval)

        self.reason = label("", "CardSub", wrap=True)
        self.reason.setAlignment(Qt.AlignCenter)
        card.addWidget(self.reason)

        self.button = QPushButton(tr("study.block_return"))
        self.button.setObjectName("Primary")
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.clicked.connect(self.return_requested.emit)
        card.addWidget(self.button, 0, Qt.AlignHCenter)

        self.release = label(tr("study.block_release"), "Hint", wrap=True)
        self.release.setAlignment(Qt.AlignCenter)
        card.addWidget(self.release)

        outer.addWidget(self.card, 0, Qt.AlignHCenter)
        outer.addStretch(1)
        self.setVisible(False)

    # ------------------------------------------------------------------ state
    def show_target(self, target: dict) -> None:
        """Cover the screen with the session's own words."""
        self._subject = str(target.get("subject") or "")
        self._session_left = int(target.get("remaining_seconds") or 0)
        interval = target.get("interval_remaining_seconds")
        self._interval_left = None if interval is None else int(interval)
        self._app = str(target.get("exe") or "")
        self._relabel()
        self._fit()
        screen = QApplication.screenAt(QApplication.instance().primaryScreen().geometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            # The usable area, not the whole screen: a cover that reaches under
            # the taskbar hides the clock and the tray with it.
            self.setGeometry(screen.availableGeometry())
        self.raise_()
        self.show()

    def _fit(self) -> None:
        """Give every wrapped label the height its own text needs.

        Long subjects and long exe names are normal, so nothing here is
        allowed to assume one line: each label is laid out at the card's
        content width and told the height that produces.
        """
        width = max(200, self.card.width() - 64)
        for widget in (self.title, self.subject_label, self.line, self.interval,
                       self.reason, self.release):
            widget.setFixedWidth(width)
            widget.setMinimumHeight(max(widget.sizeHint().height(),
                                        widget.heightForWidth(width)))
        self.card.adjustSize()
        layout = self.layout()
        if layout is not None:
            layout.activate()

    def _relabel(self) -> None:
        self.title.setText(tr("study.block_title"))
        self.subject_label.setText(self._subject)
        self.line.setText(tr("study.block_left_session",
                             duration=viewmodel.format_duration(self._session_left)))
        if self._interval_left is None:
            self.interval.setVisible(False)
        else:
            self.interval.setVisible(True)
            self.interval.setText(tr(
                "study.block_interval",
                duration=viewmodel.format_duration(self._interval_left),
            ))
        self.reason.setText(tr("study.block_reason", app=self._app))
        self.button.setText(tr("study.block_return"))
        self.release.setText(tr("study.block_release"))

    def retranslate(self) -> None:
        self._relabel()
        self._fit()

    # ------------------------------------------------------------------ paint
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        palette = self.palette()
        backdrop = QColor(palette.color(QPalette.Window))
        backdrop.setAlpha(238)
        painter.fillRect(self.rect(), backdrop)
        super().paintEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        # Escape is not a way out of a study session's block; only the interval
        # ending (or the button, which goes back to studying) ends it.
        if event.key() == Qt.Key_Escape:
            self.return_requested.emit()
            return
        super().keyPressEvent(event)
