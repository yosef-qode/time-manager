"""Taking the profile from an older copy that is still running.

After an update the new build can find the old one still alive: he closed the
dashboard to the tray, the tray never exited, and that copy holds the lock and
port 17846. The new build used to bow out quietly and the old one kept the
browser extension, which is what "the extension talks to an older version"
looks like from his side. Here the newer copy ends the older one instead.

Two rules make that safe:

* A running sitting is never killed. The sitting state is in the same sqlite
  file the other copy uses, so it can be read from a second connection without
  any new protocol message and without touching the old build.
* If the state cannot be read, it counts as a sitting. An update that waits is
  better than an update that ends the work he is doing.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from app.config.lockfile import InstanceLock, pid_alive

log = logging.getLogger(__name__)

__all__ = [
    "FREE",
    "REFUSED",
    "SITTING",
    "TOOK_OVER",
    "port_in_use",
    "sitting_running",
    "take_over",
]

FREE = "free"
TOOK_OVER = "took_over"
SITTING = "sitting"
REFUSED = "refused"


def _connect_read_only(db_path: Path | str) -> sqlite3.Connection:
    path = Path(db_path).as_posix()
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)


def _aware(moment: datetime | None) -> datetime:
    """`moment` as an aware local datetime: the comparison needs both sides."""
    if moment is None:
        return datetime.now().astimezone()
    if moment.tzinfo is None:
        return moment.astimezone()
    return moment


def sitting_running(db_path: Path | str, *, now=None) -> bool:
    """Is a sitting running (or paused) in the copy that holds this profile?

    Read-only, on the same database the other copy is using. Any doubt counts
    as yes: this answer decides whether a process is ended.
    """
    try:
        from app.core.study.models import StudySession
        from app.core.study.runner import active_session

        now = _aware(now)
        conn = _connect_read_only(db_path)
    except Exception:  # noqa: BLE001 - unknown is not "safe to kill"
        return True
    try:
        today = now.date().isoformat()
        rows = conn.execute(
            """SELECT date,start_time,duration_seconds,subject,name,pdf_path,
                      enabled,id,schedule_id
               FROM study_sessions WHERE date=?""", (today,)
        ).fetchall()
        states = conn.execute(
            "SELECT session_key,paused_since,break_ends_at,started_at FROM study_pauses"
        ).fetchall()
    except Exception:  # noqa: BLE001 - an older schema still answers "yes"
        return True
    finally:
        conn.close()

    sessions = []
    for row in rows:
        if not row[6]:
            continue
        try:
            sessions.append(StudySession(
                date=str(row[0]), start_time=str(row[1]),
                duration_seconds=int(row[2]), subject=str(row[3]),
                name=str(row[4]), pdf_path=str(row[5] or ""),
                enabled=True, id=row[7], schedule_id=row[8],
            ))
        except Exception:  # noqa: BLE001 - a broken row is still a reason to wait
            return True
    if not sessions:
        return False
    # No blanket except here: a row that cannot be built already counted as a
    # sitting above, and a programming error must surface as one instead of
    # quietly answering "a sitting is running" for every profile.
    if active_session(sessions, now) is not None:
        return True
    # `active_session` only knows a sitting has begun once the running copy has
    # written its state row, which it does a moment after the clock time. The
    # clock window is the second, independent answer: between its start and its
    # end a sitting counts as running even if nothing has been written yet.
    for session in sessions:
        try:
            started = datetime.fromisoformat(
                f"{session.date}T{session.start_time}").astimezone()
        except ValueError:
            return True
        if started <= now < started + timedelta(seconds=session.duration_seconds):
            return True
    # A paused sitting has no active clock but is still his work in progress.
    return any(row[1] for row in states)


def port_in_use(port: int, host: str = "127.0.0.1", *, timeout: float = 0.3) -> bool:
    """Is something already listening there?"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _request_close(pid: int) -> None:
    """Ask the process to close the way a window close would."""
    try:
        if os.name == "nt":
            from app.windows.spawn import no_window_kwargs

            subprocess.run(["taskkill", "/PID", str(pid)],
                           check=False, capture_output=True, timeout=10,
                           **no_window_kwargs())
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:  # noqa: BLE001 - the force step below is the answer
        log.debug("Could not ask pid %s to close.", pid, exc_info=True)


def _force_close(pid: int) -> None:
    try:
        if os.name == "nt":
            from app.windows.spawn import no_window_kwargs

            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           check=False, capture_output=True, timeout=10,
                           **no_window_kwargs())
        else:
            os.kill(pid, signal.SIGKILL)
    except Exception:  # noqa: BLE001
        log.warning("Could not end pid %s.", pid, exc_info=True)


def _wait_gone(pid: int, seconds: float, port: int | None) -> bool:
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if not pid_alive(pid) and (port is None or not port_in_use(port)):
            return True
        time.sleep(0.2)
    return not pid_alive(pid) and (port is None or not port_in_use(port))


def take_over(
    db_path: Path | str,
    *,
    port: int | None = None,
    wait_seconds: float = 8.0,
    lock: InstanceLock | None = None,
    now=None,
) -> tuple[str, int | None]:
    """Take the profile from an older live copy. Returns (result, pid).

    free      nobody else holds it
    sitting   an older copy is running a sitting: leave it, and say so
    took_over the older copy is gone and the profile is ours
    refused   it would not go even when forced
    """
    lock = lock or InstanceLock(Path(db_path).with_suffix(".lock"))
    pid = lock.held_by_other()
    if pid is None:
        return FREE, None
    if sitting_running(db_path, now=now):
        return SITTING, pid
    _request_close(pid)
    if _wait_gone(pid, wait_seconds, port):
        return TOOK_OVER, pid
    _force_close(pid)
    if _wait_gone(pid, wait_seconds, port):
        return TOOK_OVER, pid
    return REFUSED, pid
