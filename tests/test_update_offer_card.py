"""The update card: where it sits, and the two controls under the offer.

«لاحقًا» is a decision about one version, so the tests are about versions: the
same one stays quiet at the next launch, a newer one is offered, and a check he
pressed himself asks again. «إيه الجديد» shows what the release published and
nothing else - a version with no notes says so instead of inventing a summary.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _service(tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessSource
    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessSource())
    service.start_background()
    return service


@pytest.fixture()
def window(qapp, tmp_path):
    from app.ui.qt.main_window import MainWindow
    service = _service(tmp_path)
    win = MainWindow(service, tray=None)
    yield win
    win.close()
    service.stop()


def _info(version="9.9.9", notes_ar=(), notes_en=()):
    from app.core.update import ReleaseInfo
    return ReleaseInfo(version=version, url="https://example.invalid/x.zip",
                       sha256="0" * 64, size=1,
                       notes_ar=tuple(notes_ar), notes_en=tuple(notes_en))


def test_the_card_sits_under_each_screen_own_header(window):
    """Every page starts with its title, and the offer comes right after it."""
    window._show_update_offer(_info())
    for nav in ("dashboard", "day", "sessions", "reports", "stats", "settings"):
        window._select_nav(nav)
        page = window.pages.currentWidget()
        first = page.layout().itemAt(0).widget()
        second = page.layout().itemAt(1).widget()
        assert second is window.update_bar, nav
        # The header is still the first thing in the page: index 0 is its title
        # or its title row, never the card.
        assert first is not window.update_bar, nav


def test_later_keeps_this_version_quiet_until_a_newer_one(window):
    window._show_update_offer(_info("9.9.9"))
    assert window.update_bar.isHidden() is False

    window._dismiss_update()
    assert window.update_bar.isHidden()
    assert window.service.db.get_setting("update_dismissed_version", "") == "9.9.9"

    # The launch check comes back with the same version: no card.
    window._show_update_offer(_info("9.9.9"))
    assert window.update_bar.isHidden()

    # A newer release is a new decision, so it is offered again.
    window._show_update_offer(_info("9.9.10"))
    assert window.update_bar.isHidden() is False


def test_a_check_he_pressed_asks_again_after_later(window):
    window._show_update_offer(_info("9.9.9"))
    window._dismiss_update()
    window._show_update_offer(_info("9.9.9"), explicit=True)
    assert window.update_bar.isHidden() is False
    # Asking again clears the record: the next launch is not silently quiet
    # about a build he has just chosen to look at.
    assert window.service.db.get_setting("update_dismissed_version", "") == ""


def test_whats_new_shows_the_release_notes(window):
    window._show_update_offer(_info(notes_en=("first thing", "second thing")))
    assert window.update_notes.isHidden()
    assert window.update_whats_new.isHidden() is False

    window.update_whats_new.setChecked(True)
    assert window.update_notes.isHidden() is False
    text = window.update_notes.text()
    assert "first thing" in text and "second thing" in text


def test_a_feed_with_no_notes_says_so_instead_of_inventing_one(window):
    from app.i18n import tr

    window._show_update_offer(_info())
    window.update_whats_new.setChecked(True)
    assert window.update_notes.text() == tr("update.notes_missing")


def test_the_notes_follow_the_app_language(window):
    """Both languages are in the feed; the card shows the one being read."""
    from app import i18n

    before = i18n.current_language()
    try:
        window._show_update_offer(_info(notes_ar=("عربي واحد",),
                                        notes_en=("english one",)))
        window.update_whats_new.setChecked(True)
        i18n.set_language("ar")
        window.retranslate_ui()
        assert "عربي واحد" in window.update_notes.text()
        i18n.set_language("en")
        window.retranslate_ui()
        assert "english one" in window.update_notes.text()
        assert "عربي واحد" not in window.update_notes.text()
    finally:
        i18n.set_language(before)
        window.retranslate_ui()


def test_the_notes_belong_to_the_offer_not_to_a_download(window):
    """A download in flight is not the moment to re-read what changed."""
    window._show_update_offer(_info(notes_en=("first thing",)))
    window.update_whats_new.setChecked(True)
    window._update_state = "busy"
    window._render_update_state()
    assert window.update_notes.isHidden()
    assert window.update_whats_new.isHidden()
    assert window.update_later.isHidden()
