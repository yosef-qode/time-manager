"""Settings dialog: language, pairing token, monitoring, startup, backup."""

from __future__ import annotations

import logging
import threading

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal

from app import __version__
from app.config.settings import IPC_DEFAULT_PORT, load_settings, save_settings
from app.core import update as update_mod
from app.core.study.pomodoro import PRESETS
from app.i18n import current_language, tr
from app.service import AgentService

log = logging.getLogger(__name__)
from app.ui.qt.appearance import appearance_manager, apply_theme_for, theme_choices
from app.ui.qt.confirm import (ASK_RULE_KEY, ASK_SCHEDULE_KEY, set_asking,
                               should_ask)
from app.ui.qt.language import (apply_language_for, language_choices,
                                language_manager)
from app.ui.qt.fonts import available as fonts_available
from app.ui.qt.widgets import (ComboBox, match_input_height,
                               plain_field)
from app.ui.viewmodel import (
    LINK_BUSY,
    LINK_MISSING,
    format_duration,
    link_failure,
)


def _hint(text: str) -> QLabel:
    widget = QLabel(text)
    widget.setObjectName("Hint")
    widget.setWordWrap(True)
    return widget


def _form(box: QGroupBox) -> QFormLayout:
    """One shape for every group on this page.

    The page is read top to bottom, so the rows need a rhythm: the same gutter
    inside every box, the same space between a label and its control, and the
    same 8 px between rows. Qt's defaults gave each box its own metrics, which
    is why the labels did not line up from one group to the next.
    """
    layout = QFormLayout(box)
    layout.setContentsMargins(14, 16, 14, 12)
    layout.setHorizontalSpacing(14)
    layout.setVerticalSpacing(8)
    layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
    layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    return layout


def _say(widget: QLabel, text: str, role: str = "") -> None:
    """Set a message and its severity; the stylesheet owns the colour."""
    widget.setText(text)
    widget.setProperty("role", role)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class SettingsPage(QWidget):
    """Settings as a page inside the main window, not a window of its own.

    He asked for it plainly: settings should not open in a separate window. The
    form is the same form; what changed is where it lives and what its second
    button means. Save stays, because a page that applies as you type would
    surprise him mid-form. Close is gone: a page has no window to close, and
    "Back to dashboard" is the honest version of what the button was for.
    """

    # Carries a newer release up to the main window, which owns the download.
    update_available = Signal(object)
    #: He wants the dashboard again: the window decides what that means.
    back_requested = Signal()
    #: Every plan and sitting was just deleted: the window refreshes its screens.
    study_cleared = Signal()
    # (kind, version, release) - kind is "newer", "current" or "failed".
    update_checked = Signal(object)

    def __init__(self, service: AgentService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        # Wide enough for a full sentence of hint text without the column
        # folding every four words, and tall enough to show the study groups
        # together instead of one at a time.
        self.setMinimumSize(560, 420)
        # 640 wide, not 600: the monitoring rows need 595 px of form, and at
        # 600 the page grew a horizontal scrollbar that cut the end off every
        # hint sentence.
        self.resize(640, 720)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(12)
        # The page carries its own heading: a screen inside the window needs to
        # say what it is without a title bar doing it.
        self.page_title = QLabel()
        self.page_title.setObjectName("Title")
        outer.addWidget(self.page_title)

        # Scroll on short screens instead of pushing Save off-screen (same
        # treatment as the rule editor).
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._content = QWidget()
        self._form_column = QVBoxLayout(self._content)
        self._form_column.setContentsMargins(0, 0, 0, 0)
        self._form_column.setSpacing(12)
        scroll.setWidget(self._content)

        # ----------------------------------------------------------- language
        self.language_box = QGroupBox()
        language_form = _form(self.language_box)
        self.language_combo = ComboBox()
        for code, name in language_choices():
            self.language_combo.addItem(name, code)
        index = self.language_combo.findData(current_language())
        if index >= 0:
            self.language_combo.setCurrentIndex(index)
        # Live switch: the dialog (and the whole app) re-labels immediately,
        # so the user sees exactly what they are choosing.
        self.language_combo.currentIndexChanged.connect(self._language_chosen)
        self.language_label = QLabel()
        language_form.addRow(self.language_label, self.language_combo)
        self.language_hint = _hint(tr("set.language_hint"))
        language_form.addRow("", self.language_hint)
        self._form_column.addWidget(self.language_box)

        # -------------------------------------------------------- appearance
        self.appearance_box = QGroupBox()
        appearance_form = _form(self.appearance_box)
        self.theme_combo = ComboBox()
        for choice in theme_choices():
            self.theme_combo.addItem(tr(f"set.theme_{choice}"), choice)
        index = self.theme_combo.findData(appearance_manager().choice())
        if index >= 0:
            self.theme_combo.setCurrentIndex(index)
        # Live switch, like the language combo: the whole app repaints as you
        # pick, so the choice is visible before it is saved.
        self.theme_combo.currentIndexChanged.connect(self._theme_chosen)
        self._theme_label = QLabel()
        appearance_form.addRow(self._theme_label, self.theme_combo)
        self.theme_hint = _hint(tr("set.theme_hint"))
        appearance_form.addRow("", self.theme_hint)
        # What a bar on the statistics screen is measured against, besides the
        # longest bar on its own list: the day, and this machine's uptime.
        self.show_day_share = QCheckBox()
        self.show_day_share.setChecked(
            bool(service.db.get_setting("stats_show_day_share", True)))
        self.show_day_share.toggled.connect(
            lambda on: service.db.set_setting("stats_show_day_share", bool(on)))
        self._day_share_label = QLabel()
        appearance_form.addRow(self._day_share_label, self.show_day_share)
        self.show_uptime_share = QCheckBox()
        self.show_uptime_share.setChecked(
            bool(service.db.get_setting("stats_show_uptime_share", True)))
        self.show_uptime_share.toggled.connect(
            lambda on: service.db.set_setting("stats_show_uptime_share", bool(on)))
        self._uptime_share_label = QLabel()
        appearance_form.addRow(self._uptime_share_label, self.show_uptime_share)
        self._form_column.addWidget(self.appearance_box)

        # ------------------------------------------------------ monitoring
        self.monitor_box = QGroupBox()
        form = _form(self.monitor_box)
        self.interval = plain_field(QSpinBox())
        self.interval.setRange(1, 60)
        self.interval.setSuffix(tr("set.suffix_seconds"))
        # The engine reads this from the database, so the dialog reads and
        # writes it there too. It used to write config.json, which nothing
        # read, so the control silently did nothing.
        self.interval.setValue(int(self._setting("monitoring_interval", 1.0) or 1.0))
        self._interval_label = QLabel()
        form.addRow(self._interval_label, self.interval)

        # How a sitting deals with an app outside its allow-list. Two explicit
        # choices, Strict close first: it is the default for every profile,
        # including one stored before the choice existed.
        self.study_mode = ComboBox()
        self.study_mode.addItem("", "strict_close")
        self.study_mode.addItem("", "overlay")
        current_mode = getattr(service, "study_mode", lambda: None)()
        index = self.study_mode.findData(getattr(current_mode, "value", "strict_close"))
        self.study_mode.setCurrentIndex(max(0, index))
        self._study_mode_label = QLabel()
        form.addRow(self._study_mode_label, self.study_mode)

        self.foreground_only = QCheckBox()
        self.foreground_only.setChecked(bool(self._setting("enforce_foreground_only", True)))
        form.addRow("", self.foreground_only)

        self.grace = plain_field(QSpinBox())
        self.grace.setRange(0, 60)
        self.grace.setSuffix(tr("set.suffix_seconds"))
        self.grace.setValue(int(self._setting("background_grace_seconds", 5) or 5))
        self._grace_label = QLabel()
        form.addRow(self._grace_label, self.grace)

        self.idle = plain_field(QSpinBox())
        self.idle.setRange(0, 3600)
        self.idle.setSuffix(tr("set.suffix_seconds"))
        self.idle.setValue(int(self._setting("idle_grace_seconds", 0) or 0))
        self._idle_label = QLabel()
        form.addRow(self._idle_label, self.idle)

        self.browser_foreground = QCheckBox()
        self.browser_foreground.setChecked(bool(self._setting("require_browser_foreground", True)))
        form.addRow("", self.browser_foreground)

        self.close_timeout = plain_field(QSpinBox())
        self.close_timeout.setRange(0, 60)
        self.close_timeout.setSuffix(tr("set.suffix_seconds"))
        self.close_timeout.setValue(int(self._setting("graceful_close_timeout_seconds", 6) or 6))
        self._close_label = QLabel()
        form.addRow(self._close_label, self.close_timeout)
        self._form_column.addWidget(self.monitor_box)

        # ------------------------------------------------------- browser link
        self.browser_box = QGroupBox()
        browser_layout = _form(self.browser_box)

        self.port = plain_field(QSpinBox())
        self.port.setRange(1024, 65535)
        self.port.setValue(int(self._setting("ipc_port", IPC_DEFAULT_PORT)
                              or IPC_DEFAULT_PORT))
        # The field used to be a promise the page did not keep: it showed one
        # number while the agent listened on another, and he paired the
        # extension with the wrong one. It now applies as he changes it, so
        # the field and the line under it always agree.
        #: The last refusal from a port move, so Copy can refuse in turn.
        self._port_note = ""
        self._port_timer = QTimer(self)
        self._port_timer.setSingleShot(True)
        self._port_timer.setInterval(400)
        self._port_timer.timeout.connect(self._apply_port)
        self.port.valueChanged.connect(lambda _value: self._port_timer.start())
        # Leaving the field (Enter or Tab) applies it now rather than waiting
        # out the debounce: the shorter the window where the field and the
        # server disagree, the less there is to misread.
        self.port.editingFinished.connect(self._apply_port)
        self._port_label = QLabel()
        browser_layout.addRow(self._port_label, self.port)

        token_row = QHBoxLayout()
        self.token = QLineEdit(service.token)
        self.token.setReadOnly(True)
        self.token.setEchoMode(QLineEdit.Password)
        token_row.addWidget(self.token, 1)
        self.reveal = QPushButton()
        self.reveal.setObjectName("Ghost")
        self.reveal.setCheckable(True)
        self.reveal.toggled.connect(self._toggle_token)
        token_row.addWidget(self.reveal)
        self.copy_button = QPushButton()
        self.copy_button.setObjectName("Ghost")
        self.copy_button.clicked.connect(self._copy_token)
        token_row.addWidget(self.copy_button)
        holder = QWidget()
        holder.setLayout(token_row)
        self._token_label = QLabel()
        browser_layout.addRow(self._token_label, holder)

        self.regenerate = QPushButton()
        self.regenerate.setObjectName("Ghost")
        self.regenerate.clicked.connect(self._regenerate)
        browser_layout.addRow("", self.regenerate)

        # Pairing is manual, so the three things the extension needs are shown
        # together and can be copied together, and the row says whether the
        # link is actually listening rather than leaving that to the extension.
        self.copy_pairing = QPushButton()
        self.copy_pairing.setObjectName("Ghost")
        self.copy_pairing.clicked.connect(self._copy_pairing)
        browser_layout.addRow("", self.copy_pairing)
        self.link_state = _hint("")
        browser_layout.addRow("", self.link_state)
        self.pairing_hint = _hint("")
        browser_layout.addRow("", self.pairing_hint)

        self.browser_hint = _hint(tr("set.hint"))
        browser_layout.addRow("", self.browser_hint)
        self._form_column.addWidget(self.browser_box)

        # ------------------------------------------------------------ general
        self.general_box = QGroupBox()
        general_form = _form(self.general_box)
        self.startup = QCheckBox()
        self.startup.setChecked(bool(service.settings.launch_at_startup))
        general_form.addRow("", self.startup)

        # The portable build's Start-menu entry. On by default, per-user only,
        # and switching it off removes the shortcut rather than forgetting it.
        self.start_menu = QCheckBox()
        self.start_menu.setChecked(bool(
            getattr(service.settings, "start_menu_shortcut", True)))
        self.start_menu.toggled.connect(self._save_start_menu)
        general_form.addRow("", self.start_menu)

        # The desktop icon, kept the same way: the app writes it on every
        # launch, so an update cannot leave it pointing at a folder that is
        # gone, and turning it off removes it instead of forgetting it.
        self.desktop_shortcut = QCheckBox()
        self.desktop_shortcut.setChecked(bool(
            getattr(service.settings, "desktop_shortcut", True)))
        self.desktop_shortcut.toggled.connect(self._save_desktop_shortcut)
        general_form.addRow("", self.desktop_shortcut)

        # Where the profile actually is. Shown, not just logged: the one
        # question a "it forgot my settings" report has to answer is which
        # folder the app opened, and now he can read it off this screen.
        try:
            from app.config.settings import profile_dir

            self.profile_label = QLabel(str(profile_dir()))
        except Exception:  # noqa: BLE001 - a path must not break the dialog
            self.profile_label = QLabel("")
        self.profile_label.setObjectName("Hint")
        self.profile_label.setWordWrap(True)
        self.profile_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        general_form.addRow(self.profile_label)

        self.font_combo = ComboBox()
        self._font_keys: list[str] = []
        for key, label in fonts_available():
            self._font_keys.append(key)
            self.font_combo.addItem(label or tr("set.font_default"), key)
        saved_font = str(self._setting("ui_font", "") or "")
        if saved_font in self._font_keys:
            self.font_combo.setCurrentIndex(self._font_keys.index(saved_font))
        self.font_combo.currentIndexChanged.connect(self._apply_font)
        self._font_label = QLabel()
        general_form.addRow(self._font_label, self.font_combo)

        self.notifications = QCheckBox()
        self.notifications.setChecked(bool(self._setting("notifications_enabled", True)))
        general_form.addRow("", self.notifications)

        backup_row = QHBoxLayout()
        self.backup_button = QPushButton()
        self.backup_button.setObjectName("Ghost")
        self.backup_button.clicked.connect(self._backup)
        backup_row.addWidget(self.backup_button)
        open_profile = QLineEdit(str(service.db_path.parent))
        open_profile.setReadOnly(True)
        backup_row.addWidget(open_profile, 1)
        backup_holder = QWidget()
        backup_holder.setLayout(backup_row)
        self._data_label = QLabel()
        general_form.addRow(self._data_label, backup_holder)
        self._form_column.addWidget(self.general_box)

        # ---------------------------------------------------------- study data
        # It lives here, beside Back up now, because this is where data is
        # managed and the backup it takes is right next to the button that
        # takes backups by hand. The Sessions page shows sittings, not the
        # whole study side, so a wipe would be half-explained there.
        self.study_data_box = QGroupBox()
        study_form = _form(self.study_data_box)
        self.wipe_study_button = QPushButton()
        self.wipe_study_button.setObjectName("Danger")
        self.wipe_study_button.clicked.connect(self._wipe_study)
        study_form.addRow("", self.wipe_study_button)
        self.wipe_study_hint = _hint(tr("set.wipe_study_hint"))
        study_form.addRow("", self.wipe_study_hint)
        self._form_column.addWidget(self.study_data_box)

        # ------------------------------------------------------ study books
        # What each subject opens, with the one button that changes it. The
        # same choice sits in a sitting's editor, but a book belongs to the
        # subject and not to the sitting, so it gets a home of its own instead
        # of only living inside a dialog he has to open a sitting to reach.
        self.books_box = QGroupBox()
        books_form = _form(self.books_box)
        self.books_holder = QWidget()
        self.books_layout = QVBoxLayout(self.books_holder)
        self.books_layout.setContentsMargins(0, 0, 0, 0)
        self.books_layout.setSpacing(6)
        books_form.addRow("", self.books_holder)
        self.books_none = _hint("")
        books_form.addRow("", self.books_none)
        self._form_column.addWidget(self.books_box)

        # ---------------------------------------------------------- study sound
        self.sound_box = QGroupBox()
        sound_form = _form(self.sound_box)
        self.sound_enabled = QCheckBox()
        self.sound_enabled.setChecked(service.study_sound_enabled())
        self.sound_enabled.toggled.connect(self._toggle_sound)
        sound_form.addRow("", self.sound_enabled)
        sound_row = QHBoxLayout()
        self.sound_choose = QPushButton()
        self.sound_choose.setObjectName("Ghost")
        self.sound_choose.clicked.connect(self._choose_sound)
        sound_row.addWidget(self.sound_choose)
        stored = service.study_sound_path()
        self.sound_path = QLineEdit("" if service.study_sound_is_builtin() else stored)
        self.sound_path.setReadOnly(True)
        sound_row.addWidget(self.sound_path, 1)
        self.sound_builtin = QPushButton()
        self.sound_builtin.setObjectName("Ghost")
        self.sound_builtin.clicked.connect(self._use_builtin_sound)
        sound_row.addWidget(self.sound_builtin)
        # Hearing it before a sitting starts is the whole point of choosing a
        # sound: this plays the current choice for a few seconds, whether or
        # not the study-sound switch is on, because its job is choosing.
        self.sound_test = QPushButton()
        self.sound_test.setObjectName("Ghost")
        self.sound_test.clicked.connect(self._test_sound)
        sound_row.addWidget(self.sound_test)
        self._test_player = None
        #: The player's output, and an effect's own object: kept on the dialog
        #: so neither is collected while it is playing.
        self._test_audio = None
        self._test_effect = None
        self._test_timer = QTimer(self)
        self._test_timer.setSingleShot(True)
        self._test_timer.timeout.connect(self._stop_test_sound)
        sound_holder = QWidget()
        sound_holder.setLayout(sound_row)
        self._sound_label = QLabel()
        sound_form.addRow(self._sound_label, sound_holder)
        self.sound_hint = _hint("")
        sound_form.addRow("", self.sound_hint)
        self._form_column.addWidget(self.sound_box)

        # ------------------------------------------------- study pause + cycle
        self.cycle_box = QGroupBox()
        cycle_form = _form(self.cycle_box)

        self.pause_after = plain_field(QSpinBox())
        self.pause_after.setRange(0, 240)
        self.pause_after.setValue(service.study_away_pause_seconds() // 60)
        self.pause_after.valueChanged.connect(self._save_pause_after)
        self._pause_label = QLabel()
        cycle_form.addRow(self._pause_label, self.pause_after)
        self.pause_hint = _hint("")
        cycle_form.addRow("", self.pause_hint)

        # The queue: a sitting that starts late keeps its full length, and the
        # next one begins when it ends. Off by default, so every existing
        # profile keeps the fixed windows it has.
        self.sequence_sessions = QCheckBox()
        self.sequence_sessions.setChecked(service.study_sessions_in_sequence())
        self.sequence_sessions.toggled.connect(self._save_sequence)
        cycle_form.addRow("", self.sequence_sessions)
        self.sequence_hint = _hint("")
        cycle_form.addRow("", self.sequence_hint)

        # Catch-up: yesterday's unstarted sittings stay reachable today. Off by
        # default, like the queue, so a profile that never touches it keeps the
        # behaviour it has.
        self.catch_up = QCheckBox()
        self.catch_up.setChecked(service.study_catch_up_yesterday())
        self.catch_up.toggled.connect(self._save_catch_up)
        cycle_form.addRow("", self.catch_up)
        self.catch_up_hint = _hint("")
        cycle_form.addRow("", self.catch_up_hint)

        config = service.study_pomodoro()
        self.pomodoro_enabled = QCheckBox()
        self.pomodoro_enabled.setChecked(config.enabled)
        self.pomodoro_enabled.toggled.connect(self._save_cycle)
        cycle_form.addRow("", self.pomodoro_enabled)

        self.work_minutes = plain_field(QSpinBox())
        self.work_minutes.setRange(1, 24 * 60)
        self.work_minutes.setValue(config.work_minutes)
        self.work_minutes.valueChanged.connect(self._save_cycle)
        self._work_label = QLabel()
        cycle_form.addRow(self._work_label, self.work_minutes)

        self.break_minutes = plain_field(QSpinBox())
        self.break_minutes.setRange(1, 24 * 60)
        self.break_minutes.setValue(config.break_minutes)
        self.break_minutes.valueChanged.connect(self._save_cycle)
        self._break_label = QLabel()
        cycle_form.addRow(self._break_label, self.break_minutes)

        quick_row = QHBoxLayout()
        self.quick_buttons: list[QPushButton] = []
        for label, (work, rest) in PRESETS.items():
            button = QPushButton(label)
            button.setObjectName("Ghost")
            button.clicked.connect(
                lambda _checked=False, w=work, r=rest: self._use_quick_split(w, r)
            )
            quick_row.addWidget(button)
            self.quick_buttons.append(button)
        quick_holder = QWidget()
        quick_holder.setLayout(quick_row)
        self._quick_label = QLabel()
        cycle_form.addRow(self._quick_label, quick_holder)

        self.cycle_hint = _hint("")
        cycle_form.addRow("", self.cycle_hint)
        self._form_column.addWidget(self.cycle_box)

        # ------------------------------------------------- strict protection
        self.protect_box = QGroupBox()
        protect_form = _form(self.protect_box)
        self.watchdog = QCheckBox()
        self._watchdog_initial = self.watchdog.isChecked()
        self.watchdog.setChecked(bool(service.settings.strict_watchdog))
        self.watchdog.setEnabled(service.watchdog.available)
        protect_form.addRow("", self.watchdog)
        self.protect_hint = _hint("")
        protect_form.addRow("", self.protect_hint)
        self._form_column.addWidget(self.protect_box)

        # ---------------------------------------------------------- confirmations
        # Deleting has no undo, so asking is the default. Both switches live
        # here so the question can come back without editing a file.
        self.confirm_box = QGroupBox()
        confirm_form = _form(self.confirm_box)
        self.confirm_rule = QCheckBox()
        self.confirm_rule.setChecked(should_ask(service.db, ASK_RULE_KEY))
        self.confirm_rule.toggled.connect(
            lambda on: set_asking(service.db, ASK_RULE_KEY, on))
        confirm_form.addRow("", self.confirm_rule)
        self.confirm_schedule = QCheckBox()
        self.confirm_schedule.setChecked(should_ask(service.db, ASK_SCHEDULE_KEY))
        self.confirm_schedule.toggled.connect(
            lambda on: set_asking(service.db, ASK_SCHEDULE_KEY, on))
        confirm_form.addRow("", self.confirm_schedule)
        self.confirm_hint = _hint(tr("set.confirm_hint"))
        confirm_form.addRow("", self.confirm_hint)
        self._form_column.addWidget(self.confirm_box)

        # --------------------------------------------------------------- updates
        # The bar at the top of the window only appears when something is
        # newer, so a check that found nothing looked exactly like a check that
        # never ran. This row runs the check on demand and always answers in
        # words: what he is on, and what is out there.
        self.updates_box = QGroupBox()
        updates_form = _form(self.updates_box)
        self.update_check = QPushButton()
        self.update_check.setObjectName("Ghost")
        self.update_check.clicked.connect(self.check_updates)
        # The button sits at the reading edge instead of stretching across the
        # form: a control the width of the page reads as a field, not a button.
        check_row = QWidget()
        check_line = QHBoxLayout(check_row)
        check_line.setContentsMargins(0, 0, 0, 0)
        check_line.addWidget(self.update_check)
        check_line.addStretch(1)
        self._check_label = QLabel()
        updates_form.addRow(self._check_label, check_row)
        self.update_status = _hint("")
        updates_form.addRow("", self.update_status)
        self._form_column.addWidget(self.updates_box)
        self._checking = False
        self._latest_version = ""
        self._update_checked_once = False
        self.update_checked.connect(self._show_update_result)

        # -------------------------------------------------------- diagnostics
        # Every platform call in the app returns a safe default instead of
        # raising - right for the monitor loop, wrong for the person using it,
        # because a call that could not answer looked exactly like one that
        # answered "nothing". 1.8.29's idle reader was broken for months that
        # way. This row runs the real calls and says which one failed.
        self.health_box = QGroupBox()
        health_form = _form(self.health_box)
        self.health_run = QPushButton()
        self.health_run.setObjectName("Ghost")
        self.health_run.clicked.connect(self.run_health_checks)
        health_row = QWidget()
        health_line = QHBoxLayout(health_row)
        health_line.setContentsMargins(0, 0, 0, 0)
        health_line.addWidget(self.health_run)
        health_line.addStretch(1)
        health_form.addRow("", health_row)
        self.health_intro = _hint(tr("health.intro"))
        health_form.addRow("", self.health_intro)
        self.health_lines = _hint("")
        self.health_lines.setWordWrap(True)
        health_form.addRow("", self.health_lines)
        self._form_column.addWidget(self.health_box)
        self._health: list = []

        # ---------------------------------------------------------- sections
        # The page had grown into one column long enough that finding a setting
        # was scrolling. It is sections now: the list on the reading edge, one
        # section on screen, and a back button that walks back through the ones
        # he has already been in.
        self._sections = (
            ("appearance", "set.section_appearance",
             (self.language_box, self.appearance_box)),
            ("monitoring", "set.section_monitoring",
             (self.monitor_box, self.general_box)),
            ("study", "set.section_study",
             (self.cycle_box, self.books_box, self.sound_box, self.study_data_box)),
            ("protection", "set.section_protection",
             (self.protect_box, self.confirm_box)),
            ("browser", "set.section_browser", (self.browser_box,)),
            ("updates", "set.section_updates", (self.updates_box, self.health_box)),
        )
        self.section_stack = QStackedWidget()
        self.section_buttons: dict[str, QPushButton] = {}
        self._history: list[str] = []
        self._section = ""

        nav = QWidget()
        nav.setObjectName("SectionNav")
        nav_layout = QVBoxLayout(nav)
        nav_layout.setContentsMargins(0, 0, 12, 0)
        nav_layout.setSpacing(4)
        for key, _title_key, boxes in self._sections:
            page = QWidget()
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 0, 6, 0)
            page_layout.setSpacing(0)
            page_scroll = QScrollArea()
            page_scroll.setWidgetResizable(True)
            page_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            holder = QWidget()
            holder_layout = QVBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.setSpacing(12)
            for box in boxes:
                holder_layout.addWidget(box)
            holder_layout.addStretch(1)
            page_scroll.setWidget(holder)
            page_layout.addWidget(page_scroll)
            self.section_stack.addWidget(page)
            button = QPushButton()
            button.setObjectName("NavItem")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, k=key: self.show_section(k))
            self.section_buttons[key] = button
            nav_layout.addWidget(button)
        nav_layout.addStretch(1)

        self.section_back = QPushButton()
        self.section_back.setObjectName("Ghost")
        self.section_back.setCursor(Qt.PointingHandCursor)
        self.section_back.clicked.connect(self.go_back_section)
        self.section_back.setEnabled(False)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.section_back)
        top.addStretch(1)
        content_layout.addLayout(top)
        content_layout.addWidget(self.section_stack, 1)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(nav, 0)
        row.addWidget(content, 1)
        outer.addLayout(row, 1)

        self.message = QLabel()
        self.message.setObjectName("Hint")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)

        # Same height for every field here too, so the two dialogs match.
        match_input_height(
            self.token,
            self.language_combo, self.theme_combo, self.interval, self.grace,
            self.idle, self.close_timeout, self.port, open_profile,
            self.sound_path,
        )

        # Save stays; the second button navigates instead of dismissing.
        self.buttons = QDialogButtonBox()
        self.save_button = self.buttons.addButton(
            tr("dlg.save"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.save_button.setObjectName("Primary")
        self.back_button = self.buttons.addButton(
            tr("set.back_to_dashboard"), QDialogButtonBox.ButtonRole.RejectRole)
        self.back_button.setObjectName("Ghost")
        self.save_button.clicked.connect(self._save)
        self.back_button.clicked.connect(self.back_requested.emit)
        outer.addWidget(self.buttons)

        # Re-label when the language changes from anywhere (this dialog, the
        # header globe or the tray menu) while the dialog is open.
        language_manager().changed.connect(self._on_language_changed)
        appearance_manager().changed.connect(self._on_theme_changed)
        self.retranslate_ui()
        self.show_section("appearance")

    # ------------------------------------------------------- language switch
    def _language_chosen(self) -> None:
        code = self.language_combo.currentData()
        if code and code != current_language():
            apply_language_for(self.service, code)

    # ------------------------------------------------------------- sections
    def show_section(self, key: str, *, remember: bool = True) -> None:
        """Put one section on screen, and remember where he came from."""
        keys = [item[0] for item in self._sections]
        if key not in keys:
            key = keys[0]
        if key == self._section:
            return
        if remember and self._section:
            self._history.append(self._section)
        self._section = key
        self.section_stack.setCurrentIndex(keys.index(key))
        for name, button in self.section_buttons.items():
            button.setChecked(name == key)
        self.section_back.setEnabled(bool(self._history))

    def go_back_section(self) -> None:
        """The back arrow: the section he was in before this one."""
        if not self._history:
            return
        self.show_section(self._history.pop(), remember=False)
        self.section_back.setEnabled(bool(self._history))

    def section(self) -> str:
        return self._section

    def _theme_chosen(self) -> None:
        choice = self.theme_combo.currentData()
        if choice and choice != appearance_manager().choice():
            apply_theme_for(self.service, choice)

    def _on_theme_changed(self, _palette: str) -> None:
        choice = appearance_manager().choice()
        index = self.theme_combo.findData(choice)
        if index >= 0 and index != self.theme_combo.currentIndex():
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(index)
            self.theme_combo.blockSignals(False)
        self.retranslate_ui()

    def _on_language_changed(self, code: str) -> None:
        index = self.language_combo.findData(code)
        if index >= 0 and index != self.language_combo.currentIndex():
            self.language_combo.blockSignals(True)
            self.language_combo.setCurrentIndex(index)
            self.language_combo.blockSignals(False)
        self.retranslate_ui()

    def _refresh_books(self) -> None:
        """One row per subject: its document, and the button that changes it."""
        while self.books_layout.count():
            item = self.books_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        try:
            rows = self.service.study_books()
        except Exception:  # noqa: BLE001 - a settings screen must still open
            log.warning("Could not list the subject books.", exc_info=True)
            rows = []
        self.books_none.setVisible(not rows)
        for subject, name in rows:
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(6)
            words = QWidget()
            stack = QVBoxLayout(words)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(0)
            title = QLabel(subject)
            title.setWordWrap(True)
            stack.addWidget(title)
            if name:
                # The file gets its own line under the subject: on one line the
                # Arabic name and the Latin extension fight over the dot.
                # A right-to-left mark first: without it a Latin-only file
                # name is laid out as an LTR paragraph and jumps to the wrong
                # edge of the row.
                detail = QLabel("\u200f" + name)
                detail.setObjectName("CardSub")
                detail.setWordWrap(True)
                stack.addWidget(detail)
            button = QPushButton(
                tr("set.study_book_change") if name else tr("set.study_book_choose")
            )
            button.setObjectName("Ghost")
            button.clicked.connect(
                lambda _checked=False, s=subject: self._change_book(s)
            )
            line.addWidget(words, 1)
            line.addWidget(button)
            self.books_layout.addWidget(row)

    def _change_book(self, subject: str) -> None:
        """Ask for a new PDF for this subject; the copy replaces the old one."""
        from app.ui.qt.session_editor import BookPicker

        try:
            chosen = BookPicker(self.service).choose(subject, self)
        except Exception as exc:  # noqa: BLE001 - LibraryError is a sentence
            QMessageBox.warning(self, tr("set.group_study_books"), str(exc))
            return
        if chosen:
            self._refresh_books()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(tr("set.title"))
        if hasattr(self, "page_title"):
            self.page_title.setText(tr("set.title"))
        if hasattr(self, "save_button"):
            self.save_button.setText(tr("dlg.save"))
            self.back_button.setText(tr("set.back_to_dashboard"))
        self.language_box.setTitle(tr("set.group_language"))
        self.language_label.setText(tr("set.language"))
        self.language_hint.setText(tr("set.language_hint"))

        self.appearance_box.setTitle(tr("set.group_appearance"))
        self._theme_label.setText(tr("set.theme"))
        self.theme_hint.setText(tr("set.theme_hint"))
        current = self.theme_combo.currentIndex()
        for index in range(self.theme_combo.count()):
            choice = self.theme_combo.itemData(index)
            self.theme_combo.setItemText(index, tr(f"set.theme_{choice}"))
        self.theme_combo.setCurrentIndex(current)

        self.monitor_box.setTitle(tr("set.group_monitoring"))
        self._interval_label.setText(tr("set.check_every"))
        self.foreground_only.setText(tr("set.foreground_only"))
        self._grace_label.setText(tr("set.grace"))
        self._idle_label.setText(tr("set.idle"))
        self.idle.setSpecialValueText(tr("set.idle_off"))
        for spin in (self.interval, self.grace, self.idle, self.close_timeout):
            spin.setSuffix(tr("set.suffix_seconds"))
        self.browser_foreground.setText(tr("set.browser_foreground"))
        self._close_label.setText(tr("set.close_timeout"))
        if hasattr(self, "study_mode"):
            self._study_mode_label.setText(tr("set.study_mode"))
            self.study_mode.setItemText(0, tr("set.study_mode_strict"))
            self.study_mode.setItemText(1, tr("set.study_mode_overlay"))
            self.study_mode.setToolTip(tr("set.study_mode_hint"))

        self.browser_box.setTitle(tr("set.group_browser"))
        self._port_label.setText(tr("set.agent_port"))
        self._token_label.setText(tr("set.token"))
        self.reveal.setText(tr("set.hide") if self.reveal.isChecked() else tr("set.show"))
        self.copy_button.setText(tr("set.copy"))
        self.regenerate.setText(tr("set.regen"))
        self.browser_hint.setText(tr("set.hint"))
        self.copy_pairing.setText(tr("set.copy_pairing"))
        self.pairing_hint.setText(tr("set.pairing_hint"))
        self._refresh_link_state()

        self.general_box.setTitle(tr("set.group_general"))
        self.startup.setText(tr("set.startup"))
        self.start_menu.setText(tr("set.start_menu_shortcut"))
        self.start_menu.setToolTip(tr("set.start_menu_shortcut_hint"))
        self.desktop_shortcut.setText(tr("set.desktop_shortcut"))
        self.desktop_shortcut.setToolTip(tr("set.desktop_shortcut_hint"))
        self.notifications.setText(tr("set.notifications"))
        self._font_label.setText(tr("set.font"))
        self.backup_button.setText(tr("set.backup_now"))
        self._data_label.setText(tr("set.data"))

        self.sound_box.setTitle(tr("set.group_study_sound"))
        self._sound_label.setText(tr("set.study_sound"))
        self.sound_enabled.setText(tr("set.study_sound_enabled"))
        self.sound_choose.setText(tr("set.study_sound_choose"))
        self.sound_builtin.setText(tr("set.study_sound_restore"))
        self.sound_test.setText(
            tr("set.study_sound_test_stop") if self._test_player is not None
            else tr("set.study_sound_test"))
        self.sound_hint.setText(tr("set.study_sound_hint"))
        if not self.sound_path.text():
            self.sound_path.setPlaceholderText(tr("set.study_sound_builtin"))

        self.cycle_box.setTitle(tr("set.group_study_cycle"))
        self._pause_label.setText(tr("set.study_pause_after"))
        self.pause_hint.setText(tr("set.study_pause_off"))
        self.sequence_sessions.setText(tr("set.study_sequence"))
        self.catch_up.setText(tr("study.catch_up_setting"))
        self.catch_up_hint.setText(tr("study.catch_up_setting_hint"))
        self.sequence_hint.setText(tr("set.study_sequence_hint"))
        self.pomodoro_enabled.setText(tr("set.study_pomodoro"))
        self._work_label.setText(tr("set.study_pomodoro_work"))
        self._break_label.setText(tr("set.study_pomodoro_break"))
        self._quick_label.setText(tr("set.study_pomodoro_quick"))
        self.cycle_hint.setText(tr("set.study_pomodoro_hint"))

        self.protect_box.setTitle(tr("set.group_strict"))
        self.watchdog.setText(tr("set.watchdog"))
        hint = tr("set.protect_hint")
        if not self.service.watchdog.available:
            hint += tr("set.protect_hint_nonwindows")
        self.protect_hint.setText(hint)

        self.confirm_box.setTitle(tr("set.group_confirm"))
        self.confirm_rule.setText(tr("set.confirm_rule_delete"))
        self.confirm_schedule.setText(tr("set.confirm_schedule_delete"))
        self.confirm_hint.setText(tr("set.confirm_hint"))

        self.study_data_box.setTitle(tr("set.group_study_data"))
        self.wipe_study_button.setText(tr("set.wipe_study"))
        self.wipe_study_hint.setText(tr("set.wipe_study_hint"))

        self.books_box.setTitle(tr("set.group_study_books"))
        self.books_none.setText(tr("set.study_books_none"))
        self._refresh_books()

        self.section_back.setText(tr("set.section_back"))
        for key, title_key, _boxes in self._sections:
            self.section_buttons[key].setText(tr(title_key))
        self._day_share_label.setText(tr("set.stats_day_share"))
        self._uptime_share_label.setText(tr("set.stats_uptime_share"))
        self.updates_box.setTitle(tr("set.group_updates"))
        self.health_box.setTitle(tr("health.title"))
        self.health_run.setText(tr("health.run"))
        self.health_intro.setText(tr("health.intro"))
        self.health_lines.setText(self._health_text())
        self._check_label.setText(tr("set.update_check_label", version=__version__))
        self.update_check.setText(tr("set.update_check"))
        if not self._update_checked_once:
            self.update_status.setText(tr("set.update_hint", version=__version__))

        if not self.message.text():
            _say(self.message, "")

    # ---------------------------------------------------------------- updates
    def check_updates(self) -> None:
        """Ask GitHub for the newest release, off the UI thread.

        Same feed the launch-time check reads; the difference is that this one
        can be run whenever he likes and always leaves a sentence behind.
        """
        if self._checking:
            return
        self._checking = True
        self.update_check.setEnabled(False)
        _say(self.update_status, tr("set.update_checking"), "muted")

        def work() -> None:
            try:
                info = update_mod.fetch_feed()
            except update_mod.UpdateError:
                self.update_checked.emit(("failed", "", None))
                return
            if update_mod.is_newer(info.version, __version__):
                self.update_checked.emit(("newer", info.version, info))
            else:
                self.update_checked.emit(("current", info.version, info))

        threading.Thread(target=work, name="settings-update-check", daemon=True).start()

    def _show_update_result(self, payload: object) -> None:
        """Put the answer on screen, and hand a newer release to the window."""
        self._checking = False
        self._update_checked_once = True
        self.update_check.setEnabled(True)
        kind, version, info = payload if isinstance(payload, tuple) else ("failed", "", None)
        if kind == "newer":
            self._latest_version = str(version)
            _say(self.update_status, tr("set.update_available", version=version), "info")
            if info is not None:
                self.update_available.emit(info)
            return
        if kind == "current":
            self._latest_version = str(version)
            _say(self.update_status, tr("set.update_current", version=__version__), "ok")
            return
        _say(self.update_status, tr("set.update_failed"), "warn")

    # ------------------------------------------------------------------ helpers
    def _setting(self, key: str, default=None):
        assert self.service.db is not None
        return self.service.db.get_setting(key, default)

    def _set_setting(self, key: str, value) -> None:
        assert self.service.db is not None
        self.service.db.set_setting(key, value)

    def _apply_port(self) -> tuple[bool, str]:
        """Move the browser link to the port in the field. Says what happened.

        Live, not on Save: the whole complaint was a field that showed a number
        the agent was not using. Returns (moved, note) so Save can repeat the
        same words when it runs the rest of the form.
        """
        self._port_timer.stop()
        port = int(self.port.value())
        moved, why = self.service.set_ipc_port(port)
        if moved:
            self._port_note = ""
            self._refresh_link_state()
            return True, ""
        key = {
            "busy": "set.port_busy",
            "range": "set.port_range",
            "not_running": "set.port_no_agent",
            "link_down": "set.port_link_down",
        }.get(why, "set.port_bind_failed")
        note = tr(key, port=port)
        self._port_note = note
        detail = str(getattr(self.service, "_ipc_last_reason", "") or "")
        self.link_state.setToolTip(detail)
        live = self.service.ipc_listening_port()
        if live:
            # Put the field back on the port that is really in use: leaving a
            # number there that nothing listens on is the bug being fixed.
            self.port.blockSignals(True)
            self.port.setValue(live)
            self.port.blockSignals(False)
        self.link_state.setText(note)
        return False, note

    def _settled_port(self) -> int | None:
        """The port the server is on right now, after flushing any pending change.

        Every reader on this page goes through here, so the field, the state
        line and the pairing block are the same number at the same moment. A
        pending change is applied first; if it is refused, the field goes back
        to what is real and the caller is told by the returned value.
        """
        if self._port_timer.isActive():
            self._apply_port()
        live = self.service.ipc_listening_port()
        if live:
            if int(self.port.value()) != live:
                self.port.blockSignals(True)
                self.port.setValue(live)
                self.port.blockSignals(False)
            return live
        return None

    def run_health_checks(self) -> None:
        """Run the real platform checks, here, now, and report each one."""
        from app.core import health

        port = int(getattr(self.service.settings, "ipc_port", 0) or 0)
        self._health = health.run(port=port, db=self.service.db)
        self.health_lines.setText(self._health_text())

    def _health_text(self) -> str:
        """One line per check: working, not working, or not on this system."""
        lines = []
        for check in self._health:
            name = tr(f"health.{check.key}")
            if check.ok:
                lines.append(tr("health.line_ok", name=name))
            elif getattr(check, "unsupported", False):
                lines.append(tr("health.line_na", name=name))
            else:
                lines.append(tr("health.line_fail", name=name))
        return "\n".join(lines)

    def _refresh_link_state(self) -> None:
        """Say whether anything is listening, and on which port.

        The reason a dead link gives is a Python exception or a socket error, in
        English, and it used to be pasted into this line whole. The line says
        what it means now; the raw text stays in the tooltip, where a support
        question can find it and a person never has to read it.
        """
        live = self._settled_port()
        if live:
            self.link_state.setText(tr("set.port_listening", port=live))
            self.link_state.setToolTip("")
            return
        raw = getattr(self.service, "last_error", "") or ""
        kind, port = link_failure(raw)
        if kind == LINK_BUSY:
            note = (tr("link.port_busy", port=port) if port
                    else tr("link.port_busy_unknown"))
        elif kind == LINK_MISSING:
            note = tr("link.missing_piece")
        else:
            note = tr("link.down")
        self.link_state.setText(note)
        self.link_state.setToolTip(raw)

    def _copy_pairing(self) -> None:
        """Copy host, port and token as one block for the extension.

        The port is read after any pending change is flushed, and only once the
        server is really on it. A move that failed means there is nothing true
        to copy, so the page says the link is unchanged instead of handing him
        a number that will not connect.
        """
        from PySide6.QtWidgets import QApplication

        live = self._settled_port()
        if not live:
            _say(self.message, tr("set.pair_no_port"), "warn")
            return
        if self._port_note:
            _say(self.message, tr("set.pair_port_unchanged", port=live), "warn")
            return
        block = (
            f"{tr('set.pair_host')}: 127.0.0.1\n"
            f"{tr('set.pair_port')}: {live}\n"
            f"{tr('set.pair_token')}: {self.service.token}"
        )
        QApplication.clipboard().setText(block)
        _say(self.message, tr("set.pairing_copied"))

    def _toggle_token(self, revealed: bool) -> None:
        self.token.setEchoMode(QLineEdit.Normal if revealed else QLineEdit.Password)
        self.reveal.setText(tr("set.hide") if revealed else tr("set.show"))

    def _copy_token(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.service.token)
        _say(self.message, tr("set.token_copied"))

    def _regenerate(self) -> None:
        answer = QMessageBox.question(
            self, tr("set.regen_title"), tr("set.regen_body"),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        token = self.service.regenerate_token()
        self.token.setText(token)
        _say(self.message, tr("set.new_token"), "warn")

    def _choose_sound(self) -> None:
        """Pick the study sound once; it is copied into the private library."""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("set.study_sound_choose"), "",
            tr("set.study_sound_filter"),
        )
        if not path:
            return
        # A video is fine as long as it carries an audio track: the app plays
        # the sound and never shows the picture. A silent file is refused here,
        # with a reason, instead of playing nothing for a whole session.
        from app.ui.qt.sound_probe import audio_problem

        problem = audio_problem(path)
        if problem is not None:
            QMessageBox.warning(self, tr("set.group_study_sound"),
                                tr(problem, name=Path(path).name))
            return
        try:
            stored = self.service.import_study_sound(path)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr("set.group_study_sound"), str(exc))
            return
        self.sound_enabled.setChecked(True)
        self.sound_path.setText(stored)
        self.sound_path.setPlaceholderText("")

    def _save_start_menu(self, checked: bool) -> None:
        """Apply the Start-menu choice now: on creates it, off removes it."""
        try:
            settings = load_settings()
            settings.start_menu_shortcut = bool(checked)
            save_settings(settings)
        except Exception:  # noqa: BLE001 - a settings write must not break the row
            log.debug("Could not store the Start menu choice.", exc_info=True)
        try:
            from app.windows import shortcuts

            shortcuts.sync_with_setting(bool(checked))
        except Exception:  # noqa: BLE001 - the row must not raise at the user
            log.debug("Could not sync the Start menu shortcut.", exc_info=True)

    def _save_desktop_shortcut(self, checked: bool) -> None:
        """Apply the desktop icon now: on writes it, off removes it."""
        try:
            settings = load_settings()
            settings.desktop_shortcut = bool(checked)
            save_settings(settings)
        except Exception:  # noqa: BLE001 - a settings write must not break the row
            log.debug("Could not store the desktop shortcut choice.", exc_info=True)
        try:
            from app.windows import shortcuts

            shortcuts.ensure_desktop(bool(checked))
        except Exception:  # noqa: BLE001 - the row must not raise at the user
            log.debug("Could not sync the desktop shortcut.", exc_info=True)

    def _save_pause_after(self, minutes: int) -> None:
        """How long nobody at the machine pauses a session. 0 keeps it running."""
        self.service.set_study_away_pause_seconds(int(minutes) * 60)
        _say(self.message, "")

    def _save_catch_up(self, enabled: bool) -> None:
        """Whether yesterday's unstarted sittings are still his to do."""
        self.service.set_study_catch_up_yesterday(bool(enabled))
        _say(self.message, "")

    def _save_sequence(self, enabled: bool) -> None:
        """Sittings run as a queue, or each against its own clock window."""
        self.service.set_study_sessions_in_sequence(bool(enabled))
        _say(self.message, "")

    def _save_cycle(self) -> None:
        """Store the split, or say why it cannot be stored and point at the field.

        The numbers are his; nothing is corrected behind his back. A refused
        value stays on screen with the reason next to it, so he can change it
        himself.
        """
        work = int(self.work_minutes.value())
        rest = int(self.break_minutes.value())
        self.service.set_study_pomodoro_enabled(bool(self.pomodoro_enabled.isChecked()))
        problems = self.service.study_pomodoro_problems(work, rest)
        if problems:
            field, key = problems[0]
            widget = self.work_minutes if field == "work" else self.break_minutes
            widget.setFocus()
            shortest = self.service.shortest_study_session_seconds() or 0
            _say(self.message, tr(key, duration=format_duration(shortest)), "warn")
            return
        self.service.set_study_pomodoro_split(work, rest)
        _say(self.message, "")

    def _use_quick_split(self, work: int, rest: int) -> None:
        """A starting point, not a mode: it just fills the two numbers."""
        for spin, value in ((self.work_minutes, work), (self.break_minutes, rest)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._save_cycle()

    def _apply_font(self, index: int) -> None:
        """Apply the chosen face to the whole app at once, so he can see it."""
        if index < 0 or index >= len(self._font_keys):
            return
        key = self._font_keys[index]
        from PySide6.QtWidgets import QApplication

        from app.ui.qt import fonts

        applied = fonts.apply(QApplication.instance(), key)
        self._set_setting("ui_font", key if (key == "" or applied) else "")
        self.font_combo.setToolTip(applied or tr("set.font_default"))

    def _toggle_sound(self, enabled: bool) -> None:
        """The switch: off means silence for every future session too."""
        self.service.set_study_sound_enabled(bool(enabled))

    def _wipe_study(self) -> None:
        """Delete every plan and sitting, after saying it in numbers.

        The numbers come from the database at the moment the box opens, the
        backup path is in the box before he confirms, and nothing is deleted if
        the backup could not be taken.
        """
        counts = self.service.study_plan_counts()
        if not counts["plans"] and not counts["ahead"] and not counts["behind"]:
            _say(self.message, tr("set.wipe_study_nothing"))
            return
        from app.config.settings import profile_dir

        folder = str(profile_dir() / "backups")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("set.wipe_study_title"))
        box.setText(tr("set.wipe_study_body", plans=counts["plans"],
                       ahead=counts["ahead"], behind=counts["behind"],
                       recorded=counts["recorded"], folder=folder))
        confirm = box.addButton(tr("set.wipe_study_confirm"),
                                QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(tr("dlg.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)      # Enter must not delete a term of work
        box.exec()
        if box.clickedButton() is not confirm:
            return
        try:
            backup, removed = self.service.wipe_study_data()
        except Exception as exc:  # noqa: BLE001 - nothing was deleted
            _say(self.message, tr("set.wipe_study_failed", error=str(exc)), "bad")
            return
        sittings = int(removed.get("study_sessions", 0))
        where = str(backup) if backup is not None else folder
        _say(self.message, tr("set.wipe_study_done", plans=counts["plans"],
                              sittings=sittings, folder=where), "ok")
        # The page and the screens behind it must show an empty study side now.
        self.study_cleared.emit()

    def _sound_to_test(self) -> str:
        """The sound to play: the one chosen in this dialog now, else the stored one.

        The field holds the file he picked, so pressing Play plays that file
        even before the setting is saved; with nothing picked, the stored sound
        is the one that would actually run in a sitting.
        """
        chosen = self.sound_path.text().strip()
        if chosen and Path(chosen).is_file():
            return chosen
        return self.service.study_sound_path() or ""

    def _test_sound(self) -> None:
        """Play the current study sound for a few seconds, or stop it now."""
        if self._test_player is not None:
            self._stop_test_sound()
            return
        path = self._sound_to_test()
        if not path:
            _say(self.sound_hint, tr("set.study_sound_no_audio"), "warn")
            return
        # The same answer the study sound itself uses: a file with no audio
        # track is reported, not played over with something else.
        try:
            from app.ui.qt.sound_probe import audio_problem

            problem = audio_problem(path)
        except Exception:  # noqa: BLE001 - no probe available is not a reason to skip
            problem = None
        if problem:
            _say(self.sound_hint, tr(problem) if problem.startswith("set.")
                 else tr("set.study_sound_no_audio"), "warn")
            return
        try:
            from PySide6.QtCore import QUrl

            from app.core.study.sounds import sound_backend

            if sound_backend(path) == "effect":
                from PySide6.QtMultimedia import QSoundEffect

                effect = QSoundEffect()
                effect.setSource(QUrl.fromLocalFile(str(path)))
                effect.setLoopCount(1)
                effect.setVolume(0.6)
                self._test_effect = effect
                if effect.isLoaded():
                    effect.play()
                else:
                    # A sample that is not decoded yet plays into nothing if it
                    # is started now, which is how a wav could be silent.
                    def _play_when_ready(status, effect=effect) -> None:
                        if status == QSoundEffect.Status.Ready:
                            try:
                                effect.statusChanged.disconnect(_play_when_ready)
                            except (RuntimeError, TypeError):  # pragma: no cover
                                pass
                            effect.play()

                    effect.statusChanged.connect(_play_when_ready)
                self._test_player = effect
            else:
                from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

                # The output has to outlive this method: it is what the player
                # plays into, and a local one is collected the moment the
                # method returns, leaving the player playing into nothing.
                audio = QAudioOutput(self)
                audio.setVolume(0.6)
                player = QMediaPlayer(self)
                player.setAudioOutput(audio)
                player.setSource(QUrl.fromLocalFile(str(path)))
                player.play()
                self._test_audio = audio
                self._test_player = player
        except Exception:  # noqa: BLE001 - no audio device, say it plainly
            self._test_player = None
            _say(self.sound_hint, tr("set.study_sound_no_audio"), "warn")
            return
        self.sound_test.setText(tr("set.study_sound_test_stop"))
        self._test_timer.start(4000)

    def _stop_test_sound(self) -> None:
        self._test_timer.stop()
        if self._test_player is not None:
            try:
                self._test_player.stop()
            except Exception:  # noqa: BLE001
                pass
            self._test_player = None
        self._test_audio = None
        self._test_effect = None
        self.sound_test.setText(tr("set.study_sound_test"))
        self.sound_hint.setText(tr("set.study_sound_hint"))

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._stop_test_sound()
        super().closeEvent(event)

    def refresh_link_state(self) -> None:
        """Public: the window asks again each time it lands on the page."""
        self._refresh_link_state()

    def _use_builtin_sound(self) -> None:
        """Back to the bundled rain, dropping his own file from the choice."""
        self.service.use_builtin_study_sound()
        self.sound_enabled.setChecked(True)
        self.sound_path.setText("")
        self.sound_path.setPlaceholderText(tr("set.study_sound_builtin"))

    def _backup(self) -> None:
        try:
            target = self.service.backup()
        except Exception as exc:  # noqa: BLE001 - report, never crash the dialog
            _say(self.message, tr("set.backup_failed", error=exc), "bad")
            return
        _say(self.message,
             tr("set.backup_written", target=target) if target
             else tr("set.nothing_to_backup"))

    def _save(self) -> None:
        settings = self.service.settings
        settings.launch_at_startup = self.startup.isChecked()
        settings.start_menu_shortcut = self.start_menu.isChecked()
        settings.desktop_shortcut = self.desktop_shortcut.isChecked()
        settings.language = current_language()
        save_settings(settings)

        self._set_setting("monitoring_interval", float(self.interval.value()))
        if hasattr(self, "study_mode"):
            mode = self.study_mode.currentData() or "strict_close"
            if hasattr(self.service, "set_study_mode"):
                self.service.set_study_mode(mode)
        self._set_setting("enforce_foreground_only", self.foreground_only.isChecked())
        self._set_setting("background_grace_seconds", self.grace.value())
        self._set_setting("idle_grace_seconds", self.idle.value())
        self._set_setting("require_browser_foreground", self.browser_foreground.isChecked())
        self._set_setting("graceful_close_timeout_seconds", self.close_timeout.value())
        self._set_setting("notifications_enabled", self.notifications.isChecked())
        # The notifier is built before the dialog exists, so it also reads the
        # database value at startup (see run_gui); keep config.json in step so
        # a profile copied to another machine still carries the choice.
        settings.notifications_enabled = self.notifications.isChecked()
        # The port is a live setting: move the listener now, and if the new
        # port cannot be opened, say so and show the one still in use.
        moved, port_note = self._apply_port()

        # Autostart is a Windows registry entry; report what actually happened.
        startup_note = ""
        try:
            from app.windows import startup as startup_mod

            ok = startup_mod.sync_with_setting(self.startup.isChecked())
            if self.startup.isChecked() and not ok:
                startup_note = tr("set.autostart_windows_only")
        except Exception as exc:  # noqa: BLE001
            startup_note = tr("set.autostart_failed", error=exc)

        # Watchdog: install/remove the scheduled task immediately and say so.
        watchdog_note = ""
        # Only when the choice actually changed: `set_watchdog_enabled` runs
        # schtasks.exe, and a save that changed nothing else must not start a
        # process for it. This is the other half of the black-window fix - the
        # flag keeps the window hidden, and this stops the spawn happening at
        # all for a save that did not touch the watchdog.
        if self.watchdog.isEnabled() and self.watchdog.isChecked() != self._watchdog_initial:
            result = self.service.set_watchdog_enabled(self.watchdog.isChecked())
            self._watchdog_initial = self.watchdog.isChecked()
            if not result.ok and result.action not in ("NOT_PRESENT",):
                watchdog_note = tr("set.watchdog_note", action=result.action.lower(),
                                   detail=result.detail)

        # A port that could not be opened is the one thing he must not miss,
        # so it replaces the plain "Saved" line instead of being buried in it.
        if port_note:
            _say(self.message, port_note + startup_note + watchdog_note, "warn")
        else:
            _say(self.message, tr("set.saved") + startup_note + watchdog_note)


class SettingsDialog(QDialog):
    """The page in a window, for the callers that still open one.

    Kept deliberately thin: it holds a SettingsPage and forwards what the
    window needs, so the page is the single implementation and no call site or
    test had to be rewritten. The in-window page is the real path.
    """

    def __init__(self, service, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page = SettingsPage(service, self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.page)
        self.page.back_requested.connect(self.accept)
        self.setWindowTitle(tr("set.title"))
        language_manager().changed.connect(lambda *_: self.setWindowTitle(tr("set.title")))
        self.resize(640, 720)

    def reject(self) -> None:
        # A rejected dialog never gets the page's closeEvent, and a sound test
        # must not keep playing behind a closed window.
        self.page._stop_test_sound()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self.page._stop_test_sound()
        super().closeEvent(event)

    def __getattr__(self, name: str):
        # Everything the tests and callers reach for lives on the page.
        try:
            page = object.__getattribute__(self, "page")
        except AttributeError:
            raise AttributeError(name) from None
        return getattr(page, name)
