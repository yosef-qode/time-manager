"""The Study sessions screen: dated sittings, today first.

Everything shown here is computed in `app.ui.viewmodel.sessions_view`, which
is Qt-free and unit-tested: this file only paints rows and forwards the two
actions that need the agent (import a plan, delete a sitting). Nothing on this
screen changes a session behind the user's back; the importer reads the whole
file before it writes, and the page reports what it did.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.i18n import tr
from app.ui import viewmodel
from app.ui.qt.widgets import Chip, EmptyState, Panel, label


class SessionRowWidget(QFrame):
    """One sitting: when, what, how long, and what it allows."""

    delete_requested = Signal(int)
    edit_requested = Signal(int)
    skip_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SessionRow")
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 6, 4, 6)
        row.setSpacing(10)

        self.time_label = label("", "CardTitle")
        self.time_label.setMinimumWidth(52)
        row.addWidget(self.time_label, 0, Qt.AlignTop)

        text = QVBoxLayout()
        text.setSpacing(2)
        self.name_label = label("", "CardTitle", wrap=True)
        self.detail_label = label("", "CardSub", wrap=True)
        self.focus_label = label("", "CardSub", wrap=True)
        self.focus_label.setToolTip(tr("study.focus_note"))
        text.addWidget(self.name_label)
        text.addWidget(self.detail_label)
        text.addWidget(self.focus_label)
        row.addLayout(text, 1)

        self.state_chip = Chip("", "ok")
        self.state_chip.setVisible(False)
        row.addWidget(self.state_chip, 0, Qt.AlignTop)

        # Says plainly that this sitting is no longer what the plan said.
        self.edited_chip = Chip(tr("study.edited_badge"), "muted")
        self.edited_chip.setVisible(False)
        self.edited_chip.setToolTip(tr("study.edited_hint"))
        row.addWidget(self.edited_chip, 0, Qt.AlignTop)

        # Says this sitting is later than its clock time because the one before
        # it ran over: the time shown is when it will really run.
        self.queue_chip = Chip(tr("study.shifted_badge"), "muted")
        self.queue_chip.setVisible(False)
        self.queue_chip.setToolTip(tr("study.shifted_hint", time=""))
        row.addWidget(self.queue_chip, 0, Qt.AlignTop)

        self.skip_button = QPushButton(tr("study.skip"))
        self.skip_button.setObjectName("Ghost")
        self.skip_button.setCursor(Qt.PointingHandCursor)
        self.skip_button.setToolTip(tr("study.skip_hint"))
        self.skip_button.setVisible(False)
        self.skip_button.clicked.connect(self._skip)
        row.addWidget(self.skip_button, 0, Qt.AlignTop)

        self.edit_button = QPushButton(tr("study.edit"))
        self.edit_button.setObjectName("Ghost")
        self.edit_button.setCursor(Qt.PointingHandCursor)
        self.edit_button.clicked.connect(self._edit)
        row.addWidget(self.edit_button, 0, Qt.AlignTop)

        self.delete_button = QPushButton(tr("study.delete"))
        self.delete_button.setObjectName("Ghost")
        self.delete_button.setCursor(Qt.PointingHandCursor)
        self.delete_button.clicked.connect(self._delete)
        row.addWidget(self.delete_button, 0, Qt.AlignTop)

        self._session_id: int | None = None
        self._paused = False
        self._waiting = False
        self._ready = False
        self._edited = False
        self._not_started = False
        self._scheduled_label = ""
        self._waiting_turn = False
        self._waiting_behind = False
        self._skipped = False

    def set_row(self, row: viewmodel.SessionRow) -> None:
        self._session_id = row.session_id
        self.time_label.setText(row.time_label)
        self.name_label.setText(row.subject)
        self.detail_label.setText(
            f"{row.name} · {row.duration_label} · {tr('study.allowed')}: {row.allowed_label}"
        )
        self.focus_label.setText(row.focus_label)
        self.focus_label.setVisible(bool(row.focus_label))
        self.focus_label.setToolTip(tr("study.focus_note"))
        self._paused = bool(row.paused)
        self._waiting = bool(row.waiting)
        self._ready = bool(row.ready)
        self._edited = bool(row.edited)
        self._not_started = bool(row.not_started)
        self.edited_chip.setVisible(self._edited)
        self.edited_chip.setToolTip(tr("study.edited_hint"))
        self._scheduled_label = row.scheduled_label
        self._waiting_turn = bool(row.waiting_turn)
        self._waiting_behind = bool(row.waiting_behind)
        # A sitting that is ready is not also "waiting its turn": one chip says
        # what the row is, and two contradicting chips say nothing.
        self.queue_chip.setVisible(bool(row.shifted)
                                   or (self._waiting_turn and not self._ready))
        self.queue_chip.setText(
            tr("study.skipped") if self._skipped
            else tr("study.waiting_turn") if self._waiting_turn
            else tr("study.shifted_badge"))
        self.queue_chip.setToolTip(self._waiting_tooltip(row.scheduled_label))
        self.state_chip.setVisible(row.active or self._not_started)
        if row.active or self._not_started:
            self.state_chip.setText(self._chip_text())
        self.state_chip.set_role("muted" if self._not_started else "ok")
        self.skip_button.setVisible(bool(row.can_skip))
        self._skipped = bool(row.skipped)
        if row.skipped:
            self.queue_chip.setText(tr("study.skipped"))
            self.queue_chip.setToolTip(tr("study.skip_hint"))
            self.queue_chip.setVisible(True)

    def retranslate(self) -> None:
        """The words this row owns, re-read after a language switch.

        Rows are reused between refreshes (a plan of ninety sittings must not
        rebuild a hundred widgets every tick), so the buttons created in
        __init__ kept the language they were built in while the detail line,
        rebuilt on refresh, switched. That is how an Arabic screen ended up
        with "Edit" and "Delete" on it.
        """
        self.edit_button.setText(tr("study.edit"))
        self.delete_button.setText(tr("study.delete"))
        self.skip_button.setText(tr("study.skip"))
        self.skip_button.setToolTip(tr("study.skip_hint"))
        self.edited_chip.setText(tr("study.edited_badge"))
        self.edited_chip.setToolTip(tr("study.edited_hint"))
        self.queue_chip.setText(
            tr("study.skipped") if self._skipped
            else tr("study.waiting_turn") if self._waiting_turn
            else tr("study.shifted_badge"))
        self.queue_chip.setToolTip(self._waiting_tooltip(self._scheduled_label))
        self.focus_label.setToolTip(tr("study.focus_note"))
        if self.state_chip.isVisible():
            self.state_chip.setText(self._chip_text())

    def _waiting_tooltip(self, scheduled_label: str) -> str:
        """Why this sitting is not running, in the words that fit the mode."""
        if self._waiting_behind:
            # No queue: it is behind the sitting that is itself waiting for him.
            return tr("study.waiting_behind_hint")
        if self._waiting_turn:
            return tr("study.waiting_turn_hint")
        return tr("study.shifted_hint", time=scheduled_label)

    def _chip_text(self) -> str:
        if self._not_started:
            return tr("study.not_started_short")
        if self._ready:
            return tr("study.ready_short")
        if self._waiting:
            return tr("study.waiting_short")
        if self._paused:
            return tr("study.paused_short")
        return tr("study.now")

    def _edit(self) -> None:
        if self._session_id is not None:
            self.edit_requested.emit(int(self._session_id))

    def _skip(self) -> None:
        if self._session_id is not None:
            self.skip_requested.emit(int(self._session_id))

    def _delete(self) -> None:
        if self._session_id is not None:
            self.delete_requested.emit(int(self._session_id))


class IntervalRing(QWidget):
    """The circle: the interval running now, how much of it is left, its name.

    One ring, drawn from the snapshot on every tick, so it fills and empties as
    time passes without the page rebuilding anything. When the session is
    waiting for him the ring stops drawing time and shows the word he presses
    instead: the sitting does not resume, and nothing is closed, until he does.
    """

    #: He pressed the ring: start the sitting, start the break, or continue.
    continue_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("IntervalRing")
        self.setMinimumSize(124, 140)
        self.setMaximumWidth(190)
        self._remaining = 0
        self._length = 0
        self._waiting = False
        self._name = ""
        self._action = ""
        self.setVisible(False)

    def set_state(self, *, remaining: int, length: int, waiting: bool,
                  name: str, action: str = "") -> None:
        self._remaining = max(0, int(remaining))
        self._length = max(0, int(length))
        self._waiting = bool(waiting)
        self._name = name
        self._action = action
        self.setCursor(Qt.PointingHandCursor if waiting else Qt.ArrowCursor)
        self.setToolTip(action if waiting else "")
        self.update()

    @property
    def remaining(self) -> int:
        return self._remaining

    @property
    def length(self) -> int:
        return self._length

    @property
    def name(self) -> str:
        return self._name

    def sizeHint(self):  # noqa: N802 - Qt's name
        from PySide6.QtCore import QSize

        return QSize(160, 160)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        palette = self.palette()
        text_colour = palette.color(QPalette.WindowText)
        accent = palette.color(QPalette.Highlight)
        if not self._waiting and self._length and self._remaining <= 60:
            accent = QColor(text_colour)  # the last minute: calm, not alarming

        name_height = 20 if self._name else 0
        side = max(40, min(self.width() - 16, self.height() - 8 - name_height))
        rect = QRectF((self.width() - side) / 2, 4.0, side, side)
        width = max(6.0, side / 14.0)

        track = QColor(text_colour)
        track.setAlpha(38)
        pen = QPen(track, width)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawEllipse(rect)

        if self._waiting:
            # Waiting: a full ring, because none of it is being spent.
            fraction = 1.0
        elif self._length:
            fraction = max(0.0, min(1.0, self._remaining / self._length))
        else:
            fraction = 0.0
        if fraction > 0:
            arc = QPen(accent, width)
            arc.setCapStyle(Qt.RoundCap)
            painter.setPen(arc)
            # From twelve o'clock, clockwise, emptying as the interval runs.
            painter.drawArc(rect, 90 * 16, -int(360 * 16 * fraction))

        middle = self._action if self._waiting else viewmodel.format_duration(self._remaining)
        font = QFont(self.font())
        font.setBold(True)
        font.setPointSizeF(max(11.0, side / 8.5))
        painter.setFont(font)
        painter.setPen(QPen(text_colour))
        painter.drawText(
            QRectF(rect.left(), rect.top(), rect.width(), rect.height()),
            Qt.AlignCenter, middle or "",
        )

        if self._name:
            name_font = QFont(self.font())
            name_font.setPointSizeF(max(8.5, side / 16.0))
            painter.setFont(name_font)
            painter.setPen(QPen(QColor(text_colour)))
            painter.drawText(
                QRectF(0, rect.bottom() + 2, self.width(), 18),
                Qt.AlignHCenter | Qt.AlignTop, self._name,
            )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt's name
        if self._waiting and event.button() == Qt.LeftButton:
            self.continue_requested.emit()
        super().mouseReleaseEvent(event)


class SessionsPage(QWidget):
    """The screen behind the sidebar's Study sessions item."""

    import_requested = Signal()
    plans_requested = Signal()
    delete_requested = Signal(int)
    edit_requested = Signal(int)
    skip_requested = Signal(int)
    continue_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 12)
        outer.setSpacing(12)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_label = label(tr("study.title"), "Title")
        self.subtitle = label(tr("study.subtitle"), "Subtitle", wrap=True)
        titles.addWidget(self.title_label)
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        self.count_label = label("", "CardSub")
        header.addWidget(self.count_label, 0, Qt.AlignTop)
        self.import_button = QPushButton(tr("study.import"))
        self.import_button.setObjectName("Primary")
        self.import_button.setCursor(Qt.PointingHandCursor)
        self.import_button.clicked.connect(self.import_requested.emit)
        header.addWidget(self.import_button, 0, Qt.AlignTop)
        # The plans behind the sittings: where a plan gets its book, and
        # where one is deleted. Next to Import because that is where a plan
        # comes from in the first place.
        self.plans_button = QPushButton(tr("plans.title"))
        self.plans_button.setObjectName("Ghost")
        self.plans_button.setCursor(Qt.PointingHandCursor)
        self.plans_button.clicked.connect(self.plans_requested.emit)
        header.addWidget(self.plans_button, 0, Qt.AlignTop)
        outer.addLayout(header)

        self.banner = QFrame()
        self.banner.setObjectName("StudyBanner")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        self.ring = IntervalRing()
        self.ring.continue_requested.connect(self.continue_requested.emit)
        banner_layout.addWidget(self.ring, 0, Qt.AlignTop)
        self.banner_label = label("", "CardTitle", wrap=True)
        banner_layout.addWidget(self.banner_label, 1)
        self.banner.setVisible(False)
        outer.addWidget(self.banner)

        # Shown only when this build cannot open the reader (for example a
        # packaged build missing QtPdf). It never blocks the rest of the page.
        self.reader_note = label("", "CardSub", wrap=True)
        self.reader_note.setObjectName("ReaderNote")
        self.reader_note.setVisible(False)
        outer.addWidget(self.reader_note)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        body = QWidget()
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(12)

        self.panels: dict[str, Panel] = {}
        self.rows: dict[str, list[SessionRowWidget]] = {}
        for key in ("catch_up", "today", "missed", "upcoming", "past"):
            panel = Panel(tr(f"study.group_{key}"))
            self.panels[key] = panel
            self.rows[key] = []
            self.body_layout.addWidget(panel)
        self.body_layout.addStretch(1)
        self.scroll.setWidget(body)
        outer.addWidget(self.scroll, 1)

        self.empty = EmptyState(tr("study.empty"), tr("study.import"))
        self.empty.action_clicked.connect(self.import_requested.emit)
        self.empty.setVisible(False)
        outer.addWidget(self.empty)

    # ------------------------------------------------------------------ paint
    def _paint_ring(self, snapshot) -> None:
        """Show the interval running now, or the wait, from the snapshot."""
        active = getattr(snapshot, "study_active", None)
        if not isinstance(active, dict):
            self.ring.setVisible(False)
            self._ring_kind = ""
            return
        if active.get("ready"):
            # Its time has come and nothing is running: the ring offers the
            # press and shows no time, because no time is passing.
            self.ring.set_state(remaining=0, length=0, waiting=True, name="",
                                action=tr("study.start"))
            self._ring_kind = "ready"
            self.ring.setVisible(True)
            return
        if active.get("waiting"):
            self.ring.set_state(remaining=0, length=0, waiting=True, name="",
                                action=tr("study.continue"))
            self._ring_kind = "wait"
            self.ring.setVisible(True)
            return
        interval = active.get("pomodoro")
        if isinstance(interval, dict):
            kind = str(interval.get("kind") or "WORK")
            remaining = int(interval.get("remaining_seconds") or 0)
            length = int(interval.get("length_seconds") or 0)
        else:
            # No Pomodoro: the sitting itself is the interval being spent.
            kind = "WORK"
            remaining = int(active.get("remaining_seconds") or 0)
            length = int(active.get("duration_seconds") or 0)
        self._ring_kind = kind
        self.ring.set_state(remaining=remaining, length=length, waiting=False,
                            name=self._ring_name(kind))
        self.ring.setVisible(True)

    @staticmethod
    def _ring_name(kind: str) -> str:
        return tr({
            "BREAK": "study.interval_break_name",
            "LONG_BREAK": "study.interval_long_break_name",
        }.get(kind, "study.interval_work_name"))

    def _rows_for(self, key: str, rows) -> None:
        panel = self.panels[key]
        existing = self.rows[key]
        # Reuse the widgets we already have; a plan of 92 sittings must not
        # rebuild a hundred widgets on every refresh tick.
        while len(existing) < len(rows):
            widget = SessionRowWidget()
            widget.delete_requested.connect(self.delete_requested.emit)
            widget.edit_requested.connect(self.edit_requested.emit)
            widget.skip_requested.connect(self.skip_requested.emit)
            panel.body.insertWidget(max(0, panel.body.count() - 1), widget)
            existing.append(widget)
        for widget, row in zip(existing, rows):
            widget.set_row(row)
            widget.setVisible(True)
        for widget in existing[len(rows):]:
            widget.setVisible(False)
        panel.setVisible(bool(rows))

    def refresh(self, snapshot, now=None) -> None:
        view = viewmodel.sessions_view(snapshot, now)
        self.count_label.setText(view.count_label)
        self._rows_for("catch_up", view.catch_up)
        self._rows_for("today", view.today)
        self._rows_for("missed", view.missed)
        self._rows_for("upcoming", view.upcoming)
        self._rows_for("past", view.past)
        self._paint_ring(snapshot)
        banner_text = view.banner or view.next_label
        self.banner.setVisible(bool(banner_text))
        self.banner_label.setText(banner_text)
        self.banner.setProperty("role", "ok" if view.banner else "info")
        self.empty.setVisible(view.empty)


    def set_reader_note(self, text: str) -> None:
        """Say why the reader cannot open, or clear the note with ""."""
        self.reader_note.setText(text)
        self.reader_note.setVisible(bool(text))

    def retranslate(self) -> None:
        self.title_label.setText(tr("study.title"))
        self.subtitle.setText(tr("study.subtitle"))
        self.import_button.setText(tr("study.import"))
        self.plans_button.setText(tr("plans.title"))
        for key, panel in self.panels.items():
            panel.title_label.setText(tr(f"study.group_{key}").upper())
        self.empty.set_texts(tr("study.empty"), tr("study.import"))
        for rows in self.rows.values():
            for widget in rows:
                widget.retranslate()
        kind = getattr(self, "_ring_kind", "")
        if kind == "wait":
            self.ring.set_state(remaining=0, length=0, waiting=True, name="",
                                action=tr("study.continue"))
        elif kind == "ready":
            self.ring.set_state(remaining=0, length=0, waiting=True, name="",
                                action=tr("study.start"))
        elif kind:
            self.ring.set_state(remaining=self.ring.remaining, length=self.ring.length,
                                waiting=False, name=self._ring_name(kind))
