"""A sitting whose day is over says so, once (1.8.17).

His words: «خلي لو جلسة يومها عدّى تعدّي وتقولي بس إنها عدت». So a sitting he
never pressed, on a date that has gone, is closed as passed and he hears about
it one time: one notice naming it, or one carrying the count when several went
by while the app was closed. Never twice, on this launch or any later one.

Today's sittings are not touched: a past-due one still waits for his press, and
only a day that has ended makes a sitting passed.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.adapters import RecordingNotifier
from app.core.study.models import StudyPauseState
from app.i18n import tr

TODAY = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)


def plan(*dates, name="فلسفة عامة"):
    return json.dumps({
        "format": "instinct-study-plan/1",
        "sessions": [
            {
                "name": f"{name} · صفحة 1",
                "subject": name,
                "pdf_path": f"{name}.pdf",
                "start_time": "13:00",
                "duration_seconds": 3000,
                "recurrence": "ONCE",
                "one_time_date": date,
                "allowed_apps": [],
                "allowed_domains": [],
                "counted_apps": [],
                "counted_domains": [],
            }
            for date in dates
        ],
    }, ensure_ascii=False)


@pytest.fixture()
def service(tmp_path):
    from app.service import AgentService

    notifier = RecordingNotifier()
    svc = AgentService(
        tmp_path / "t.db", clock=FakeClock(TODAY), notifier=notifier,
        concurrency_guard=False, bind_ipc=False,
    )
    svc.start()
    yield svc
    svc.stop(backup=False)


def yesterday() -> str:
    return (TODAY.date() - timedelta(days=1)).isoformat()


def test_a_sitting_whose_day_ended_is_announced_once(service):
    assert service.import_study_plan(plan(yesterday())).ok
    keys = service.announce_passed_sittings()
    assert len(keys) == 1
    messages = service._notifier.drain()
    assert len(messages) == 1
    title, body, urgent = messages[0]
    assert title == tr("study.passed_title")
    assert "فلسفة عامة" in body
    assert urgent is False
    # Same day again: nothing. Nothing is repeated on a later launch either.
    assert service.announce_passed_sittings() == []
    assert service._notifier.drain() == []


def test_the_marker_survives_a_new_day(service, tmp_path):
    assert service.import_study_plan(plan(yesterday())).ok
    assert service.announce_passed_sittings()
    service._notifier.drain()
    # The next launch is another day: the same sitting must not come back.
    service._passed_checked_on = ""
    assert service.announce_passed_sittings() == []
    assert service._notifier.drain() == []


def test_several_passed_sittings_are_one_message_with_a_count(service):
    two_days_ago = (TODAY.date() - timedelta(days=2)).isoformat()
    three_days_ago = (TODAY.date() - timedelta(days=3)).isoformat()
    assert service.import_study_plan(
        plan(yesterday(), two_days_ago, three_days_ago, name="فقه")
    ).ok
    keys = service.announce_passed_sittings()
    assert len(keys) == 3
    messages = service._notifier.drain()
    assert len(messages) == 1
    assert messages[0][1] == tr("study.passed_body_many", count=3)


def test_todays_sitting_is_left_waiting(service):
    assert service.import_study_plan(plan(TODAY.date().isoformat())).ok
    assert service.announce_passed_sittings() == []
    assert service._notifier.drain() == []


def test_a_sitting_he_skipped_is_not_announced(service):
    assert service.import_study_plan(plan(yesterday())).ok
    sitting = service.study_sessions()[0]
    from app.core.study.runner import session_key

    service.db.set_study_state(
        session_key(sitting), StudyPauseState(skipped_at=TODAY - timedelta(days=1))
    )
    assert service.announce_passed_sittings() == []
    assert service._notifier.drain() == []


def test_a_sitting_that_ran_is_not_announced(service):
    assert service.import_study_plan(plan(yesterday())).ok
    sitting = service.study_sessions()[0]
    from app.core.study.runner import session_key

    service.db.set_study_activity(session_key(sitting), {"focus_seconds": 600})
    assert service.announce_passed_sittings() == []
    assert service._notifier.drain() == []


def test_the_day_view_calls_the_group_passed(service, qapp):
    """He called it «عدّت», so the group header says that and not «لم تبدأ»."""
    from PySide6.QtWidgets import QWidget

    from app.ui.qt import sessions as sessions_page

    host = QWidget()          # kept alive: a temporary parent takes the page with it
    page = sessions_page.SessionsPage(host)
    labels = [panel.title_label.text() for panel in page.panels.values()]
    from app.i18n import AR, EN

    # The word he used, in his language, and the English that goes with it.
    assert AR["study.group_missed"] == "عدّت"
    assert EN["study.group_missed"] == "Passed"
    # And the panel in front of him carries the same text.
    assert tr("study.group_missed").upper() in labels
