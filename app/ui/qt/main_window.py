"""The dashboard window: live status, per-rule usage, audit trail."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QPixmap
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QStackedWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.core import update
from app.core.pause import MAX_PAUSE_MINUTES
from app.core.scheduling.schedule_import import parse_schedule_document, plan_import
from app.core.tracking.daylog import KIND_SITE
from app.i18n import tr
from app.service import AgentService
from app.ui import viewmodel
from app.ui.qt.appearance import appearance_manager, apply_theme_for, theme_choices
from app.ui.qt.icons import (FaviconFetcher, IconCache, app_icon,
                             executable_icon_key, nav_icon, resolve_executable,
                             running_executable_paths)
from app.ui.qt.sizing import centre_on_screen, fit_window_to_screen
from app.ui.qt.language import (apply_language_for, language_choices,
                                language_manager, language_name)
from app.ui.qt.widgets import (Chip, EmptyState, Panel, RuleCard, SecurityBanner,
                               StatTileCard, StatusPill, label)
from app.ui.qt.reports import ReportsPage
from app.ui.qt.sessions import SessionsPage
from app.core.study.activity import StudyActivityProbe
from app.core.study.library import LibraryError
from app.core.study.progress import resolve_session_file
from app.ui.qt.rule_editor import RuleDialog
from app.ui.qt import confirm
from app.ui.qt.settings_dialog import SettingsDialog, SettingsPage
from app.ui.qt.extension_help import ExtensionHelpDialog
from app.ui.qt.tour import DEFAULT_STEPS, TourOverlay

log = logging.getLogger(__name__)

REFRESH_MS = 1000
TIMELINE_MS = 5000

# The update check asks GitHub once, a couple of seconds after the window is
# up, and never blocks the first paint. Offline is not an error: the bar simply
# stays hidden.
UPDATE_CHECK_DELAY_MS = 2500
# A long session should not stay on the first answer forever: the old check
# ran once at launch, so a build released while he was working never showed up.
UPDATE_RECHECK_MS = 6 * 60 * 60 * 1000


class MainWindow(QMainWindow):
    # Emitted from worker threads; Qt delivers them on the UI thread.
    update_offer = Signal(object)
    update_staged = Signal(object)
    update_failed = Signal(str)
    #: The runner asks "still studying?" from the monitor thread; this carries
    #: the question to the UI thread, which is the only place a dialog may open.
    quiet_prompt_requested = Signal(object, int)

    """Thin view over `AgentService.snapshot()`.

    The window never mutates agent state directly: every action goes through
    the service, and the next refresh paints the result. That keeps the UI
    honest (it shows what the agent really did) and testable.

    Widgets that carry *static* text keep their handles so `retranslate_ui()`
    can re-label the whole window in place when the language changes, no
    restart, no window rebuild. Anything computed per tick comes from
    `app.ui.viewmodel`, which reads the catalog itself.
    """

    hide_to_tray = Signal()

    def __init__(self, service: AgentService, *, tray=None,
                 autostart_tour: bool = False) -> None:
        super().__init__()
        self.service = service
        self.tray = tray
        self.tour: TourOverlay | None = None
        self.setWindowTitle(f"Time Manager {__version__}")
        self.setWindowIcon(app_icon(64))
        # Compact by default and never larger than the desktop: a 1366x768
        # laptop at 125% scaling has about 580 logical pixels of height, so the
        # window has to fit that without being maximised. The last size and
        # position win once the user has moved it.
        # The minimum used to be a hard 880x540, which a 1366x768 laptop at
        # 125% scaling cannot give: the window opened wider than the screen.
        # sizing.py lowers the minimum to what the screen has, and keeps the
        # preferred size on a screen that can hold it.
        self._restore_geometry()

        root = QWidget()
        self.setCentralWidget(root)
        # Sidebar first, main area second: under an RTL layout Qt mirrors the
        # row, so the navigation lands on the right exactly as the mockup shows.
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # ------------------------------------------------------------- sidebar
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(212)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(14, 20, 14, 18)
        side.setSpacing(4)

        self.brand = label(tr("mw.title"), "CardTitle")
        side.addWidget(self.brand)
        side.addSpacing(10)

        self.nav_dashboard = QPushButton(tr("nav.dashboard"))
        self.nav_day = QPushButton(tr("nav.day"))
        self.nav_stats = QPushButton(tr("nav.stats"))
        self.nav_sessions = QPushButton(tr("nav.sessions"))
        self.nav_reports = QPushButton(tr("nav.reports"))
        self.nav_rules = QPushButton(tr("nav.rules"))
        self.nav_settings = QPushButton(tr("nav.settings"))
        for button in (self.nav_dashboard, self.nav_day, self.nav_stats,
                       self.nav_sessions, self.nav_reports, self.nav_rules,
                       self.nav_settings):
            button.setObjectName("Nav")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            side.addWidget(button)
        # Every item carries its own glyph; the open one is a filled pill.
        self._nav_kinds = {
            self.nav_dashboard: "dashboard",
            self.nav_day: "day",
            self.nav_stats: "stats",
            self.nav_sessions: "sessions",
            self.nav_reports: "reports",
            self.nav_rules: "rules",
            self.nav_settings: "settings",
        }
        self.nav_dashboard.setChecked(True)
        self.nav_dashboard.clicked.connect(lambda: self._select_nav("dashboard"))
        self.nav_day.clicked.connect(lambda: self._select_nav("day"))
        self.nav_stats.clicked.connect(lambda: self._select_nav("stats"))
        self.nav_sessions.clicked.connect(lambda: self._select_nav("sessions"))
        self.nav_reports.clicked.connect(lambda: self._select_nav("reports"))
        self.nav_rules.clicked.connect(lambda: self._select_nav("rules"))
        self.nav_settings.clicked.connect(lambda: self._select_nav("settings"))
        side.addStretch(1)

        # The secondary controls live at the foot of the sidebar: the header
        # keeps only what acts on the rules (pause, import, new rule), which is
        # what the mockup's narrow header can hold without clipping.
        self.theme_button = QPushButton()
        self.theme_button.setObjectName("Nav")
        self.theme_menu = QMenu(self)
        self._theme_group = QActionGroup(self)
        self._theme_group.setExclusive(True)
        self._theme_actions: dict[str, QAction] = {}
        for choice in theme_choices():
            action = QAction(tr(f"set.theme_{choice}"), self)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, c=choice: self._switch_theme(c))
            self._theme_group.addAction(action)
            self.theme_menu.addAction(action)
            self._theme_actions[choice] = action
        self.theme_button.setMenu(self.theme_menu)
        self.theme_button.setObjectName("Nav")
        side.addWidget(self.theme_button)

        self.language_button = QPushButton()
        self.language_button.setObjectName("Nav")
        self.language_button.setToolTip(tr("tray.language"))
        self.language_menu = QMenu(self)
        self._language_group = QActionGroup(self)
        self._language_group.setExclusive(True)
        self._language_actions: dict[str, QAction] = {}
        for code, name in language_choices():
            action = QAction(name, self)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, c=code: self._switch_language(c))
            self._language_group.addAction(action)
            self.language_menu.addAction(action)
            self._language_actions[code] = action
        self.language_button.setMenu(self.language_menu)
        self.guide_button = QPushButton(tr("mw.guide"))
        self.guide_button.setObjectName("Nav")
        self.guide_button.clicked.connect(self.start_tour)
        # Language and guide are one-off controls, not places to go: they share
        # a row under the theme so the sidebar is a list of screens with two
        # small settings beneath it, not five items of equal weight.
        tools = QHBoxLayout()
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(6)
        for button in (self.language_button, self.guide_button):
            button.setProperty("compact", True)
        tools.addWidget(self.language_button, 1)
        tools.addWidget(self.guide_button, 1)
        side.addLayout(tools)
        self._nav_kinds[self.guide_button] = "guide"
        self._nav_kinds[self.theme_button] = "theme"
        self._nav_kinds[self.language_button] = "language"
        self.apply_nav_icons()
        shell.addWidget(self.sidebar)

        # ----------------------------------------------------------- main area
        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        shell.addWidget(main, 1)

        # A newer build on GitHub: one card that follows him from screen to
        # screen, under each screen's own header, and nothing is downloaded
        # until he presses the button. Hidden until the check comes back newer.
        self.update_bar = QFrame(self)
        self.update_bar.setObjectName("UpdateBar")
        update_row = QHBoxLayout(self.update_bar)
        update_row.setContentsMargins(14, 10, 14, 10)
        update_row.setSpacing(14)
        update_words = QVBoxLayout()
        update_words.setSpacing(3)
        self.update_title = QLabel("")
        self.update_title.setObjectName("UpdateTitle")
        update_words.addWidget(self.update_title)
        self.update_label = QLabel("")
        self.update_label.setObjectName("UpdateDetail")
        self.update_label.setWordWrap(True)
        update_words.addWidget(self.update_label)
        # «إيه الجديد»: what the release published, in the card, so the version
        # can be judged before 78 MB come down. Hidden until he asks for it.
        self.update_notes = QLabel("")
        self.update_notes.setObjectName("UpdateDetail")
        self.update_notes.setWordWrap(True)
        self.update_notes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.update_notes.setVisible(False)
        update_words.addWidget(self.update_notes)
        # Two quiet controls under the offer. «لاحقًا» is a decision about this
        # version, so it is remembered by version and the next launch is quiet.
        self.update_action_row = QHBoxLayout()
        self.update_action_row.setContentsMargins(0, 2, 0, 0)
        self.update_action_row.setSpacing(8)
        self.update_whats_new = QPushButton(tr("update.whats_new"))
        self.update_whats_new.setCheckable(True)
        self.update_whats_new.toggled.connect(self._toggle_update_notes)
        self.update_later = QPushButton(tr("update.later"))
        self.update_later.clicked.connect(self._dismiss_update)
        for _button in (self.update_whats_new, self.update_later):
            _button.setObjectName("Ghost")
            _button.setCursor(Qt.PointingHandCursor)
            # Same tight shape as a panel's action button: the card must not
            # grow a full-height row of its own.
            _button.setStyleSheet(
                "QPushButton#Ghost { padding: 2px 10px; font-size: 11.5px; }"
            )
            self.update_action_row.addWidget(_button)
        self.update_action_row.addStretch(1)
        update_words.addLayout(self.update_action_row)
        update_row.addLayout(update_words, 1)
        self.update_button = QPushButton(tr("update.download"))
        self.update_button.setObjectName("Primary")
        self.update_button.clicked.connect(self._update_button_pressed)
        update_row.addWidget(self.update_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.update_bar.setVisible(False)

        # Two real screens behind the sidebar: the dashboard, and reports. Both
        # are the same window, so switching is instant and nothing reloads.
        self.pages = QStackedWidget()
        main_layout.addWidget(self.pages)
        dashboard_page = QWidget()
        outer = QVBoxLayout(dashboard_page)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(16)
        self.pages.addWidget(dashboard_page)

        header = QHBoxLayout()
        header.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = label(tr("mw.title"), "Title")
        title_box.addWidget(self.title_label)
        self.subtitle = label(tr("mw.starting"), "Subtitle")
        title_box.addWidget(self.subtitle)
        header.addLayout(title_box)
        header.addStretch(1)

        # The monitoring state is a status, not an action: a dot and words, so
        # it never reads as the third button in the toolbar row.
        self.health_chip = StatusPill(tr("mw.chip_starting"), "muted")
        header.addWidget(self.health_chip)

        self.pause_button = QPushButton(tr("mw.pause"))
        self.pause_button.setObjectName("Ghost")
        self.pause_menu = QMenu(self)
        self._pause_actions: list[tuple[int, QAction]] = []
        for minutes in (15, 30, 60, 120):
            action = QAction(tr("mw.pause_for", minutes=minutes), self)
            action.triggered.connect(lambda _=False, m=minutes: self._pause(m))
            self.pause_menu.addAction(action)
            self._pause_actions.append((minutes, action))
        self._pause_all_action = QAction(
            tr("mw.pause_until_tomorrow", hours=MAX_PAUSE_MINUTES // 60), self
        )
        self._pause_all_action.triggered.connect(lambda: self._pause(MAX_PAUSE_MINUTES))
        self.pause_menu.addAction(self._pause_all_action)
        self.pause_menu.addSeparator()
        self.resume_action = QAction(tr("mw.resume"), self)
        self.resume_action.triggered.connect(self._resume)
        self.pause_menu.addAction(self.resume_action)
        self.pause_button.setMenu(self.pause_menu)
        header.addWidget(self.pause_button)

        # Write the weekly timetable once in a file, apply it to many rules.
        self.import_button = QPushButton(tr("mw.import_schedule"))
        self.import_button.setObjectName("Ghost")
        self.import_button.clicked.connect(self._import_schedule)
        header.addWidget(self.import_button)

        outer.addLayout(header)

        self.banner = label("", "Banner", wrap=True)
        self.banner.setVisible(False)
        # After a silenced delete this row offers the way back, at the moment
        # he would think of it: where the delete happened, not in Settings.
        self.ask_again_button = QPushButton(tr("confirm.ask_again"))
        self.ask_again_button.setObjectName("Ghost")
        self.ask_again_button.setVisible(False)
        self._ask_again_shown = False
        self.ask_again_button.clicked.connect(self._ask_again_for_rules)
        self.banner_row = QWidget()
        banner_layout = QHBoxLayout(self.banner_row)
        banner_layout.setContentsMargins(0, 0, 0, 0)
        banner_layout.addWidget(self.banner, 1)
        banner_layout.addWidget(self.ask_again_button)
        self.banner_row.setVisible(False)
        outer.addWidget(self.banner_row)

        self._pending_update: update.ReleaseInfo | None = None
        self._update_state = ""
        # One line about the last repair attempt, shown in the banner row until
        # the link comes up or the next pause banner replaces it.
        self._link_fix_note = ""
        self._link_fix_kind = viewmodel.LINK_OTHER
        #: Which screen he was on before this one, so Settings can open the
        #: section that belongs to it.
        self._last_page = ""
        # One cheap real check a few times a minute: a platform call that
        # cannot answer must show up in the window, not only in a debug log.
        self._health_note = ""
        self._health_checked_at = 0.0
        self._update_version = ""
        self.update_offer.connect(self._show_update_offer)
        self.update_staged.connect(self._finish_update)
        self.update_failed.connect(self._fail_update)
        QTimer.singleShot(UPDATE_CHECK_DELAY_MS, self._check_for_updates)
        # ...and again every six hours, so a long day still hears about a build
        # published after it started. The check is quiet unless something is
        # newer, and it never downloads on its own.
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(UPDATE_RECHECK_MS)
        self.update_timer.timeout.connect(self._check_for_updates)
        self.update_timer.start()

        # Phase 7: anti-bypass findings, shown above the rules when non-empty.
        self.security_banner = SecurityBanner()
        self.security_banner.setVisible(False)
        outer.addWidget(self.security_banner)

        # ------------------------------------------------------------- tiles
        self.tiles_row = QHBoxLayout()
        self.tiles_row.setSpacing(12)
        self.tile_cards = [StatTileCard() for _ in range(3)]
        for card in self.tile_cards:
            self.tiles_row.addWidget(card, 1)
        outer.addLayout(self.tiles_row)

        # ------------------------------------------------------------- rules
        content = QHBoxLayout()
        content.setSpacing(12)

        rules_column = QVBoxLayout()
        rules_column.setSpacing(8)
        rules_header = QHBoxLayout()
        self.rules_title = label(tr("mw.rules_title"), "SectionTitle")
        rules_header.addWidget(self.rules_title)
        rules_header.addStretch(1)
        self.rules_meta = label("", "CardSub")
        rules_header.addWidget(self.rules_meta)
        self.new_rule_button = QPushButton(tr("mw.new_rule"))
        self.new_rule_button.setObjectName("Primary")
        # The mockup's "add a rule" is a button, not a link beside a title: a
        # real height and a real icon size, so it reads as the action it is.
        self.new_rule_button.setMinimumHeight(36)
        self.new_rule_button.setCursor(Qt.PointingHandCursor)
        self.new_rule_button.clicked.connect(self._new_rule)
        rules_header.addWidget(self.new_rule_button)
        rules_column.addLayout(rules_header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.rules_container = QWidget()
        self.rules_layout = QVBoxLayout(self.rules_container)
        self.rules_layout.setContentsMargins(0, 0, 6, 0)
        self.rules_layout.setSpacing(10)
        self.rules_layout.addStretch(1)
        self.scroll.setWidget(self.rules_container)
        rules_column.addWidget(self.scroll, 1)
        content.addLayout(rules_column, 1)

        # The status panels sit under the rules, inside the same scroll area:
        # the mockup's main column scrolls as one, and a 2x2 grid keeps each
        # panel wide enough to read its lines without wrapping every word.
        self.panels_holder = QWidget()
        panels = QGridLayout(self.panels_holder)
        panels.setContentsMargins(0, 10, 6, 0)
        panels.setSpacing(12)
        self.browser_panel = Panel(tr("mw.panel_browser"))
        # The one panel whose empty state is a puzzle ("what browser
        # extension?") gets a Help button that answers it with this install's
        # folder and token: install steps + pairing, no terminal needed.
        self.help_button = self.browser_panel.add_action(
            tr("mw.panel_help"), self._open_extension_help
        )
        panels.addWidget(self.browser_panel, 0, 0)
        self.link_panel = Panel(tr("mw.panel_link"))
        # A dead link is worth one control. The usual reason on Windows is a
        # port another copy still holds, and that the app can fix itself.
        self.link_fix_button = self.link_panel.add_action(
            tr("mw.link_fix_retry"), self._repair_link
        )
        self.link_fix_button.setVisible(False)
        panels.addWidget(self.link_panel, 0, 1)
        self.detector_panel = Panel(tr("mw.panel_detectors"))
        panels.addWidget(self.detector_panel, 1, 0)
        self.timeline_panel = Panel(tr("mw.panel_timeline"))
        panels.addWidget(self.timeline_panel, 1, 1)
        self.rules_layout.insertWidget(self.rules_layout.count() - 1, self.panels_holder)
        outer.addLayout(content, 1)

        self.reports = ReportsPage()
        self.reports.set_icon_provider(self.icon_for_rule)
        self.reports.empty_action.connect(self._new_rule)
        self.pages.addWidget(self.reports)

        self.sessions = SessionsPage()
        self._still_studying: object | None = None
        self.quiet_prompt_requested.connect(self._show_still_studying)
        self.service.on_quiet_prompt = (
            lambda active, quiet: self.quiet_prompt_requested.emit(active, quiet))
        self.sessions.import_requested.connect(self._import_study_plan)
        self.sessions.plans_requested.connect(self._manage_study_plans)
        self.sessions.continue_requested.connect(self._continue_study_break)
        self.sessions.edit_requested.connect(self._edit_study_session)
        self.sessions.delete_requested.connect(self._delete_study_session)
        self.sessions.skip_requested.connect(self._skip_study_session)
        self.pages.addWidget(self.sessions)

        # The day screen: what had focus all day, apart from any rule.
        from app.ui.qt.day import DayPage

        self.day_page = DayPage(self.service)
        self.pages.addWidget(self.day_page)

        # The stats screen: what the whole record says, measured and undecorated.
        from app.ui.qt.stats import StatsPage

        self.stats_page = StatsPage(self.service)
        self.pages.addWidget(self.stats_page)

        # Settings is a page in the same stack as the rest, not a window he has
        # to close: the sidebar lands on it like any other screen.
        self.settings_page = SettingsPage(self.service)
        # A check he pressed is him asking, so it re-offers even if «لاحقًا»
        # put this version away earlier.
        self.settings_page.update_available.connect(
            lambda info: self._show_update_offer(info, explicit=True)
        )
        self.settings_page.back_requested.connect(lambda: self._select_nav("dashboard"))
        # A wiped study side must show as wiped everywhere, not on the next tick.
        self.settings_page.study_cleared.connect(self._after_study_wiped)
        self.pages.addWidget(self.settings_page)

        # The study reader: opened by the monitor's session state, never by a
        # click, and it publishes focus signals the machine reads.
        self._study_window = None
        #: The sitting that was running on the last tick, and how much of it
        #: was left, so its end can be told from a skip.
        self._running_sitting: dict | None = None
        self._running_remaining: int | None = None
        #: The questions window of the sitting that just ended, when one is up.
        self._questions_window = None
        #: The big Start / Continue window, created the first time a sitting
        #: waits for his press.
        self._waiting_prompt = None
        self._study_probe = StudyActivityProbe()
        self._study_player = None
        self._block_surface = None
        self._study_audio = None
        self.service.set_study_probe(self._study_probe)

        # ------------------------------------------------------------ statusbar
        # The bar carries the profile path and nothing else. The pulse line it
        # used to show (ticks, browser) is the tray tooltip's job: the same
        # words, out of the way of the window.
        self.setStatusBar(QStatusBar())
        # The profile path is a fact for Settings, not for the chrome: a
        # filesystem path in the status bar is the kind of thing that makes a
        # finished window look like a developer build.

        self._cards: dict[int, RuleCard] = {}
        # Real target icons, cached in the profile: a website's favicon as the
        # browser reported it, an app's own icon read from its executable.
        self.icons = IconCache()
        # Sites whose icon the browser has not handed over yet: the app fetches
        # `/favicon.ico` from the site itself, on a worker thread, and caches it.
        # No third-party favicon service is involved, so the list of watched
        # sites never leaves this machine.
        self.favicons = FaviconFetcher(self.icons)
        # Two worker threads per window, and a window that is closed and
        # dropped must take them with it: a suite that builds windows used to
        # end with a hundred of them alive, which is the state the 1.8.15
        # ubuntu run crashed in.
        # A closure over the fetcher, not a method of this window: Qt drops a
        # connection whose receiver is the object being destroyed, so a bound
        # method here never ran and the workers outlived the window.
        self.destroyed.connect(lambda *_: self.favicons.stop())
        self._rule_pixmaps: dict[int, QPixmap] = {}
        self._last_rows: list = []
        self._icon_timer = QTimer(self)
        self._icon_timer.timeout.connect(self._collect_favicons)
        self._icon_timer.start(600)
        self._exe_paths: dict[str, str] = {}
        self._exe_paths_at = 0.0
        # The day and stats screens name the same apps and sites the rules do,
        # so they ask the same cache for the same icon instead of drawing a
        # name where the rest of the app draws the app's own mark.
        self.day_page.set_icon_provider(self.icon_for_name)
        self.stats_page.set_icon_provider(self.icon_for_name)
        self._empty: EmptyState | None = None

        # The face he chose, applied before anything is shown, so the window
        # never appears in one font and changes under him.
        try:
            from PySide6.QtWidgets import QApplication

            from app.ui.qt import fonts

            fonts.apply(QApplication.instance(),
                        str(self.service.db.get_setting("ui_font", "") or ""))
        except Exception:  # noqa: BLE001 - a missing face must not stop the GUI
            log.debug("Could not apply the chosen font.", exc_info=True)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh)
        self.refresh_timer.start(REFRESH_MS)
        self.timeline_timer = QTimer(self)
        self.timeline_timer.timeout.connect(self.refresh_timeline)
        self.timeline_timer.start(TIMELINE_MS)

        # Re-label in place when another window switches the language
        # (the tray menu and the settings dialog both can).
        language_manager().changed.connect(self._on_language_changed)
        appearance_manager().changed.connect(self._on_theme_changed)

        self.retranslate_ui()
        self.refresh()
        self.refresh_timeline()

        if autostart_tour:
            # Let the first paint settle before dimming the window.
            QTimer.singleShot(900, self.start_tour)

    # ------------------------------------------------------------- geometry
    def _restore_geometry(self) -> None:
        """The size he last chose, fitted to this screen, then centred.

        The stored value is a whole geometry, and its position is deliberately
        dropped: the window opens in the middle every launch. Its size is kept,
        because that is what he chose about how much he wants to see, and it is
        clamped to the screen he is on now so a size from a bigger display
        cannot run off the edge.
        """
        stored = None
        try:
            if self.service.db is not None:
                stored = self.service.db.get_setting("window_geometry")
        except Exception:  # noqa: BLE001 - a broken row must not block the window
            stored = None
        size = None
        if stored:
            try:
                geometry = QByteArray.fromBase64(str(stored).encode("ascii"))
                if self.restoreGeometry(geometry):
                    size = self.size()
            except Exception:  # noqa: BLE001
                log.debug("Stored window geometry is unusable.", exc_info=True)
        fit_window_to_screen(
            self,
            preferred=(size.width(), size.height()) if size is not None else (1040, 680),
            minimum=(880, 540), margins=(60, 90),
        )
        # Where it opens is not the stored position: it is the middle.
        centre_on_screen(self)

    def _remember_geometry(self) -> None:
        try:
            if self.service.db is not None:
                self.service.db.set_setting(
                    "window_geometry",
                    bytes(self.saveGeometry().toBase64()).decode("ascii"),
                )
        except Exception:  # noqa: BLE001 - never break the window over a size
            log.debug("Could not store the window geometry.", exc_info=True)

    # ---------------------------------------------------------------- sidebar
    def _select_nav(self, page: str) -> None:
        """The sidebar's real behaviour: dashboard scrolls to the top, rules
        scrolls to the rule list, reports opens its own screen. No item is a
        dead end and no link points at a screen that does not exist."""
        self.nav_dashboard.setChecked(page == "dashboard")
        self.nav_day.setChecked(page == "day")
        self.nav_stats.setChecked(page == "stats")
        self.nav_sessions.setChecked(page == "sessions")
        self.nav_reports.setChecked(page == "reports")
        self.nav_rules.setChecked(page == "rules")
        self.nav_settings.setChecked(page == "settings")
        previous_page = getattr(self, "_last_page", "")
        if page == "day":
            # The page comes to the front first: a screen whose read fails must
            # not be a nav item that does nothing.
            self.pages.setCurrentWidget(self.day_page)
            self._refresh_page(self.day_page, "the day screen")
        elif page == "stats":
            self.pages.setCurrentWidget(self.stats_page)
            self._refresh_page(self.stats_page, "the stats screen")
        elif page == "sessions":
            self.pages.setCurrentWidget(self.sessions)
        elif page == "reports":
            self.pages.setCurrentWidget(self.reports)
        elif page == "settings":
            # He was reading the plan, so he is almost certainly changing
            # something about it: Settings opens on the study section, not on
            # the first one in the list.
            if self._last_page in ("sessions", "day"):
                self.settings_page.show_section("study")
            self.pages.setCurrentWidget(self.settings_page)
        else:
            self.pages.setCurrentIndex(0)
        self._place_update_card()
        self._last_page = page
        if page == "dashboard":
            self.scroll.verticalScrollBar().setValue(0)
        elif page == "sessions":
            self.refresh_sessions()
        elif page == "reports":
            self.refresh_reports()
        elif page == "settings":
            # Coming back to the page must show the live port and link state,
            # not what it said the last time it was open.
            self.settings_page.refresh_link_state()
        else:
            self.scroll.ensureWidgetVisible(self.rules_title_widget(), 0, 0)

    @staticmethod
    def _refresh_page(page, what: str) -> None:
        """Refresh a screen, but never let its failure be a dead nav item.

        A screen whose read raised used to raise inside the button's slot: Qt
        logs the traceback to a console a windowed build does not have, the
        page never reached the front, and the button read as doing nothing at
        all. The screen opens regardless; it shows its own state.
        """
        try:
            page.refresh()
        except Exception:  # noqa: BLE001 - a broken read is not a dead button
            log.warning("Could not refresh %s.", what, exc_info=True)

    def refresh_reports(self) -> None:
        """Rebuild the reports screen from stored history."""
        self.reports.refresh(self.service.snapshot(), self.service.clock.local_now())

    def refresh_sessions(self) -> None:
        """Rebuild the study sessions screen from the stored plan."""
        self.sessions.refresh(self.service.snapshot(), self.service.clock.local_now())

    def _show_still_studying(self, active, quiet_seconds: int) -> None:
        """A long quiet stretch: ask, on the UI thread, once.

        Unanswered means pause: the prompt closes itself after a minute and
        `accepted_by_user` stays false, which is the same answer as "Pause now".
        """
        from app.ui.qt.still_studying import StillStudyingPrompt

        if self._still_studying is not None:
            return
        minutes = max(1, int(quiet_seconds) // 60)
        prompt = StillStudyingPrompt(quiet_minutes=minutes, parent=self)
        self._still_studying = prompt
        try:
            prompt.exec()
        finally:
            self._still_studying = None
            prompt.close()
        self.service.quiet_answered(keep_going=prompt.accepted_by_user)

    def _manage_study_plans(self) -> None:
        """The plans behind the sittings: give one its book, or delete it.

        The dialog's own `changed` signal is wired to `refresh_sessions`: a
        deleted plan takes its future sittings with it, and a screen that did
        not re-read them would keep showing sittings that no longer exist.
        """
        from app.ui.qt.manage_plans import ManagePlansDialog

        today = self.service.clock.local_now().date().isoformat()
        dialog = ManagePlansDialog(self.service, today=today, parent=self)
        dialog.changed.connect(self.refresh_sessions)
        dialog.exec()
        dialog.close()

    def _edit_study_session(self, session_id: int) -> None:
        """Change one imported sitting in place: same row, marked as changed."""
        from app.ui.qt.session_editor import BookPicker, SessionEditDialog

        session = next(
            (item for item in self.service.study_sessions() if item.id == session_id),
            None,
        )
        if session is None:
            return

        dialog = SessionEditDialog(
            session, self._study_save_callback(session_id), self,
            books=BookPicker(self.service),
        )
        if dialog.exec() == SessionEditDialog.Accepted:
            self.refresh_sessions()

    def _study_save_callback(self, session_id: int):
        """What the editor's Save button runs, named field by named field.

        Not `**values`: the dialog hands over a dictionary, and a dictionary
        passes straight through a signature check, so a field the service does
        not accept became a TypeError inside a slot - the dialog stayed open
        with his edit in it and no message, which is exactly what he reported
        on 26 Dec. Spelled out here, a field that does not exist is an error at
        the call site, in the test that drives this dialog, not at his desk.
        """

        def save(values: dict) -> list[str]:
            repeat = values.get("repeat", "once")
            weekdays = values.get("weekdays") or []
            problems = self.service.update_study_session(
                session_id,
                start_time=values.get("start_time"),
                duration_minutes=values.get("duration_minutes"),
                name=values.get("name"),
                allowed_apps=values.get("allowed_apps"),
                allowed_domains=values.get("allowed_domains"),
                website_policy=values.get("website_policy"),
            )
            if problems:
                return problems
            if repeat == "weekly":
                # The sitting stays as it is; the rule produces the weeks after
                # it, starting from this one.
                return self.service.repeat_study_session(session_id, weekdays)
            return []

        return save

    def _continue_study_break(self) -> None:
        """He pressed the ring: start the sitting, start the break, or continue.

        One control, because the sitting knows which of the three it is
        waiting for and he does not have to.
        """
        if self.service.press_study():
            self.refresh_sessions()

    # ------------------------------------------------- study reader + sound
    def _sync_study(self, snapshot) -> None:
        """Open the reader for a running session, close it when it ends."""
        # Once a day, and free on every other tick: sittings whose date has gone
        # without a press are closed as passed, and he hears about them once.
        try:
            self.service.announce_passed_sittings()
        except Exception:  # noqa: BLE001 - a notice must not stop the tick
            pass
        active = getattr(snapshot, "study_active", None)
        self._sync_waiting_prompt(active)
        if not isinstance(active, dict):
            if not getattr(snapshot, "study_known", True):
                # The status poll could not read the plan at all. That is not
                # the sitting ending, and the reader is not the poll's to
                # close: it stays exactly as it is until a poll that knows
                # says otherwise. Closing it here is what made the reader
                # vanish in the middle of a sitting.
                return
            if self._study_window is not None:
                self._study_window.close()
                self._study_window = None
            self._stop_study_sound()
            self._study_just_ended()
            return
        if active.get("ready"):
            # The book opens when he presses Start, not before: until then the
            # sitting has not begun and nothing about it is running.
            if self._study_window is not None:
                self._study_window.close()
                self._study_window = None
            self._stop_study_sound()
            return
        self._remember_running(active)
        if self._study_window is None:
            self._open_study_reader(active)
        if self._study_window is not None:
            # Study time, not wall time: the reader counts what he actually
            # studies, so a 30-minute sitting on 25/5 reads 25 minutes.
            self._study_window.set_remaining(
                int(active.get("work_remaining_seconds",
                               active.get("remaining_seconds", 0)) or 0)
            )
            pomodoro_now = active.get("pomodoro")
            on_break_now = (isinstance(pomodoro_now, dict)
                            and pomodoro_now.get("kind") != "WORK")
            self._study_window.set_break(
                int(pomodoro_now.get("remaining_seconds") or 0)
                if on_break_now else None
            )
            self._study_window.set_paused(bool(active.get("paused_manual")))
            # The reader carries the light sign that the extension is talking to
            # the agent: without it the browser is closed for the sitting, so it
            # is the one fact worth showing on that window.
            self._study_window.set_browser_connected(
                bool(getattr(snapshot, "browsers_connected", 0))
            )
        # The rain belongs to work time. A break is his to use the machine, and
        # a paused sitting is not running, so both go quiet.
        pomodoro = active.get("pomodoro")
        on_break = isinstance(pomodoro, dict) and pomodoro.get("kind") != "WORK"
        # The rain belongs to work he is actually doing: not to a sitting that
        # is waiting for his press, not to a break waiting to be started.
        if (active.get("paused") or active.get("waiting") or on_break
                or active.get("ready") or active.get("break_ready")):
            self._stop_study_sound()
        else:
            self._start_study_sound()

    def _sync_waiting_prompt(self, active) -> None:
        """The big Start / Continue window, shown only while a sitting waits.

        One window, showing the sitting that is waiting now: a press, a skip or
        a day that ended all make it disappear, because it asks the snapshot
        whether anything is still waiting on every tick instead of being opened
        and forgotten.
        """
        from app.ui.qt.waiting_prompt import WaitingPrompt

        waiting = isinstance(active, dict) and (
            bool(active.get("ready")) or bool(active.get("waiting")))
        if not waiting:
            if self._waiting_prompt is not None:
                self._waiting_prompt.clear()
            return
        if self._waiting_prompt is None:
            self._waiting_prompt = WaitingPrompt(self)
            self._waiting_prompt.pressed.connect(self._press_from_prompt)
        self._waiting_prompt.show_for(active)

    def _press_from_prompt(self) -> None:
        """He pressed the big button: the same press the ring makes."""
        self._continue_study_break()
        if self._waiting_prompt is not None:
            self._waiting_prompt.clear()

    # ------------------------------------------------- study block surface
    def _sync_study_block(self) -> None:
        """Cover a disallowed app while a session runs, and only then.

        The decision is the machine's (it knows the allow-list, the interval
        and who is protected); this only paints it and puts focus back where
        he should be. Nothing is killed.
        """
        target = self.service.study_block()
        if not isinstance(target, dict):
            if self._block_surface is not None:
                self._block_surface.hide()
            return
        if self._block_surface is None:
            from app.ui.qt.block_surface import BlockSurface

            self._block_surface = BlockSurface()
            self._block_surface.return_requested.connect(self._back_to_studying)
        self._block_surface.show_target(target)
        self._back_to_studying()

    def _back_to_studying(self) -> None:
        """Put the reader (or this window) in front, so the block holds."""
        window = self._study_window
        if window is not None:
            window.showNormal()
            window.raise_()
            window.activateWindow()
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _open_study_reader(self, active: dict) -> None:
        from app.core.study.models import StudySession

        session = StudySession(
            id=active.get("id"),
            date=str(active.get("date") or ""),
            start_time=str(active.get("start_time") or "00:00"),
            duration_seconds=int(active.get("duration_seconds") or 60),
            subject=str(active.get("subject") or ""),
            name=str(active.get("name") or ""),
            pdf_path=str(active.get("pdf_path") or ""),
            allowed_apps=tuple(active.get("allowed_apps") or ()),
            counted_apps=tuple(active.get("counted_apps") or ()),
            enabled=bool(active.get("enabled", True)),
        )
        try:
            from app.ui.qt.pdf_reader import StudyPdfWindow
        except Exception as exc:  # noqa: BLE001 - a missing QtPdf must not kill the GUI
            # A packaged build once shipped without PySide6.QtPdf and the whole
            # window failed to construct. The reader is optional equipment: the
            # rules, the sessions and the allow-list all work without it, so it
            # says what is missing and steps aside.
            log.warning("The study reader is unavailable: %s", exc)
            self.sessions.set_reader_note(
                tr("study.reader_unavailable", detail=str(exc))
            )
            return
        self.sessions.set_reader_note("")
        # A profile written before the library holds the path he picked; the
        # first use copies it in, and the page progress moves with it.
        self.service.adopt_study_file(session.subject)
        path = resolve_session_file(session, self.service.db)
        if path is None:
            # Ask once, at the moment the file is needed, then remember the
            # answer for the subject so no later sitting asks again.
            path, _ = QFileDialog.getOpenFileName(
                self, tr("study.title"),
                str(Path.home()), "PDF (*.pdf)",
            )
            if not path:
                return
            try:
                # Copied into the private library first, so the sitting keeps
                # working if he moves or deletes the original, and the backup
                # contains the document it refers to.
                path = self.service.set_study_file(session.subject, path, session.pdf_path)
            except LibraryError as exc:
                QMessageBox.warning(self, tr("study.title"), str(exc))
                return
            except Exception:  # noqa: BLE001 - a failed remember must not block reading
                log.debug("Could not remember the study file.", exc_info=True)
        self._study_window = StudyPdfWindow(
            session, path, self.service.db, probe=self._study_probe, parent=None,
        )
        self._study_window.closed.connect(self._study_window_closed)
        self._study_window.pause_toggled.connect(self._toggle_study_pause)
        self._study_window.show()
        self._study_window.raise_()
        self._study_window.activateWindow()

    def _study_window_closed(self) -> None:
        self._study_window = None

    def _toggle_study_pause(self, paused: bool) -> None:
        """His pause button: freeze the sitting, or pick it back up.

        The sitting's own clock is what freezes, so the time he spends paused is
        given back and never counts as study - not in the sitting's totals, not
        in the day's study total, not in the stats. A pause he asked for ends
        only when he asks, even with him sitting right there.
        """
        try:
            if paused:
                self.service.pause_study_now()
            else:
                self.service.resume_study_now()
        except Exception:  # noqa: BLE001 - a button must never break the sitting
            log.warning("Could not change the sitting's pause.", exc_info=True)

    # ------------------------------------------------- study questions window
    def _remember_running(self, active: dict) -> None:
        """Keep the sitting that is running, and how much of it is left.

        The end of a sitting is not a signal the machine sends: the snapshot
        simply stops naming one. What separates "it finished" from "he skipped
        it, or it was deleted" is how much time was left on the last tick.
        """
        if active.get("ready"):
            return
        self._running_sitting = dict(active)
        self._running_remaining = int(active.get("remaining_seconds") or 0)

    def _study_just_ended(self) -> None:
        """A sitting that ran out opens its questions; a skipped one does not."""
        running = self._running_sitting
        remaining = self._running_remaining
        self._running_sitting = None
        self._running_remaining = None
        if not running or remaining is None or remaining > 90:
            return
        self.open_study_questions(running)

    def open_study_questions(self, active: dict) -> None:
        """Ask this sitting's questions, against this sitting's own key."""
        from app.ui.qt.questions import QuestionsWindow

        try:
            self.service.ensure_study_questions()
        except Exception:  # noqa: BLE001 - an empty bank is not a crash
            log.warning("Could not prepare the questions.", exc_info=True)
        session = self._session_from_active(active)
        if session is None:
            return
        if self._questions_window is not None:
            self._questions_window.close()
        self._questions_window = QuestionsWindow(self.service, session, parent=None)
        self._questions_window.show()
        self._questions_window.raise_()
        self._questions_window.activateWindow()

    def _session_from_active(self, active: dict):
        from app.core.study.models import StudySession

        try:
            return StudySession(
                id=active.get("id"),
                date=str(active.get("date") or ""),
                start_time=str(active.get("start_time") or "00:00"),
                duration_seconds=int(active.get("duration_seconds") or 60),
                subject=str(active.get("subject") or ""),
                name=str(active.get("name") or ""),
                pdf_path=str(active.get("pdf_path") or ""),
                allowed_apps=tuple(active.get("allowed_apps") or ()),
                counted_apps=tuple(active.get("counted_apps") or ()),
                enabled=bool(active.get("enabled", True)),
            )
        except Exception:  # noqa: BLE001 - a half-read sitting asks nothing
            log.warning("Could not read the sitting that just ended.", exc_info=True)
            return None

    def _start_study_sound(self) -> None:
        """Play the study sound, looping, for as long as the session runs.

        A WAV goes through QSoundEffect, which mixes in the audio thread and
        repeats the sample buffer without a gap, so the built-in rain's
        crossfaded loop point stays seamless. Anything else goes through
        QMediaPlayer, which is the right tool for compressed formats even
        though its looping can leave a small gap.
        """
        path = self.service.study_sound_path()
        if not path or self._study_player is not None:
            return
        try:
            from PySide6.QtCore import QUrl

            from app.core.study.sounds import sound_backend

            if sound_backend(path) == "effect":
                from PySide6.QtMultimedia import QSoundEffect

                effect = QSoundEffect()
                effect.setSource(QUrl.fromLocalFile(path))
                effect.setLoopCount(int(QSoundEffect.Infinite.value))
                effect.setVolume(0.6)
                effect.play()
                self._study_player = effect
            else:
                from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

                self._study_audio = QAudioOutput()
                self._study_audio.setVolume(0.6)
                player = QMediaPlayer()
                player.setAudioOutput(self._study_audio)
                player.setSource(QUrl.fromLocalFile(path))
                player.setLoops(QMediaPlayer.Loops.Infinite)
                player.play()
                self._study_player = player
        except Exception:  # noqa: BLE001 - no audio device must not stop a session
            log.warning("Could not play the study sound.", exc_info=True)
            self._study_player = None
        self._block_surface = None

    def _stop_study_sound(self) -> None:
        if self._study_player is not None:
            try:
                self._study_player.stop()
            except Exception:  # noqa: BLE001
                log.debug("Could not stop the study sound.", exc_info=True)
            self._study_player = None
        self._block_surface = None

    # -------------------------------------------------------- study sessions
    def _import_study_plan(self) -> None:
        """Read a plan file and report exactly what was and was not imported."""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("study.import"), "", "JSON (*.json);;All files (*)"
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, tr("study.title"), str(exc))
            return
        result = self.service.import_study_plan(text)
        if not result.ok:
            detail = "\n".join(problem.describe() for problem in result.problems[:8])
            self._study_message(
                QMessageBox.Warning,
                tr("study.import_failed", count=len(result.problems)) + "\n\n" + detail,
            )
        else:
            if result.skipped_excluded:
                text = tr("study.import_excluded", count=result.imported,
                          skipped=result.skipped_excluded)
            elif result.skipped_existing:
                text = tr("study.import_skipped", count=result.imported,
                          skipped=result.skipped_existing)
            else:
                text = tr("study.import_ok", count=result.imported)
            if result.warnings:
                text += "\n\n" + tr("study.import_warnings") + "\n" + "\n".join(
                    warning.describe() for warning in result.warnings[:8]
                )
            self._study_message(QMessageBox.Information, text)
        self.refresh_sessions()

    def _study_message(self, icon, text: str) -> None:
        """One message box, with a translated button instead of Qt's "OK"."""
        box = QMessageBox(self)
        box.setIcon(icon)
        box.setWindowTitle(tr("study.title"))
        box.setText(text)
        box.setStandardButtons(QMessageBox.Ok)
        box.button(QMessageBox.Ok).setText(tr("dlg.ok"))
        box.exec()

    def _skip_study_session(self, session_id: int) -> None:
        """Skip one sitting: it will not run, and the queue moves on."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("study.title"))
        box.setText(tr("study.skip_confirm"))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.button(QMessageBox.Yes).setText(tr("study.skip"))
        box.button(QMessageBox.Cancel).setText(tr("dlg.cancel"))
        if box.exec() != QMessageBox.Yes:
            return
        if self.service.skip_study_session(int(session_id)):
            self.statusBar().showMessage(tr("study.skipped"), 4000)
        self.refresh_sessions()

    def _delete_study_session(self, session_id: int) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("study.title"))
        box.setText(tr("study.delete") + "?")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.button(QMessageBox.Yes).setText(tr("dlg.delete"))
        box.button(QMessageBox.Cancel).setText(tr("dlg.cancel"))
        if box.exec() != QMessageBox.Yes:
            return
        if self.service.delete_study_session(int(session_id)):
            self.statusBar().showMessage(tr("study.deleted"), 4000)
        self.refresh_sessions()

    def rules_title_widget(self):
        """The section header the Rules nav item scrolls to."""
        return self.rules_title

    # ------------------------------------------------------- language switch
    def _switch_language(self, code: str) -> None:
        applied = apply_language_for(self.service, code)
        log.info("UI language switched to %s", applied)

    def _switch_theme(self, choice: str) -> None:
        applied = apply_theme_for(self.service, choice)
        log.info("UI theme set to %s (%s)", appearance_manager().choice(), applied)

    def apply_nav_icons(self) -> None:
        """Re-draw the sidebar glyphs in the active theme's own colours."""
        from app.ui.qt import theme as theme_module

        tokens = theme_module.active()
        for button, kind in getattr(self, "_nav_kinds", {}).items():
            button.setIcon(nav_icon(kind, tokens.text_dim, tokens.accent_text))
            button.setIconSize(QSize(18, 18))

    def _on_theme_changed(self, _palette: str) -> None:
        self.apply_nav_icons()
        self.retranslate_ui()
        self.refresh()

    def _on_language_changed(self, _code: str) -> None:
        self.retranslate_ui()
        self.refresh()
        self.refresh_timeline()

    def _watch_platform_health(self) -> None:
        """Re-run the idle check every 30 seconds and warn while it fails.

        The idle counter is what "he left the desk" is built on, so a machine
        where it cannot be read is a machine where a sitting counts in front of
        an empty chair. This is the one platform call worth checking on a timer:
        it is a single GetLastInputInfo, and the alternative is silence.
        """
        from app.core import health

        try:
            now = self.service.clock.mono()
        except Exception:  # noqa: BLE001 - a clock failure is not this feature
            return
        if self._health_checked_at and now - self._health_checked_at < 30:
            return
        self._health_checked_at = now
        try:
            check = health.check_idle()
        except Exception:  # noqa: BLE001 - a broken check must not break the window
            log.debug("Platform health check failed to run.", exc_info=True)
            return
        if check.ok or check.unsupported:
            self._health_note = ""
        else:
            self._health_note = tr("health.idle_warning")

    def _repair_link(self) -> None:
        """Bring the browser link up without sending him into Settings.

        Success is shown by the panel itself: the line turns into the port it
        listens on and the button goes away. A failure keeps the button and adds
        one sentence, so a press that changed nothing does not look like a press
        that was ignored.
        """
        self.link_fix_button.setEnabled(False)
        try:
            ok, _code, _port = self.service.repair_browser_link()
        except Exception:  # noqa: BLE001 - a repair attempt must not crash the window
            log.warning("Could not repair the browser link.", exc_info=True)
            ok = False
        finally:
            self.link_fix_button.setEnabled(True)
        self._link_fix_note = "" if ok else tr("mw.link_fix_failed")
        self.refresh()

    # ------------------------------------------------------------- updates
    def _check_for_updates(self) -> None:
        """Ask GitHub, off the UI thread, whether a newer build exists."""
        if self._update_state in ("busy", "ready") or self._pending_update is not None:
            return

        def work() -> None:
            try:
                info = update.fetch_feed()
            except update.UpdateError:
                return          # offline, blocked, malformed: stay quiet
            if update.is_newer(info.version, __version__):
                self.update_offer.emit(info)

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _show_update_offer(self, info: object, *, explicit: bool = False) -> None:
        """Offer a newer build, unless he already put this one aside.

        The launch and six-hourly checks come in here silently, so a dismissed
        version must not come back on its own; the check in Settings passes
        `explicit` and forgets the dismissal, because pressing it is him asking.
        """
        if not isinstance(info, update.ReleaseInfo):
            return
        self._pending_update = info
        if explicit:
            self._forget_dismissal()
        elif info.version and info.version == self._dismissed_version():
            self._update_state = ""
            self._render_update_state()
            return
        self._update_state = "offer"
        self._render_update_state()

    def _dismissed_version(self) -> str:
        """The version he pressed «لاحقًا» on, or ""."""
        try:
            return str(self.service.db.get_setting("update_dismissed_version", "") or "")
        except Exception:  # noqa: BLE001 - a broken profile must not break the card
            return ""

    def _forget_dismissal(self) -> None:
        if not self._dismissed_version():
            return
        try:
            self.service.db.set_setting("update_dismissed_version", "")
        except Exception:  # noqa: BLE001
            log.debug("Could not clear the dismissed update.", exc_info=True)

    def _dismiss_update(self) -> None:
        """«لاحقًا»: this build's offer goes away until a newer one appears."""
        version = getattr(self._pending_update, "version", "")
        if version:
            try:
                self.service.db.set_setting("update_dismissed_version", version)
            except Exception:  # noqa: BLE001
                log.debug("Could not remember the dismissed update.", exc_info=True)
        self.update_whats_new.setChecked(False)
        self.update_notes.setVisible(False)
        self._update_state = ""
        self._render_update_state()

    def _notes_text(self) -> str:
        """The release's own notes in the app's language, one item per line.

        Never a made-up summary: a version with nothing written down says so.
        The feed carries both languages, so switching language re-reads the
        card rather than leaving the other language's bullets on screen.
        """
        from app.i18n import current_language

        notes = ()
        reader = getattr(self._pending_update, "notes_for", None)
        if callable(reader):
            notes = tuple(reader(current_language()) or ())
        if not notes:
            return tr("update.notes_missing")
        return "\n".join(f"\u2022 {line}" for line in notes)

    def _toggle_update_notes(self, shown: bool) -> None:
        self.update_notes.setText(self._notes_text())
        self.update_notes.setVisible(shown)
        self.update_whats_new.setText(
            tr("update.whats_new_hide") if shown else tr("update.whats_new")
        )

    @staticmethod
    def _update_size(info: object) -> str:
        """The download's size in whole megabytes, or "" when it is unknown."""
        size = getattr(info, "size", 0) or 0
        if not size:
            return ""
        return str(max(1, round(size / (1024 * 1024))))

    def _place_update_card(self) -> None:
        """Move the offer under the current screen's header.

        The offer is about the app, not about one screen, so it follows him
        from page to page. It sits under that page's header rather than above
        it: the window still starts with its own name, and the offer is the
        first thing under it. A hidden widget takes no room in a layout, so a
        window with nothing to offer is laid out exactly as before.
        """
        page = self.pages.currentWidget()
        layout = page.layout() if page is not None else None
        if isinstance(layout, QVBoxLayout):
            layout.insertWidget(1, self.update_bar)

    def _render_update_state(self) -> None:
        """Turn the state into words in one place, so no label goes stale.

        The bar used to be set from five different methods, and each one wrote
        its own line: after a failed download the button still said "restart",
        because nothing reset it. Every transition now calls this.
        """
        info = self._pending_update
        version = getattr(info, "version", "") if info is not None else ""
        size = self._update_size(info)
        state = self._update_state
        if state == "offer":
            self.update_title.setText(tr("update.available", version=version))
            self.update_label.setText(
                tr("update.offer_detail", current=__version__, size=size)
                if size else tr("update.offer_detail_unknown", current=__version__)
            )
            self.update_button.setText(tr("update.download"))
            self.update_button.setEnabled(True)
        elif state == "busy":
            self.update_title.setText(tr("update.downloading"))
            self.update_label.setText(
                tr("update.busy_detail", size=size) if size
                else tr("update.busy_detail_unknown")
            )
            self.update_button.setText(tr("update.busy_button"))
            self.update_button.setEnabled(False)
        elif state == "ready":
            self.update_title.setText(tr("update.ready", version=version))
            running = self._study_is_running()
            self.update_label.setText(
                tr("update.restart_wait") if running
                else tr("update.ready_detail", version=version)
            )
            self.update_button.setText(tr("update.restart"))
            self.update_button.setEnabled(not running)
        elif state == "failed":
            self.update_title.setText(tr("update.failed"))
            self.update_label.setText(tr("update.failed_detail"))
            self.update_button.setText(tr("update.retry"))
            self.update_button.setEnabled(True)
        self.update_button.setToolTip(
            tr("update.restart_hint") if state == "ready" else "")
        offer = state == "offer"
        self.update_whats_new.setVisible(offer)
        self.update_later.setVisible(offer)
        if not offer:
            # The notes belong to the offer: a download that is running or done
            # is not the moment to re-read them.
            self.update_whats_new.setChecked(False)
            self.update_notes.setVisible(False)
        elif not self.update_notes.isHidden():
            # A language switch while the notes are open re-reads them in the
            # new language instead of leaving the old one on screen.
            self.update_notes.setText(self._notes_text())
        shown = state in ("offer", "busy", "ready", "failed")
        if shown:
            self._place_update_card()
        self.update_bar.setVisible(shown)

    def _update_button_pressed(self) -> None:
        """One button, two jobs: download the update, then restart into it."""
        if self._update_state == "ready":
            self._restart_into_update()
            return
        self._download_update()

    def _download_update(self) -> None:
        """Fetch and unpack the update only after he asks for it."""
        info = self._pending_update
        if info is None or self._update_state == "busy":
            return
        self._update_state = "busy"
        self._render_update_state()

        def work() -> None:
            try:
                root = update.updates_root()
                root.mkdir(parents=True, exist_ok=True)
                archive = update.download(
                    info.url,
                    root / f"TimeManager-{info.version}.zip",
                    info.sha256,
                    info.size,
                )
                update.stage(archive, root / info.version)
                archive.unlink(missing_ok=True)
                # One staged copy is enough; the old ones cost disk and one of
                # them is what the launch hand-off could reach by mistake.
                update.prune_staged(root, keep=info.version)
            except (update.UpdateError, OSError) as exc:
                self.update_failed.emit(str(exc))
                return
            self.update_staged.emit(info)

        threading.Thread(target=work, name="update-download", daemon=True).start()

    def _finish_update(self, info: object) -> None:
        version = getattr(info, "version", "")
        self._update_state = "ready"
        self._update_version = version
        # The button becomes the restart: the build on disk is already the new
        # one, and quitting by hand to reach it is the thing he complained about.
        self._render_update_state()

    def _study_is_running(self) -> bool:
        """Is a sitting running right now, which a restart would cut short?"""
        try:
            snapshot = self.service.snapshot()
        except Exception:  # noqa: BLE001 - never block an update on a snapshot
            return False
        return isinstance(getattr(snapshot, "study_active", None), dict)

    def _update_restart_enabled(self) -> None:
        """Refuse to restart under a running sitting, and say why.

        A restart kills this process, so it would end the sitting where it
        stands: the time up to now is kept, but the sitting is over and its
        window is gone. That is not a thing to do to him without asking, so the
        button is off while one runs and the line above says what it waits for.
        """
        if self._update_state == "ready":
            self._render_update_state()

    def _restart_into_update(self) -> None:
        """Start the staged build - the new exe on disk - and leave this one.

        Nothing is carried across: the staged build reads the same profile, so
        settings, the plan, the page he stopped at and the queue all come back.
        What does not come back is anything held only in this process, which is
        why the sitting check above exists and why the timer is stopped first.
        """
        if self._update_state != "ready":
            return
        if self._study_is_running():
            return
        from app.core import update

        # Exactly the build that was just staged. Asking for "the newest
        # staged folder" is what used to start an older copy when the new one
        # was half-unpacked, and that copy then offered the same update again.
        staged = update.staged_launch_target(__version__, prefer=self._update_version)
        if staged is None:
            self._update_state = "failed"
            self._render_update_state()
            return
        if not update.is_bootable(staged):
            # An exe with no payload is not a build: discard it and say so
            # rather than starting a Windows bootloader dialog.
            log.warning("Staged build %s is incomplete; discarding it.", staged)
            update.discard_staged(staged)
            self._update_state = "failed"
            self._render_update_state()
            return
        exe = next((staged / name for name in ("TimeManagerTray.exe", "TimeManager.exe")
                    if (staged / name).is_file()), None)
        if exe is None:
            self._update_state = "failed"
            self._render_update_state()
            return
        try:
            import subprocess

            from app.windows.spawn import no_window_kwargs

            subprocess.Popen([str(exe)], cwd=str(staged), **no_window_kwargs())
        except OSError:
            log.warning("Could not start the updated build.", exc_info=True)
            self.update_label.setText(tr("update.failed"))
            self._update_state = "failed"
            return
        # Leave cleanly: the same quit path a menu exit takes, so the service
        # flushes what it holds before this process ends.
        from PySide6.QtWidgets import QApplication

        QApplication.instance().quit()

    def _fail_update(self, message: str) -> None:
        log.warning("update download failed: %s", message)
        self._update_state = "failed"
        self._render_update_state()

    def retranslate_ui(self) -> None:
        """Re-apply every static string from the catalog (live, no restart)."""
        from app.i18n import current_language

        self._render_update_state()
        self.title_label.setText(tr("mw.title"))
        self.subtitle.setText(tr("mw.starting"))
        self.health_chip.update_text(tr("mw.chip_starting"), "muted")
        for minutes, action in self._pause_actions:
            action.setText(tr("mw.pause_for", minutes=minutes))
        self._pause_all_action.setText(
            tr("mw.pause_until_tomorrow", hours=MAX_PAUSE_MINUTES // 60)
        )
        self.resume_action.setText(tr("mw.resume"))
        self.update_whats_new.setText(
            tr("update.whats_new_hide") if self.update_whats_new.isChecked()
            else tr("update.whats_new")
        )
        self.update_later.setText(tr("update.later"))
        self.link_fix_button.setText(
            tr("mw.link_fix_port") if self._link_fix_kind == viewmodel.LINK_BUSY
            else tr("mw.link_fix_retry")
        )
        self.new_rule_button.setText(tr("mw.new_rule"))
        self.import_button.setText(tr("mw.import_schedule"))
        self.guide_button.setText(tr("mw.guide"))
        self.rules_title.setText(tr("mw.rules_title"))
        self.brand.setText(tr("mw.title"))
        self.nav_dashboard.setText(tr("nav.dashboard"))
        self.nav_day.setText(tr("nav.day"))
        self.nav_stats.setText(tr("nav.stats"))
        self.nav_sessions.setText(tr("nav.sessions"))
        self.nav_reports.setText(tr("nav.reports"))
        self.nav_rules.setText(tr("nav.rules"))
        self.nav_settings.setText(tr("nav.settings"))
        self.browser_panel.set_title(tr("mw.panel_browser"))
        self.help_button.setText(tr("mw.panel_help"))
        self.link_panel.set_title(tr("mw.panel_link"))
        self.detector_panel.set_title(tr("mw.panel_detectors"))
        self.timeline_panel.set_title(tr("mw.panel_timeline"))

        active = current_language()
        for code, action in self._language_actions.items():
            action.setChecked(code == active)
        # The header button offers the *other* language, by its own name.
        other = "en" if active == "ar" else "ar"
        self.language_button.setText(language_name(other))
        self.language_button.setToolTip(tr("tray.language"))

        for choice, action in self._theme_actions.items():
            action.setText(tr(f"set.theme_{choice}"))
            action.setChecked(choice == appearance_manager().choice())
        self.theme_button.setText(tr(f"set.theme_{appearance_manager().choice()}"))
        self.theme_button.setToolTip(tr("set.group_appearance"))
        self.reports.retranslate()
        self.sessions.retranslate()
        self.day_page.retranslate()
        self.stats_page.retranslate()
        if self._block_surface is not None:
            self._block_surface.retranslate()

        if self._empty is not None:
            self._empty.set_texts(tr("mw.empty"), tr("mw.empty_action"))
        if self.tour is not None:
            self.tour.retranslate()

    # ------------------------------------------------------------------ paint
    def refresh(self) -> None:
        snapshot = self.service.snapshot()
        self.setWindowTitle(viewmodel.window_title(snapshot))

        role, text = viewmodel.health(snapshot)
        self.health_chip.update_text(text, role)
        # Use the agent's clock: the dashboard must agree with the accounting
        # (and the demo/screenshot runs on a fake clock).
        self.subtitle.setText(
            f"{snapshot.day} · {viewmodel.format_reset(self.service.clock.local_now())}"
            f" · v{snapshot.agent_version}"
        )

        banner = viewmodel.pause_banner(snapshot) or self._link_fix_note
        self.banner.setText(banner or "")
        self.banner.setVisible(bool(banner))
        self.banner_row.setVisible(bool(banner) or self._ask_again_shown)
        self._watch_platform_health()
        notices = viewmodel.security_notices(snapshot)
        if self._health_note:
            notices = notices + [("warn", self._health_note)]
        self.security_banner.set_notices(notices)
        self.pause_button.setText(
            tr("mw.paused_chip",
               duration=viewmodel.format_duration(snapshot.pause_remaining_seconds))
            if snapshot.paused else tr("mw.pause")
        )
        self.resume_action.setEnabled(snapshot.paused)

        for card, tile in zip(self.tile_cards, viewmodel.stat_tiles(snapshot)):
            card.set_tile(tile)

        rows = viewmodel.rule_rows(snapshot)
        self._sync_cards(rows)
        self._apply_icons(rows, snapshot)
        self.rules_meta.setText(
            tr("mw.rules_meta", count=len(rows),
               active=sum(1 for r in rows if r.enabled))
        )

        self.browser_panel.clear()
        for line in viewmodel.browser_lines(snapshot):
            self.browser_panel.add_line(line)
        self.link_panel.clear()
        for line in viewmodel.link_lines(snapshot):
            # The failure line is a sentence, not a socket address: mono only
            # suits the line that carries the port.
            self.link_panel.add_line(line, mono=bool(snapshot.ipc_running))
        kind, _port = viewmodel.link_failure(getattr(snapshot, "ipc_last_error", ""))
        fixable = (not snapshot.ipc_running) and kind != viewmodel.LINK_MISSING
        self._link_fix_kind = kind
        self.link_fix_button.setVisible(fixable)
        if fixable:
            self.link_fix_button.setText(
                tr("mw.link_fix_port") if kind == viewmodel.LINK_BUSY
                else tr("mw.link_fix_retry")
            )
        if snapshot.ipc_running:
            self._link_fix_note = ""
        self.detector_panel.clear()
        for line in viewmodel.detector_lines(snapshot):
            self.detector_panel.add_line(line)
        if self.pages.currentWidget() is self.reports:
            # Reports read stored history: rebuild them only while visible.
            self.reports.refresh(snapshot, self.service.clock.local_now())
        elif self.pages.currentWidget() is self.sessions:
            self.sessions.refresh(snapshot, self.service.clock.local_now())
        self._sync_study(snapshot)
        self._sync_study_block()
        if self.tray is not None:
            self.tray.update_status(snapshot)

    # ------------------------------------------------------------------ icons
    @staticmethod
    def _icon_key(row) -> str:
        prefix = "web" if row.is_website else "exe"
        # For a website the domain is the identity: target may still be a URL
        # typed by hand, and a URL built into the favicon path 404s.
        name = (getattr(row, "domain", "") or row.target or row.name)
        return f"{prefix}:{name.lower()}"

    def _apply_icons(self, rows, snapshot) -> None:
        """Paint each row's real icon when the target has one.

        Nothing is downloaded: a website icon comes from the browser tab that
        is already open (or from the cache on disk), an app icon from the
        executable that is running. A target with neither keeps the initial.
        """
        web_icons = getattr(snapshot, "web_icons", None) or {}
        self._last_rows = list(rows)
        for row in rows:
            card = self._cards.get(row.rule_id)
            if card is None:
                continue
            key = self._icon_key(row)
            pixmap = self.icons.get(key)
            if pixmap is None and row.is_website:
                site = getattr(row, "domain", "") or row.target or row.name
                data_url = (web_icons.get(site) or web_icons.get(row.target)
                            or web_icons.get(row.name.lower()))
                if data_url:
                    pixmap = self.icons.store_data_url(key, data_url)
                else:
                    # Nothing from the browser: ask the site itself, in the
                    # background. The letter avatar stays until it lands.
                    self.favicons.request(key, site.lower())
            elif pixmap is None:
                pixmap = self._executable_icon(row)
            if pixmap is not None:
                self._rule_pixmaps[row.rule_id] = pixmap
                card.glyph.set_pixmap(pixmap)
            else:
                self._rule_pixmaps.pop(row.rule_id, None)

    def icon_for_name(self, name: str, kind: str = "app"):
        """The target's own icon for a name on the day and stats screens.

        The same cache the rules use, keyed the same way, so an app that
        already shows its icon on the dashboard shows it here without a second
        read. A site's icon is asked for once, from the site itself, on a
        worker thread; the screen repaints when it lands.
        """
        text = (name or "").strip()
        if not text:
            return None
        if kind == KIND_SITE:
            key = f"web:{text.lower()}"
            cached = self.icons.get(key)
            if cached is None:
                self.favicons.request(key, text.lower())
            return cached
        path = resolve_executable(text)
        if not path:
            now = time.monotonic()
            if now - self._exe_paths_at > 30.0:
                self._exe_paths = running_executable_paths()
                self._exe_paths_at = now
            path = resolve_executable(text, self._exe_paths)
        if not path:
            return None
        key = executable_icon_key(path, text)
        cached = self.icons.get(key)
        if cached is not None:
            return cached
        return self.icons.store_executable(key, path)

    def icon_for_rule(self, rule_id: int):
        """The rule's icon if one is known, for the reports and the tray."""
        return self._rule_pixmaps.get(rule_id)

    def _collect_favicons(self) -> None:
        """Paint the favicons that arrived since the last tick."""
        arrived = self.favicons.poll()
        if not arrived:
            return
        wanted = {self._icon_key(row): row.rule_id for row in self._last_rows}
        changed = False
        for key, pixmap in arrived:
            rule_id = wanted.get(key)
            if rule_id is None:
                continue
            self._rule_pixmaps[rule_id] = pixmap
            card = self._cards.get(rule_id)
            if card is not None:
                card.glyph.set_pixmap(pixmap)
            changed = True
        if changed:
            self.refresh()
            self._refresh_page(self.day_page, "the day screen")
            self._refresh_page(self.stats_page, "the stats screen")

    def wait_for_icons(self, timeout: float = 8.0) -> None:
        """Let pending favicon fetches finish (screenshots only, never the UI)."""
        from PySide6.QtWidgets import QApplication

        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline and self.favicons.busy():
            QApplication.processEvents()
            time.sleep(0.05)
        self._collect_favicons()

    def _executable_icon(self, row):
        """The executable's own icon, read from its path.

        The path comes from the rule when it already holds one (a rule picked
        with Browse), otherwise from the running process table, refreshed at
        most twice a minute. The cache is keyed on that path rather than on the
        image name, so two builds of the same name keep their own icons.
        """
        target = row.target or row.name
        name = (target or "").lower()
        path = resolve_executable(target)
        if not path:
            now = time.monotonic()
            if now - self._exe_paths_at > 30.0:
                self._exe_paths = running_executable_paths()
                self._exe_paths_at = now
            path = resolve_executable(target, self._exe_paths)
        if not path:
            return None
        key = executable_icon_key(path, target)
        cached = self.icons.get(key)
        if cached is not None:
            return cached
        return self.icons.store_executable(key, path)

    @property
    def cards(self) -> dict[int, RuleCard]:
        """Rule cards by rule id: a copy, so callers cannot corrupt the view."""
        return dict(self._cards)

    def _sync_cards(self, rows) -> None:
        if not rows:
            for card in self._cards.values():
                card.setParent(None)
                card.deleteLater()
            self._cards.clear()
            if self._empty is None:
                self._empty = EmptyState(tr("mw.empty"), tr("mw.empty_action"))
                self._empty.action_clicked.connect(self._new_rule)
                self.rules_layout.insertWidget(0, self._empty)
            return
        if self._empty is not None:
            self._empty.setParent(None)
            self._empty.deleteLater()
            self._empty = None

        seen: set[int] = set()
        for index, row in enumerate(rows):
            card = self._cards.get(row.rule_id)
            if card is None:
                card = RuleCard(row)
                card.toggle_requested.connect(self._toggle_rule)
                card.delete_requested.connect(self._delete_rule)
                card.edit_requested.connect(self._edit_rule)
                self._cards[row.rule_id] = card
                self.rules_layout.insertWidget(index, card)
            else:
                card.update_row(row)
                # keep the display order stable while numbers change
                current = self.rules_layout.indexOf(card)
                if current != index:
                    self.rules_layout.removeWidget(card)
                    self.rules_layout.insertWidget(index, card)
            seen.add(row.rule_id)
        for rule_id in list(self._cards):
            if rule_id not in seen:
                card = self._cards.pop(rule_id)
                card.setParent(None)
                card.deleteLater()

    def refresh_timeline(self) -> None:
        rows = self.service.enforcement_history(limit=40)
        self.timeline_panel.clear()
        if not rows:
            self.timeline_panel.add_line(tr("mw.nothing_enforced"))
            return
        for line in viewmodel.timeline(rows, limit=8):
            self.timeline_panel.add_line(line, mono=True)

    # ------------------------------------------------------------ guided tour
    def start_tour(self, steps=None) -> TourOverlay:
        """Highlight the dashboard step by step (shadow + arrows)."""
        if self.tour is not None:
            self.tour.skip()
            self.tour = None
        overlay = TourOverlay(self, tuple(steps) if steps else DEFAULT_STEPS)
        overlay.finished.connect(self._tour_finished)
        self.tour = overlay
        overlay.start()
        return overlay

    def _tour_finished(self, completed: bool) -> None:
        self.tour = None
        if completed:
            # Remember it so the first-run tour does not reappear every launch.
            try:
                if self.service.db is not None:
                    self.service.db.set_setting("tour_seen", True)
            except Exception:  # noqa: BLE001 - never break the UI over a flag
                log.debug("Could not store the tour flag.", exc_info=True)

    # ---------------------------------------------------------------- actions
    def _pause(self, minutes: int) -> None:
        self.service.pause(minutes)
        self.refresh()

    def _resume(self) -> None:
        self.service.resume()
        self.refresh()

    # -------------------------------------------------------------- rule edits
    def _new_rule(self) -> None:
        dialog = RuleDialog(None, parent=self)
        # The dialog stores, then confirms. It used to confirm first and let
        # this line raise into a Qt slot: "created" on screen, nothing stored.
        dialog.store = self.service.save_rule
        if dialog.exec():
            self.refresh()
            self.refresh_timeline()

    def _ask_again_for_rules(self) -> None:
        """Turn the question back on for rule deletes, from the notice itself."""
        confirm.set_asking(self.service.db, confirm.ASK_RULE_KEY, True)
        self._ask_again_shown = False
        self.ask_again_button.setVisible(False)
        self.banner.setText(tr("confirm.asking_again"))
        self.banner.setVisible(True)
        self.banner_row.setVisible(True)

    def _edit_rule(self, rule_id: int) -> None:
        rule = next((r for r in self.service.list_rules() if r.id == rule_id), None)
        if rule is None:
            return
        dialog = RuleDialog(rule, parent=self)
        dialog.store = self.service.save_rule
        if dialog.exec():
            self.refresh()

    def _import_schedule(self) -> None:
        """Apply a schedule file (JSON or CSV) to the rules it names."""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("mw.import_schedule"), "", tr("import.filter")
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as handle:
                text = handle.read()
            schedules = parse_schedule_document(text, os.path.basename(path))
            plan = plan_import(self.service.list_rules(), schedules)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("mw.import_schedule"), str(exc))
            return

        if not plan.applied:
            QMessageBox.information(
                self, tr("mw.import_schedule"),
                tr("import.none_matched", names=", ".join(plan.unmatched) or "-"),
            )
            return

        details = "\n".join(
            f"• {rule.name}: {viewmodel.schedule_text(schedule)}"
            for rule, schedule in plan.applied
        )
        body = tr("import.confirm_body", count=plan.count) + "\n\n" + details
        if plan.unmatched:
            body += "\n\n" + tr("import.unmatched", names=", ".join(plan.unmatched))
        answer = QMessageBox.question(
            self, tr("mw.import_schedule"), body,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        for rule, schedule in plan.applied:
            rule.schedule = schedule
            self.service.save_rule(rule)
        self.refresh()
        QMessageBox.information(
            self, tr("mw.import_schedule"), tr("import.done", count=plan.count)
        )

    def _delete_rule(self, rule_id: int) -> None:
        """Delete a rule, after asking: this is the one action with no undo."""
        rule = next((r for r in self.service.db.list_rules() if r.id == rule_id), None)
        if rule is None:
            return
        db = self.service.db
        if confirm.should_ask(db, confirm.ASK_RULE_KEY):
            accepted, silence = confirm.ask_rule_delete(self, rule.target or rule.name)
            if not accepted:
                return
            if silence:
                # He said once is enough; Settings can turn the question back on.
                confirm.set_asking(db, confirm.ASK_RULE_KEY, False)
        self.service.delete_rule(rule_id)
        self.statusBar().showMessage(tr("card.deleted"), 4000)
        if not confirm.should_ask(db, confirm.ASK_RULE_KEY):
            self._ask_again_shown = True
            self.ask_again_button.setVisible(True)
            self.banner_row.setVisible(True)
        self.refresh()

    def _toggle_rule(self, rule_id: int, enable: bool) -> None:
        self.service.set_rule_enabled(rule_id, enable)
        self.refresh()

    def _open_extension_help(self) -> None:
        """Install/pair instructions for the browser extension (Help button)."""
        ExtensionHelpDialog(self.service, parent=self).exec()

    def _after_study_wiped(self) -> None:
        """Every plan and sitting is gone: repaint every screen that showed one."""
        self.refresh()
        self.refresh_sessions()
        self.refresh_timeline()
        if self.tray is not None:
            self.tray.update_status(self.service.snapshot())

    def _open_settings(self) -> None:
        """Open settings where it lives: a page in this window."""
        self._select_nav("settings")

    # ------------------------------------------------------------------ window
    def closeEvent(self, event: QCloseEvent) -> None:
        """Closing hides to the tray; only Quit really exits (see tray menu)."""
        if self.tray is not None and self.tray.available:
            event.ignore()
            self._remember_geometry()
            self.hide()
            self.hide_to_tray.emit()
            return
        self._remember_geometry()
        super().closeEvent(event)

    def confirm_quit(self) -> bool:
        answer = QMessageBox.question(
            self, tr("mw.quit_title"), tr("mw.quit_body"),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return answer == QMessageBox.Yes
