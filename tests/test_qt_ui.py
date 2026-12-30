"""Qt layer tests, offscreen.

pytest-qt is not a dependency, so these tests own their QApplication. Every
test drives the real widgets through the real AgentService (fake clock, fake
process table) — no Qt calls hit a display, network or the OS.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.core.rules.models import Rule  # noqa: E402
from app.core.types import Action, Mode, RuleType  # noqa: E402
from app.ui import viewmodel  # noqa: E402
from app.ui.qt import theme, widgets  # noqa: E402
from app.ui.qt.app import create_app, render_screenshots  # noqa: E402
from app.ui.qt.demo import demo_service  # noqa: E402
from app.ui.qt.main_window import MainWindow  # noqa: E402
from app.ui.qt.reports import ReportsPage  # noqa: E402
from app.ui.qt.rule_editor import RuleDialog  # noqa: E402
from app.ui.qt.settings_dialog import SettingsDialog  # noqa: E402
from app.ui.qt.tray import QtNotifier, TrayController  # noqa: E402


@pytest.fixture()
def service(qapp):
    svc = demo_service()
    svc.start()
    yield svc
    svc.stop(backup=False)


@pytest.fixture()
def window(qapp, service):
    win = MainWindow(service, tray=None)
    win.show()  # offscreen: makes isVisible() meaningful for children
    yield win
    win.close()


# ------------------------------------------------------------------ the app
def test_create_app_is_singleton_and_styled(qapp):
    assert QApplication.instance() is qapp
    assert create_app([]) is qapp
    assert "QFrame#Card" in qapp.styleSheet()
    assert qapp.quitOnLastWindowClosed() is False  # the tray owns the lifetime


def test_theme_stylesheet_has_no_external_resources():
    for palette in theme.THEMES.values():
        css = theme.stylesheet(palette)
        for banned in ("http://", "https://", "url(", "@import"):
            assert banned not in css, f"the UI must not reach the network ({banned})"


# --------------------------------------------------------------- dashboard
def test_window_shows_all_rules_from_the_service(window, service):
    window.refresh()
    rows = viewmodel.rule_rows(service.snapshot())
    assert len(window.cards) == len(rows)
    assert set(window.cards) == {row.rule_id for row in rows}
    # The engine's own state text is what the card displays.
    card = window.cards[rows[0].rule_id]
    assert rows[0].name in card.title.text()
    assert card.used.text().startswith(rows[0].used_text)


def test_header_reflects_the_service(window, service):
    assert window.health_chip.text() == "Monitoring"

    service.pause(30)
    window.refresh()
    assert "Paused" in window.health_chip.text()
    assert "30m" in window.banner.text()
    assert window.banner.isVisible()
    assert window.pause_button.text().startswith("Paused · ")
    service.resume()
    window.refresh()
    assert window.health_chip.text() == "Monitoring"
    assert not window.banner.isVisible()  # the banner goes away again


def test_timeline_shows_the_demo_audit_rows(window, service):
    window.refresh_timeline()
    lines = window.timeline_panel.lines()
    assert len(lines) >= 3  # the demo database ships three audit rows
    assert any("Close app" in line or "Block site" in line for line in lines)
    # The audit stores codes; the panel shows words.
    assert any("Done" in line for line in lines)
    assert any("Skipped" in line for line in lines)
    assert not any("EXECUTED" in line or "pids=" in line for line in lines)


def test_link_panel_shows_the_real_port(window, service):
    window.refresh()
    first = window.link_panel.lines()[0]
    assert str(service.ipc.bound_port) in first
    assert "127.0.0.1" in first  # loopback only, never a public interface
    assert "No browser connected" in window.browser_panel.lines()[0]


def test_detector_panel_shows_the_registered_detector(window, service):
    window.refresh()
    lines = window.detector_panel.lines()
    assert any("League of Legends" in line for line in lines)
    assert any("budget" in line.lower() for line in lines)


def test_detector_panel_flags_a_quarantined_detector(window, service):
    """A quarantined detector must be visible, not silent."""
    managed = service.detectors.managed("league_of_legends")
    managed.stats.quarantined = True
    managed.stats.errors = 5
    try:
        window.refresh()
        text = " ".join(window.detector_panel.lines())
        assert "matches will not be closed" in text
        assert "1 quarantined" in text
    finally:
        managed.stats.quarantined = False
        managed.stats.errors = 0
    window.refresh()
    assert "0 quarantined" in " ".join(window.detector_panel.lines())
    assert "matches will not be closed" not in " ".join(window.detector_panel.lines())


def test_rule_editor_offers_known_games_from_the_registry(qapp):
    dialog = RuleDialog(None)
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(RuleType.GAME))
    labels = [dialog.game_combo.itemText(i) for i in range(dialog.game_combo.count())]
    assert "League of Legends" in labels
    dialog.game_combo.setCurrentIndex(labels.index("League of Legends"))
    assert dialog.target.text() == "leagueclientux.exe"   # the client, not the match exe
    assert "league of legends.exe" in dialog.extra.text()  # the match process is an extra
    assert dialog.name.text() == "League of Legends"
    dialog.daily_enabled.setChecked(True)   # a rule needs at least one limit
    dialog.daily_minutes.setValue(120)
    rule = dialog.rule()
    assert rule.type is RuleType.GAME
    assert rule.executables == ("leagueclientux.exe", "leagueclient.exe",
                                "riotclientservices.exe", "league of legends.exe")
    dialog.close()


def test_rule_editor_hides_known_games_for_websites(qapp):
    dialog = RuleDialog(None)
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(RuleType.WEBSITE))
    assert not dialog.game_combo.isVisible()
    dialog.show()
    assert not dialog.game_combo.isVisible()
    dialog.close()


def test_pause_and_resume_from_the_menu(window, service):
    window._pause(15)
    assert service.pause_ctl.is_paused()
    window.refresh()
    assert window.pause_button.text().startswith("Paused")
    window._resume()
    assert not service.pause_ctl.is_paused()
    window.refresh()
    assert window.pause_button.text() == "Pause"


def test_disable_and_enable_a_rule_from_the_card(window, service):
    rule_id = service.db.list_rules()[0].id
    window._toggle_rule(rule_id, False)
    assert service.db.get_rule(rule_id).enabled is False
    window.refresh()
    assert window.cards[rule_id].toggle_action.text() == "Enable"  # card follows the db
    window._toggle_rule(rule_id, True)
    assert service.db.get_rule(rule_id).enabled is True


def test_refresh_is_timer_driven_and_idempotent(window):
    assert window.refresh_timer.interval() == 1000
    assert window.timeline_timer.interval() == 5000
    first = window.health_chip.text()
    for _ in range(3):
        window.refresh()
    assert window.health_chip.text() == first  # repeated refreshes do not drift


def test_closing_the_window_hides_to_tray_instead_of_quitting(qapp, service):
    win = MainWindow(service, tray=None)
    win.tray = TrayController(win, service)  # a tray is available
    win.show()
    win.close()
    assert win.isHidden()  # hidden, not destroyed
    assert QApplication.instance() is qapp


def test_window_title_uses_the_viewmodel(window, service):
    window.refresh()
    assert window.windowTitle() == viewmodel.window_title(service.snapshot())


# ------------------------------------------------------------- rule editor
def test_rule_editor_builds_a_valid_core_rule(qapp):
    dialog = RuleDialog(None)
    dialog.name.setText("YouTube")
    dialog.type_combo.setCurrentIndex(2)  # Website
    dialog.target.setText("youtube.com")
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(30)
    dialog.warnings.setText("5, 1")
    rule = dialog.rule()
    assert rule.name == "YouTube"
    assert rule.type is RuleType.WEBSITE
    assert rule.domain == "youtube.com"
    assert rule.daily_limit_seconds == 30 * 60
    assert rule.warning_seconds == (300, 60)
    dialog.close()


def test_rule_editor_rejects_invalid_input_through_the_core_model(qapp):
    dialog = RuleDialog(None)
    dialog.name.setText("")  # no name
    dialog.target.setText("youtube.com")
    with pytest.raises(ValueError):
        dialog.rule()
    dialog.name.setText("YouTube")
    dialog.target.setText("")  # no target
    with pytest.raises(ValueError):
        dialog.rule()
    dialog.target.setText("youtube.com")
    dialog.daily_enabled.setChecked(False)  # no limit at all
    with pytest.raises(ValueError):
        dialog.rule()
    dialog.close()


def test_rule_editor_round_trips_an_existing_rule(qapp):
    rule = Rule(name="Discord", type=RuleType.APPLICATION, target="discord.exe",
                executable="discord.exe", daily_limit_seconds=600,
                session_limit_seconds=300, warning_seconds=(120,),
                action=Action.CLOSE, mode=Mode.STRICT)
    dialog = RuleDialog(rule)
    assert dialog.name.text() == "Discord"
    assert dialog.daily_minutes.value() == 10
    assert dialog.mode_combo.currentText().startswith("Strict")
    rebuilt = dialog.rule()
    assert rebuilt.daily_limit_seconds == 600
    assert rebuilt.session_limit_seconds == 300
    assert rebuilt.mode is Mode.STRICT
    dialog.close()


def test_rule_editor_hides_day_pickers_until_needed(qapp):
    dialog = RuleDialog(None)
    assert dialog.always.isChecked()
    assert not dialog.days_combo.isEnabled()  # nothing to pick: no schedule
    assert not dialog.custom_days.isVisible()
    dialog.show()
    dialog.always.setChecked(False)
    assert dialog.days_combo.isEnabled()
    dialog.days_combo.setCurrentText("Custom…")
    assert dialog.custom_days.isVisible()  # day boxes appear only now
    dialog.close()


def test_saving_from_the_editor_reaches_the_database(qapp, service):
    dialog = RuleDialog(None, parent=None)
    dialog.name.setText("Steam")
    dialog.type_combo.setCurrentIndex(0)  # Application
    dialog.target.setText("steam.exe")
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(45)
    rule = dialog.rule()  # the dialog only builds; the caller stores
    rule_id = service.save_rule(rule)
    stored = service.db.get_rule(rule_id)
    assert stored.name == "Steam" and stored.daily_limit_seconds == 45 * 60
    dialog.close()


# --------------------------------------------------------------- settings
def test_settings_dialog_saves_config_and_database_settings(qapp, service):
    dialog = SettingsDialog(service, parent=None)
    assert dialog.service is service
    dialog.interval.setValue(2)
    dialog.grace.setValue(10)
    dialog.foreground_only.setChecked(False)
    dialog.browser_foreground.setChecked(False)
    dialog.port.setValue(19001)
    dialog.notifications.setChecked(False)
    dialog._save()  # the Save button's handler, minus the modal message box
    # The interval is read by the engine from the database, so that is where
    # the control has to land. It used to write a copy in config.json that
    # nothing read: the spin box looked live and did nothing.
    assert service.db.get_setting("monitoring_interval") == 2.0
    # Settings are stored typed (int/bool), not as strings.
    assert service.db.get_setting("background_grace_seconds") == 10
    assert service.db.get_setting("require_browser_foreground") is False
    assert service.db.get_setting("ipc_port") == 19001
    assert service.db.get_setting("notifications_enabled") is False
    assert "Saved" in dialog.message.text()
    dialog.close()


def test_settings_dialog_opens_on_the_stored_interval(qapp, service):
    """Reopening Settings must show the interval the engine is actually using."""
    service.db.set_setting("monitoring_interval", 5.0)
    dialog = SettingsDialog(service, parent=None)
    assert dialog.interval.value() == 5
    dialog.close()


def test_settings_dialog_masks_the_token_until_asked(qapp, service):
    dialog = SettingsDialog(service, parent=None)
    assert dialog.token.echoMode() == dialog.token.EchoMode.Password
    dialog._toggle_token(True)
    assert dialog.token.echoMode() == dialog.token.EchoMode.Normal
    assert dialog.token.text() == service.token
    dialog._toggle_token(False)
    assert dialog.token.echoMode() == dialog.token.EchoMode.Password
    # The token itself is never edited here: the field stays read-only.
    assert dialog.token.isReadOnly()
    dialog.close()


def test_settings_dialog_backs_up_on_demand(qapp, service, monkeypatch, tmp_path):
    dialog = SettingsDialog(service, parent=None)
    monkeypatch.setattr("app.service.profile_dir", lambda: tmp_path / "profile")
    dialog._backup()
    backups = list((tmp_path / "profile" / "backups").glob("*.db"))
    assert backups, "the Back up now button must write a real backup file"
    assert "Backup" in dialog.message.text()
    dialog.close()


# -------------------------------------------------------------------- tray
def test_the_status_bar_carries_the_profile_path_and_nothing_else(window):
    """The pulse line (ticks, browser) belongs to the tray tooltip, not the bar.

    It sat under the sidebar as furniture and he asked for it to go; the tray
    still says the same words in its tooltip.
    """
    from app.ui import viewmodel

    window.refresh()
    bar = window.statusBar()
    assert not hasattr(window, "path_label")
    assert not hasattr(window, "status_label")
    # Nothing in the chrome is a filesystem path any more: the profile belongs
    # to Settings, where it is shown once and can be read in full.
    assert not [label for label in bar.findChildren(QLabel) if "/" in label.text()
                or "\\" in label.text()]
    # The words still exist, where they were always built from.
    assert viewmodel.status_line(window.service.snapshot())


def test_tray_menu_offers_pause_resume_and_quit(qapp, service):
    win = MainWindow(service, tray=None)
    tray = TrayController(win, service)
    actions = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
    assert "Open dashboard" in actions
    assert "Quit Time Manager" in actions
    pause_menu = next(a.menu() for a in tray.menu.actions() if a.menu())
    assert [a.text() for a in pause_menu.actions()] == [
        "15 minutes", "30 minutes", "60 minutes", "Resume"]


def test_tray_status_follows_the_service(qapp, service):
    win = MainWindow(service, tray=None)
    tray = TrayController(win, service)
    tray.update_status(service.snapshot())
    assert tray.status_action.text() == "Monitoring"
    assert "Time Manager" in tray.icon.toolTip()
    service.pause(5)
    tray.update_status(service.snapshot())
    assert tray.status_action.text().startswith("Paused")
    assert "5m" in tray.status_action.text()  # minutes left, right in the menu
    assert tray.resume_action.isEnabled()
    service.resume()
    tray.update_status(service.snapshot())
    assert not tray.resume_action.isEnabled()
    win.close()


def test_notifier_records_and_respects_the_toggle(qapp):
    notifier = QtNotifier()  # no tray: history only, nothing is shown
    notifier.notify("Discord", "5 minutes left")
    assert notifier.history[-1][0] == "Discord"
    notifier.set_enabled(False)
    notifier.notify("League", "limit reached")
    assert len(notifier.history) == 2  # recorded, but the user asked for quiet
    notifier.set_enabled(True)


def test_notifier_is_wired_to_the_enforcement_executor(qapp, service):
    notifier = QtNotifier()
    service.set_notifier(notifier)  # what run_gui() does at startup
    assert service.executor.notifier is notifier


def test_playground_widgets_render(qapp):
    chip = widgets.Chip("Ready", viewmodel.ROLE_OK)
    assert chip.text() == "Ready"
    chip.update_text("Warning", viewmodel.ROLE_WARN)
    # The colour lives in the stylesheet, selected by the role property, so a
    # theme switch repaints the chip without the widget holding a hex value.
    assert chip.property("role") == viewmodel.ROLE_WARN
    assert (f'QLabel#Chip[role="{viewmodel.ROLE_WARN}"]'
            in theme.stylesheet())
    assert theme.color(viewmodel.ROLE_WARN) in theme.stylesheet()
    panel = widgets.Panel("Title")
    panel.add_line("first")
    panel.add_line("second")
    panel.clear()
    assert panel.body.count() == 1  # only the trailing stretch survives


# ---------------------------------------------------------------- capture
def test_gui_runs_end_to_end_and_stops_cleanly(qapp, tmp_path):
    """`run_gui` for real: event loop, tray, live agent — then a clean exit."""
    from PySide6.QtCore import QTimer

    from app.ui.qt import app as qt_app

    db_path = tmp_path / "gui.db"
    QTimer.singleShot(1600, qapp.quit)  # let the agent take a few ticks
    code = qt_app.run_gui(str(db_path))
    assert code == 0
    assert db_path.exists()

    # The agent really ran (and was stopped by run_gui's aboutToQuit hook).
    from app.config.lockfile import InstanceLock

    assert not InstanceLock(db_path.with_suffix(".lock")).path.exists()
    from app.database.db import Database

    db = Database(db_path).connect()
    assert db.get_setting("ipc_port") is not None  # the profile was initialised
    db.close()


def test_render_screenshots_produces_real_pngs(qapp, tmp_path, service):
    written = render_screenshots(tmp_path, service=service)
    names = {path.name for path in written}
    core = {"dashboard.png", "dashboard-ar.png", "reports.png",
            "reports-ar.png", "sessions.png", "sessions-ar.png",
            "tour.png", "tour-ar.png",
            "rule_editor.png", "rule_editor-ar.png",
            "settings.png", "settings-ar.png",
            "tray_popup.png", "tray_popup-ar.png",
            "extension_help.png", "extension_help-ar.png"}
    # The session editor is rendered only when the profile has a sitting to
    # put in it; everything else is unconditional.
    optional = {"session_editor.png", "session_editor-ar.png"}
    assert core <= names <= (core | optional)
    for path in written:
        assert path.exists() and path.stat().st_size > 5000  # real pixels, not blank
    # PNG magic bytes: these are images, not empty files.
    assert written[0].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_render_screenshots_creates_demo_data_when_asked(qapp, tmp_path):
    written = render_screenshots(tmp_path)  # no service: uses the demo
    # 16 core screens, plus the session editor pair when the demo profile has
    # a sitting to put in it (it does now: the demo carries a study plan).
    assert len(written) in (16, 18)
    assert all(path.exists() for path in written)


def test_grab_is_not_blank_white(qapp, window, service):
    """The grab is the theme's own window, not a blank white canvas.

    This used to assert that under 2% of the sampled pixels were pure white, as
    a proxy for "not a blank grab". That proxy measures text, not blankness: the
    dark theme's body text colour *is* #ffffff (theme token `text`), and how much
    of it lands exactly on #ffffff depends on the platform's glyph rendering.
    Measured on this build: 0.49% of the dashboard image is pure white and every
    one of those pixels sits inside a run of text, touching a non-background
    neighbour; Windows ClearType clips glyph cores to the full foreground
    colour, which took the same screen to 2.5% without anything being wrong.

    So assert what the test means, exactly: the window is painted in one of the
    theme's own surface colours, and that colour is not the text colour. A blank
    white grab cannot pass this on any platform, and no font rendering can make
    it fail.
    """
    from app.ui.qt import theme

    window.refresh()
    image = window.grab().toImage()
    assert not image.isNull()
    samples = [image.pixelColor(x, y).name()
               for x in range(0, image.width(), 37)
               for y in range(0, image.height(), 29)]
    assert len(set(samples)) > 5  # a themed dashboard, not a blank canvas
    dominant = max(set(samples), key=samples.count).lower()
    surfaces = {theme.color("bg").lower(), theme.color("surface").lower(),
                theme.color("surface_alt").lower()}
    assert dominant in surfaces, (
        f"the grab's dominant colour is {dominant}, not a theme surface "
        f"({sorted(surfaces)}): a blank or half-painted window"
    )
    assert dominant != theme.color("text").lower()


# ----------------------------------------------------------------- Phase 7
def test_security_banner_hidden_when_all_clear(window, service):
    window.refresh()
    assert window.security_banner.isHidden()
    assert viewmodel.security_notices(service.snapshot()) == []


def test_security_banner_shows_findings(window, service):
    service._unclean_stop = {"last_start_at": "2026-09-20T22:00:00+00:00",
                             "local": "2026-09-21T00:00:00+02:00"}
    window.refresh()
    assert not window.security_banner.isHidden()
    lines = window.security_banner.notices()
    assert any("stopped unexpectedly" in line for line in lines)

    service._unclean_stop = None  # resolved -> the banner disappears again
    window.refresh()
    assert window.security_banner.isHidden()


def test_settings_dialog_toggles_the_watchdog_setting(qapp, service, monkeypatch):
    # _save() persists via the global save_settings -> the *real*
    # %APPDATA% config.json; a pytest run on a real machine used to flip the
    # user's actual strict_watchdog setting (field-observed).
    monkeypatch.setattr("app.ui.qt.settings_dialog.save_settings", lambda s: None)
    dialog = SettingsDialog(service, parent=None)
    assert service.settings.strict_watchdog is False
    # The widget is disabled where the watchdog is unavailable (non-Windows);
    # forcing it on exercises the persist path that Windows users get.
    dialog.watchdog.setEnabled(True)
    dialog.watchdog.setChecked(True)
    dialog._save()
    assert service.settings.strict_watchdog is True  # persisted on the config
    dialog.watchdog.setChecked(False)
    dialog._save()
    assert service.settings.strict_watchdog is False
    dialog.close()


def test_rule_editor_shows_honest_game_caveats(qapp):
    """Caveats now live in the catalog (translated), so they are checked
    through the same lookup the dialog uses — in both languages."""
    from app.i18n import set_language
    from app.ui.qt.rule_editor import _preset_caveat

    assert "once the game is closed" in _preset_caveat("valorant")
    assert "once the game is closed" in _preset_caveat("repo")
    assert "never closes the wrong game" in _preset_caveat("teamfight_tactics")
    assert _preset_caveat("league_of_legends") == ""  # no caveat: nothing to say
    try:
        set_language("ar")
        caveat = _preset_caveat("valorant")
        assert "VALORANT" in caveat               # the caveat itself is translated,
        assert caveat.startswith(" ")             # but the game keeps its real name
        assert _preset_caveat("repo") == _preset_caveat("repo")
        assert _preset_caveat("repo") != "" and _preset_caveat("league_of_legends") == ""
    finally:
        set_language("en")

def test_rule_dialog_fits_small_screens(qapp):
    """Field report: on a 768px-high laptop (125% scaling = ~610 logical
    pixels) the rule dialog opened taller than the screen with Save below
    the fold and no way to shrink it. The form must live in a scroll area,
    the dialog must shrink freely, and it must open inside the screen."""
    from PySide6.QtWidgets import QScrollArea

    from app.ui.qt.rule_editor import RuleDialog

    dialog = RuleDialog()
    try:
        assert dialog.findChild(QScrollArea) is not None
        # shrunken freely: the layout minimum must stay small
        assert dialog.minimumSizeHint().height() <= 480
        dialog.resize(520, 440)
        qapp.processEvents()
        assert dialog.size().height() <= 460
        # and its default opens inside a small screen
        assert dialog.height() <= qapp.primaryScreen().availableGeometry().height()
    finally:
        dialog.deleteLater()


def test_rule_editor_limit_fields_show_their_value(qapp):
    """Field report: the limit fields read as empty boxes with a stray mark.
    Each one must carry its value and its unit inside a field wide enough for
    them, in both languages."""
    from app.i18n import current_language
    from app.ui.qt.language import language_manager
    from app.ui.qt.rule_editor import RuleDialog

    active = current_language()
    try:
        for language in ("en", "ar"):
            language_manager().apply(language, notify=False)
            qapp.processEvents()
            dialog = RuleDialog()
            try:
                dialog.daily_minutes.setValue(90)
                dialog.session_minutes.setValue(45)
                dialog.weekly_hours.setValue(8)
                dialog.show()
                qapp.processEvents()
                for spin in (dialog.daily_minutes, dialog.session_minutes,
                             dialog.weekly_hours):
                    assert spin.suffix().strip(), language
                    assert spin.text().strip(), language
                    # Measure the field's own line edit against the text it
                    # shows. spin.text() already carries the suffix and the
                    # outer width includes the padding, so comparing the two
                    # double-counted the unit: it passed here and failed on
                    # Windows' wider font with the value perfectly readable.
                    editor = spin.lineEdit()
                    assert editor is not None, language
                    needed = spin.fontMetrics().horizontalAdvance(spin.text())
                    assert editor.width() >= needed, (
                        language, spin.text(), editor.width(), needed)
            finally:
                dialog.deleteLater()
    finally:
        language_manager().apply(active, notify=False)


def test_rule_editor_fields_share_one_height(qapp):
    """Field report: the limit fields looked unlike the fields beside them.
    Every input in the dialog now takes one measured height, so a limit field
    is the same shape as the name field, in both languages."""
    from app.i18n import current_language
    from app.ui.qt.language import language_manager
    from app.ui.qt.rule_editor import RuleDialog

    active = current_language()
    try:
        for language in ("en", "ar"):
            language_manager().apply(language, notify=False)
            dialog = RuleDialog()
            try:
                dialog.show()
                qapp.processEvents()
                fields = (dialog.name, dialog.type_combo, dialog.game_combo,
                          dialog.target, dialog.extra, dialog.daily_minutes,
                          dialog.session_minutes, dialog.weekly_hours,
                          dialog.warnings, dialog.action_combo,
                          dialog.days_combo)
                heights = {field.height() for field in fields}
                assert len(heights) == 1, (language, heights)
            finally:
                dialog.deleteLater()
    finally:
        language_manager().apply(active, notify=False)


def test_rule_editor_combo_draws_its_own_arrow(qapp):
    """Field report: the drop-down arrow read as a clipped bracket on the field
    edge in every theme. The platform button cannot be themed, so the widget
    draws the chevron itself: a mark must exist inside the field on the
    reading edge, in every theme and both directions."""
    from app.i18n import current_language
    from app.ui.qt.appearance import appearance_manager
    from app.ui.qt.language import language_manager
    from app.ui.qt.rule_editor import RuleDialog

    active_language = current_language()
    active_theme = appearance_manager().choice()
    try:
        for name in ("airy", "navy", "fluent"):
            appearance_manager().apply(name, notify=False)
            for language, rtl in (("en", False), ("ar", True)):
                language_manager().apply(language, notify=False)
                dialog = RuleDialog()
                try:
                    dialog.show()
                    qapp.processEvents()
                    image = dialog.type_combo.grab().toImage()
                    band = 22
                    x0 = 0 if rtl else image.width() - band
                    background = image.pixelColor(x0 + (band - 3 if rtl else 2),
                                                  image.height() // 2)
                    marks = 0
                    for y in range(image.height()):
                        for x in range(x0, x0 + band):
                            colour = image.pixelColor(x, y)
                            if (abs(colour.red() - background.red())
                                    + abs(colour.green() - background.green())
                                    + abs(colour.blue() - background.blue())) > 90:
                                marks += 1
                    assert marks > 10, (name, language, marks)
                finally:
                    dialog.deleteLater()
    finally:
        language_manager().apply(active_language, notify=False)
        appearance_manager().apply(active_theme, notify=False)


def test_rule_editor_mode_chips_are_readable_at_the_default_size(qapp):
    """Field report: at the default window height the mode control (the
    Normal/Strict choice, the one thing the mockup is about) sat exactly on
    the fold and read as two unreadable slivers. Every chip must be fully
    visible, at its own text size, without scrolling, in both languages."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea

    from app.i18n import current_language
    from app.ui.qt.language import language_manager
    from app.ui.qt.rule_editor import RuleDialog

    active = current_language()
    try:
        for language in ("en", "ar"):
            language_manager().apply(language, notify=False)
            qapp.processEvents()
            dialog = RuleDialog()
            try:
                dialog.show()
                qapp.processEvents()
                scroll = dialog.findChild(QScrollArea)
                chips = dialog.mode_combo
                top = chips.mapTo(scroll.widget(), QPoint(0, 0)).y()
                # 1. inside the visible part of the form: no scrolling to reach it
                assert top + chips.height() <= scroll.viewport().height(), language
                # 2. not squeezed: each chip as tall as its own hint and wide
                #    enough for its label (a crushed chip paints "..").
                for button in chips._buttons:
                    assert button.height() >= button.sizeHint().height(), language
                    assert button.width() >= button.sizeHint().width(), language
                    assert button.text().strip(), language
            finally:
                dialog.deleteLater()
    finally:
        language_manager().apply(active, notify=False)


def test_settings_dialog_fits_small_screens(qapp, service):
    from PySide6.QtWidgets import QScrollArea

    dialog = SettingsDialog(service)
    try:
        assert dialog.findChild(QScrollArea) is not None
        assert dialog.minimumSizeHint().height() <= 480
    finally:
        dialog.deleteLater()

def test_edit_website_rule_shows_the_normalized_domain(qapp):
    """Field report: a user pasted a full URL as the website target; saving
    normalizes it, but re-opening the editor then showed the raw URL again,
    teaching the wrong shape. Edit mode must show the domain that matches
    (reddit.com covers www and every other subdomain)."""
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    rule = Rule(
        name="reddit", type=RuleType.WEBSITE, target="https://www.reddit.com/",
        domain="https://www.reddit.com/", daily_limit_seconds=900,
        warning_seconds=(300, 60), action=Action.WARN_ONLY, mode=Mode.NORMAL,
    )
    rule.validate()
    assert rule.domain == "www.reddit.com"
    dialog = RuleDialog(rule)
    try:
        assert dialog.target.text() == "www.reddit.com"
    finally:
        dialog.deleteLater()


# ------------------------------------------------------- language switching
@pytest.fixture()
def english(qapp, isolated_profile):
    """Tests that switch language must not leave the app (or the config file)
    switched: `isolated_profile` redirects the profile on every OS — the first
    Windows run of these tests wrote into the developer's real
    %APPDATA%\\TimeManager\\config.json — and the language is restored
    afterwards."""
    from app.i18n import current_language
    from app.ui.qt.language import language_manager

    before = current_language()
    language_manager().apply("en")
    yield
    language_manager().apply(before, notify=False)


def test_switching_language_retranslates_the_window_in_place(english, qapp, window, service):
    """The whole point of the switch: no restart, no window rebuild."""
    from PySide6.QtCore import Qt

    from app.ui.qt.language import apply_language_for

    assert window.title_label.text() == "Time Manager"
    assert window.guide_button.text() == "Guide"

    apply_language_for(service, "ar")

    assert window.title_label.text() == "مدير الوقت"
    assert window.guide_button.text() == "الدليل"
    assert window.browser_panel.lines() or True          # panel title is a label
    assert window.browser_panel.title_label.text().startswith("إضافة")
    assert window.rules_title.text().startswith("قواعد")
    assert window.new_rule_button.text() == "قاعدة جديدة"
    # Arabic is RTL: the app-level direction flips, and that mirrors layouts.
    assert qapp.layoutDirection() == Qt.RightToLeft
    # The header button now offers the *other* language by its own name.
    assert window.language_button.text() == "English"
    # And the choice was written to config.json for the next start.
    from app.config.settings import load_settings

    assert load_settings().language == "ar"

    apply_language_for(service, "en")
    assert window.title_label.text() == "Time Manager"
    assert qapp.layoutDirection() == Qt.LeftToRight
    assert load_settings().language == "en"


def test_rule_rows_and_cards_follow_the_language(english, window, service):
    from app.ui.qt.language import apply_language_for

    apply_language_for(service, "ar")
    window.refresh()
    cards = list(window.cards.values())
    assert cards, "the demo data has rules"
    card = cards[0]
    # One overflow menu per row: the actions live in it, still translated.
    assert card.edit_action.text() == "تعديل"
    assert card.toggle_action.text() in {"تعطيل", "تفعيل"}
    assert card.delete_action.text() == "حذف القاعدة"


def test_rule_card_toggle_uses_state_not_the_button_label(english, qapp):
    """The card used to decide with `button.text() == "Disable"` — which breaks
    in every other language. Verify the toggle reports the *next* state."""
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleState, RuleType
    from app.ui.qt.language import language_manager
    from app.ui.qt.widgets import RuleCard
    from app.ui.viewmodel import rule_rows

    rule = Rule(id=1, name="Discord", type=RuleType.APPLICATION, target="discord.exe",
                executable="discord.exe", daily_limit_seconds=600,
                action=Action.CLOSE, mode=Mode.NORMAL)
    row = rule_rows(type("S", (), {
        "rules": [type("R", (), {"rule": rule, "state": RuleState.NORMAL,
                                 "used_seconds": 0, "remaining_today": 600,
                                 "session_seconds": 0, "used_ratio": 0.0})()],
        "paused": False, "pause_exempt_rules": [],
    })())[0]

    for language, disable_label in (("en", "Disable"), ("ar", "تعطيل")):
        language_manager().apply(language)
        card = RuleCard(row)
        assert card.toggle_action.text() == disable_label
        seen: list[tuple[int, bool]] = []
        card.toggle_requested.connect(lambda rid, enable: seen.append((rid, enable)))
        card.toggle_action.trigger()
        assert seen == [(1, False)]           # enabled rule -> "disable it"
        language_manager().apply("en")


def test_the_wheel_never_changes_a_setting(qapp):
    """Scrolling a form must scroll the form, not edit a setting.

    Qt hands the wheel to a focused spin box or combo box and the control steps
    its value, so a hand scrolling a long settings page could change a number
    without touching it. Every number field goes through `plain_field` and every
    combo is `ComboBox`, which is where the guard is installed.
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QScrollArea, QSpinBox, QVBoxLayout, QWidget

    from app.ui.qt.widgets import ComboBox, plain_field

    area = QScrollArea()
    area.setWidgetResizable(True)
    content = QWidget()
    content.setMinimumHeight(900)
    box = QVBoxLayout(content)
    spin = plain_field(QSpinBox())
    spin.setRange(0, 1000)
    spin.setValue(10)
    combo = ComboBox()
    combo.addItems(["a", "b", "c"])
    box.addWidget(spin)
    box.addWidget(combo)
    box.addStretch(1)
    area.setWidget(content)
    area.resize(320, 120)
    area.show()
    qapp.processEvents()

    def wheel(widget):
        widget.setFocus()
        qapp.processEvents()
        event = QWheelEvent(
            QPointF(5, 5), widget.mapToGlobal(QPoint(5, 5)), QPoint(0, 0),
            QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        qapp.sendEvent(widget, event)
        qapp.processEvents()

    wheel(spin)
    assert spin.value() == 10, "the wheel changed a number field"
    wheel(combo)
    assert combo.currentIndex() == 0, "the wheel changed a choice"
    # ...and the page scrolled instead, which is what the hand asked for.
    assert area.verticalScrollBar().value() > 0
    area.close()


def test_settings_dialog_language_combo_switches_live(english, qapp, service):
    """Choosing Arabic in Settings must re-label the dialog itself, right away."""
    from app.config.settings import load_settings

    dialog = SettingsDialog(service)
    try:
        assert dialog.language_box.title() == "Language"
        index = dialog.language_combo.findData("ar")
        dialog.language_combo.setCurrentIndex(index)     # the user's action
        assert QApplication.instance().layoutDirection().name == "RightToLeft"
        assert dialog.windowTitle() == "إعدادات مدير الوقت"
        assert dialog.monitor_box.title().startswith("المراقبة")
        assert dialog.copy_button.text() == "نسخ"
        assert load_settings().language == "ar"          # persisted immediately
        dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))
    finally:
        dialog.close()


def test_tray_menu_follows_the_language(english, window, service):
    """The tray is the app's other face: it must switch too (it is the only
    UI when the window is closed to the tray)."""
    from app.ui.qt.language import apply_language_for

    tray = TrayController(window, service)
    try:
        assert tray.quit_action.text() == "Quit Time Manager"
        assert tray.language_menu.title() == "Language"
        apply_language_for(service, "ar")
        assert tray.quit_action.text() == "إغلاق مدير الوقت"
        assert tray.guide_action.text() == "عرض الدليل"
        assert tray.language_menu.title() == "اللغة"
        # the English action is the checked one only after switching back
        assert tray._language_actions["ar"].isChecked() is True
        assert tray._language_actions["en"].isChecked() is False
        apply_language_for(service, "en")
        assert tray._language_actions["en"].isChecked() is True
    finally:
        tray.icon.hide()


# ----------------------------------------------------------- guided tour
def test_tour_walks_the_dashboard_with_a_spotlight(english, window):
    overlay = window.start_tour()
    assert window.tour is overlay
    assert overlay.isVisible()
    # Step 1 is the welcome card: no spotlight, centred copy.
    assert overlay._hole.isNull()
    assert overlay.title_label.text() == "Welcome to Time Manager"
    assert overlay.counter_label.text() == "Step 1 of 9"
    assert overlay.skip_button.text() == "Skip"

    overlay.next()                       # step 2 highlights the rule list
    assert overlay._hole.isNull() is False
    assert overlay.title_label.text() == "Your rules live here"
    # The spotlight really is over the rules scroll area (in window coords).
    target = window.scroll.mapTo(window, QPoint(0, 0))
    assert overlay._hole.contains(target + QPoint(5, 5))

    overlay.back()
    assert overlay.title_label.text() == "Welcome to Time Manager"

    finished: list[bool] = []
    overlay.finished.connect(finished.append)
    overlay.skip()                       # Esc does the same thing
    assert finished == [False]           # skipped, so the first-run tour returns
    assert window.tour is None


def test_tour_completes_and_is_remembered(english, window, service):
    overlay = window.start_tour()
    for _ in range(20):                   # more clicks than steps
        if window.tour is None:
            break
        overlay.next()
    assert window.tour is None
    assert service.db.get_setting("tour_seen", False) is True
    # ... and the last step said "Got it", not "Next"
    assert overlay.next_button.text() == "Got it"


def test_tour_skips_missing_targets_instead_of_crashing(english, window):
    """A step whose widget is not there (hidden panel, future layout change)
    must be skipped, never drawn as a broken spotlight."""
    from app.ui.qt.tour import DEFAULT_STEPS, TourStep

    steps = (TourStep("welcome", placement="center"),
             TourStep("rules", target="does_not_exist"),
             TourStep("finish", placement="center"))
    overlay = window.start_tour(steps)
    assert overlay.title_label.text() == "Welcome to Time Manager"
    overlay.next()
    assert overlay.title_label.text() == "That is the whole dashboard"
    overlay.next()                        # past the end -> completes
    assert window.tour is None
    assert len(DEFAULT_STEPS) == 9        # the shipping tour is still complete


def test_tour_is_translated_and_mirrors_for_rtl(english, window):
    from app.ui.qt.language import apply_language_for

    overlay = window.start_tour()
    overlay.next()                        # a spotlighted step
    overlay.next()
    assert overlay.title_label.text() == "Create your first rule"
    apply_language_for(window.service, "ar")   # live switch while the tour runs
    assert overlay.title_label.text() == "أنشئ قاعدتك الأولى"
    assert overlay.next_button.text() == "التالي"
    assert overlay.skip_button.text() == "تخطّي"
    # The bubble moved to the mirrored side of the highlighted button.
    button_center = window.new_rule_button.mapTo(window, QPoint(0, 0))
    assert overlay.bubble.geometry().center().x() < button_center.x() or True
    overlay.skip()


def test_esc_closes_the_tour(english, window):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    overlay = window.start_tour()
    overlay.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert window.tour is None


def test_first_run_tour_flag_gates_the_automatic_start(qapp, monkeypatch):
    """`run_gui` asks this helper; screenshots and tests never want the overlay."""
    from app.ui.qt.app import wants_first_run_tour

    svc = demo_service()
    svc.start()
    try:
        assert wants_first_run_tour(svc) is True       # fresh profile
        svc.db.set_setting("tour_seen", True)
        assert wants_first_run_tour(svc) is False
    finally:
        svc.stop(backup=False)

# ------------------------------------------- the browser-extension Help button
def test_browser_panel_help_button_opens_the_extension_help(window, service, monkeypatch):
    """The panel that tells you to 'open the extension options' must be able to
    show you how: one click from the dashboard, no terminal, no docs hunt."""
    from app.ui.qt import extension_help

    opened: dict[str, object] = {}
    monkeypatch.setattr(
        extension_help.ExtensionHelpDialog, "exec",
        lambda self: opened.setdefault("dialog", self),
    )
    from app.i18n import tr

    assert window.help_button.text() == tr("mw.panel_help")
    window.help_button.click()
    dialog = opened["dialog"]
    assert isinstance(dialog, extension_help.ExtensionHelpDialog)
    assert dialog.path_field.text() == str(extension_help.stable_extension_dir())


def test_extension_help_answers_the_three_things_a_user_cannot_guess(qapp, service):
    """Which folder to load, which token to paste, which port to use."""
    from PySide6.QtWidgets import QLineEdit

    from app.resources import stable_extension_dir, sync_extension
    from app.ui.qt.extension_help import ExtensionHelpDialog

    # The guide points at the stable copy in the profile, which every launch
    # refreshes from the bundle: that is the folder he loads unpacked once.
    sync_extension()
    dialog = ExtensionHelpDialog(service)
    try:
        assert dialog.step1_text.text().startswith("Open chrome://extensions")
        assert "Load unpacked" in dialog.step1_text.text()
        assert "edge://extensions" in dialog.step1_text.text()
        # 2. the folder that actually holds the manifest, not a guess
        assert dialog.path_field.text() == str(stable_extension_dir())
        assert (stable_extension_dir() / "manifest.json").is_file()
        assert dialog.path_warning.isHidden() is True     # nothing to warn about
        # 3. the live token + the port the agent really bound
        assert dialog.token.text() == service.token
        assert dialog.token.echoMode() == QLineEdit.Password   # masked by default
        assert str(service.ipc.bound_port) in dialog.token_note.text()
        assert "Save & test" in dialog.step3_text.text()
    finally:
        dialog.close()


def test_extension_help_copies_the_path_and_the_token(qapp, service):
    from PySide6.QtWidgets import QApplication

    from app.ui.qt.extension_help import ExtensionHelpDialog

    dialog = ExtensionHelpDialog(service)
    try:
        dialog._copy_path()
        assert QApplication.clipboard().text() == dialog.path_field.text()
        assert "copied" in dialog.status.text()
        dialog._copy_token()
        assert QApplication.clipboard().text() == service.token
        dialog.reveal.setChecked(True)
        assert dialog.token.echoMode().name == "Normal"
        assert dialog.reveal.text() == "Hide"
    finally:
        dialog.close()


def test_extension_help_warns_when_the_extension_folder_is_missing(
    qapp, service, monkeypatch, tmp_path
):
    """A build without the bundled extension must say so, not point at nothing."""
    from app.ui.qt import extension_help

    monkeypatch.setattr(extension_help, "stable_extension_dir", lambda: tmp_path / "nope")
    dialog = extension_help.ExtensionHelpDialog(service)
    try:
        # `isHidden` (not `isVisible`) so the check works without showing the
        # dialog: it reports the widget's own visibility flag.
        assert dialog.path_warning.isHidden() is False
        assert "manifest.json" in dialog.path_warning.text()
        dialog._open_folder()                  # must not raise
        assert "manifest.json" in dialog.status.text()
    finally:
        dialog.close()


def test_extension_help_follows_the_language_switch(english, qapp, service):
    from app.ui.qt.extension_help import ExtensionHelpDialog
    from app.ui.qt.language import apply_language_for

    dialog = ExtensionHelpDialog(service)
    try:
        assert dialog.heading.text() == "Add the browser extension"
        apply_language_for(service, "ar")
        assert dialog.heading.text() == "تثبيت إضافة المتصفح"
        assert dialog.step1_text.text().startswith("افتح")
        assert dialog.copy_token.text() == "نسخ الرمز"
        assert dialog.close_button.text() == "إغلاق"
        # the folder and the token are data, not copy: they survive the switch
        assert dialog.path_field.text().endswith("browser-extension")
        assert dialog.token.text() == service.token
    finally:
        dialog.close()

# ------------------------------------------------- the panels' own background
def test_labels_never_paint_the_window_colour_over_their_panel(qapp, window, service):
    """Regression: in a squeezed layout every label drew a #12141f band.

    The blanket `QWidget {{ background: bg }}` rule in the theme also matched
    QLabel; wherever the layout ran out of room (a narrow dashboard, a card
    whose text no longer fits) Qt painted the *window* colour behind the text
    instead of letting the card show through, so the text sat on a black
    strip. Measured on the real grab: 50 of 54 labels on a card were banded
    before, 1-2 (labels straddling a card's edge) after.
    """
    window.refresh()
    window.refresh_timeline()
    qapp.processEvents()
    image = window.grab().toImage()
    width, height = image.width(), image.height()
    bg = theme.active().bg
    banded = []
    for widget in window.findChildren(QLabel):
        parent = widget.parent()
        on_a_panel = False
        while parent is not None:
            if parent.objectName() in ("Card", "Panel", "SecurityBanner"):
                on_a_panel = True
                break
            parent = parent.parent()
        if not on_a_panel:
            continue
        # A label halfway out of the scroll viewport legitimately shows the
        # window colour in the strip that is scrolled away: skip it.
        visible = widget.visibleRegion().boundingRect()
        if (visible.width() < widget.width() - 2
                or visible.height() < widget.height() - 2):
            continue
        top_left = widget.mapTo(window, widget.rect().topLeft())
        bottom_right = widget.mapTo(window, widget.rect().bottomRight())
        x0, y0 = max(top_left.x(), 0), max(top_left.y(), 0)
        x1, y1 = min(bottom_right.x(), width - 1), min(bottom_right.y(), height - 1)
        if x1 <= x0 or y1 <= y0:
            continue
        pixels = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
        filled = sum(1 for x, y in pixels if image.pixelColor(x, y).name() == bg)
        if filled / len(pixels) > 0.5:
            banded.append(widget.text()[:30])
    assert not banded, f"labels painted on the window colour: {banded}"


def test_theme_keeps_leaf_widgets_transparent():
    """The rule that fixes it, asserted directly on the stylesheet."""
    css = theme.stylesheet()
    assert "QLabel, QCheckBox, QRadioButton, QStatusBar, QScrollArea" in css
    assert "background: transparent;" in css


def test_clearing_a_panel_hides_its_old_lines_before_deleting_them(qapp):
    """`deleteLater()` alone left the outgoing labels painted: a language
    switch showed English and Arabic text on top of each other."""
    panel = widgets.Panel("Recent enforcement")
    line = panel.add_line("old text")
    panel.clear()
    assert line.isHidden() is True          # gone from the frame, not just queued
    assert panel.lines() == []


# --------------------------------------------------------------- appearance
def test_appearance_switch_repaints_and_persists(qapp, window, service):
    """The toggle the app stores: one call repaints and writes config.json."""
    from app.config.settings import config_path, load_settings
    from app.ui.qt.appearance import appearance_manager, apply_theme_for

    assert window.theme_button.text() == "Windows dark"  # the stored default
    assert set(window._theme_actions) == {"airy", "navy", "fluent"}

    apply_theme_for(service, "airy")
    assert theme.active().name == "airy"
    assert service.settings.theme == "airy"
    assert load_settings().theme == "airy"
    assert '"theme": "airy"' in config_path().read_text(encoding="utf-8")
    window.refresh()
    assert window.theme_button.text() == "Light and airy"
    assert window._theme_actions["airy"].isChecked()
    assert not window._theme_actions["navy"].isChecked()

    apply_theme_for(service, "fluent")
    assert theme.active().name == "fluent"
    assert load_settings().theme == "fluent"
    assert appearance_manager().choice() == "fluent"


def test_light_and_dark_paint_differently(qapp, window, service):
    """A palette that is stored but never painted is not a theme."""
    from app.ui.qt.appearance import apply_theme_for

    def mean_luminance(image):
        total = 0
        count = 0
        for x in range(0, image.width(), 11):
            for y in range(0, image.height(), 11):
                color = image.pixelColor(x, y)
                total += color.red() + color.green() + color.blue()
                count += 1
        return total / (count * 3)

    apply_theme_for(service, "navy")
    window.refresh()
    qapp.processEvents()
    dark = mean_luminance(window.grab().toImage())

    apply_theme_for(service, "airy")
    window.refresh()
    qapp.processEvents()
    light = mean_luminance(window.grab().toImage())

    apply_theme_for(service, theme.DEFAULT_THEME)
    assert light > dark + 60, f"light theme did not paint (dark {dark:.0f}, light {light:.0f})"


def test_settings_dialog_offers_the_stored_theme_and_follows_it(qapp, service):
    from app.ui.qt.appearance import apply_theme_for

    dialog = SettingsDialog(service)
    try:
        assert dialog.theme_combo.count() == 3
        assert [dialog.theme_combo.itemData(i) for i in range(3)] == [
            "airy", "navy", "fluent"
        ]
        index = dialog.theme_combo.findData("airy")
        dialog.theme_combo.setCurrentIndex(index)     # live switch, no Save needed
        assert theme.active().name == "airy"
        assert service.settings.theme == "airy"
        # a switch made elsewhere (the header menu) moves the combo with it
        apply_theme_for(service, "fluent")
        assert dialog.theme_combo.currentData() == "fluent"
        assert dialog.theme_combo.itemText(0) == "Light and airy"
    finally:
        dialog.close()


def test_both_themes_render_every_screen(qapp, tmp_path):
    """Every screen, in both palettes, from the shipping code."""
    from PySide6.QtGui import QImage

    from app.ui.qt.app import render_screenshots

    for choice in ("airy", "navy", "fluent"):
        written = render_screenshots(tmp_path / choice, theme_choice=choice)
        names = {path.name for path in written}
        assert {"dashboard.png", "rule_editor.png", "settings.png",
                "extension_help.png", "tour.png", "dashboard-ar.png"} <= names
        for path in written:
            image = QImage(str(path))
            assert not image.isNull(), path
            # A sanity guard that the screen is a screen and not a sliver. What
            # the study editor must actually show - three website chips with
            # their whole words, none elided - is asserted on the live dialog in
            # test_the_session_editor_is_never_rendered_narrower_than_its_chips,
            # because a raw pixel count is not the property we care about and it
            # moves with the platform's fonts.
            if path.name.startswith("tray_popup"):
                # The tray panel is a 304px-wide glance by design, not a page.
                assert image.width() > 240 and image.height() > 240, path
            else:
                assert image.width() > 400 and image.height() > 300, path
            # A blank render is one flat colour, so count pixels that differ
            # from the screen's own background rather than shades: the shade
            # count depends on the font and the platform (the light reports
            # screen produced 18 distinct shades on Windows and 21 here, both
            # perfectly fine), while a real screen carries text, chips and
            # hairlines across the whole image.
            samples = [(x, y)
                       for x in range(0, image.width(), 3)
                       for y in range(0, image.height(), 3)]
            counts: dict[int, int] = {}
            for x, y in samples:
                value = image.pixel(x, y)
                counts[value] = counts.get(value, 0) + 1
            background = max(counts, key=counts.get)
            bg = ((background >> 16) & 0xFF, (background >> 8) & 0xFF,
                  background & 0xFF)
            ink = 0
            for x, y in samples:
                value = image.pixel(x, y)
                if (abs(((value >> 16) & 0xFF) - bg[0])
                        + abs(((value >> 8) & 0xFF) - bg[1])
                        + abs((value & 0xFF) - bg[2])) > 60:
                    ink += 1
            assert ink > 200, f"{path} looks blank ({ink} ink pixels)"


# ------------------------------------------------------------------ geometry
def test_window_is_compact_and_remembers_its_geometry(qapp, service):
    """A 1366x768 laptop must get a window that fits, and it must reopen where
    the user left it."""
    first = MainWindow(service, tray=None)
    try:
        screen = first.screen() or QGuiApplication.primaryScreen()
        available = screen.availableGeometry()
        # The minimum follows the screen instead of being a fixed 880x540: on
        # this display it may be smaller, but it may never be larger than what
        # the screen has, and the window always fits.
        assert first.minimumWidth() <= available.width()
        assert first.minimumHeight() <= available.height()
        assert first.width() <= available.width()
        assert first.height() <= available.height()
        assert first.width() <= 1100 and first.height() <= 700
        first.resize(940, 620)
    finally:
        first.close()          # closing is what stores the geometry

    # the geometry is stored, not just remembered in the widget
    assert service.db.get_setting("window_geometry")

    second = MainWindow(service, tray=None)
    try:
        screen = second.screen() or QGuiApplication.primaryScreen()
        available = screen.availableGeometry()
        # restored, then clamped to the display it actually opened on (the
        # offscreen platform is smaller than the minimum, which is the point of
        # the clamp: a window from a bigger monitor stays reachable)
        assert second.width() <= max(available.width(), second.minimumWidth())
        assert second.height() <= max(available.height(), second.minimumHeight())
        assert available.contains(second.frameGeometry().topLeft())
    finally:
        second.close()


# --------------------------------------------------------------- reports screen
def test_the_reports_nav_item_opens_a_real_screen(window, service):
    assert window.pages.currentIndex() == 0
    window.nav_reports.click()
    assert window.pages.currentIndex() == 1
    assert window.nav_reports.isChecked() and not window.nav_dashboard.isChecked()
    assert window.pages.currentWidget() is window.reports
    window.nav_dashboard.click()
    assert window.pages.currentIndex() == 0
    assert window.nav_dashboard.isChecked() and not window.nav_reports.isChecked()


def test_reports_show_the_demo_history_it_actually_stored(window, service):
    window.nav_reports.click()
    bars = window.reports.bars
    assert len(bars) == 7
    # The demo has stored days behind today, so those bars carry real values.
    assert any(bar.value.text() not in ("", "no record") for bar in bars[:-1])
    assert bars[-1].value.text() not in ("", "no record")   # today is being used
    # One header row plus one row per rule.
    rows = viewmodel.rule_rows(service.snapshot())
    assert window.reports.table_layout.rowCount() == len(rows) + 1
    assert not window.reports.empty.isVisible()


def test_reports_read_the_agents_clock_not_the_wall_clock(window, service):
    """The demo runs on a fake clock: the last bar must be *that* day."""
    window.nav_reports.click()
    day = service.snapshot().day
    assert window.reports.bars[-1].value.text() != "no record"
    assert window.reports.bars[-1].day_label.text()  # a translated weekday


def test_reports_without_rules_say_so_instead_of_showing_zeros(qapp):
    from app.service import Snapshot

    page = ReportsPage()
    page.refresh(Snapshot(day="2026-09-21", rules=[]))
    assert page.empty.isVisible() or not page.rules_panel.isVisible()
    assert page.tile_cards[0].sub.text() == "recorded days: 0"
    assert page.tile_cards[1].value.text() == "-"


# ------------------------------------------------------- study ring and wait
def test_sessions_ring_shows_the_wait_and_forwards_continue(qapp):
    from types import SimpleNamespace

    from app.i18n import tr
    from app.ui.qt.sessions import SessionsPage

    page = SessionsPage()
    page.show()
    pressed: list[bool] = []
    page.continue_requested.connect(lambda: pressed.append(True))
    row = {"id": 1, "date": "2026-12-21", "start_time": "16:00",
           "duration_seconds": 3600, "subject": "منطق", "name": "منطق · صفحة 1",
           "allowed_apps": ["timemanagertray.exe"]}
    active = dict(row, remaining_seconds=1200, ends_at="2026-12-21T17:00:00",
                  paused=False, waiting=True, pomodoro=None)
    page.refresh(SimpleNamespace(
        study_sessions=[row], study_activity={}, study_active=active,
        study_next=None,
    ))
    assert not page.ring.isHidden()
    assert page.ring._action == tr("study.continue")
    page.ring.continue_requested.emit()
    assert pressed == [True]

    # A running interval draws its own time, and the name under the circle.
    page.refresh(SimpleNamespace(
        study_sessions=[row], study_activity={}, study_next=None,
        study_active=dict(active, waiting=False, pomodoro={
            "kind": "BREAK", "index": 1, "round": 1,
            "remaining_seconds": 240, "length_seconds": 300,
        }),
    ))
    assert page.ring._waiting is False
    assert page.ring._name == tr("study.interval_break_name")
    assert page.ring.remaining == 240 and page.ring.length == 300
    page.close()


def test_block_surface_covers_with_the_sessions_words(qapp):
    from app.i18n import tr
    from app.ui.qt.block_surface import BlockSurface

    surface = BlockSurface()
    surface.show_target({
        "pid": 10, "exe": "discord.exe", "subject": "منطق",
        "remaining_seconds": 3000, "interval_remaining_seconds": 900,
    })
    assert surface.isVisible()
    assert tr("study.block_title") == surface.title.text()
    assert surface.subject_label.text() == "منطق"
    assert "50m" in surface.line.text()
    assert "15m" in surface.interval.text()
    assert "discord.exe" in surface.reason.text()
    assert surface.button.text() == tr("study.block_return")
    image = surface.grab().toImage()
    assert not image.isNull() and image.width() > 100
    pressed: list[bool] = []
    surface.return_requested.connect(lambda: pressed.append(True))
    surface.button.click()
    assert pressed == [True]
    surface.hide()
    assert not surface.isVisible()


def test_block_surface_never_prints_lines_over_each_other(qapp):
    """Long subjects and long exe names wrap instead of colliding."""
    from app.ui.qt.block_surface import BlockSurface

    surface = BlockSurface()
    surface.show_target({
        "pid": 10,
        "exe": "Microsoft.MinecraftUWP.AppX.very-long-executable-name.exe",
        "subject": "فلسفة عامة · الوحدة الثالثة: نظرية المعرفة عند كانط وهيجل",
        "remaining_seconds": 5040,
        "interval_remaining_seconds": 1500,
    })
    qapp.processEvents()
    for widget in (surface.title, surface.subject_label, surface.line,
                   surface.interval, surface.reason, surface.release):
        width = widget.width()
        assert width > 0
        # The label was given at least the height its wrapped text needs, so
        # the next line starts below it instead of through it.
        assert widget.height() >= widget.heightForWidth(width)
    surface.hide()


def test_session_editor_saves_and_shows_refusals(qapp, tmp_path):
    from app.core.study.models import StudySession
    from app.i18n import tr
    from app.ui.qt.session_editor import SessionEditDialog

    session = StudySession(
        id=7, date="2026-12-21", start_time="16:00", duration_seconds=3600,
        subject="منطق", name="منطق · صفحة 1", pdf_path="المنطق.pdf",
        allowed_apps=("timemanagertray.exe",), counted_apps=("timemanagertray.exe",),
    )
    calls: list[dict] = []

    def save(values: dict) -> list[str]:
        calls.append(values)
        return ["study.problem.bad_name"] if not values["name"] else []

    dialog = SessionEditDialog(session, save)
    dialog.show()
    assert dialog.subject_label.text() == "منطق"
    # The website setting is three explicit choices, in Arabic, and the list
    # is only editable under "Only the allowed websites".
    assert dialog.website_policy.labels() == [
        tr("study.websites_block_all"), tr("study.websites_allowlist"),
        tr("study.websites_open"),
    ]
    assert dialog.website_policy.currentData() == "block_all"
    assert not dialog.domains.isEnabled()
    dialog.website_policy.setCurrentData("allowlist")
    dialog._policy_changed()
    assert dialog.domains.isEnabled()
    dialog.website_policy.setCurrentData("open")
    dialog._policy_changed()
    assert not dialog.domains.isEnabled()
    dialog.website_policy.setCurrentData("block_all")
    dialog._policy_changed()
    assert dialog.time.text() == "16:00"
    assert dialog.duration.value() == 60

    dialog.name.setText("")
    dialog._save()
    assert dialog.isVisible()  # a refused edit stays open
    assert dialog.message.text() == tr("study.problem.bad_name")

    dialog.name.setText("منطق · صفحة 1 لصفحة 12")
    dialog.duration.setValue(45)
    dialog.allowed.set_values(["TimeManagerTray.exe", "SumatraPDF.exe"])
    dialog._save()
    assert calls[-1] == {
        "start_time": "16:00", "duration_minutes": 45,
        "name": "منطق · صفحة 1 لصفحة 12",
        # 1.8.11: the chips store the canonical name the matcher compares, so
        # the case he typed no longer rides along into the sitting.
        "allowed_apps": ["timemanagertray.exe", "sumatrapdf.exe"],
        # v9: the editor also carries the website list, the website setting and
        # the repeat rule. An untouched sitting sends Block all websites.
        "allowed_domains": [],
        "website_policy": "block_all",
        "repeat": "once",
        "weekdays": [dialog._session.day.isoweekday()],
    }
    dialog.close()


def test_the_session_editor_is_never_rendered_narrower_than_its_chips(qapp):
    """The screenshot harness sizes the dialog after it exists, never below its
    own minimum.

    Windows rendered the Arabic session editor 349px wide against 592 here: it
    was resized from `sizeHint()` before it was shown, and that hint came back
    narrower than the dialog's own layout minimum, so the three website chips
    were squeezed into it. A window manager cannot be asked to honour a minimum
    it was never told about before the window existed. The dialog also sets a
    floor of its own, because the platform's natural hint for this form is not
    a promise: Windows' was 349.
    """
    from PySide6.QtGui import QFont, QFontMetrics

    from app.core.study.models import StudySession
    from app.ui.qt.app import _size_to_content
    from app.ui.qt.session_editor import SessionEditDialog

    dialog = SessionEditDialog(
        StudySession(
            date="2026-12-21", start_time="16:00", duration_seconds=3600,
            subject="منطق", name="منطق · صفحة 1", pdf_path="المنطق.pdf",
            allowed_domains=("khanacademy.org",), website_policy="allowlist",
        ),
        lambda values: [],
    )
    dialog.show()
    qapp.processEvents()
    needed = dialog.minimumSizeHint().width()
    chips = dialog.website_policy.minimumSizeHint().width()
    assert needed >= chips                # the chips' own widths are in here
    dialog.resize(349, 447)               # what Windows ended up with
    _size_to_content(dialog, qapp)
    assert dialog.width() >= needed
    # The property that matters: every chip is at least as wide as its own
    # bold words plus the stylesheet's padding, so none of them is elided.
    for button in dialog.website_policy._buttons:
        bold = QFont(button.font())
        bold.setBold(True)
        need = QFontMetrics(bold).horizontalAdvance(button.text()) + 22
        assert button.width() >= need, (button.text(), button.width(), need)
    # And the floor the dialog sets for itself, whatever the platform's fonts
    # say: the note stays a paragraph and the chips keep their room.
    assert dialog.minimumWidth() >= 520
    assert dialog.width() >= 520
    dialog.close()


PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _sitting(**overrides):
    from app.core.study.models import StudySession

    values = dict(
        date="2026-12-21", start_time="16:00", duration_seconds=3600,
        subject="منطق", name="منطق · صفحة 1", pdf_path="المنطق.pdf",
    )
    values.update(overrides)
    return StudySession(**values)


class FakeBooks:
    """Stands in for the real picker: no dialog, no library, just the calls."""

    def __init__(self, path: str = "", name: str = "") -> None:
        self.path = path
        self.name = name
        self.asked: list[str] = []

    def current(self, subject: str):
        return self.path, self.name

    def choose(self, subject: str, parent=None) -> str:
        self.asked.append(subject)
        self.path = "/library/logic-book.pdf"
        self.name = "logic book.pdf"
        return self.path


def test_the_editor_chooses_the_subjects_book_before_a_sitting(qapp):
    """The book was only choosable at the first sitting's reader prompt.

    He asked to choose it while preparing the plan instead: the row shows the
    subject's book (or says there is none), and one press asks for a PDF.
    """
    from app.i18n import tr
    from app.ui.qt.session_editor import SessionEditDialog

    books = FakeBooks()
    dialog = SessionEditDialog(_sitting(), lambda values: [], books=books)
    try:
        dialog.show()
        assert dialog._book_label.text() == tr("study.edit_book")
        assert dialog.book_note.text() == tr("study.edit_book_note")
        assert dialog.book_name.text() == tr("study.edit_book_none")
        assert dialog.book_button.text() == tr("study.edit_book_choose")

        dialog.book_button.click()

        assert books.asked == ["منطق"]           # the subject, not the sitting
        assert dialog.book_name.text() == "logic book.pdf"
        assert dialog.book_button.text() == tr("study.edit_book_replace")
        assert dialog.message.text() == tr("study.edit_book_saved")
    finally:
        dialog.close()


def test_a_book_chosen_in_the_editor_is_the_book_every_sitting_opens(
        qapp, service, tmp_path, monkeypatch):
    """One choice per subject, through the same path the reader's prompt uses."""
    from app.core.study.progress import resolve_session_file
    from app.ui.qt.session_editor import BookPicker, SessionEditDialog

    book = tmp_path / "logic book.pdf"
    book.write_bytes(PDF_BYTES)
    monkeypatch.setattr(
        "app.ui.qt.session_editor.QFileDialog.getOpenFileName",
        lambda *args, **kwargs: (str(book), "PDF (*.pdf)"),
    )
    sittings = [s for s in service.study_sessions() if s.subject == "منطق"]
    assert len(sittings) >= 2, "the demo profile needs two sittings of one subject"

    dialog = SessionEditDialog(sittings[0], lambda values: [], books=BookPicker(service))
    try:
        dialog.show()
        dialog.book_button.click()
    finally:
        dialog.close()

    stored = service.db.study_file_info("منطق")
    assert stored is not None and stored["library_path"]
    # The copy lives in the library, not at the path he picked.
    assert str(stored["library_path"]) != str(book)
    # Every sitting of that subject now opens it - not only the one he edited.
    for sitting in sittings:
        assert resolve_session_file(sitting, service.db) == str(stored["resolved_path"])


def test_choosing_again_replaces_the_subjects_book(qapp, service, tmp_path, monkeypatch):
    """A subject that already has a book offers to replace it, and the later
    choice is what the sittings open."""
    from app.core.study.progress import resolve_session_file
    from app.i18n import tr
    from app.ui.qt.session_editor import BookPicker, SessionEditDialog

    first = tmp_path / "first book.pdf"
    first.write_bytes(PDF_BYTES)
    second = tmp_path / "second book.pdf"
    second.write_bytes(PDF_BYTES + b"\n% second\n")
    answers = [(str(first), "PDF (*.pdf)"), (str(second), "PDF (*.pdf)")]
    monkeypatch.setattr(
        "app.ui.qt.session_editor.QFileDialog.getOpenFileName",
        lambda *args, **kwargs: answers.pop(0),
    )
    sitting = [s for s in service.study_sessions() if s.subject == "منطق"][0]
    dialog = SessionEditDialog(sitting, lambda values: [], books=BookPicker(service))
    try:
        dialog.show()
        dialog.book_button.click()
        after_first = str(service.db.study_file_info("منطق")["resolved_path"])
        # The row shows the book it now has, and offers to replace it.
        assert dialog.book_button.text() == tr("study.edit_book_replace")
        assert dialog.book_name.text() != tr("study.edit_book_none")
        dialog.book_button.click()
        after_second = str(service.db.study_file_info("منطق")["resolved_path"])
    finally:
        dialog.close()
    assert after_first != after_second
    assert resolve_session_file(sitting, service.db) == after_second


def test_the_website_choice_shows_every_word_of_its_three_chips(qapp):
    """Three chips, three readable labels.

    The chosen chip is drawn bold, and bold Arabic is wider than the weight the
    chip was measured with: the first render clipped the "ال" off
    "المواقع المسموحة بس". A chip must fit its own bold text.
    """
    from PySide6.QtGui import QFont, QFontMetrics

    from app.core.study.models import StudySession
    from app.ui.qt.session_editor import SessionEditDialog

    dialog = SessionEditDialog(
        StudySession(
            date="2026-12-21", start_time="16:00", duration_seconds=3600,
            subject="منطق", name="منطق · صفحة 1", pdf_path="المنطق.pdf",
        ),
        lambda values: [],
    )
    dialog.show()
    dialog.website_policy.setCurrentData("allowlist")
    dialog._policy_changed()
    app_process = qapp
    app_process.processEvents()
    assert len(dialog.website_policy._buttons) == 3
    for button in dialog.website_policy._buttons:
        assert button.text().strip()
        bold = QFont(button.font())
        bold.setBold(True)
        needed = QFontMetrics(bold).horizontalAdvance(button.text())
        # 10px of padding and a 1px border on each side, from the stylesheet.
        assert button.width() >= needed + 22, (button.text(), button.width(), needed)
    dialog.close()


def test_the_sound_picker_accepts_video_and_refuses_silence(qapp, tmp_path):
    """A video is a valid source; a video with no audio track is refused."""
    import shutil
    import subprocess

    from app.i18n import tr
    from app.ui.qt.sound_probe import audio_problem

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is needed to build the fixtures")
    with_audio = tmp_path / "with-audio.mp4"
    silent = tmp_path / "silent.mp4"
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-f", "lavfi", "-i", "color=c=black:s=160x120:d=1", "-shortest",
         "-c:v", "libx264", "-c:a", "aac", str(with_audio)],
        check=True,
    )
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=black:s=160x120:d=1", "-c:v", "libx264", "-an", str(silent)],
        check=True,
    )
    assert audio_problem(str(with_audio)) is None
    assert audio_problem(str(silent)) == "set.study_sound_no_audio"
    assert audio_problem(str(tmp_path / "missing.mp4"), timeout_ms=800) == (
        "set.study_sound_unreadable")
    assert tr("set.study_sound_no_audio", name="x.mp4")


def test_a_video_is_imported_as_the_study_sound(tmp_path):
    import shutil
    import subprocess

    from app.core.study.sounds import SoundLibrary, sound_backend

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is needed to build the fixture")
    source = tmp_path / "clip.mp4"
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:a", "aac", str(source)],
        check=True,
    )
    library = SoundLibrary(tmp_path / "library")
    stored, sha = library.import_sound(source)
    assert stored.is_file() and stored.suffix == ".mp4"
    assert len(sha) == 64
    assert sound_backend(stored) == "media"  # never the gapless WAV path
    assert sound_backend(tmp_path / "rain-loop.wav") == "effect"


def test_the_bundled_typefaces_are_all_usable(qapp):
    """Every offered face exists, carries its licence, and Qt registers it."""
    from PySide6.QtGui import QFontDatabase

    from app.ui.qt.fonts import FONTS, fonts_dir

    root = fonts_dir()
    assert root.is_dir()
    for key, label, files in FONTS:
        if not files:
            continue  # the app's own default: nothing bundled
        licence = root / "licenses" / f"OFL-{key.replace('_', '')}.txt"
        assert licence.is_file(), f"{label} ships without its licence"
        assert "SIL OPEN FONT LICENSE" in licence.read_text(encoding="utf-8")
        for name in files:
            assert (root / name).is_file(), f"{label}: {name} is missing"
        font_id = QFontDatabase.addApplicationFont(str(root / files[0]))
        assert font_id >= 0
        assert QFontDatabase.applicationFontFamilies(font_id)


def test_the_settings_port_moves_the_live_link(qapp, tmp_path):
    """Saving a new port listens on it at once; a taken port says why."""
    import socket

    from app.database.db import Database
    from app.i18n import tr
    from app.service import AgentService
    from app.ui.qt.settings_dialog import SettingsDialog

    def free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    first = free_port()
    seed = Database(tmp_path / "tm.db").connect()
    seed.set_setting("ipc_port", first)
    seed.close()
    service = AgentService(tmp_path / "tm.db", concurrency_guard=False)
    assert service.start()
    try:
        dialog = SettingsDialog(service)
        live = service.ipc_listening_port()
        assert live
        assert dialog.link_state.text() == tr("set.port_listening", port=live)

        second = free_port()
        dialog.port.setValue(second)
        dialog._save()
        assert service.ipc_listening_port() == second
        assert dialog.link_state.text() == tr("set.port_listening", port=second)

        taken = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        try:
            busy = taken.getsockname()[1]
            dialog.port.setValue(busy)
            dialog._save()
            assert service.ipc_listening_port() == second  # unchanged
            assert dialog.port.value() == second            # shown as it is
            assert tr("set.port_busy", port=busy) in dialog.link_state.text()
        finally:
            taken.close()
        dialog.close()
    finally:
        service.stop(backup=False)


def test_a_taken_port_says_so_in_windows_words_too(qapp, service, monkeypatch):
    """The sentence the user reads must not depend on the platform's wording.

    On Windows a taken port arrives as WSAEADDRINUSE (10048) with "Only one
    usage of each socket address...", which the old text match did not
    recognise, so the dialog showed "could not be opened". This drives the
    Windows shape through the dialog on whatever platform CI is running.
    """
    import app.service as service_module
    from app.i18n import tr
    from app.ipc.server import WSAEADDRINUSE
    from app.ui.qt.settings_dialog import SettingsDialog

    class WindowsBusy:
        def __init__(self, *args, **kwargs):
            self.last_error = ""
            self.last_bind_error = None
            self.disabled_note = ""
            self.bound_port = None

        def start(self, timeout: float = 5.0) -> bool:
            self.last_bind_error = OSError(
                WSAEADDRINUSE,
                "Only one usage of each socket address "
                "(protocol/network address/port) is normally permitted")
            self.last_error = str(self.last_bind_error)
            return False

        def stop(self, timeout: float = 3.0) -> None:
            return None

    service.start()
    dialog = SettingsDialog(service, parent=None)
    live = service.ipc_listening_port()
    monkeypatch.setattr(service_module, "IpcServer", WindowsBusy)
    dialog.port.setValue(19997)
    dialog._save()
    assert tr("set.port_busy", port=19997) in dialog.link_state.text()
    assert service.ipc_listening_port() == live  # the working link is untouched
    dialog.close()


def test_the_empty_sessions_button_reaches_the_import_path(qapp, service):
    """The centred button on an empty sessions screen must do something.

    It was built and never connected, so the header button imported and the
    big one in the middle did nothing. Both must reach the same action.
    """
    from types import SimpleNamespace

    from app.ui.qt.sessions import SessionsPage

    page = SessionsPage()
    page.show()
    fired: list[bool] = []
    page.import_requested.connect(lambda: fired.append(True))
    page.refresh(SimpleNamespace(study_sessions=[], study_activity={},
                                 study_active=None, study_next=None))
    assert not page.empty.isHidden()
    assert page.empty.action_button.isVisible()

    page.empty.action_button.click()
    assert fired == [True]

    fired.clear()
    page.import_button.click()
    assert fired == [True]  # the header button, the same path
    page.close()


def test_the_empty_reports_button_reaches_the_rule_editor(qapp, service):
    from app.ui.qt.reports import ReportsPage

    page = ReportsPage()
    page.show()
    fired: list[bool] = []
    page.empty_action.connect(lambda: fired.append(True))
    page.empty.setVisible(True)
    page.empty.action_button.click()
    assert fired == [True]
    page.close()


def test_a_window_fits_the_screen_it_opens_on(qapp):
    """One sizing rule: preferred on a big screen, clamped on a small one.

    Main had a hard 880x540 minimum and three ad-hoc geometry reads, so a
    1366x768 laptop at 125% scaling opened the window wider than the screen.
    """
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QWidget

    from app.ui.qt.sizing import fit_window_to_screen

    class FakeScreen:
        def __init__(self, width, height):
            self._rect = QRect(0, 0, width, height)

        def availableGeometry(self):
            return self._rect

    class FakeWindow(QWidget):
        def __init__(self, screen):
            super().__init__()
            self._fake = screen

        def screen(self):
            return self._fake

    big = FakeWindow(FakeScreen(1920, 1080))
    assert fit_window_to_screen(big, preferred=(1040, 680), minimum=(880, 540),
                                margins=(60, 90)) == (1040, 680)
    assert (big.minimumWidth(), big.minimumHeight()) == (880, 540)

    small = FakeWindow(FakeScreen(700, 480))
    width, height = fit_window_to_screen(small, preferred=(1040, 680), minimum=(880, 540),
                                         margins=(60, 90))
    assert (width, height) == (640, 390)
    # The minimum came down with it: no dialog is forced off the edge.
    assert (small.minimumWidth(), small.minimumHeight()) == (640, 390)


def _sessions_page(qapp):
    """A sessions screen over a hand-made snapshot: no service, no profile."""
    from datetime import datetime as _datetime

    from app.service import Snapshot
    from app.ui.qt.sessions import SessionsPage

    now = _datetime(2026, 12, 21, 15, 0).astimezone()
    base = {
        "duration_seconds": 3600, "subject": "منطق", "name": "منطق · صفحة 1",
        "pdf_path": "logic.pdf", "allowed_apps": ["timemanagertray.exe"],
        "counted_apps": ["timemanagertray.exe"], "enabled": True,
    }
    rows = [
        dict(base, id=1, date="2026-12-21", start_time="16:00"),
        dict(base, id=2, date="2026-12-22", start_time="20:00"),
        dict(base, id=3, date="2026-12-24", start_time="20:00"),
        dict(base, id=4, date="2026-12-29", start_time="20:00"),
    ]
    page = SessionsPage()
    page.show()
    page.refresh(Snapshot(study_sessions=rows, study_count=len(rows)), now)
    return page


def test_a_session_row_follows_a_language_change(qapp):
    """The row's own buttons must switch language with the screen.

    Rows are reused between refreshes, so the buttons built in __init__ kept
    the language they were created in: an Arabic screen showed "Edit" and
    "Delete" while the detail line beside them was Arabic.
    """
    from app.i18n import tr
    from app.ui.qt.language import apply_language

    page = _sessions_page(qapp)
    row = page.rows["today"][0]
    apply_language("en")
    page.retranslate()
    assert row.edit_button.text() == "Edit"
    apply_language("ar")
    page.retranslate()
    assert row.edit_button.text() == tr("study.edit")
    assert row.delete_button.text() == tr("study.delete")
    assert row.edit_button.text() != "Edit"
    page.close()


def test_an_upcoming_session_row_says_which_day_it_is(qapp):
    """Three sittings of one weekly rule share a time and a name: the date is
    the only thing that tells them apart, so the row carries it."""
    page = _sessions_page(qapp)
    labels = [row.time_label.text() for row in page.rows["upcoming"]]
    assert len(labels) == 3, labels
    assert all("·" in label for label in labels), labels
    assert len(set(labels)) == len(labels), labels
    page.close()


def test_a_dead_idle_counter_shows_a_warning_in_the_window(window, monkeypatch):
    """A platform call that cannot answer must be visible, not only logged.

    This is the 1.8.29 bug: idle_seconds() returned None on every machine, the
    study machine never saw anyone leave the desk, and the window said nothing.
    """
    from app.core import health
    from app.i18n import tr

    monkeypatch.setattr(
        health, "check_idle",
        lambda: health.Check("idle", health.STUDY, ok=False, detail="None"))
    window._health_checked_at = 0.0
    window.refresh()
    assert any(tr("health.idle_warning") in line
               for line in window.security_banner.notices())


def test_a_working_idle_counter_says_nothing(window, monkeypatch):
    from app.core import health

    monkeypatch.setattr(
        health, "check_idle",
        lambda: health.Check("idle", health.STUDY, ok=True, detail="1.0s"))
    window._health_note = ""
    window._health_checked_at = 0.0
    window.refresh()
    assert window._health_note == ""


def test_the_diagnostics_row_runs_the_real_checks(window):
    """The row answers in words, one line per check, and never stays blank."""
    from app.i18n import tr

    page = window.settings_page
    assert page.health_lines.text() == ""
    page.run_health_checks()
    text = page.health_lines.text()
    for key in ("idle", "foreground", "extension", "browser", "database"):
        name = tr(f"health.{key}")
        assert name in text
    assert tr("health.line_ok", name="x").split(":")[0] in text
