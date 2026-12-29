"""The day screen: where the day went, in apps, games and sites.

One screen answers one question - "what did I do today" - so it is a day at a
time, with the three kinds kept apart because they are not the same kind of
time: a game is not a document, and a website is not either. Each kind gets a
short list of totals, and under them a single 24-hour line shows when the day
happened and where the gaps are.

The gaps are the point as much as the totals: an empty stretch is time he was
not at the machine, and filling it with "Desktop" would be a lie the rest of
the screen inherits.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QSizePolicy,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.tracking.daylog import KIND_APP, KIND_GAME, KIND_SITE, summarise
from app.i18n import tr
from app.ui.qt import theme as theme_module
from app.ui.viewmodel import format_duration

log = logging.getLogger(__name__)

__all__ = ["DayPage"]

#: The order the three kinds are shown in: what he made, what he played, and
#: where he read.
_KINDS = (KIND_APP, KIND_GAME, KIND_SITE)
_KIND_KEYS = {
    KIND_APP: "day.apps",
    KIND_GAME: "day.games",
    KIND_SITE: "day.sites",
}


class _Timeline(QWidget):
    """The day as one line: a bar per stretch, coloured by kind."""

    def __init__(self, segments=(), parent=None) -> None:
        super().__init__(parent)
        self._segments = list(segments)
        self.setMinimumHeight(64)

    def set_segments(self, segments) -> None:
        self._segments = list(segments)
        self.update()

    def _colour(self, kind: str) -> QColor:
        tokens = theme_module.active()
        pick = {KIND_APP: tokens.accent, KIND_GAME: tokens.danger,
                KIND_SITE: tokens.info}.get(kind, tokens.text_dim)
        colour = QColor(pick)
        colour.setAlpha(210)
        return colour

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tokens = theme_module.active()
        width = max(1, self.width())
        height = max(1, self.height())
        bar_height = 18.0
        top = 6.0
        # The empty line first: it is the day, and the stretches sit on it.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens.surface_alt))
        painter.drawRoundedRect(QRectF(0, top, width, bar_height), 5, 5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(tokens.line), 1))
        for hour in range(0, 25, 3):
            x = width * hour / 24.0
            painter.drawLine(int(x), int(top + bar_height),
                             int(x), int(top + bar_height + 4))
        label_pen = QPen(QColor(tokens.text_dim))
        painter.setPen(label_pen)
        font = painter.font()
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1))
        painter.setFont(font)
        for hour in range(0, 24, 3):
            x = width * hour / 24.0
            painter.drawText(QRectF(x - 14, top + bar_height + 5, 28, 14),
                             Qt.AlignmentFlag.AlignCenter, f"{hour:02d}")
        painter.setPen(Qt.PenStyle.NoPen)
        for left, right, kind in self._segments:
            x = width * left
            w = max(1.5, width * (right - left))
            painter.setBrush(self._colour(kind))
            painter.drawRoundedRect(QRectF(x, top, w, bar_height), 2.5, 2.5)
        painter.end()


class _KindCard(QFrame):
    """One kind's totals: the name, the time, and a bar to compare them."""

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._title = title
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(6)
        self.heading = QLabel(title)
        self.heading.setObjectName("CardTitle")
        outer.addWidget(self.heading)
        self.total = QLabel("")
        self.total.setObjectName("CardSub")
        outer.addWidget(self.total)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        outer.addLayout(self.rows)
        outer.addStretch(1)

    def set_rows(self, title: str, total_seconds: int, items: list[tuple[str, int]]) -> None:
        self.heading.setText(title)
        self.total.setText(format_duration(total_seconds) if total_seconds else "")
        while self.rows.count():
            item = self.rows.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if not items:
            empty = QLabel(tr("day.kind_empty"))
            empty.setObjectName("Hint")
            self.rows.addWidget(empty)
            return
        longest = max(seconds for _, seconds in items) or 1
        for name, seconds in items[:6]:
            line = QWidget()
            row = QVBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            words = QHBoxLayout()
            words.setContentsMargins(0, 0, 0, 0)
            label = QLabel(name)
            label.setWordWrap(True)
            value = QLabel(format_duration(seconds))
            value.setObjectName("CardSub")
            # The duration never wraps and never shrinks: a card that answers
            # "how long" must not elide the answer to "50 د".
            value.setWordWrap(False)
            value.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            # Exactly as wide as the words it holds: a squeezed label clips
            # the hours off "1س 50د" and leaves a duration that reads "50د".
            value.setFixedWidth(value.fontMetrics().horizontalAdvance(value.text()) + 10)
            words.addWidget(label, 1)
            words.addWidget(value, 0)
            row.addLayout(words)
            track = QWidget()
            track.setFixedHeight(7)
            track_line = QHBoxLayout(track)
            track_line.setContentsMargins(0, 3, 0, 0)
            track_line.setSpacing(0)
            bar = QFrame()
            bar.setFixedHeight(4)
            share = max(0.04, seconds / longest)
            tokens = theme_module.active()
            bar.setStyleSheet(
                f"background: {tokens.accent}; border: 0; border-radius: 2px;"
            )
            bar.setMinimumWidth(3)
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
                track_line.addWidget(bar, int(round(share * 100)))
                track_line.addStretch(int(round((1 - share) * 100)))
            else:
                track_line.addStretch(int(round((1 - share) * 100)))
                track_line.addWidget(bar, int(round(share * 100)))
            row.addWidget(track)
            self.rows.addWidget(line)


class DayPage(QWidget):
    """One day, one screen: the three totals and the day's own timeline."""

    def __init__(self, service, parent=None) -> None:
        super().__init__(parent)
        self._service = service
        self._day = date.today()

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title = QLabel(tr("day.title"))
        self.title.setObjectName("CardTitle")
        header.addWidget(self.title)
        self.when = QLabel("")
        self.when.setObjectName("CardSub")
        header.addWidget(self.when)
        header.addStretch(1)
        self.prev_button = QPushButton("‹")
        self.prev_button.setObjectName("Ghost")
        self.prev_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_button.clicked.connect(lambda: self._shift(-1))
        self.next_button = QPushButton("›")
        self.next_button.setObjectName("Ghost")
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.clicked.connect(lambda: self._shift(1))
        self.clear_button = QPushButton(tr("day.clear"))
        self.clear_button.setObjectName("Ghost")
        self.clear_button.clicked.connect(self._clear)
        header.addWidget(self.clear_button)
        header.addWidget(self.prev_button)
        header.addWidget(self.next_button)
        root.addLayout(header)

        self.subtitle = QLabel(tr("day.subtitle"))
        self.subtitle.setObjectName("CardSub")
        self.subtitle.setWordWrap(True)
        root.addWidget(self.subtitle)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.cards = {}
        for kind in _KINDS:
            card = _KindCard(tr(_KIND_KEYS[kind]))
            self.cards[kind] = card
            cards.addWidget(card, 1)
        root.addLayout(cards)

        self.timeline_title = QLabel(tr("day.timeline"))
        self.timeline_title.setObjectName("SectionTitle")
        root.addWidget(self.timeline_title)
        self.timeline = _Timeline()
        root.addWidget(self.timeline)
        self.gap_note = QLabel(tr("day.gap_note"))
        self.gap_note.setObjectName("Hint")
        self.gap_note.setWordWrap(True)
        root.addWidget(self.gap_note)

        self.empty = QLabel(tr("day.empty"))
        self.empty.setObjectName("Hint")
        root.addWidget(self.empty)
        root.addStretch(1)
        self.refresh()

    # ------------------------------------------------------------------ data
    def _shift(self, days: int) -> None:
        self._day = self._day + timedelta(days=days)
        if self._day > date.today():
            self._day = date.today()
        self.refresh()

    def _rows(self) -> list[dict]:
        db = getattr(self._service, "db", None)
        if db is None:
            return []
        try:
            return db.activity_for_day(self._day.isoformat())
        except Exception:  # noqa: BLE001 - a screen must still open
            log.warning("Could not read the day log.", exc_info=True)
            return []

    def refresh(self) -> None:
        rows = self._rows()
        summary = summarise(rows)
        today = date.today()
        if self._day == today:
            self.when.setText(tr("day.today"))
        else:
            self.when.setText(self._day.strftime("%Y-%m-%d"))
        self.next_button.setEnabled(self._day < today)
        self.empty.setVisible(not rows)
        self.timeline.set_segments(summary.segments)
        for kind, card in self.cards.items():
            items = summary.totals.get(kind, [])
            total = sum(seconds for _, seconds in items)
            card.set_rows(tr(_KIND_KEYS[kind]), total, items)

    # ----------------------------------------------------------------- clear
    def _clear(self) -> None:
        db = getattr(self._service, "db", None)
        if db is None:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("day.clear"))
        box.setText(tr("day.clear_ask"))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.button(QMessageBox.StandardButton.Yes).setText(tr("day.clear_yes"))
        box.button(QMessageBox.StandardButton.Cancel).setText(tr("dlg.cancel"))
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        try:
            db.clear_activity()
        except Exception:  # noqa: BLE001
            log.warning("Could not clear the day log.", exc_info=True)
            return
        self.refresh()
