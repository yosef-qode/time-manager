"""Optional catch-up: yesterday's sittings are his to do, if he says so (1.8.21).

Off by default: a day that ends puts its sittings behind him, exactly as
before. On, a sitting from yesterday he never started is still reachable today
- it waits for his press and keeps its full length - and it stops being
announced as "passed" while it can still be caught up.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.core.clock import FakeClock
from app.core.enforcement.adapters import RecordingNotifier
from app.core.study.models import StudyPauseState
from app.core.study.runner import active_session, session_key
from app.service import Snapshot
from app.ui import viewmodel

NOW = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)


def day(offset: int) -> str:
    return (NOW.date() + timedelta(days=offset)).isoformat()


def sitting(**overrides):
    """A real StudySession: the machine takes models, the view takes dicts."""
    from app.core.study.models import StudySession

    values = dict(
        id=1, date=day(-1), start_time="13:00", duration_seconds=3000,
        subject="فلسفة عامة", name="فلسفة عامة · صفحة 1", pdf_path="فلسفة.pdf",
        enabled=True,
    )
    values.update(overrides)
    return StudySession(**values)


def item(**overrides):
    """The same sitting as the snapshot carries it: a plain dict."""
    return sitting(**overrides).to_dict()


# ------------------------------------------------------------------- the machine
def test_off_by_default_a_yesterday_sitting_is_not_offered():
    assert active_session([sitting()], NOW, {}, catch_up=False) is None


def test_on_a_yesterday_sitting_waits_for_his_press():
    active = active_session([sitting()], NOW, {}, catch_up=True)
    assert active is not None
    assert active.ready is True
    assert active.session.date == day(-1)


def test_todays_sitting_comes_before_yesterdays():
    active = active_session(
        [sitting(id=1), sitting(id=2, date=day(0), subject="فقه", name="فقه · صفحة 1")],
        NOW, {}, catch_up=True,
    )
    assert active.session.date == day(0)


def test_a_skipped_yesterday_sitting_is_not_offered():
    sessions = [sitting()]
    states = {session_key(sessions[0]): StudyPauseState(skipped_at=NOW - timedelta(days=1))}
    assert active_session(sessions, NOW, states, catch_up=True) is None


def test_a_sitting_older_than_yesterday_is_out_of_reach():
    assert active_session([sitting(date=day(-2))], NOW, {}, catch_up=True) is None


# ------------------------------------------------------------------- the day view
def test_the_day_view_gives_it_a_group_of_its_own():
    snapshot = Snapshot(study_sessions=[item()], study_count=1, study_catch_up=True)
    view = viewmodel.sessions_view(snapshot, NOW)
    assert [row.session_id for row in view.catch_up] == [1]
    assert view.past == ()
    assert view.catch_up[0].can_skip is True


def test_with_it_off_yesterday_stays_in_history():
    snapshot = Snapshot(study_sessions=[item()], study_count=1)
    view = viewmodel.sessions_view(snapshot, NOW)
    assert view.catch_up == ()
    assert [row.session_id for row in view.past] == [1]


# ------------------------------------------------------------- the announcement
@pytest.fixture()
def service(tmp_path):
    from app.service import AgentService

    notifier = RecordingNotifier()
    svc = AgentService(tmp_path / "t.db", clock=FakeClock(NOW), notifier=notifier,
                       concurrency_guard=False, bind_ipc=False)
    svc.start()
    yield svc
    svc.stop(backup=False)


def plan(*dates):
    return json.dumps({
        "format": "instinct-study-plan/1",
        "sessions": [{
            "name": f"فلسفة عامة · صفحة {index}",
            "subject": "فلسفة عامة", "pdf_path": "فلسفة.pdf",
            "start_time": "13:00", "duration_seconds": 3000,
            "recurrence": "ONCE", "one_time_date": date,
            "allowed_apps": [], "allowed_domains": [],
            "counted_apps": [], "counted_domains": [],
        } for index, date in enumerate(dates, start=1)],
    }, ensure_ascii=False)


def test_with_catch_up_on_yesterday_is_not_announced_as_passed(service):
    assert service.import_study_plan(plan(day(-1))).ok
    service.set_study_catch_up_yesterday(True)
    assert service.announce_passed_sittings() == []
    assert service._notifier.drain() == []


def test_a_sitting_out_of_reach_is_announced_even_with_catch_up_on(service):
    assert service.import_study_plan(plan(day(-2))).ok
    service.set_study_catch_up_yesterday(True)
    keys = service.announce_passed_sittings()
    assert len(keys) == 1
    assert len(service._notifier.drain()) == 1


def test_with_catch_up_off_yesterday_is_announced_as_before(service):
    assert service.import_study_plan(plan(day(-1))).ok
    assert service.study_catch_up_yesterday() is False
    assert len(service.announce_passed_sittings()) == 1


def test_the_setting_is_stored(service):
    assert service.study_catch_up_yesterday() is False
    service.set_study_catch_up_yesterday(True)
    assert service.study_catch_up_yesterday() is True
    assert service.snapshot().study_catch_up is True
