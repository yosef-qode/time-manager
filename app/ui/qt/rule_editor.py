"""Rule editor dialog: create/edit an app, game or website rule.

The dialog only collects input; every constraint is validated by the core
`Rule` model (the same code the database and the engine use), so a rule that
cannot exist in the file cannot be created here either.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTime
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QScrollArea,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.rules.models import Rule
from app.core.scheduling.schedule_import import (
    ALL_RULES,
    ScheduleImportError,
    parse_schedule_document,
)
from app.core.types import Action, Mode, RuleType
import logging

from app.i18n import tr

log = logging.getLogger(__name__)
from app.ui.qt.sizing import available_rect, fit_window_to_screen
from app.ui.qt.widgets import (ComboBox, SegmentedControl, mark_invalid,
                               match_input_height, plain_field)

#: (catalog key, payload token). The combo shows `tr(key)` and stores the
#: token, so the logic never compares translated text, that comparison was
#: the first thing Arabic would have broken.
DAY_CHOICES: tuple[tuple[str, str], ...] = (
    ("schedule.every_day", "EVERYDAY"),
    ("schedule.weekdays", "WEEKDAYS"),
    ("schedule.weekends", "WEEKENDS"),
    ("schedule.custom", "CUSTOM"),
)
DAY_TOKENS = ["SAT", "SUN", "MON", "TUE", "WED", "THU", "FRI"]


def presets() -> list[dict]:
    """Known games from the detector registry (built-in + plugins).

    Imported lazily and defensively: the rule editor must open even if the
    detector layer is unavailable for any reason.
    """
    try:
        from app.core.detection.loader import build_host

        host, _ = build_host()
        return host.presets()
    except Exception:  # noqa: BLE001 - never block rule editing on this
        return []


#: Honest per-game caveats for "wait for the match to end" (Phase 8,
#: docs/PHASE8.md). They live in the catalog (`re.caveat.<detector id>`) so they
#: are translated like everything else; an unknown detector has no caveat.
def _preset_caveat(detector_id: str) -> str:
    key = f"re.caveat.{detector_id}"
    text = tr(key)
    return f" {text}" if text != key else ""


class RuleDialog(QDialog):
    def __init__(self, rule: Rule | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.existing = rule
        #: The caller's store, called with the finished rule. The dialog only
        #: confirms after this returns: a message that says "created" before
        #: anything is written is how he made a rule and found nothing.
        self.store = None
        #: Widgets currently carrying the red outline.
        self._marked: list = []
        #: What was actually stored, so the caller does not rebuild (and
        #: re-validate) the rule outside this dialog's error handling.
        self.stored_rule: Rule | None = None
        self.setWindowTitle(tr("re.title_edit") if rule else tr("re.title_new"))
        # Short screens (e.g. 1366x768 at 125% scaling leave ~610 logical
        # pixels): the form scrolls instead of pushing Save off-screen, and
        # the dialog shrinks as far as the user wants.
        self.setMinimumSize(480, 320)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 10)
        outer.setSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        form_column = QVBoxLayout(content)
        form_column.setContentsMargins(0, 0, 0, 0)
        form_column.setSpacing(6)
        scroll.setWidget(content)
        self._scroll = scroll
        self._content = content
        self._fitted = False

        # ------------------------------------------------------------- basics
        basics = QGroupBox(tr("re.group_basics"))
        form = QFormLayout(basics)
        form.setSpacing(6)
        form.setVerticalSpacing(5)

        self.name = QLineEdit(rule.name if rule else "")
        self.name.setPlaceholderText(tr("re.name_placeholder"))
        form.addRow(tr("re.name"), self.name)

        self.type_combo = ComboBox()
        for rule_type, key in (
            (RuleType.APPLICATION, "re.type_app"),
            (RuleType.GAME, "re.type_game"),
            (RuleType.WEBSITE, "re.type_website"),
        ):
            self.type_combo.addItem(tr(key), rule_type)
        self.type_combo.currentIndexChanged.connect(self._type_changed)
        form.addRow(tr("re.type"), self.type_combo)

        # Known games come from the detector registry, so users never have to
        # guess process names (and a plugin can add its own to this list).
        known_games = presets()
        self.game_combo = ComboBox()
        self.game_combo.addItem(tr("re.pick_game"), None)
        for preset in known_games:
            self.game_combo.addItem(preset.get("name") or preset.get("id"), preset)
        self.game_combo.currentIndexChanged.connect(self._game_preset_chosen)
        self.game_combo.setVisible(bool(known_games))
        form.addRow(tr("re.known_game"), self.game_combo)

        target_row = QHBoxLayout()
        target_row.setContentsMargins(0, 0, 0, 0)
        self.target = QLineEdit()
        self.target.setPlaceholderText(tr("re.target_placeholder"))
        target_row.addWidget(self.target, 1)
        self.browse = QPushButton(tr("re.browse"))
        self.browse.setObjectName("Ghost")
        self.browse.clicked.connect(self._browse)
        target_row.addWidget(self.browse)
        holder = QWidget()
        holder.setLayout(target_row)
        form.addRow(tr("re.target"), holder)

        self.extra = QLineEdit()
        self.extra.setPlaceholderText(tr("re.also_match_placeholder"))
        # Typing a known game's process fills in the rest of that game's
        # processes, so one rule covers the launcher and the match.
        self.target.editingFinished.connect(self._fill_game_processes)
        form.addRow(tr("re.also_match"), self.extra)

        self.hint = QLabel()
        self.hint.setObjectName("Hint")
        self.hint.setWordWrap(True)
        form.addRow("", self.hint)
        form_column.addWidget(basics)

        # ------------------------------------------------------------- limits
        limits = QGroupBox(tr("re.group_limits"))
        form2 = QFormLayout(limits)
        form2.setSpacing(6)
        form2.setVerticalSpacing(5)

        self.daily_enabled = QCheckBox(tr("re.daily"))
        self.daily_minutes = plain_field(QSpinBox())
        self.daily_minutes.setRange(1, 24 * 60)
        self.daily_minutes.setSuffix(tr("re.suffix_minutes"))
        daily_row = QHBoxLayout()
        daily_row.setContentsMargins(0, 0, 0, 0)
        daily_row.addWidget(self.daily_enabled)
        daily_row.addWidget(self.daily_minutes, 1)
        daily_holder = QWidget()
        daily_holder.setLayout(daily_row)
        form2.addRow("", daily_holder)

        self.session_enabled = QCheckBox(tr("re.session"))
        self.session_minutes = plain_field(QSpinBox())
        self.session_minutes.setRange(1, 24 * 60)
        self.session_minutes.setSuffix(tr("re.suffix_minutes"))
        session_row = QHBoxLayout()
        session_row.setContentsMargins(0, 0, 0, 0)
        session_row.addWidget(self.session_enabled)
        session_row.addWidget(self.session_minutes, 1)
        session_holder = QWidget()
        session_holder.setLayout(session_row)
        form2.addRow("", session_holder)

        # Weekly: a rolling seven days, in hours (a week is 168 hours, so a
        # minutes spin box would only be tedious).
        self.weekly_enabled = QCheckBox(tr("re.weekly"))
        self.weekly_hours = plain_field(QSpinBox())
        self.weekly_hours.setRange(1, 7 * 24)
        self.weekly_hours.setSuffix(tr("re.suffix_hours"))
        weekly_row = QHBoxLayout()
        weekly_row.setContentsMargins(0, 0, 0, 0)
        weekly_row.addWidget(self.weekly_enabled)
        weekly_row.addWidget(self.weekly_hours, 1)
        weekly_holder = QWidget()
        weekly_holder.setLayout(weekly_row)
        form2.addRow("", weekly_holder)

        for box, spin in ((self.daily_enabled, self.daily_minutes),
                          (self.session_enabled, self.session_minutes),
                          (self.weekly_enabled, self.weekly_hours)):
            box.toggled.connect(spin.setEnabled)
            spin.setEnabled(box.isChecked())

        self.warnings = QLineEdit("10, 5, 2")
        self.warnings.setPlaceholderText(tr("re.warn_placeholder"))
        form2.addRow(tr("re.warn_me"), self.warnings)

        self.action_combo = ComboBox()
        form2.addRow(tr("re.when_limit"), self.action_combo)

        # Mode as a segmented control: two exclusive chips read at a glance,
        # where a combo box with a full sentence per option did not.
        # Short labels on purpose: the long sentences ("Normal: instances
        # already running may finish") made the chips wider than the form and
        # pushed the fields off the dialog. The detail lives in the hint below.
        self.mode_combo = SegmentedControl((
            (tr("re.mode_normal_short"), Mode.NORMAL),
            (tr("re.mode_strict_short"), Mode.STRICT),
        ))
        self.mode_hint = QLabel()
        self.mode_hint.setObjectName("Hint")
        self.mode_hint.setWordWrap(True)
        form2.addRow("", self.mode_hint)
        self.mode_combo._group.buttonClicked.connect(
            lambda *_: self._mode_changed()
        )
        self._mode_changed()
        form2.addRow(tr("re.mode"), self.mode_combo)
        form_column.addWidget(limits)

        # ----------------------------------------------------------- schedule
        schedule_box = QGroupBox(tr("re.group_schedule"))
        form3 = QFormLayout(schedule_box)
        self.always = QCheckBox(tr("re.always"))
        self.always.setChecked(True)
        self.always.toggled.connect(self._schedule_toggled)
        form3.addRow("", self.always)

        self.days_combo = ComboBox()
        for key, token in DAY_CHOICES:
            self.days_combo.addItem(tr(key), token)
        self.days_combo.currentIndexChanged.connect(self._schedule_toggled)
        form3.addRow(tr("re.days"), self.days_combo)

        self.custom_days = QWidget()
        custom_row = QHBoxLayout(self.custom_days)
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(4)
        # Day chips, Saturday first: the week a person here reads starts on
        # Saturday, not on Monday. Checkable buttons, same API as the boxes.
        self.day_boxes: dict[str, QPushButton] = {}
        for token in DAY_TOKENS:
            chip = QPushButton(tr(f"day.{token}"))
            chip.setObjectName("DayChip")
            chip.setCheckable(True)
            chip.setCursor(Qt.PointingHandCursor)
            self.day_boxes[token] = chip
            custom_row.addWidget(chip)
        custom_row.addStretch(1)
        form3.addRow("", self.custom_days)

        # A schedule can hold several windows in one day (08:00-10:00 and
        # 16:00-18:00): a study timetable is rarely one block. The editor used
        # to expose only the first window, so a rule with more than one would
        # have lost the rest on save.
        self.window_enabled = QCheckBox(tr("re.only_between"))
        self.window_enabled.toggled.connect(self._schedule_toggled)
        form3.addRow("", self.window_enabled)

        self.windows_holder = QWidget()
        self.windows_layout = QVBoxLayout(self.windows_holder)
        self.windows_layout.setContentsMargins(0, 0, 0, 0)
        self.windows_layout.setSpacing(4)
        self.window_rows: list[tuple[QWidget, QTimeEdit, QTimeEdit]] = []
        form3.addRow("", self.windows_holder)

        self.add_window_button = QPushButton(tr("re.add_window"))
        self.add_window_button.setObjectName("Ghost")
        self.add_window_button.clicked.connect(lambda: self._add_window_row())
        form3.addRow("", self.add_window_button)

        # Write the timetable once in a file instead of clicking every rule.
        self.import_button = QPushButton(tr("re.import_schedule"))
        self.import_button.setObjectName("Ghost")
        self.import_button.clicked.connect(self._import_schedule)
        form3.addRow("", self.import_button)
        form_column.addWidget(schedule_box)

        self._marked = []
        self.error = QLabel()
        self.error.setObjectName("Hint")
        self.error.setProperty("role", "bad")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        form_column.addWidget(self.error)
        form_column.addStretch(1)

        outer.addWidget(scroll)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        # One filled action (Save) and one outline (Cancel): two filled buttons
        # of the same weight made neither of them look like the next step.
        self.save_button = buttons.button(QDialogButtonBox.Save)
        self.cancel_button = buttons.button(QDialogButtonBox.Cancel)
        self.cancel_button.setObjectName("Ghost")
        # Qt's own button text is English unless its translations are loaded,
        # which left "Save" and "Cancel" sitting in the middle of an Arabic
        # dialog. Every label in this app comes from the catalog instead.
        self.save_button.setText(tr("dlg.save"))
        self.save_button.setObjectName("Primary")
        self.cancel_button.setText(tr("dlg.cancel"))
        outer.addWidget(buttons)

        # Every field shares one height, measured from a plain text field:
        # the number fields and the combos carry their own arrow and stepper
        # space in Qt's hint, which made them taller than the fields beside
        # them. Same border, same radius, same padding, same height.
        self._field_height = match_input_height(
            self.name,
            self.type_combo, self.game_combo, self.target, self.extra,
            self.daily_minutes, self.session_minutes, self.weekly_hours,
            self.warnings, self.action_combo, self.mode_combo, self.days_combo,
        )

        # Open at the height the form actually needs, capped by the screen:
        # the mode chips used to land exactly on the fold at the old fixed
        # 760 px, so the one control the editor exists for was the one you had
        # to scroll to find.
        fit_window_to_screen(
            self, preferred=(620, self.preferred_height()), minimum=(480, 320),
        )

        self._add_window_row()  # one row ready for a window, empty of meaning until ticked
        self._connect_marks()
        if rule:
            self._load(rule)
        self._type_changed()
        self._schedule_toggled()  # always: day boxes start hidden, fields disabled

    # ------------------------------------------------------------------ sizing
    def _chrome_height(self) -> int:
        """Everything in the dialog that is not the scrolling form."""
        layout = self.layout()
        margins = layout.contentsMargins()
        buttons = self.save_button.parentWidget()
        return (margins.top() + margins.bottom() + layout.spacing()
                + buttons.sizeHint().height())

    def preferred_height(self) -> int:
        """The height the whole form needs, chrome included.

        The form's own hint is the number that survives a real layout: a
        QFormLayout asked for `heightForWidth` over-reports by ~100 px, and
        the widget's height before it is shown is the old, unlaid-out one.
        """
        return self._content.sizeHint().height() + self._chrome_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._fitted:
            return
        self._fitted = True
        # One correction pass, growth only: the hint measured before the first
        # layout can be a few pixels short for wrapped labels, and a dialog
        # that opens with a scrollbar on a screen that had room for the whole
        # form is the bug this pass exists to catch.
        needed = self.preferred_height()
        room = (available_rect(self, margins=(32, 64)) or (0, 0))[1]
        if needed > self.height() and room > self.height():
            self.resize(self.width(), min(needed, room))

    # ------------------------------------------------------------------ setup
    def _mode_changed(self) -> None:
        """Say what the chosen mode means, under the chips."""
        self.mode_hint.setText(
            tr("re.mode_strict_hint")
            if self.mode_combo.currentData() == Mode.STRICT
            else tr("re.mode_normal_hint")
        )

    def _load(self, rule: Rule) -> None:
        index = self.type_combo.findData(rule.type)
        if index >= 0:
            self.type_combo.setCurrentIndex(index)
        # Website rules: show the normalized domain, not whatever was typed
        # (a pasted URL would teach the wrong shape; the domain is what
        # actually matches: and the shortest form, e.g. reddit.com, is the
        # one that covers every subdomain).
        self.target.setText(rule.domain or rule.target)
        self.extra.setText(", ".join(rule.extra_executables))
        if rule.daily_limit_seconds:
            self.daily_enabled.setChecked(True)
            self.daily_minutes.setValue(max(1, rule.daily_limit_seconds // 60))
        if rule.session_limit_seconds:
            self.session_enabled.setChecked(True)
            self.session_minutes.setValue(max(1, rule.session_limit_seconds // 60))
        if rule.weekly_limit_seconds:
            self.weekly_enabled.setChecked(True)
            self.weekly_hours.setValue(max(1, round(rule.weekly_limit_seconds / 3600)))
        self.warnings.setText(", ".join(str(w // 60) for w in rule.warning_seconds))
        index = self.action_combo.findData(rule.action)
        if index >= 0:
            self.action_combo.setCurrentIndex(index)
        self.mode_combo.setCurrentIndex(0 if rule.mode == Mode.NORMAL else 1)
        if rule.schedule is not None:
            self.always.setChecked(False)
            days = rule.schedule.days
            if days is None or len(days) == 7:
                self._select_days("EVERYDAY")
            elif days == frozenset({"MON", "TUE", "WED", "THU", "FRI"}):
                self._select_days("WEEKDAYS")
            elif days == frozenset({"SAT", "SUN"}):
                self._select_days("WEEKENDS")
            else:
                self._select_days("CUSTOM")
                for token in days:
                    if token in self.day_boxes:
                        self.day_boxes[token].setChecked(True)
            if rule.schedule.windows:
                self.window_enabled.setChecked(True)
                self._clear_windows()
                for start, end in rule.schedule.windows:
                    self._add_window_row(
                        QTime(start.hour, start.minute), QTime(end.hour, end.minute)
                    )
        self._schedule_toggled()
        self._fill_game_processes()


    def _fill_game_processes(self) -> None:
        """Add the rest of a known game's processes to the extra list.

        Additive on purpose: what he typed stays, what he removed stays
        removed, and nothing is written twice.
        """
        if self.type_combo.currentData() != RuleType.GAME:
            return
        from app.core.detection.known import known_executables_for

        target = self.target.text().strip()
        known = known_executables_for(target)
        if not known:
            return
        current = [part.strip() for part in self.extra.text().split(",") if part.strip()]
        seen = {item.lower() for item in current}
        seen.add(target.lower())
        added = [exe for exe in known if exe.lower() not in seen]
        if not added:
            return
        merged = current + added
        self.extra.setText(", ".join(merged))
        covered = ", ".join([target, *merged])
        self.hint.setText(tr("re.covers_processes", count=len([target, *merged]),
                             list=covered))

    def _game_preset_chosen(self, index: int) -> None:
        preset = self.game_combo.itemData(index)
        if not isinstance(preset, dict):
            return
        executables = list(preset.get("executables") or ())
        if not executables:
            return
        self.type_combo.setCurrentIndex(self.type_combo.findData(RuleType.GAME))
        self.target.setText(str(executables[0]))
        self.extra.setText(", ".join(str(e) for e in executables[1:]))
        if self.name.text().strip() in ("", tr("re.title_new")):
            self.name.setText(str(preset.get("name") or preset.get("id")))
        self.hint.setText(
            tr("re.preset_hint", name=preset.get("name"), id=preset.get("id"))
            + _preset_caveat(str(preset.get("id")))
        )

    def _type_changed(self) -> None:
        rule_type: RuleType = self.type_combo.currentData()
        is_site = rule_type == RuleType.WEBSITE
        self.browse.setVisible(not is_site)
        self.browse.setEnabled(not is_site)
        self.extra.setEnabled(not is_site)
        self.game_combo.setVisible(not is_site and self.game_combo.count() > 1)
        self.target.setPlaceholderText(tr({
            RuleType.WEBSITE: "re.placeholder_site",
            RuleType.GAME: "re.placeholder_game",
            RuleType.APPLICATION: "re.placeholder_app",
        }[rule_type]))
        self.hint.setText(tr({
            RuleType.WEBSITE: "re.hint_website",
            RuleType.GAME: "re.hint_game",
            RuleType.APPLICATION: "re.hint_app",
        }[rule_type]))

        # actions valid for this type
        current = self.action_combo.currentData()
        self.action_combo.clear()
        if is_site:
            self.action_combo.addItem(tr("re.action_block_site"), Action.BLOCK)
            self.action_combo.addItem(tr("re.action_warn"), Action.WARN_ONLY)
        else:
            if rule_type == RuleType.GAME:
                self.action_combo.addItem(tr("re.action_wait"),
                                          Action.WAIT_FOR_SESSION_END)
            self.action_combo.addItem(tr("re.action_close"), Action.CLOSE)
            self.action_combo.addItem(tr("re.action_prevent"), Action.BLOCK)
            self.action_combo.addItem(tr("re.action_warn"), Action.WARN_ONLY)
        index = self.action_combo.findData(current) if current else -1
        if index >= 0:
            self.action_combo.setCurrentIndex(index)

    def _select_days(self, token: str) -> None:
        """Select a days-combo entry by its payload token (never by text)."""
        index = self.days_combo.findData(token)
        if index >= 0:
            self.days_combo.setCurrentIndex(index)

    def _schedule_toggled(self) -> None:
        enabled = not self.always.isChecked()
        for widget in (self.days_combo, self.window_enabled, self.custom_days,
                       self.windows_holder, self.add_window_button):
            widget.setEnabled(enabled)
        self.custom_days.setVisible(enabled and self.days_combo.currentData() == "CUSTOM")
        windows_visible = enabled and self.window_enabled.isChecked()
        self.windows_holder.setVisible(windows_visible)
        self.add_window_button.setVisible(windows_visible)

    # ------------------------------------------------------------- windows
    def _add_window_row(self, start: QTime | None = None,
                        end: QTime | None = None) -> None:
        """One editable "from - to" row (a schedule can have several)."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        start_edit = plain_field(QTimeEdit(start or QTime(18, 0)))
        end_edit = plain_field(QTimeEdit(end or QTime(22, 0)))
        for edit in (start_edit, end_edit):
            edit.setDisplayFormat("HH:mm")
            edit.setFixedHeight(getattr(self, "_field_height", 0)
                                or edit.sizeHint().height())
        remove = QPushButton("×")
        remove.setObjectName("WindowRemove")
        # A 28 px button with the base button padding has no room left for its
        # own glyph: the × was painted outside the button and the row showed an
        # empty box. The QSS rule for this name drops the padding.
        remove.setFixedSize(28, getattr(self, "_field_height", 0) or 28)
        remove.setToolTip(tr("re.remove_window"))
        layout.addWidget(start_edit)
        layout.addWidget(QLabel(tr("fmt.and")))
        layout.addWidget(end_edit)
        layout.addWidget(remove)
        layout.addStretch(1)
        self.windows_layout.addWidget(row)
        self.window_rows.append((row, start_edit, end_edit))
        remove.clicked.connect(lambda: self._remove_window_row(row))

    def _remove_window_row(self, row: QWidget) -> None:
        self.window_rows = [entry for entry in self.window_rows if entry[0] is not row]
        self.windows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()

    def _clear_windows(self) -> None:
        for row, _, _ in list(self.window_rows):
            self._remove_window_row(row)

    def _window_values(self) -> list[list[str]]:
        values: list[list[str]] = []
        for _, start_edit, end_edit in self.window_rows:
            start, end = start_edit.time(), end_edit.time()
            if start == end:
                raise ValueError(tr("re.err_window_order"))
            values.append([start.toString("HH:mm"), end.toString("HH:mm")])
        return values

    def _browse(self) -> None:
        start = os.environ.get("WINDIR", "") or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self, tr("re.pick_app_title"), start, tr("re.pick_app_filter")
        )
        if not path:
            return
        self.target.setText(os.path.basename(path).lower())
        if not self.name.text().strip():
            self.name.setText(os.path.splitext(os.path.basename(path))[0].title())

    # ------------------------------------------------------------------- save
    def _parse_warnings(self) -> tuple[int, ...]:
        raw = self.warnings.text().replace(";", ",")
        values: list[int] = []
        for chunk in raw.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            values.append(int(float(chunk) * 60) if "." in chunk else int(chunk) * 60)
        return tuple(sorted({v for v in values if v > 0}, reverse=True))

    def _schedule_payload(self) -> dict | None:
        if self.always.isChecked():
            return None
        # The combo stores its token as item data; reading `currentText()` here
        # compared translated labels (and indexed the tuple by a string), so
        # saving any rule with a schedule raised instead of saving.
        token = self.days_combo.currentData()
        if token == "CUSTOM":
            days = [t for t, box in self.day_boxes.items() if box.isChecked()]
            if not days:
                raise ValueError(tr("re.err_need_day"))
        else:
            days = token
        payload: dict = {"days": days}
        if self.window_enabled.isChecked():
            windows = self._window_values()
            if windows:
                payload["windows"] = windows
        return payload

    # -------------------------------------------------------------- import
    def _import_schedule(self) -> None:
        """Load a schedule file into this form (nothing is saved yet)."""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("re.import_title"), "", tr("import.filter")
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as handle:
                text = handle.read()
            schedules = parse_schedule_document(text, os.path.basename(path))
            schedule = self._pick_schedule(schedules)
        except (OSError, ValueError) as exc:
            self._show_error(str(exc))
            return
        self._apply_schedule(schedule)
        self.error.setVisible(False)

    def _pick_schedule(self, schedules):
        """Choose the entry this rule should get out of the file."""
        if ALL_RULES in schedules:
            return schedules[ALL_RULES]
        if len(schedules) == 1:
            return next(iter(schedules.values()))
        current = self.name.text().strip().lower()
        for key, schedule in schedules.items():
            if current and key.strip().lower() == current:
                return schedule
        raise ScheduleImportError(
            tr("re.import_multiple", names=", ".join(schedules))
        )

    def _apply_schedule(self, schedule) -> None:
        """Show a parsed schedule in the form's controls."""
        self.always.setChecked(schedule is None)
        self._clear_windows()
        if schedule is None:
            self.window_enabled.setChecked(False)
            self._add_window_row()
            self._schedule_toggled()
            return
        days = schedule.days
        if days is None or len(days) == 7:
            token = "EVERYDAY"
        elif days == frozenset({"MON", "TUE", "WED", "THU", "FRI"}):
            token = "WEEKDAYS"
        elif days == frozenset({"SAT", "SUN"}):
            token = "WEEKENDS"
        else:
            token = "CUSTOM"
        for day_token, box in self.day_boxes.items():
            box.setChecked(days is not None and day_token in days)
        self._select_days(token)
        if schedule.windows:
            self.window_enabled.setChecked(True)
            for start, end in schedule.windows:
                self._add_window_row(
                    QTime(start.hour, start.minute), QTime(end.hour, end.minute)
                )
        else:
            self.window_enabled.setChecked(False)
            self._add_window_row()
        self._schedule_toggled()

    #: Which control the message is about. The outline is the "where"; the
    #: message stays the "what", exactly as it was.
    _ERROR_FIELDS = {
        "re.err_need_target": ("target",),
        "re.err_need_name": ("name",),
        "re.err_need_limits": ("daily_minutes", "session_minutes", "weekly_hours"),
        "re.err_need_days": ("days_combo",),
        "re.err_need_day": ("day_chips",),
        "re.err_window_order": ("window_times",),
    }

    def _error_widgets(self, message: str) -> list:
        """The controls this message is about, by matching the catalog text."""
        for key, names in self._ERROR_FIELDS.items():
            if tr(key) != message:
                continue
            found = []
            for name in names:
                if name == "day_chips":
                    found.extend(self.day_boxes.values())
                elif name == "window_times":
                    for _holder, start, end in self.window_rows:
                        found.extend([start, end])
                else:
                    widget = getattr(self, name, None)
                    if widget is not None:
                        found.append(widget)
            return found
        return []

    def _clear_marks(self, *_args) -> None:
        """Any edit clears the outline: the message stops being about it."""
        for widget in self._marked:
            mark_invalid(widget, False)
        self._marked = []

    def _mark_for(self, message: str) -> None:
        self._clear_marks()
        self._marked = self._error_widgets(message)
        for widget in self._marked:
            mark_invalid(widget, True)

    def _connect_marks(self) -> None:
        """Wire every edit that should clear the red outline."""
        for signal in (self.target.textChanged, self.name.textChanged,
                       self.daily_minutes.valueChanged,
                       self.session_minutes.valueChanged,
                       self.weekly_hours.valueChanged):
            signal.connect(self._clear_marks)
        for toggle in (self.daily_enabled, self.session_enabled, self.weekly_enabled):
            toggle.toggled.connect(self._clear_marks)
        for chip in self.day_boxes.values():
            chip.toggled.connect(self._clear_marks)

    def _show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.setVisible(True)
        self._mark_for(message)

    def rule(self) -> Rule:
        """Build the Rule from the form (raises ValueError when invalid)."""
        rule_type: RuleType = self.type_combo.currentData()
        target = self.target.text().strip()
        if not target:
            raise ValueError(tr("re.err_need_target"))
        if not self.name.text().strip():
            raise ValueError(tr("re.err_need_name"))

        daily = self.daily_minutes.value() * 60 if self.daily_enabled.isChecked() else None
        session = (self.session_minutes.value() * 60
                   if self.session_enabled.isChecked() else None)
        weekly = (self.weekly_hours.value() * 3600
                  if self.weekly_enabled.isChecked() else None)
        if daily is None and session is None and weekly is None:
            raise ValueError(tr("re.err_need_limits"))

        extra = tuple(
            part.strip() for part in self.extra.text().split(",") if part.strip()
        )
        kwargs = dict(
            name=self.name.text().strip(),
            type=rule_type,
            target=target,
            action=self.action_combo.currentData(),
            mode=self.mode_combo.currentData(),
            daily_limit_seconds=daily,
            session_limit_seconds=session,
            weekly_limit_seconds=weekly,
            warning_seconds=self._parse_warnings(),
            schedule=self._schedule_payload(),
            enabled=self.existing.enabled if self.existing else True,
            id=self.existing.id if self.existing else None,
        )
        if rule_type == RuleType.WEBSITE:
            kwargs["domain"] = target
        else:
            kwargs["executable"] = target
            kwargs["extra_executables"] = extra
        return Rule(**kwargs)  # validation happens here, on purpose

    def _save(self) -> None:
        try:
            rule = self.rule()
        except ValueError as exc:
            self._show_error(str(exc))
            return
        # Store first, confirm second. A store that fails leaves the dialog
        # open with the reason on the same line the validation uses, so the
        # rule he just typed is still there to fix instead of vanishing.
        if self.store is not None:
            try:
                stored = self.store(rule)
            except Exception as exc:  # noqa: BLE001 - any store failure is his to see
                log.warning("Storing a rule failed.", exc_info=True)
                self.error.setText(tr("re.store_failed", error=str(exc)))
                self.error.setVisible(True)
                return
            self.stored_rule = stored if isinstance(stored, Rule) else rule
        else:
            self.stored_rule = rule
        self.error.setVisible(False)
        from app.ui.viewmodel import action_label

        QMessageBox.information(
            self, tr("re.saved_title"),
            tr(
                "re.saved_body",
                name=rule.name,
                type=tr(f"type.{rule.type.value.lower()}"),
                target=rule.target,
                daily=self._minutes_text(rule.daily_limit_seconds),
                session=self._minutes_text(rule.session_limit_seconds),
                weekly=(f"{rule.weekly_limit_seconds // 3600}h"
                        if rule.weekly_limit_seconds else tr("re.none")),
                action=action_label(rule),
                mode=(tr("re.mode_strict_short") if rule.mode == Mode.STRICT
                      else tr("re.mode_normal_short")),
            ),
        )
        self.accept()

    @staticmethod
    def _minutes_text(seconds: int | None) -> str:
        if seconds is None:
            return tr("re.none")
        return tr("re.minutes", minutes=seconds // 60)
