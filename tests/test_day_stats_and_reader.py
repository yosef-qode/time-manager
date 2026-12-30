"""The three screens Q hit in 1.8.27: the day button, the icons, the reader.

Three separate promises, each tested on its own:

* the sidebar's «يومي» opens the day screen even when that screen's read
  fails - a screen that raises must not turn a nav item into a dead button;
* the day and stats screens show an app's and a site's own icon where they
  name it, the same icons the rules show, and an initial when the target is
  not on this machine;
* a status poll that could not read the plan at all does not close the study
  reader, because that is not the sitting ending.
"""

import os
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")

from PySide6.QtGui import QColor, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.enforcement.policy import PROTECTED_EXES  # noqa: E402
from app.core.monitoring.processes import ProcessInfo, SystemSnapshot  # noqa: E402
from app.core.study.policy import AllowlistPolicy  # noqa: E402
from app.core.tracking.daylog import KIND_APP, KIND_SITE  # noqa: E402
from app.service import Snapshot  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _pixmap(colour: str = "#3355ff") -> QPixmap:
    pixmap = QPixmap(8, 8)
    pixmap.fill(QColor(colour))
    return pixmap


@pytest.fixture()
def service(tmp_path, qapp):
    from app.database.db import Database

    db = Database(tmp_path / "screens.db").connect()
    today = date.today()
    for offset in (0, 1, 9):
        day = (today - timedelta(days=offset)).isoformat()
        db.add_activity_row(day=day, started=f"{day}T09:00:00", ended=f"{day}T10:00:00",
                            seconds=3600, kind=KIND_APP, name="code.exe", title="main.py")
    db.add_activity_row(day=today.isoformat(), started=f"{today}T11:00:00",
                        ended=f"{today}T11:40:00", seconds=2400,
                        kind=KIND_SITE, name="youtube.com", domain="youtube.com")
    db.record_session_day("k1", day=today.isoformat(), subject="منطق", seconds=1500)
    yield SimpleNamespace(db=db)
    db.close()


# --------------------------------------------------------------- the day button
def test_the_day_button_opens_the_screen_even_when_its_read_fails(qapp):
    """A failing read must not make the nav item do nothing.

    Qt logs a slot's traceback to a console a windowed build does not have, so
    the failure was silent: the page never came to the front and the button
    read as dead. The screen opens; it says its own state.
    """
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service)

        def explode():
            raise RuntimeError("the day log could not be read")

        window.day_page.refresh = explode
        window._select_nav("day")
        assert window.pages.currentWidget() is window.day_page
        assert window.nav_day.isChecked() is True

        window.stats_page.refresh = explode
        window._select_nav("stats")
        assert window.pages.currentWidget() is window.stats_page
    finally:
        service.stop(backup=False)


# ------------------------------------------------------------------- the icons
def test_the_day_screen_draws_the_apps_own_icon(service, qapp):
    from app.ui.qt.day import DayPage
    from app.ui.qt.widgets import Glyph

    page = DayPage(service)
    asked = []

    def provider(name, kind):
        asked.append((name, kind))
        return _pixmap() if name == "code.exe" else None

    page.set_icon_provider(provider)
    assert ("code.exe", KIND_APP) in asked

    glyphs = page.cards[KIND_APP].findChildren(Glyph)
    assert glyphs, "the app row has no glyph"
    assert any(not glyph.pixmap().isNull() for glyph in glyphs)

    # A site with no icon on this machine keeps its initial, never a stand-in.
    site_glyphs = page.cards[KIND_SITE].findChildren(Glyph)
    assert site_glyphs
    assert all(glyph.pixmap().isNull() for glyph in site_glyphs)


def test_the_stats_screen_draws_the_top_app_and_site_icons(service, qapp):
    from app.ui.qt.stats import StatsPage

    page = StatsPage(service)
    wanted = {"code.exe": KIND_APP, "youtube.com": KIND_SITE}

    def provider(name, kind):
        assert wanted.get(name) == kind
        return _pixmap()

    page.set_icon_provider(provider)
    for key, name in (("top_app", "code.exe"), ("top_site", "youtube.com")):
        fact = page.facts[key]
        assert fact.value.text() == name
        assert fact.glyph is not None
        assert not fact.glyph.pixmap().isNull()


def test_a_fact_that_names_nothing_has_no_glyph(qapp):
    from app.ui.qt.stats import StatsPage

    page = StatsPage(SimpleNamespace(db=None))
    assert page.facts["top_app"].glyph is None


# ------------------------------------------------------- the reader stays open
class _FakeReader:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:  # what _sync_study calls when a sitting ends
        self.closed = True


def test_the_reader_survives_a_poll_that_could_not_read_the_plan(qapp):
    """`study_known` False is "we could not read", not "the sitting ended".

    The whole study section of the status poll sits in one try: when anything
    in it raised - and the tick that closes his games is exactly the tick that
    writes the most - `study_active` came back empty, and the reader was closed
    as if the sitting had ended.
    """
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service)
        reader = _FakeReader()
        window._study_window = reader

        window._sync_study(Snapshot(study_active=None, study_known=False))
        assert reader.closed is False
        assert window._study_window is reader
    finally:
        service.stop(backup=False)


def test_the_reader_closes_when_the_sitting_really_ended(qapp):
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service)
        reader = _FakeReader()
        window._study_window = reader

        window._sync_study(Snapshot(study_active=None, study_known=True))
        assert reader.closed is True
        assert window._study_window is None
    finally:
        service.stop(backup=False)


# ------------------------------------------------- the app itself is never closed
def test_no_rule_can_close_time_manager():
    assert {"timemanager.exe", "timemanagertray.exe"} <= PROTECTED_EXES

    snapshot = SystemSnapshot(processes=(
        ProcessInfo(pid=500, exe="TimeManagerTray.exe", name="TimeManagerTray.exe"),
        ProcessInfo(pid=501, exe="discord.exe", name="discord.exe"),
    ))
    # No `always_allowed`: the image names alone must keep it open, so a caller
    # that forgets the argument cannot close the app and its reader with it.
    decision = AllowlistPolicy(self_pid=1).decide(snapshot, allowed_apps=())
    assert 500 in {process.pid for process, _why in decision.protected}
    assert 500 not in decision.pids_to_close
    assert decision.pids_to_close == (501,)


# ------------------------------------------------- the language switch reaches them
def test_the_day_and_stats_screens_follow_a_language_switch(service, qapp):
    """These two screens were the ones the switch never touched.

    The reports and the sessions retranslated; the day and stats screens kept
    their old headings until the app was restarted.
    """
    from app.i18n import set_language
    from app.ui.qt.day import DayPage
    from app.ui.qt.stats import StatsPage

    day = DayPage(service)
    stats = StatsPage(service)
    try:
        set_language("ar")
        day.retranslate()
        stats.retranslate()
        assert day.title.text() == "يومي"
        assert day.range_buttons["week"].text() == "أسبوع"
        assert day.cards[KIND_APP].heading.text() == "البرامج"
        assert stats.title_label.text() == "إحصائيات"
        assert stats.subjects_title.text() == "وقت المذاكرة لكل مادة"
    finally:
        set_language("en")


# ------------------------------------------- the app never counts as its own usage
def test_the_app_does_not_count_itself(service, qapp):
    """Time Manager's window and tray are the tool, not what he did.

    Rows already recorded before it stopped sampling itself are hidden too, so
    the statistics he is looking at do not include looking at them.
    """
    from app.core.tracking.daylog import is_own_app, summarise
    from app.ui.qt.day import DayPage
    from app.ui.qt.stats import StatsPage

    assert is_own_app("TimeManagerTray.exe")
    assert is_own_app("TimeManager.exe")
    assert not is_own_app("code.exe")

    today = date.today().isoformat()
    service.db.add_activity_row(day=today, started=f"{today}T08:00:00",
                                ended=f"{today}T09:00:00", seconds=3600,
                                kind=KIND_APP, name="TimeManagerTray.exe", title="Time Manager")
    rows = service.db.activity_for_day(today)
    assert all(not is_own_app(row["name"]) for row in rows)
    assert summarise(rows).totals.get(KIND_APP, [])[0][0] == "code.exe"

    totals = service.db.activity_totals(today, today)
    assert all(not is_own_app(row["name"]) for row in totals)

    page = DayPage(service)
    names = [name for name, _seconds in summarise(page._rows()).totals[KIND_APP]]
    assert "TimeManagerTray.exe" not in names

    stats = StatsPage(service)
    assert stats.facts["top_app"].value.text() == "code.exe"
