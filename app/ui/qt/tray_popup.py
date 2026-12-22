"""The panel that drops from the tray icon: today's usage, and one way in.

The context menu (right click) keeps the controls; this is what a click on the
icon shows, the way the mockup draws it: every rule as a bar with the minutes
left beside it, the day's total under them, and one button.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QVBoxLayout, QWidget)

from app.i18n import tr
from app.ui import viewmodel
from app.ui.qt.widgets import Chip, Glyph, label, sync_bar_direction

#: How many rules the popup lists before it stops: a popup is a glance, not
#: the dashboard, and the button under it is the way to the rest.
MAX_ROWS = 5


class TrayPopup(QFrame):
    """A frameless panel, shown next to the tray icon."""

    open_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("TrayPopup")
        self.setFixedWidth(304)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title = label("Time Manager", "CardTitle")
        header.addWidget(self.title)
        header.addStretch(1)
        self.status_chip = Chip("", "ok")
        header.addWidget(self.status_chip)
        outer.addLayout(header)

        self.section = label(tr("tray.usage_today"), "SectionTitle")
        outer.addWidget(self.section)

        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(10)
        outer.addLayout(self.rows_box)
        self.rows: list[tuple[QLabel, QLabel, QProgressBar]] = []

        self.empty = label(tr("tray.no_rules"), "CardSub")
        outer.addWidget(self.empty)

        self.total = label("", "CardSub")
        outer.addWidget(self.total)

        self.open_button = QPushButton(tr("tray.open_dashboard"))
        self.open_button.setObjectName("Primary")
        self.open_button.clicked.connect(self.open_requested.emit)
        outer.addWidget(self.open_button)

    # ------------------------------------------------------------- content
    def _clear_rows(self) -> None:
        while self.rows_box.count():
            item = self.rows_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.rows = []

    def set_icon_provider(self, provider) -> None:
        self._icon_for = provider

    def set_snapshot(self, snapshot) -> None:
        """Rebuild from a service snapshot; every number comes from it."""
        self._clear_rows()
        rows = viewmodel.rule_rows(snapshot)
        for row in rows[:MAX_ROWS]:
            holder = QWidget()
            box = QVBoxLayout(holder)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(4)

            line = QHBoxLayout()
            line.setSpacing(8)
            glyph = Glyph(row.title or row.name, size=18)
            provider = getattr(self, "_icon_for", None)
            if callable(provider):
                found = provider(row.rule_id)
                if found is not None:
                    glyph.set_pixmap(found)
            line.addWidget(glyph)
            name = label(row.title or row.name, "CardSub")
            line.addWidget(name)
            line.addStretch(1)
            remaining = label(row.remaining_text, "CardSub")
            line.addWidget(remaining)
            box.addLayout(line)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            percent = int(round(row.progress * 100))
            bar.setValue(percent)
            bar.setProperty(
                "level", "bad" if percent >= 100 else "warn" if percent >= 80 else "info"
            )
            sync_bar_direction(bar)
            box.addWidget(bar)

            self.rows_box.addWidget(holder)
            self.rows.append((name, remaining, bar))
        self.empty.setVisible(not rows)

        role, text = viewmodel.health(snapshot)
        self.status_chip.update_text(text, role if role != "info" else "ok")

        statuses = list(snapshot.rules)
        today = sum(status.used_seconds for status in statuses)
        allowed = [
            status.rule.daily_limit_seconds for status in statuses
            if status.rule.daily_limit_seconds is not None
        ]
        if allowed:
            self.total.setText(tr("tray.total_line",
                                  total=viewmodel.format_duration(today),
                                  limit=viewmodel.format_duration(sum(allowed))))
        else:
            self.total.setText(tr("tray.total_none",
                                  total=viewmodel.format_duration(today)))

    def retranslate_ui(self) -> None:
        self.section.setText(tr("tray.usage_today"))
        self.empty.setText(tr("tray.no_rules"))
        self.open_button.setText(tr("tray.open_dashboard"))
