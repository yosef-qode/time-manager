"""The Reports screen: what was recorded, and what the rules actually did.

Everything here comes from stored history (`daily_usage`, `enforcement_log`)
through `app.ui.viewmodel`, which is where the wording and the numbers are
tested. A day with no record says "no record": it never renders as zero, and
nothing is extrapolated, averaged in or trended beyond the seven days shown.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QProgressBar,
                               QSizePolicy, QVBoxLayout, QWidget)

from app.i18n import tr
from app.ui import viewmodel
from app.ui.qt.widgets import (EmptyState, Glyph, Panel, StatTileCard, label,
                               repolish, sync_bar_direction)


class DayBarRow(QWidget):
    """One day of the last seven: its name, a bar, and the recorded time."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.day_label = label("", "CardSub")
        self.day_label.setMinimumWidth(46)
        row.addWidget(self.day_label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        row.addWidget(self.bar, 1)
        self.value = label("", "CardUsed")
        self.value.setMinimumWidth(70)
        self.value.setAlignment(Qt.AlignTrailing | Qt.AlignVCenter)
        row.addWidget(self.value)

    def set_day(self, bar: viewmodel.DayBar, maximum: int) -> None:
        self.day_label.setText(bar.label)
        share = int(round(100 * bar.seconds / maximum)) if maximum else 0
        self.bar.setValue(max(0, min(100, share)))
        self.bar.setProperty("level", "info")
        sync_bar_direction(self.bar)
        repolish(self.bar)
        if bar.recorded or bar.today:
            self.value.setText(viewmodel.format_duration(bar.seconds))
        else:
            self.value.setText(tr("report.no_record"))


class ReportsPage(QWidget):
    """The screen behind the sidebar's Reports item."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 12)
        outer.setSpacing(12)

        self.title_label = label(tr("report.title"), "Title")
        outer.addWidget(self.title_label)
        self.subtitle = label(tr("report.subtitle"), "Subtitle")
        outer.addWidget(self.subtitle)

        self.tiles_row = QHBoxLayout()
        self.tiles_row.setSpacing(12)
        self.tile_cards = [StatTileCard() for _ in range(3)]
        for card in self.tile_cards:
            self.tiles_row.addWidget(card, 1)
        outer.addLayout(self.tiles_row)

        self.week_panel = Panel(tr("report.panel_week"))
        self.bars = [DayBarRow() for _ in range(7)]
        for row in self.bars:
            self.week_panel.add_widget(row)
        outer.addWidget(self.week_panel)

        self.rules_panel = Panel(tr("report.panel_rules"))
        self.table = QWidget()
        self.table_layout = QGridLayout(self.table)
        self.table_layout.setContentsMargins(0, 0, 0, 0)
        self.table_layout.setHorizontalSpacing(12)
        self.table_layout.setVerticalSpacing(6)
        self.rules_panel.add_widget(self.table)
        outer.addWidget(self.rules_panel, 1)

        self.empty = EmptyState(tr("report.empty"), tr("report.empty_action"))
        self.empty.setVisible(False)
        outer.addWidget(self.empty)
        # The same action as the header button; wired through the empty state's
        # own signal so it cannot be left dangling.
        self.empty_action = self.empty.action_clicked

    # ------------------------------------------------------------------ paint
    def set_icon_provider(self, provider) -> None:
        """`provider(rule_id) -> QPixmap | None`, from the window's icon cache."""
        self._icon_for = provider

    def _clear_table(self) -> None:
        while self.table_layout.count():
            item = self.table_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def refresh(self, snapshot, now=None) -> None:
        rows = viewmodel.report_rows(snapshot)
        # The agent's clock, not the wall clock: the reports must agree with the
        # accounting (and the demo/screenshot runs on a fake clock).
        bars = viewmodel.week_bars(snapshot, now)
        summary = viewmodel.report_summary(snapshot, rows, bars)
        for card, tile in zip(self.tile_cards, viewmodel.report_tiles(summary)):
            card.set_tile(tile)

        maximum = max((bar.seconds for bar in bars), default=0)
        for row, bar in zip(self.bars, bars):
            row.set_day(bar, maximum)

        self._clear_table()
        has_rules = bool(rows)
        self.empty.setVisible(not has_rules)
        self.rules_panel.setVisible(has_rules)
        if not has_rules:
            return

        headers = ("report.col_rule", "report.col_today", "report.col_yesterday",
                   "report.col_week", "report.col_enforced")
        for column, key in enumerate(headers):
            cell = label(tr(key), "CardSub")
            cell.setMinimumWidth(0)
            if column:
                cell.setAlignment(Qt.AlignTrailing | Qt.AlignVCenter)
                cell.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.table_layout.addWidget(cell, 0, column)
        # The rule column yields space to the numbers: a long executable name
        # must never push the last column off the panel.
        # Bound every column: a grid is never narrower than the sum of its
        # columns' minimums, and an unbounded label pushed the last column past
        # the panel edge (visible in Arabic, where that column sits leftmost).
        self.table_layout.setColumnMinimumWidth(0, 0)
        self.table_layout.setColumnMinimumWidth(1, 62)  # today, bold
        self.table_layout.setColumnMinimumWidth(2, 58)
        self.table_layout.setColumnMinimumWidth(3, 58)
        self.table_layout.setColumnMinimumWidth(4, 44)
        self.table_layout.setHorizontalSpacing(8)
        for index, row in enumerate(rows, start=1):
            # The rule's own icon, then its name: the same mark the dashboard
            # row carries, and the same letter avatar when there is none.
            holder = QWidget()
            holder_row = QHBoxLayout(holder)
            holder_row.setContentsMargins(0, 0, 0, 0)
            holder_row.setSpacing(8)
            glyph = Glyph(row.title, size=22)
            pixmap = getattr(self, "_icon_for", None)
            if callable(pixmap):
                found = pixmap(row.rule_id)
                if found is not None:
                    glyph.set_pixmap(found)
            holder_row.addWidget(glyph)
            title = label(row.title, "CardTitle")
            title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            title.setToolTip(row.title)
            holder_row.addWidget(title, 1)
            self.table_layout.addWidget(holder, index, 0)
            cells = (
                viewmodel.format_duration(row.today_seconds),
                row.yesterday_text,
                row.week_text,
                str(row.enforced_count) if row.enforced_count else "-",
            )
            for offset, text in enumerate(cells, start=1):
                cell = label(text, "CardUsed" if offset == 1 else "CardSub")
                cell.setAlignment(Qt.AlignTrailing | Qt.AlignVCenter)
                cell.setMinimumWidth(0)
                cell.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                self.table_layout.addWidget(cell, index, offset)
        self.table_layout.setColumnStretch(0, 1)

    def retranslate(self) -> None:
        """Re-apply the static wording after a language switch."""
        self.title_label.setText(tr("report.title"))
        self.subtitle.setText(tr("report.subtitle"))
        self.week_panel.set_title(tr("report.panel_week"))
        self.rules_panel.set_title(tr("report.panel_rules"))
        self.empty.set_texts(tr("report.empty"), tr("report.empty_action"))
