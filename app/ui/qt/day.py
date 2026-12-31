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

from app.core.tracking.categories import CATEGORIES, CATEGORY_KEYS, classify
from app.core.tracking.daylog import KIND_APP, KIND_GAME, KIND_SITE, summarise
from app.core.tracking.history import (
    DayTotal, KINDS, summarise_week, summarise_year, week_start,
)
from app.i18n import tr
from app.ui.qt import theme as theme_module
from app.ui.qt.widgets import EmptyState, Glyph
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

    def __init__(self, title: str, kind: str = KIND_APP, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._title = title
        self._kind = kind
        #: `provider(name, kind) -> QPixmap | None`, set by the window.
        self._icon_for = None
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

    def set_icon_provider(self, provider) -> None:
        self._icon_for = provider

    def retranslate(self, title: str) -> None:
        self._title = title
        self.heading.setText(title)

    def set_rows(self, title: str, total_seconds: int, items: list[tuple[str, int]],
                 *, classify=None, on_change=None) -> None:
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
            words.setSpacing(6)
            # The app's own icon, the same one the rules show; the initial
            # stays when the executable cannot be found on this machine.
            glyph = Glyph(name, size=18)
            found = None
            if callable(self._icon_for):
                try:
                    found = self._icon_for(name, self._kind)
                except Exception:  # noqa: BLE001 - an icon is never worth a screen
                    log.debug("No icon for %s.", name, exc_info=True)
                    found = None
            if found is not None:
                glyph.set_pixmap(found)
            words.addWidget(glyph, 0)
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
            if callable(classify):
                category = classify(name)
                chip = QPushButton(tr(CATEGORY_KEYS.get(category, "cat.other")))
                chip.setObjectName("Ghost")
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setToolTip(tr("cat.change"))
                chip.setFlat(True)
                if callable(on_change):
                    chip.clicked.connect(
                        lambda _checked=False, n=name: on_change(n, self._kind)
                    )
                words.addWidget(chip, 0)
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


class _TotalRow(QWidget):
    """One line of a longer view: a name, a bar, and how long it was."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(3)
        words = QHBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(8)
        self.name = QLabel("")
        self.name.setObjectName("CardSub")
        self.value = QLabel("")
        self.value.setObjectName("CardSub")
        self.value.setWordWrap(False)
        self.value.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        words.addWidget(self.name, 1)
        words.addWidget(self.value, 0)
        outer.addLayout(words)
        self.track = QFrame()
        self.track.setFixedHeight(5)
        self.track.setStyleSheet("border-radius: 2px;")
        outer.addWidget(self.track)

    def set_row(self, name: str, seconds: int, share: float) -> None:
        from app.ui.qt import theme as theme_module

        tokens = theme_module.active()
        self.name.setText(name)
        self.value.setText(format_duration(seconds) if seconds else "")
        self.value.setFixedWidth(
            max(28, self.value.fontMetrics().horizontalAdvance(self.value.text()) + 10)
        )
        width = max(0.02, min(1.0, share))
        self.track.setStyleSheet(
            "border-radius: 2px; background: qlineargradient("
            f"x1:0, y1:0, x2:1, y2:0, stop:0 {tokens.accent}, "
            f"stop:{width:.3f} {tokens.accent}, "
            f"stop:{width:.3f} {tokens.surface_alt}, stop:1 {tokens.surface_alt});"
        )


class _DayColumn(QFrame):
    """One day of a week: its name, its total, and its three kinds."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(4)
        self.heading = QLabel("")
        self.heading.setObjectName("CardSub")
        outer.addWidget(self.heading)
        self.total = QLabel("")
        self.total.setObjectName("CardTitle")
        outer.addWidget(self.total)
        outer.addStretch(1)
        #: Width of a compact column, or 0 when the column fills its share.
        self._compact = 0
        self.bars: dict[str, QFrame] = {}
        for kind in KINDS:
            bar = QFrame()
            bar.setFixedHeight(5)
            bar.setStyleSheet("border-radius: 2px;")
            self.bars[kind] = bar
            outer.addWidget(bar)

    def set_compact(self, width: int) -> None:
        """Make the column as wide as its own content, and no wider."""
        self._compact = width
        self.setFixedWidth(width)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

    def set_day(self, heading: str, day: DayTotal, longest: int, *,
                today: bool = False) -> None:
        from app.ui.qt import theme as theme_module

        tokens = theme_module.active()
        colours = {KIND_APP: tokens.accent, KIND_GAME: tokens.danger,
                   KIND_SITE: tokens.info}
        self.heading.setText(heading)
        self.total.setText(format_duration(day.total_seconds) if day.total_seconds else "")
        # Today is the one column the band is about, so its name is set in the
        # reading colour and its total a size above the other six. The object
        # names carry the difference; the theme holds the sizes.
        self.heading.setObjectName("DayTodayName" if today else "CardSub")
        self.total.setObjectName("DayToday" if today else "CardTitle")
        for label in (self.heading, self.total):
            label.style().unpolish(label)
            label.style().polish(label)
        if self._compact:
            # A compact column is only as wide as its own words need, and
            # today's total is set a size above the other six, so its column
            # grows to hold it instead of clipping the hours off the number.
            width = self._compact
            if today and self.total.text():
                margins = self.layout().contentsMargins()
                width = max(width, self.total.fontMetrics().horizontalAdvance(
                    self.total.text()) + margins.left() + margins.right() + 8)
            self.setFixedWidth(width)
        # A bar grows away from the edge the language reads from: from the
        # right in Arabic, from the left in English.
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x1, x2 = ("1", "0") if rtl else ("0", "1")
        for kind, bar in self.bars.items():
            seconds = day.totals.get(kind, 0)
            share = (seconds / longest) if longest else 0.0
            colour = colours.get(kind, tokens.text_dim)
            bar.setStyleSheet(
                "border-radius: 2px; background: "
                + (f"qlineargradient(x1:{x1}, y1:0, x2:{x2}, y2:0, stop:0 {colour}, "
                   f"stop:{max(0.02, share):.3f} {colour}, "
                   f"stop:{max(0.02, share):.3f} {tokens.surface_alt}, "
                   f"stop:1 {tokens.surface_alt})" if seconds else tokens.surface_alt)
                + ";"
            )


class DayPage(QWidget):
    """One day, one week or one year: the same question at three widths."""

    #: The three ranges, in the order the switch shows them.
    RANGES = ("day", "week", "year")

    def __init__(self, service, parent=None) -> None:
        super().__init__(parent)
        self._service = service
        self._day = date.today()
        self._range = "day"

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title = QLabel(tr("day.title"))
        self.title.setObjectName("CardTitle")
        header.addWidget(self.title)

        # The range switch: one screen, three widths, so there is one place to
        # look for "what did I do".
        self.range_buttons: dict[str, QPushButton] = {}
        for name in self.RANGES:
            button = QPushButton(tr(f"day.range_{name}"))
            button.setObjectName("Ghost")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, key=name: self.set_range(key))
            self.range_buttons[name] = button
            header.addWidget(button)
        self.range_buttons["day"].setChecked(True)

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

        # The one number the screen is about, big enough to be the first thing
        # read: three cards of equal weight gave the day no focal point.
        headline = QHBoxLayout()
        headline.setSpacing(10)
        self.headline = QLabel("\u2014")
        self.headline.setObjectName("TileValue")
        self.headline_caption = QLabel(tr("day.total_caption"))
        self.headline_caption.setObjectName("CardSub")
        headline.addWidget(self.headline)
        headline.addWidget(self.headline_caption, 0, Qt.AlignmentFlag.AlignBottom)
        headline.addStretch(1)
        root.addLayout(headline)

        # ------------------------------------------------------------ the day
        self.day_box = QWidget()
        day_layout = QVBoxLayout(self.day_box)
        day_layout.setContentsMargins(0, 0, 0, 0)
        day_layout.setSpacing(10)

        self.cards_widget = QWidget()
        cards = QHBoxLayout(self.cards_widget)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(10)
        self.cards = {}
        for kind in _KINDS:
            card = _KindCard(tr(_KIND_KEYS[kind]), kind)
            self.cards[kind] = card
            cards.addWidget(card, 1)
        day_layout.addWidget(self.cards_widget)

        self.timeline_title = QLabel(tr("day.timeline"))
        self.timeline_title.setObjectName("SectionTitle")
        day_layout.addWidget(self.timeline_title)
        self.timeline = _Timeline()
        self.timeline.setSizePolicy(QSizePolicy.Policy.Preferred,
                                    QSizePolicy.Policy.Expanding)
        self.timeline.setMaximumHeight(110)
        day_layout.addWidget(self.timeline)
        self.gap_note = QLabel(tr("day.gap_note"))
        self.gap_note.setObjectName("Hint")
        self.gap_note.setWordWrap(True)
        day_layout.addWidget(self.gap_note)

        self.empty = QLabel(tr("day.empty"))
        self.empty.setObjectName("Hint")
        day_layout.addWidget(self.empty)

        # The week he is inside, as seven small columns. It is the same data
        # the week view shows, kept here so a tall window has something true in
        # it instead of an empty half-page under the day.
        # (The empty panel above sits before the strip: an empty day reads as
        # one sentence and then the week it belongs to.)
        self.empty_panel = EmptyState(tr("day.empty_panel"))
        self.empty_panel.setVisible(False)
        day_layout.addWidget(self.empty_panel)

        self.strip_title = QLabel(tr("day.strip_title"))
        self.strip_title.setObjectName("SectionTitle")
        day_layout.addWidget(self.strip_title)
        self.strip_widget = QWidget()
        strip = QHBoxLayout(self.strip_widget)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(8)
        self.strip_columns: list[_DayColumn] = []
        for _index in range(7):
            column = _DayColumn()
            # The week takes whatever height the window has left, so the day
            # screen fills instead of ending in a void, and the day names and
            # totals have room to be read rather than squeezed.
            # A week column is a card, not a pillar: it takes the height a
            # week card needs and stops there, so a tall window gets a band of
            # days under the timeline rather than seven empty columns.
            column.setMinimumHeight(96)
            column.setMaximumHeight(170)
            # A week column holds a day name and a total, so it is as wide as
            # those need and no wider: stretched across the panel the seven
            # cards read as empty slots rather than as a week.
            column.set_compact(100)
            self.strip_columns.append(column)
            strip.addWidget(column)
        # The row stops after the seventh day and the rest of the width stays
        # empty. The stretch goes last, which in Arabic puts it on the left and
        # keeps the week against the reading edge.
        strip.addStretch(1)
        day_layout.addWidget(self.strip_widget, 1)

        root.addWidget(self.day_box, 1)

        # ----------------------------------------------------------- the week
        self.week_box = QWidget()
        week_layout = QVBoxLayout(self.week_box)
        week_layout.setContentsMargins(0, 0, 0, 0)
        week_layout.setSpacing(10)
        columns = QHBoxLayout()
        columns.setSpacing(8)
        self.week_columns: list[_DayColumn] = []
        for _index in range(7):
            column = _DayColumn()
            self.week_columns.append(column)
            columns.addWidget(column, 1)
        week_layout.addLayout(columns)
        self.week_totals = {}
        totals_box = QHBoxLayout()
        totals_box.setSpacing(10)
        for kind in KINDS:
            label = QLabel("")
            label.setObjectName("CardSub")
            self.week_totals[kind] = label
            totals_box.addWidget(label, 1)
        week_layout.addLayout(totals_box)
        self.week_note = QLabel("")
        self.week_note.setObjectName("SectionTitle")
        week_layout.addWidget(self.week_note)
        self.week_box.setVisible(False)
        root.addWidget(self.week_box, 1)

        # ----------------------------------------------------------- the year
        self.year_box = QWidget()
        year_layout = QVBoxLayout(self.year_box)
        year_layout.setContentsMargins(0, 0, 0, 0)
        year_layout.setSpacing(6)
        self.month_rows: list[_TotalRow] = []
        for _index in range(12):
            row = _TotalRow()
            self.month_rows.append(row)
            year_layout.addWidget(row)
        self.year_note = QLabel("")
        self.year_note.setObjectName("SectionTitle")
        year_layout.addWidget(self.year_note)
        self.year_box.setVisible(False)
        root.addWidget(self.year_box, 1)

        # Whatever is left over stays at the bottom as space, not as stretched
        # controls: a card that grows to fill a tall window reads as empty.
        root.addStretch(1)
        self.refresh()

    # ------------------------------------------------------------ categories
    def category_of(self, name: str, kind: str, title: str = "") -> str:
        """What kind of thing this is, by the same rules the statistics use."""
        overrides = {}
        games = frozenset()
        if self._service is not None:
            reader = getattr(self._service, "category_overrides", None)
            if callable(reader):
                try:
                    overrides = reader() or {}
                except Exception:  # noqa: BLE001 - a screen must still open
                    overrides = {}
            reader = getattr(self._service, "own_game_executables", None)
            if callable(reader):
                try:
                    games = reader() or frozenset()
                except Exception:  # noqa: BLE001
                    games = frozenset()
        return classify(name, kind, title=title, overrides=overrides, own_games=games)

    def _change_category(self, name: str, kind: str) -> None:
        """His correction: one menu, five answers, remembered for good."""
        from PySide6.QtWidgets import QMenu

        saver = getattr(self._service, "set_category_override", None)
        if not callable(saver):
            return
        menu = QMenu(self)
        menu.setTitle(tr("cat.change"))
        current = self.category_of(name, kind)
        for category in CATEGORIES:
            action = menu.addAction(tr(CATEGORY_KEYS[category]))
            action.setCheckable(True)
            action.setChecked(category == current)
            action.triggered.connect(
                lambda _checked=False, c=category: self._apply_category(name, kind, c)
            )
        menu.exec(self.cursor().pos())

    def _apply_category(self, name: str, kind: str, category: str) -> None:
        if self._service.set_category_override(kind, name, category):
            self.refresh()

    # ------------------------------------------------------------------ data
    def retranslate(self) -> None:
        """The same screen in the language he just picked.

        The day screen and the stats screen were the two the language switch
        never touched: their headings stayed in the old language until the app
        was restarted.
        """
        self.title.setText(tr("day.title"))
        for name, button in self.range_buttons.items():
            button.setText(tr(f"day.range_{name}"))
        self.clear_button.setText(tr("day.clear"))
        self.subtitle.setText(tr("day.subtitle"))
        self.headline_caption.setText(tr("day.total_caption"))
        self.strip_title.setText(tr("day.strip_title"))
        self.empty_panel.set_texts(tr("day.empty_panel"), "")
        self.timeline_title.setText(tr("day.timeline"))
        self.gap_note.setText(tr("day.gap_note"))
        self.empty.setText(tr("day.empty"))
        for kind, card in self.cards.items():
            card.retranslate(tr(_KIND_KEYS[kind]))
        self.refresh()

    def set_icon_provider(self, provider) -> None:
        """`provider(name, kind) -> QPixmap | None`, from the window's cache."""
        for card in self.cards.values():
            card.set_icon_provider(provider)
        self.refresh()

    def set_range(self, name: str) -> None:
        if name not in self.RANGES:
            return
        self._range = name
        for key, button in self.range_buttons.items():
            button.setChecked(key == name)
        self.refresh()

    def _shift(self, step: int) -> None:
        """One day, one week or one year back or forward, never past today."""
        today = date.today()
        if self._range == "day":
            self._day = self._day + timedelta(days=step)
        elif self._range == "week":
            self._day = week_start(self._day) + timedelta(days=7 * step)
        else:
            try:
                self._day = self._day.replace(year=self._day.year + step)
            except ValueError:      # 29 February in a year without one
                self._day = self._day.replace(year=self._day.year + step, day=28)
        if self._day > today:
            self._day = today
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

    def _range_rows(self, first: str, last: str) -> list[dict]:
        db = getattr(self._service, "db", None)
        if db is None:
            return []
        try:
            return db.activity_totals(first, last)
        except Exception:  # noqa: BLE001 - a screen must still open
            log.warning("Could not read the activity totals.", exc_info=True)
            return []

    def refresh(self) -> None:
        """Redraw the screen, and never take the window down with it.

        This runs while the window is still being built, so anything that
        raises here - one malformed stored row was enough - kills the app
        before it is ever shown, with no screen to explain itself. A day that
        cannot be summarised says so instead.
        """
        today = date.today()
        try:
            if self._range == "day":
                self._refresh_day(today)
            elif self._range == "week":
                self._refresh_week(today)
            else:
                self._refresh_year(today)
        except Exception:  # noqa: BLE001 - a broken day must not break the app
            log.exception("Could not refresh the day screen.")
            self._show_broken()

    def _show_broken(self) -> None:
        """Say the screen could not be built, in words, instead of dying."""
        self.day_box.setVisible(True)
        self.week_box.setVisible(False)
        self.year_box.setVisible(False)
        self.cards_widget.setVisible(False)
        self.timeline.set_segments([])
        self.headline.setVisible(False)
        self.headline_caption.setVisible(False)
        self.empty.setText(tr("day.broken"))
        self.empty.setVisible(True)

    def _refresh_day(self, today: date) -> None:
        self.day_box.setVisible(True)
        self.week_box.setVisible(False)
        self.year_box.setVisible(False)
        rows = self._rows()
        summary = summarise(rows)
        if self._day == today:
            self.when.setText(tr("day.today"))
        else:
            self.when.setText(self._day.strftime("%Y-%m-%d"))
        self.next_button.setEnabled(self._day < today)
        self.empty.setVisible(not rows)
        self.timeline.set_segments(summary.segments)
        total_seconds = sum(seconds for items in summary.totals.values()
                            for _name, seconds in items)
        self.headline.setText(format_duration(total_seconds) if total_seconds else "")
        self.headline.setVisible(bool(total_seconds))
        self.headline_caption.setVisible(bool(total_seconds))

        # With nothing recorded there is no shape to draw and no kinds to
        # list: one panel that says so beats three cards each repeating it.
        has_data = bool(rows)
        self.cards_widget.setVisible(has_data)
        self.timeline.setVisible(has_data)
        self.gap_note.setVisible(has_data)
        self.timeline_title.setVisible(has_data)
        self.strip_title.setVisible(True)
        for column in self.strip_columns:
            column.setVisible(True)
        self.empty_panel.setVisible(not has_data)
        self.empty.setVisible(False)

        for kind, card in self.cards.items():
            items = summary.totals.get(kind, [])
            total = sum(seconds for _, seconds in items)
            card.set_rows(tr(_KIND_KEYS[kind]), total, items,
                          classify=lambda name, k=kind: self.category_of(name, k),
                          on_change=self._change_category)

        # The week he is in, so the space under the day carries information.
        start = week_start(self._day)
        week_rows = self._range_rows(start.isoformat(),
                                     (start + timedelta(days=6)).isoformat())
        week = summarise_week(week_rows, start=start)
        longest = max((day_total.total_seconds for day_total in week.days), default=0)
        names = [tr(f"day.weekday_{index}") for index in range(7)]
        for column, name, day_total in zip(self.strip_columns, names, week.days):
            column.set_day(name, day_total, longest,
                           today=day_total.day == today.isoformat())

    def _refresh_week(self, today: date) -> None:
        self.day_box.setVisible(False)
        self.week_box.setVisible(True)
        self.year_box.setVisible(False)
        self.headline.setVisible(False)
        self.headline_caption.setVisible(False)
        start = week_start(self._day)
        rows = self._range_rows(start.isoformat(),
                                (start + timedelta(days=6)).isoformat())
        week = summarise_week(rows, start=start)
        longest = max((day.total_seconds for day in week.days), default=0)
        names = [tr(f"day.weekday_{index}") for index in range(7)]
        for column, name, day_total in zip(self.week_columns, names, week.days):
            column.set_day(name, day_total, longest)
        for kind, label in self.week_totals.items():
            seconds = week.totals.get(kind, 0)
            label.setText(f"{tr(_KIND_KEYS[kind])}: {format_duration(seconds)}"
                          if seconds else tr(_KIND_KEYS[kind]))
        self.when.setText(f"{start.isoformat()} — {(start + timedelta(days=6)).isoformat()}")
        self.next_button.setEnabled(start + timedelta(days=7) <= today)
        if week.busiest_day:
            weekday = date.fromisoformat(week.busiest_day)
            self.week_note.setText(
                tr("day.week_busiest",
                   day=tr(f"day.weekday_{(weekday.weekday() + 1) % 7}"),
                   duration=format_duration(week.busiest_seconds))
            )
        else:
            self.week_note.setText(tr("day.week_empty"))

    def _refresh_year(self, today: date) -> None:
        self.day_box.setVisible(False)
        self.week_box.setVisible(False)
        self.year_box.setVisible(True)
        self.headline.setVisible(False)
        self.headline_caption.setVisible(False)
        year = self._day.year
        rows = self._range_rows(f"{year}-01-01", f"{year}-12-31")
        summary = summarise_year(rows, year=year)
        self.when.setText(str(year))
        self.next_button.setEnabled(year < today.year)
        by_month = {month.month: month for month in summary.months}
        longest = max((month.total_seconds for month in summary.months), default=0)
        for index, row in enumerate(self.month_rows):
            number = index + 1
            month = by_month.get(f"{year}-{number:02d}")
            seconds = month.total_seconds if month else 0
            row.set_row(tr(f"day.month_{number}"), seconds,
                        (seconds / longest) if longest else 0.0)
        if summary.days_recorded:
            self.year_note.setText(
                tr("day.year_note",
                   days=summary.days_recorded,
                   average=format_duration(summary.average_per_day))
            )
        else:
            self.year_note.setText(tr("day.year_empty"))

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
