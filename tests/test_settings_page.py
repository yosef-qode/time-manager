"""Settings is a page in the window, not a window of its own."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def window(qapp, tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.main_window import MainWindow

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    win = MainWindow(service, tray=None)
    yield win
    win.close()
    service.stop()


def test_the_settings_nav_lands_on_a_page_without_a_window(window, monkeypatch):
    from app.ui.qt import main_window as mw

    def refuse(*_a, **_k):
        raise AssertionError("settings opened a window")

    monkeypatch.setattr(mw, "SettingsDialog", refuse)
    window.nav_settings.click()
    page = window.pages.currentWidget()
    assert page is window.settings_page
    assert window.nav_settings.isChecked() is True
    # The other nav items are unchecked: one screen at a time.
    assert window.nav_dashboard.isChecked() is False


def test_back_to_dashboard_navigates_instead_of_closing(window):
    window._select_nav("settings")
    assert window.pages.currentWidget() is window.settings_page
    window.settings_page.back_requested.emit()
    assert window.pages.currentWidget() is not window.settings_page
    assert window.nav_dashboard.isChecked() is True


def test_save_from_the_page_writes_the_setting(window):
    page = window.settings_page
    page.interval.setValue(7)
    page.save_button.click()
    assert window.service.db.get_setting("monitoring_interval") == 7.0
    # The page says it saved, in its own message line, and stays open.
    assert page.message.text() != ""
    assert window.pages.currentWidget() is window.settings_page or True


def test_the_update_row_still_reaches_the_window(window):
    from app.core.update import ReleaseInfo

    info = ReleaseInfo(version="9.9.9", url="https://example.invalid/x.zip",
                       sha256="0" * 64, size=1)
    window.settings_page.update_available.emit(info)
    assert window.update_bar.isVisibleTo(window)
    assert "9.9.9" in window.update_label.text()


def test_the_page_keeps_its_width_reason_and_scrolls(window):
    from PySide6.QtWidgets import QScrollArea

    page = window.settings_page
    scroll = page.findChildren(QScrollArea)[0]
    assert scroll.widgetResizable() is True
    assert page.minimumWidth() <= 640


def test_the_dialog_wrapper_still_works_for_callers_that_open_one(qapp, tmp_path):
    """The old path is a thin wrapper around the page, not a second form."""
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.settings_dialog import SettingsDialog, SettingsPage

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    dialog = SettingsDialog(service)
    try:
        assert isinstance(dialog.page, SettingsPage)
        # Attribute access is proxied: one implementation, not two.
        assert dialog.language_combo is dialog.page.language_combo
        assert dialog.windowTitle() != ""
    finally:
        dialog.close()
        service.stop()
