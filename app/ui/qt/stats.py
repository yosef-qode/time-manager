"""The stats screen: what the recorded days say, and nothing they do not.

Every number here comes from two tables: the activity log (in detail for the
last thirty days, folded into per-day totals behind that) and the per-day study
totals written when a sitting completes. Nothing is computed from the sittings
table, so deleting a sitting does not rewrite a month of history, and nothing
is awarded: no badges, no streaks to keep alive, no score.

The screen says its own limits in one line, because a stats page that hides
them is the one thing it must not do: a day the app was not running is a gap,
not a zero, and the averages are per recorded day.
"""

from __future__ import annotations

import logging
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.tracking.categories import (
    CATEGORIES, CATEGORY_KEYS, categories_of, classify,
)
from app.core.tracking.daylog import KIND_APP, KIND_GAME, KIND_SITE
from app.core.tracking.history import build_stats
from app.i18n import tr
from app.ui.qt.widgets import EmptyState, Glyph
from app.ui.viewmodel import format_duration

log = logging.getLogger(__name__)

__all__ = ["StatsPage"]

_KIND_KEYS = {KIND_APP: "day.apps", KIND_GAME: "day.games", KIND_SITE: "day.sites"}


class _Fact(QFrame):
    """One measured thing: what it is, what it says, and the detail under it."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(4)
        self.heading = QLabel("")
        self.heading.setObjectName("CardSub")
        outer.addWidget(self.heading)
        self.value_row = QHBoxLayout()
        self.value_row.setContentsMargins(0, 0, 0, 0)
        self.value_row.setSpacing(6)
        self.glyph: Glyph | None = None
        self.value = QLabel("")
        self.value.setObjectName("CardTitle")
        self.value.setWordWrap(True)
        self.value_row.addWidget(self.value, 1)
        outer.addLayout(self.value_row)
        self.note = QLabel("")
        self.note.setObjectName("Hint")
        self.note.setWordWrap(True)
        outer.addWidget(self.note)

    def set_fact(self, heading: str, value: str, note: str = "",
                 glyph_text: str = "", icon=None) -> None:
        self.heading.setText(heading)
        self.value.setText(value)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        # A fact that names an app or a site carries that target's own mark,
        # the same one the rules show. The initial is the honest fallback for
        # an executable this machine does not have.
        if glyph_text:
            if self.glyph is None:
                self.glyph = Glyph(glyph_text, size=20)
                self.value_row.insertWidget(0, self.glyph, 0)
            self.glyph.set_initial(glyph_text)
            if icon is not None:
                self.glyph.set_pixmap(icon)
            self.glyph.setVisible(True)
        elif self.glyph is not None:
            self.glyph.setVisible(False)


class StatsPage(QWidget):
    """Where the whole record is read at once."""

    def __init__(self, service, parent=None) -> None:
        super().__init__(parent)
        self._service = service

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(10)

        self.title_label = QLabel(tr("stats.title"))
        self.title_label.setObjectName("CardTitle")
        outer.addWidget(self.title_label)
        self.caveat = QLabel(tr("stats.caveat"))
        self.caveat.setObjectName("Hint")
        self.caveat.setWordWrap(True)
        outer.addWidget(self.caveat)

        # The page grows with the window instead of scrolling inside a card:
        # the grid reflows, and a short window scrolls as a whole.
        body = QWidget()
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(10)

        self.facts: dict[str, _Fact] = {}
        self.facts_widget = QWidget()
        grid = QGridLayout(self.facts_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        order = [
            "longest_day", "top_app", "top_site",
            "average", "days_recorded", "best_weekday",
            "streak_current", "streak_longest", "week_compare",
        ]
        for index, key in enumerate(order):
            fact = _Fact()
            fact.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            self.facts[key] = fact
            grid.addWidget(fact, index // 3, index % 3)
        self._body.addWidget(self.facts_widget)

        # With nothing recorded the grid above is nine dashes, which reads as
        # nine broken numbers. One panel says what will appear here instead.
        self.empty_panel = EmptyState(tr("stats.empty_panel"))
        self.empty_panel.setVisible(False)
        self._body.addWidget(self.empty_panel)

        self.categories_title = QLabel(tr("stats.categories"))
        self.categories_title.setObjectName("SectionTitle")
        self._body.addWidget(self.categories_title)
        self.categories_box = QVBoxLayout()
        self.categories_box.setSpacing(6)
        self._body.addLayout(self.categories_box)
        self.categories_note = QLabel(tr("stats.categories_note"))
        self.categories_note.setObjectName("Hint")
        self.categories_note.setWordWrap(True)
        self._body.addWidget(self.categories_note)

        self.subjects_title = QLabel(tr("stats.subjects"))
        self.subjects_title.setObjectName("SectionTitle")
        self._body.addWidget(self.subjects_title)
        self.subjects_box = QVBoxLayout()
        self.subjects_box.setSpacing(6)
        self._body.addLayout(self.subjects_box)
        self.study_note = QLabel(tr("stats.study_note"))
        self.study_note.setObjectName("Hint")
        self.study_note.setWordWrap(True)
        self._body.addWidget(self.study_note)

        self.empty = QLabel(tr("stats.empty"))
        self.empty.setObjectName("Hint")
        self._body.addWidget(self.empty)
        self._body.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.refresh()

    # ------------------------------------------------------------------ data
    def retranslate(self) -> None:
        """The same screen in the language he just picked."""
        self.title_label.setText(tr("stats.title"))
        self.caveat.setText(tr("stats.caveat"))
        self.categories_title.setText(tr("stats.categories"))
        self.categories_note.setText(tr("stats.categories_note"))
        self.subjects_title.setText(tr("stats.subjects"))
        self.study_note.setText(tr("stats.study_note"))
        self.empty.setText(tr("stats.empty"))
        self.empty_panel.set_texts(tr("stats.empty_panel"), "")
        self.refresh()

    def set_icon_provider(self, provider) -> None:
        """`provider(name, kind) -> QPixmap | None`, from the window's cache."""
        self._icon_for = provider
        self.refresh()

    def _icon(self, name: str, kind: str):
        provider = getattr(self, "_icon_for", None)
        if not callable(provider) or not name:
            return None
        try:
            return provider(name, kind)
        except Exception:  # noqa: BLE001 - an icon is never worth a screen
            log.debug("No icon for %s.", name, exc_info=True)
            return None

    def _add_bar_row(self, layout, name: str, seconds: int, longest: int) -> None:
        """One measured line: a name, its time, and a bar to compare it."""
        from app.ui.qt import theme as theme_module

        line = QWidget()
        row = QVBoxLayout(line)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        words = QHBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        name_label = QLabel(name)
        value = QLabel(format_duration(seconds))
        value.setObjectName("CardSub")
        value.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        words.addWidget(name_label, 1)
        words.addWidget(value, 0)
        row.addLayout(words)
        tokens = theme_module.active()
        share = max(0.02, seconds / longest) if longest else 0.02
        bar = QFrame()
        bar.setFixedHeight(5)
        bar.setStyleSheet(
            "border-radius: 2px; background: qlineargradient("
            f"x1:0, y1:0, x2:1, y2:0, stop:0 {tokens.accent}, "
            f"stop:{share:.3f} {tokens.accent}, "
            f"stop:{share:.3f} {tokens.surface_alt}, stop:1 {tokens.surface_alt});"
        )
        row.addWidget(bar)
        layout.addWidget(line)

    def _activity_rows(self) -> list[dict]:
        db = getattr(self._service, "db", None)
        if db is None:
            return []
        try:
            first, last = db.activity_year_bounds()
            if not first or not last:
                return []
            return db.activity_totals(first, last)
        except Exception:  # noqa: BLE001 - a screen must still open
            log.warning("Could not read the activity history.", exc_info=True)
            return []

    def _study_days(self) -> dict[str, dict[str, int]]:
        db = getattr(self._service, "db", None)
        if db is None:
            return {}
        try:
            return db.study_days()
        except Exception:  # noqa: BLE001
            log.warning("Could not read the study days.", exc_info=True)
            return {}

    def refresh(self) -> None:
        stats = build_stats(
            activity_rows=self._activity_rows(),
            study_days=self._study_days(),
            today=date.today(),
        )
        none = tr("stats.none")

        longest = stats.longest_day
        self.facts["longest_day"].set_fact(
            tr("stats.longest_day"),
            format_duration(longest[1]) if longest else none,
            longest[0] if longest else "",
        )
        self.facts["top_app"].set_fact(
            tr("stats.top_app"),
            stats.top_app[0] if stats.top_app else none,
            format_duration(stats.top_app[1]) if stats.top_app else "",
            glyph_text=stats.top_app[0] if stats.top_app else "",
            icon=self._icon(stats.top_app[0], KIND_APP) if stats.top_app else None,
        )
        self.facts["top_site"].set_fact(
            tr("stats.top_site"),
            stats.top_site[0] if stats.top_site else none,
            format_duration(stats.top_site[1]) if stats.top_site else "",
            glyph_text=stats.top_site[0] if stats.top_site else "",
            icon=self._icon(stats.top_site[0], KIND_SITE) if stats.top_site else None,
        )
        self.facts["average"].set_fact(
            tr("stats.average"),
            format_duration(stats.average_per_day) if stats.average_per_day else none,
        )
        self.facts["days_recorded"].set_fact(
            tr("stats.days_recorded"), str(stats.days_recorded)
        )
        self.facts["best_weekday"].set_fact(
            tr("stats.best_weekday"),
            tr(f"day.weekday_{stats.best_weekday[0]}") if stats.best_weekday else none,
            format_duration(stats.best_weekday[1]) if stats.best_weekday else "",
        )
        self.facts["streak_current"].set_fact(
            tr("stats.streak_current"),
            tr("stats.streak_value", days=stats.current_streak)
            if stats.current_streak else none,
            stats.current_streak_start or "",
        )
        self.facts["streak_longest"].set_fact(
            tr("stats.streak_longest"),
            tr("stats.streak_value", days=stats.longest_streak)
            if stats.longest_streak else none,
            " — ".join(stats.longest_streak_range) if stats.longest_streak_range else "",
        )
        this_week, last_week = stats.this_week_seconds, stats.last_week_seconds
        difference = this_week - last_week
        if difference > 0:
            direction = tr("stats.week_up", difference=format_duration(difference))
        elif difference < 0:
            direction = tr("stats.week_down", difference=format_duration(-difference))
        else:
            direction = tr("stats.week_same")
        self.facts["week_compare"].set_fact(
            tr("stats.week_compare"),
            tr("stats.week_compare_value",
               this_week=format_duration(this_week),
               last_week=format_duration(last_week)),
            direction,
        )

        # Time by category, over the same rows the facts above were read from.
        rows = self._activity_rows()
        overrides = {}
        games = frozenset()
        for reader, setter in (("category_overrides", "overrides"),
                               ("own_game_executables", "games")):
            found = getattr(self._service, reader, None)
            if callable(found):
                try:
                    value = found()
                except Exception:  # noqa: BLE001
                    value = None
                if setter == "overrides":
                    overrides = value or {}
                else:
                    games = value or frozenset()
        by_category = categories_of(rows, overrides=overrides, own_games=games)
        while self.categories_box.count():
            item = self.categories_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        shown = [(category, by_category[category]) for category in CATEGORIES
                 if by_category.get(category)]
        longest_category = max((seconds for _, seconds in shown), default=0)
        for category, seconds in shown:
            self._add_bar_row(self.categories_box, tr(CATEGORY_KEYS[category]),
                              seconds, longest_category)
        self.categories_title.setVisible(bool(shown))
        self.categories_note.setVisible(bool(shown))

        while self.subjects_box.count():
            item = self.subjects_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        longest_subject = max((seconds for _, seconds in stats.subjects), default=0)
        for subject, seconds in stats.subjects:
            line = QWidget()
            row = QVBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            words = QHBoxLayout()
            words.setContentsMargins(0, 0, 0, 0)
            name = QLabel(subject)
            value = QLabel(format_duration(seconds))
            value.setObjectName("CardSub")
            value.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            words.addWidget(name, 1)
            words.addWidget(value, 0)
            row.addLayout(words)
            from app.ui.qt import theme as theme_module

            tokens = theme_module.active()
            share = max(0.02, seconds / longest_subject) if longest_subject else 0.02
            bar = QFrame()
            bar.setFixedHeight(5)
            bar.setStyleSheet(
                "border-radius: 2px; background: qlineargradient("
                f"x1:0, y1:0, x2:1, y2:0, stop:0 {tokens.accent}, "
                f"stop:{share:.3f} {tokens.accent}, "
                f"stop:{share:.3f} {tokens.surface_alt}, stop:1 {tokens.surface_alt});"
            )
            row.addWidget(bar)
            self.subjects_box.addWidget(line)
        self.subjects_title.setVisible(bool(stats.subjects))
        self.study_note.setVisible(bool(stats.subjects))
        has_record = bool(stats.days_recorded or stats.subjects)
        self.facts_widget.setVisible(has_record)
        self.empty.setVisible(False)
        self.empty_panel.setVisible(not has_record)
