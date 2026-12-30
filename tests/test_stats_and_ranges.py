"""The week and year views, and the stats screen, over a real database.

The arithmetic is tested on its own in test_history.py; these tests are about
the screens: that they build, that a range switch reads the right rows, and
that nothing on them invents a number when there is nothing recorded.
"""

import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.database.db import Database  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def service(tmp_path, qapp):
    from types import SimpleNamespace

    db = Database(tmp_path / "stats.db").connect()
    today = date.today()
    for offset, seconds in ((0, 3600), (1, 1800), (10, 900)):
        day = (today - timedelta(days=offset)).isoformat()
        db.add_activity_row(day=day, started=f"{day}T09:00:00", ended=f"{day}T10:00:00",
                            seconds=seconds, kind="app", name="code.exe", title="main.py")
    db.record_session_day("k1", day=today.isoformat(), subject="منطق", seconds=1500)
    yield SimpleNamespace(db=db)
    db.close()


def test_the_day_page_switches_between_a_day_a_week_and_a_year(service, qapp):
    from app.ui.qt.day import DayPage

    page = DayPage(service)
    assert page.day_box.isVisibleTo(page)
    assert not page.week_box.isVisibleTo(page)

    page.set_range("week")
    assert page.week_box.isVisibleTo(page) and not page.day_box.isVisibleTo(page)
    # Seven columns, and the week's totals under them.
    assert len(page.week_columns) == 7
    assert page.week_note.text()

    page.set_range("year")
    assert page.year_box.isVisibleTo(page)
    assert len(page.month_rows) == 12
    assert page.year_note.text()


def test_a_week_with_nothing_recorded_says_so(service, qapp):
    from app.ui.qt.day import DayPage

    page = DayPage(service)
    page.set_range("week")
    page._day = date(2020, 1, 1)
    page.refresh()
    assert page.week_note.text()          # the empty wording, not a blank
    assert all(column.total.text() == "" for column in page.week_columns)


def test_the_stats_page_shows_what_was_recorded(service, qapp):
    from app.ui.qt.stats import StatsPage

    page = StatsPage(service)
    assert page.facts["top_app"].value.text() == "code.exe"
    assert page.facts["days_recorded"].value.text() == "3"
    assert page.facts["streak_current"].value.text()      # one sitting today
    assert page.subjects_box.count() == 1                 # منطق
    assert not page.empty.isVisibleTo(page)


def test_the_stats_page_with_nothing_recorded_shows_no_numbers(qapp):
    from types import SimpleNamespace

    from app.ui.qt.stats import StatsPage

    class _Empty:
        def activity_year_bounds(self):
            return None, None

        def activity_totals(self, first, last):
            return []

        def study_days(self):
            return {}

    page = StatsPage(SimpleNamespace(db=_Empty()))
    # With nothing recorded the screen is one panel that says so, not a grid of
    # nine dashes that reads as nine broken numbers.
    assert page.facts_widget.isVisibleTo(page) is False
    assert page.empty_panel.isVisibleTo(page) is True
    assert page.empty.isVisibleTo(page) is False
