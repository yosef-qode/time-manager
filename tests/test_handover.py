"""Taking the profile from an older copy, without ending his sitting.

The complaint: after an update the browser extension still talked to an older
app version. An older copy was alive in the tray holding the lock and port
17846, the new build hit AgentAlreadyRunning and bowed out, and the old one kept
the extension. These tests cover the three answers that fixes it.
"""

import os
import socket
import sqlite3

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _db_with_sitting(tmp_path, *, date, start_time, minutes, started=False):
    """A profile with one sitting, and whether he has pressed Start on it.

    A sitting begins at his press now, so its clock time alone says nothing
    about whether it is running: `started=True` writes the press the way the
    running copy does.
    """
    from app.core.study.models import StudyPauseState
    from app.core.study.runner import session_key
    from app.database.db import Database

    path = tmp_path / "tm.db"
    db = Database(path).connect()
    sitting = _session(date=date, start_time=start_time, minutes=minutes)
    db.add_study_session(sitting)
    if started:
        db.set_study_state(session_key(sitting), StudyPauseState(
            started_at=f"{date}T{start_time}:00"))
    db.close()
    return path


def _session(*, date, start_time, minutes):
    from app.core.study.models import StudySession

    return StudySession(date=date, start_time=start_time,
                        duration_seconds=minutes * 60, subject="Math",
                        name="Algebra", pdf_path="algebra.pdf")


# ------------------------------------------------------- is a sitting running
def test_a_sitting_he_started_is_running(tmp_path):
    from datetime import datetime

    from app.core.handover import sitting_running

    now = datetime.now()
    path = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                            start_time=now.strftime("%H:%M"), minutes=90,
                            started=True)
    assert sitting_running(path, now=now) is True


def test_a_sitting_waiting_for_his_press_is_not_running(tmp_path):
    """Its clock time has come and nobody pressed: nothing is open to lose."""
    from datetime import datetime

    from app.core.handover import sitting_running

    now = datetime.now()
    path = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                            start_time=now.strftime("%H:%M"), minutes=90)
    assert sitting_running(path, now=now) is False


def test_a_finished_sitting_is_not_running(tmp_path):
    from datetime import datetime, timedelta

    from app.core.handover import sitting_running

    now = datetime.now()
    path = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                            start_time=(now - timedelta(hours=4)).strftime("%H:%M"),
                            minutes=30)
    assert sitting_running(path, now=now) is False


def test_a_database_it_cannot_read_counts_as_running(tmp_path):
    """Unknown is not 'safe to kill': an update can wait, a sitting cannot."""
    from app.core.handover import sitting_running

    assert sitting_running(tmp_path / "missing.db") is True
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database")
    assert sitting_running(broken) is True


def test_an_empty_profile_has_no_sitting(tmp_path):
    from app.core.handover import sitting_running
    from app.database.db import Database

    path = tmp_path / "tm.db"
    Database(path).connect().close()
    assert sitting_running(path) is False


# ------------------------------------------------------------------- the port
def test_the_port_is_seen_as_taken():
    from app.core.handover import port_in_use

    server = socket.socket()
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        assert port_in_use(port) is True
    finally:
        server.close()
    assert port_in_use(port) is False


# ------------------------------------------------------------------ take over
def _free_profile(tmp_path):
    from app.database.db import Database

    path = tmp_path / "tm.db"
    Database(path).connect().close()
    return path


def _lock_held_by(tmp_path, pid):
    path = tmp_path / "tm.lock"
    path.write_text(f"{pid}:0", encoding="utf-8")
    return path


def test_a_running_sitting_is_left_alone(tmp_path, foreign_pid, monkeypatch):
    from datetime import datetime

    from app.core import handover

    now = datetime.now()
    db = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                          start_time=now.strftime("%H:%M"), minutes=90,
                          started=True)
    _lock_held_by(tmp_path, foreign_pid)
    asked = []
    monkeypatch.setattr(handover, "_request_close", lambda pid: asked.append(pid))
    monkeypatch.setattr(handover, "_force_close", lambda pid: asked.append(pid))
    outcome, pid = handover.take_over(db, now=now)
    assert outcome == handover.SITTING and pid == foreign_pid
    assert asked == [], "a running sitting must never be ended"


def test_no_sitting_takes_the_profile_over(tmp_path, foreign_pid, monkeypatch):
    from app.core import handover

    db = _free_profile(tmp_path)
    _lock_held_by(tmp_path, foreign_pid)
    asked = []
    monkeypatch.setattr(handover, "_request_close", lambda pid: asked.append(("ask", pid)))
    monkeypatch.setattr(handover, "_force_close", lambda pid: asked.append(("force", pid)))
    monkeypatch.setattr(handover, "_wait_gone", lambda pid, seconds, port: True)
    outcome, pid = handover.take_over(db)
    assert outcome == handover.TOOK_OVER and pid == foreign_pid
    assert asked == [("ask", foreign_pid)]


def test_a_copy_that_will_not_go_is_escalated_then_refused(tmp_path, foreign_pid, monkeypatch):
    from app.core import handover

    db = _free_profile(tmp_path)
    _lock_held_by(tmp_path, foreign_pid)
    asked = []
    monkeypatch.setattr(handover, "_request_close", lambda pid: asked.append(("ask", pid)))
    monkeypatch.setattr(handover, "_force_close", lambda pid: asked.append(("force", pid)))
    monkeypatch.setattr(handover, "_wait_gone", lambda pid, seconds, port: False)
    outcome, pid = handover.take_over(db)
    assert outcome == handover.REFUSED
    assert asked == [("ask", foreign_pid), ("force", foreign_pid)]


def test_nothing_running_is_just_free(tmp_path):
    from app.core import handover

    db = _free_profile(tmp_path)
    outcome, pid = handover.take_over(db)
    assert (outcome, pid) == (handover.FREE, None)


def test_the_wait_is_bounded(foreign_pid):
    """A copy that never exits costs the wait, not forever."""
    import time

    from app.core import handover

    start = time.monotonic()
    assert handover._wait_gone(foreign_pid, 0.3, None) is False
    assert time.monotonic() - start < 3.0


# ---------------------------------------------------- aware against aware
def test_a_naive_now_is_read_as_local_time(tmp_path):
    """The CI failure: a naive `now` compared against aware start times.

    It passed at UTC+2 and raised TypeError on the UTC runners, where the
    blanket except turned every profile into "a sitting is running".
    """
    from datetime import datetime

    from app.core.handover import sitting_running

    now = datetime.now()                      # deliberately naive
    path = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                            start_time=now.strftime("%H:%M"), minutes=90,
                            started=True)
    assert sitting_running(path, now=now) is True


def test_a_naive_now_with_no_sitting_is_false(tmp_path):
    from datetime import datetime, timedelta

    from app.core.handover import sitting_running

    now = datetime.now()
    path = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                            start_time=(now - timedelta(hours=5)).strftime("%H:%M"),
                            minutes=30)
    assert sitting_running(path, now=now) is False


def test_a_programming_error_is_not_mistaken_for_a_sitting(tmp_path, monkeypatch):
    """Failing safe is right for unreadable data, wrong for a bug."""
    from datetime import datetime

    import app.core.study.runner as runner

    from app.core import handover

    now = datetime.now()
    path = _db_with_sitting(tmp_path, date=now.date().isoformat(),
                            start_time=now.strftime("%H:%M"), minutes=90)

    def boom(*_a, **_k):
        raise RuntimeError("a bug, not a bad row")

    monkeypatch.setattr(runner, "active_session", boom)
    with pytest.raises(RuntimeError):
        handover.sitting_running(path, now=now)
