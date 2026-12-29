"""GUI entry point: builds the QApplication, starts the agent, shows the window.

Also hosts `render_screenshots()`: used by `--gui-shot` and the Qt test suite
to render the real widgets offscreen into PNGs, so the dashboards in the docs
are produced by the shipping code rather than by hand.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from app.service import AgentAlreadyRunning, AgentService
from app.ui.qt import theme
from app.ui.qt.appearance import apply_saved_theme, apply_theme, appearance_manager
from app.ui.qt.language import apply_saved_language, language_manager
from app.ui.qt.main_window import MainWindow
from app.ui.qt.rule_editor import RuleDialog
from app.ui.qt.extension_help import ExtensionHelpDialog
from app.ui.qt.settings_dialog import SettingsDialog
from app.ui.qt.sizing import centre_dialogs, centre_main_window
from app.ui.qt.tray import QtNotifier, TrayController
from app.ui.qt.tray_popup import TrayPopup

log = logging.getLogger(__name__)


def create_app(argv: list[str] | None = None,
               *, theme_choice: str | None = None) -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(argv if argv is not None else sys.argv[:1])
    app.setApplicationName("Time Manager")
    app.setApplicationVersion(__import__("app").__version__)
    app.setQuitOnLastWindowClosed(False)  # the tray keeps the agent alive
    # The palette goes on before the first widget exists, so the very first
    # paint is already in the right theme (and `system` is resolved against
    # this display, not a guess made at import time).
    appearance_manager().apply(theme_choice or theme.DEFAULT_THEME, notify=False)
    return app


def _setting_or(service: AgentService, key: str, fallback):
    """The database value for `key`, or `fallback` if it is not there yet.

    The database is the live store for behavioural knobs (see
    app/config/settings.py); config.json only carries what the first paint
    needs. A missing row must never block startup, so this never raises.
    """
    try:
        if service.db is None:
            return fallback
        value = service.db.get_setting(key, fallback)
        return fallback if value is None else value
    except Exception:  # noqa: BLE001 - a missing settings row must not block startup
        return fallback


def wants_first_run_tour(service: AgentService) -> bool:
    """True until the user has seen the guided tour through to the end.

    Stored as a plain setting so it survives reinstalls of the app folder but
    not a fresh profile: a new user gets the tour, everyone else never sees
    it unless they ask for it (Guide button / tray menu).
    """
    try:
        if service.db is None:
            return False
        return not bool(service.db.get_setting("tour_seen", False))
    except Exception:  # noqa: BLE001 - a missing settings row must not block startup
        return False


def _add_to_start_menu(service) -> None:
    """Keep the shortcuts and the autostart entry pointing at this build.

    Called once per launch, before any widget exists, and it does the same
    three things every time rather than trusting a stored path:

    * the Start-menu entry (per-user, Windows only),
    * the desktop shortcut, when the setting is on,
    * the Run entry that starts the app with Windows, when that is on.

    An update is a new folder, so every one of those held an absolute path to
    a folder that is then deleted: that is why the icon and the autostart went
    away. Rewriting them on each launch, from the exe that is running now, is
    what makes them survive an update - and it also covers extracting a new
    build over the old folder, where nothing changed but the folder's contents.

    The stored path is only used to say in the log that the app moved. Nothing
    here raises: a shortcut that cannot be written is logged and the app starts
    normally, which is the whole point of doing it here.
    """
    import sys
    from pathlib import Path

    try:
        from app.core.launch_repair import moved as app_moved
        from app.windows import shortcuts, startup

        settings = service.settings
        current = str(Path(sys.executable).resolve())
        db = getattr(service, "db", None)
        stored = ""
        try:
            stored = str(db.get_setting("last_exe_path", "") or "") if db is not None else ""
        except Exception:  # noqa: BLE001 - a missing row means a first run
            stored = ""
        if app_moved(current, stored):
            log.info("The app moved from %s to %s; repointing its shortcuts.",
                     stored, current)

        shortcuts.sync_with_setting(
            bool(getattr(settings, "start_menu_shortcut", True)))
        shortcuts.ensure_desktop(
            bool(getattr(settings, "desktop_shortcut", True)))
        if bool(getattr(settings, "launch_at_startup", False)):
            startup.sync_with_setting(True)
        if db is not None:
            db.set_setting("last_exe_path", current)
        # The same fact in a file, because adoption runs before any database is
        # open: it is how a launch learns which folder the app last ran from.
        try:
            from app.config.settings import app_dir

            app_dir().mkdir(parents=True, exist_ok=True)
            (app_dir() / "last_exe_path").write_text(current, encoding="utf-8")
        except OSError:
            log.debug("Could not record where this launch ran from.", exc_info=True)
    except Exception:  # noqa: BLE001 - a shortcut must never cost a launch
        log.debug("Could not sync the launch entries.", exc_info=True)


def run_gui(db_path: str | None = None, *, notifier_out: list | None = None) -> int:
    """Start the agent + tray + dashboard. Returns the process exit code."""
    app = create_app()
    service = AgentService(db_path)
    # Before any widget is built: the first paint must already be in the
    # user's language, text direction and theme.
    apply_saved_language(service.settings)
    apply_saved_theme(service.settings)
    notifier = QtNotifier()
    service.set_notifier(notifier)
    notifier.set_enabled(_setting_or(service, "notifications_enabled",
                                     service.settings.notifications_enabled))

    # A newer build can be started while an older copy is still alive in the
    # tray, holding the profile and the browser link. Take it over here, before
    # the lock is claimed: the update applies by itself, which is what he asked
    # for, and a running sitting is never cut.
    # Keep the extension folder Chrome was pointed at current, so an update is
    # a Reload there rather than a new folder to find.
    try:
        from app.resources import sync_extension

        sync_extension()
    except Exception:  # noqa: BLE001 - never block a launch on this
        log.warning("Could not refresh the browser extension folder.", exc_info=True)

    from app.core import handover

    db_path = getattr(service, "db_path", None)
    outcome, other_pid = (
        handover.take_over(db_path, port=getattr(service.settings, "ipc_port", None))
        if db_path is not None else (handover.FREE, None))
    if outcome in (handover.SITTING, handover.REFUSED):
        from app import __version__ as _version
        from app.i18n import tr

        text = (tr("handover.sitting", version=_version) if outcome == handover.SITTING
                else tr("handover.refused"))
        QMessageBox.information(None, tr("handover.title"), text)
        return 3

    # A GUI run must sit on a stable port: the extension is paired to a number,
    # and an OS-chosen port is a new number every launch. 0 stays the demo's
    # and the tests' way of asking for an ephemeral port.
    if int(getattr(service.settings, "ipc_port", 0) or 0) == 0:
        from app.config.settings import IPC_DEFAULT_PORT

        service.settings.ipc_port = IPC_DEFAULT_PORT

    try:
        service.start_background()
    except AgentAlreadyRunning as exc:
        QMessageBox.warning(None, "Time Manager", str(exc))
        return 3
    except Exception as exc:  # noqa: BLE001 - show it instead of dying silently
        QMessageBox.critical(None, "Time Manager", f"Could not start:\n\n{exc}")
        return 1

    _add_to_start_menu(service)
    window = MainWindow(service, tray=None,
                        autostart_tour=wants_first_run_tour(service))
    # The first open lands in the middle of the screen; a profile that already
    # remembers a position keeps it (see centre_main_window), and every dialog
    # the app opens is centred on the screen of the window it belongs to.
    centre_main_window(window, service.db)
    centre_dialogs(app)
    tray = TrayController(window, service)
    notifier.tray = tray
    window.tray = tray
    if notifier_out is not None:
        notifier_out.append(notifier)

    if not service.settings.start_minimized:
        window.show()

    app.aboutToQuit.connect(lambda: service.stop())
    return app.exec()


# --------------------------------------------------------------------- capture
def _size_to_content(widget, app) -> None:
    """Size a dialog to its own content, after it exists, within the screen.

    A dialog resized from `sizeHint()` *before* `show()` is sized from a hint
    taken while the widget had no width context. On Windows the study editor's
    hint came back narrower than its own layout minimum, so the window was laid
    out at 349px against 592 here and the three website chips were squeezed into
    it. Sizing after `show()`, and never below `minimumSizeHint()` (which is
    where the chips' own widths live), keeps every word readable; the clamp to
    the screen is what a window manager does with an oversized window anyway.
    """
    widget.adjustSize()
    hint = widget.sizeHint()
    # Both kinds of minimum: the layout's own (the chips' widths live there)
    # and any floor the widget sets for itself.
    minimum = widget.minimumSizeHint().expandedTo(widget.minimumSize())
    width = max(hint.width(), minimum.width())
    height = max(hint.height(), minimum.height())
    screen = widget.screen() or app.primaryScreen()
    if screen is not None:
        available = screen.availableGeometry()
        width = min(width, max(320, available.width() - 40))
        height = min(height, max(240, available.height() - 40))
    # The minimum wins over the screen: a window squeezed below its own layout
    # minimum hides its words, which is the defect this replaced.
    widget.resize(max(width, minimum.width()), max(height, minimum.height()))


def render_screenshots(out_dir: str | Path, service: AgentService | None = None,
                       *, theme_choice: str | None = None,
                       icon_wait: float = 0.0) -> list[Path]:
    """Render dashboard/editor/settings/tray offscreen; returns the file paths.

    `theme_choice` renders the same screens in `light` or `dark` instead of
    whatever the process is using (the docs and the theme tests both need
    both).
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    app = create_app(theme_choice=theme_choice)
    previous_theme = appearance_manager().choice()
    written: list[Path] = []

    owns_service = service is None
    if service is None:
        # Demo data on a fake clock: the screenshots show a real engine run.
        from app.ui.qt.demo import demo_service

        service = demo_service()
        service.start()

    window = MainWindow(service, tray=None)
    window.resize(1000, 760)
    window.show()
    app.processEvents()
    window.refresh()
    window.refresh_timeline()
    app.processEvents()
    if icon_wait:
        # The demo's sites have no browser to hand over a favicon, so the app
        # fetches each site's own /favicon.ico. A screenshot run gives those
        # fetches a few seconds; the app itself never waits for them.
        window.wait_for_icons(icon_wait)
        app.processEvents()

    target = out / "dashboard.png"
    window.grab().save(str(target))
    written.append(target)

    # The reports screen, behind the sidebar's Reports item.
    window._select_nav("reports")
    app.processEvents()
    window.refresh()
    app.processEvents()
    target = out / "reports.png"
    window.grab().save(str(target))
    written.append(target)

    # The study sessions screen. It is rendered from the shipping widgets like
    # everything else, which is also how the packaged build proves it can
    # paint this page at all (a build once shipped without QtPdf and died on
    # this screen).
    window._select_nav("sessions")
    app.processEvents()
    window.refresh()
    app.processEvents()
    target = out / "sessions.png"
    window.grab().save(str(target))
    written.append(target)
    window._select_nav("dashboard")
    app.processEvents()

    # The guided tour, rendered by the shipping overlay (shadow + arrow).
    overlay = window.start_tour()
    app.processEvents()
    overlay.next()          # step 2 spotlights the rule list
    app.processEvents()
    target = out / "tour.png"
    window.grab().save(str(target))
    written.append(target)
    overlay.skip()
    app.processEvents()

    editor = RuleDialog(None, parent=window)
    editor.name.setText("Steam")
    editor.target.setText("steam.exe")
    editor.daily_enabled.setChecked(True)
    editor.daily_minutes.setValue(90)
    editor.session_enabled.setChecked(True)
    editor.session_minutes.setValue(45)
    editor.warnings.setText("15, 5")
    editor.always.setChecked(True)
    # The size the dialog opens at: the whole form, at the editor's width.
    editor.resize(600, editor.preferred_height())
    editor.show()
    app.processEvents()
    target = out / "rule_editor.png"
    editor.grab().save(str(target))
    written.append(target)
    editor.close()

    settings = SettingsDialog(service, parent=window)
    settings.resize(620, 640)
    settings.show()
    app.processEvents()
    target = out / "settings.png"
    settings.grab().save(str(target))
    written.append(target)
    settings.close()

    # One study sitting in the editor: the website list, its note, and the
    # weekly repeat with the day chips. Rendered from the shipping dialog, so a
    # packaged build proves it paints them.
    try:
        sittings = service.study_sessions()
    except Exception:  # noqa: BLE001 - a demo profile with no plan is fine
        sittings = []
    if sittings:
        from app.ui.qt.session_editor import BookPicker, SessionEditDialog

        session_dialog = SessionEditDialog(
            sittings[0], lambda values: [], window, books=BookPicker(service),
        )
        session_dialog.repeat.setCurrentIndex(1)  # weekly: the chips are visible
        session_dialog.show()
        app.processEvents()
        # Sized once it exists, from its own layout and its own minimum: the
        # website chips and the day chips are sized for their words, and a hint
        # taken before the window existed is not the same thing.
        _size_to_content(session_dialog, app)
        app.processEvents()
        session_dialog.repaint()
        target = out / "session_editor.png"
        session_dialog.grab().save(str(target))
        written.append(target)
        session_dialog.close()

    # The tray panel. A real tray menu cannot be photographed, so the panel
    # behind a click is rendered from the shipping widget instead.
    popup = TrayPopup()
    popup.set_icon_provider(window.icon_for_rule)
    popup.set_snapshot(service.snapshot())
    popup.adjustSize()
    popup.show()
    app.processEvents()
    popup.repaint()
    target = out / "tray_popup.png"
    popup.grab().save(str(target))
    written.append(target)
    popup.close()

    # The extension Help dialog behind the Browser extension panel's Help
    # button: the folder and the token are masked here (the token is a
    # machine secret: a screenshot must never carry a usable one).
    help_dialog = ExtensionHelpDialog(service, parent=window)
    help_dialog.resize(620, 560)
    help_dialog.show()
    app.processEvents()
    target = out / "extension_help.png"
    help_dialog.grab().save(str(target))
    written.append(target)
    help_dialog.close()

    # Arabic: the same dashboard, switched language + RTL layout. Rendered
    # from the live window so the docs cannot drift from the shipped strings.
    from app.i18n import current_language

    active = current_language()
    try:
        language_manager().apply("ar")
        app.processEvents()
        window.refresh()
        window.refresh_timeline()
        app.processEvents()
        target = out / "dashboard-ar.png"
        window.grab().save(str(target))
        written.append(target)

        overlay_ar = window.start_tour()
        app.processEvents()
        overlay_ar.next()
        app.processEvents()
        target = out / "tour-ar.png"
        window.grab().save(str(target))
        written.append(target)
        overlay_ar.skip()
        app.processEvents()
        window._select_nav("reports")
        app.processEvents()
        window.refresh()
        app.processEvents()
        target = out / "reports-ar.png"
        window.grab().save(str(target))
        written.append(target)
        window._select_nav("sessions")
        app.processEvents()
        window.refresh()
        app.processEvents()
        target = out / "sessions-ar.png"
        window.grab().save(str(target))
        written.append(target)
        window._select_nav("dashboard")
        app.processEvents()

        # The dialogs again, in Arabic: a right-to-left layout is where a
        # theme's spacing and alignment usually break, so the docs show it.
        editor_ar = RuleDialog(None, parent=window)
        editor_ar.name.setText("ستيم")
        editor_ar.target.setText("steam.exe")
        editor_ar.daily_enabled.setChecked(True)
        editor_ar.daily_minutes.setValue(90)
        editor_ar.session_enabled.setChecked(True)
        editor_ar.session_minutes.setValue(45)
        editor_ar.weekly_enabled.setChecked(True)
        editor_ar.weekly_hours.setValue(8)
        editor_ar.warnings.setText("15, 5")
        editor_ar.always.setChecked(True)
        editor_ar.resize(600, editor_ar.preferred_height())
        editor_ar.show()
        app.processEvents()
        editor_ar.repaint()  # a switched layout needs a real paint before the grab
        target = out / "rule_editor-ar.png"
        editor_ar.grab().save(str(target))
        written.append(target)
        editor_ar.close()

        settings_ar = SettingsDialog(service, parent=window)
        settings_ar.resize(620, 640)
        settings_ar.show()
        app.processEvents()
        settings_ar.repaint()  # a switched layout needs a real paint before the grab
        target = out / "settings-ar.png"
        settings_ar.grab().save(str(target))
        written.append(target)
        settings_ar.close()

        if sittings:
            from app.ui.qt.session_editor import BookPicker, SessionEditDialog

            session_ar = SessionEditDialog(
                sittings[0], lambda values: [], window, books=BookPicker(service),
            )
            session_ar.repeat.setCurrentIndex(1)
            session_ar.show()
            app.processEvents()
            _size_to_content(session_ar, app)
            app.processEvents()
            session_ar.repaint()
            target = out / "session_editor-ar.png"
            session_ar.grab().save(str(target))
            written.append(target)
            session_ar.close()

        popup_ar = TrayPopup()
        popup_ar.set_icon_provider(window.icon_for_rule)
        popup_ar.set_snapshot(service.snapshot())
        popup_ar.adjustSize()
        popup_ar.show()
        app.processEvents()
        popup_ar.repaint()
        target = out / "tray_popup-ar.png"
        popup_ar.grab().save(str(target))
        written.append(target)
        popup_ar.close()

        help_ar = ExtensionHelpDialog(service, parent=window)
        help_ar.resize(620, 560)
        help_ar.show()
        app.processEvents()
        help_ar.repaint()  # a switched layout needs a real paint before the grab
        target = out / "extension_help-ar.png"
        help_ar.grab().save(str(target))
        written.append(target)
        help_ar.close()
    finally:
        # Never leave the process (or the test suite) in a switched state.
        language_manager().apply(active, notify=False)
        window.refresh()
        app.processEvents()

    window.hide()
    if owns_service:
        service.stop(backup=False)
    if theme_choice is not None:
        # Never leave the process (or the test suite) on a switched palette.
        apply_theme(previous_theme, notify=False)
    return written
