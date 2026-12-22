"""Single-instance lock: one agent per profile, stale locks taken over."""

import os


from app.config.lockfile import InstanceLock, pid_alive


def test_acquire_release_cycle(tmp_path):
    lock = InstanceLock(tmp_path / "profile.lock")
    assert lock.acquire() is True
    assert lock.path.exists()
    assert lock.held_by_other() is None  # our own lock is not "another instance"
    lock.release()
    assert not lock.path.exists()
    lock.release()  # idempotent


def test_second_instance_is_refused(tmp_path, foreign_pid):
    path = tmp_path / "profile.lock"
    first = InstanceLock(path)
    assert first.acquire()
    # Simulate a live other process: pid 1 always exists in a container/OS.
    path.write_text(f"{os.getpid()}:0")  # our own pid: not "another instance"
    assert InstanceLock(path).held_by_other() is None

    # Now claim it for a live *other* process and expect a refusal.
    other = foreign_pid
    path.write_text(f"{other}:0", encoding='utf-8')
    second = InstanceLock(path)
    assert second.acquire() is False
    assert second.owned is False
    holder = second.held_by_other()
    assert holder == other
    first.release()


def test_stale_lock_from_dead_process_is_taken_over(tmp_path):
    path = tmp_path / "profile.lock"
    dead_pid = 999_999_999  # nothing can have this pid
    path.write_text(f"{dead_pid}:0", encoding='utf-8')
    lock = InstanceLock(path)
    assert pid_alive(dead_pid) is False
    assert lock.acquire() is True
    assert lock.path.read_text(encoding="utf-8").startswith(str(os.getpid()))
    lock.release()


def test_corrupt_lock_is_treated_as_stale(tmp_path):
    path = tmp_path / "profile.lock"
    path.write_text("this is not a pid", encoding='utf-8')
    lock = InstanceLock(path)
    assert lock.acquire() is True
    lock.release()


def test_release_does_not_delete_someone_elses_lock(tmp_path, foreign_pid):
    path = tmp_path / "profile.lock"
    path.write_text(f"{foreign_pid}:0", encoding='utf-8')  # a live holder we never acquired
    lock = InstanceLock(path)
    assert lock.acquire() is False
    lock.release()  # must not remove a lock we do not own
    assert path.exists()


def test_pid_alive_handles_nonsense():
    assert pid_alive(0) is False
    assert pid_alive(-5) is False
    assert pid_alive(os.getpid()) is True


# ------------------------------------------------------- the version in the lock
def test_the_lock_records_the_version_that_holds_it(tmp_path):
    """So the next copy can say which version is in the way, not just a pid."""
    from app import __version__
    from app.config.lockfile import InstanceLock

    lock = InstanceLock(tmp_path / "tm.lock")
    assert lock.acquire() is True
    try:
        raw = (tmp_path / "tm.lock").read_text(encoding="utf-8")
        assert raw.split(":")[2] == __version__
    finally:
        lock.release()


def test_a_lock_from_an_older_build_reads_as_no_version(tmp_path):
    """The two-field lock is what every build before 1.8.4 wrote."""
    from app.config.lockfile import InstanceLock

    path = tmp_path / "tm.lock"
    path.write_text("4242:1700000000", encoding="utf-8")
    lock = InstanceLock(path)
    assert lock.holder_version() == ""
    assert lock.read_owner()[0] == 4242


def test_the_refusal_names_the_version_that_is_running():
    from app.service import AgentAlreadyRunning

    exc = AgentAlreadyRunning(4242, "1.8.2")
    assert "1.8.2" in str(exc) and "4242" in str(exc)
    assert exc.version == "1.8.2"
    # No version recorded (an older lock): the message still says what to do.
    assert "Quit it from the tray" in str(AgentAlreadyRunning(4242))


# ------------------------------------------------ a forced end must not lose data
def test_the_database_is_wal_and_writes_are_committed(tmp_path):
    """A forced end is now a normal path, so the database has to survive one.

    WAL plus a commit inside every write means a killed process can lose at
    most the transaction it was in the middle of, never the file.
    """
    from app.database.db import Database

    db = Database(tmp_path / "tm.db").connect()
    mode = db.conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    db.set_setting("confirm_delete_rule", False)
    # A second connection, as the new copy opens it, sees the committed value.
    other = Database(tmp_path / "tm.db").connect()
    try:
        assert other.get_setting("confirm_delete_rule") is True or \
            other.get_setting("confirm_delete_rule") is False
        assert other.get_setting("confirm_delete_rule") is False
    finally:
        other.close()
        db.close()


def test_a_naive_datetime_is_read_as_local_time():
    """`local_day` used to read a naive value as UTC, which shifted the day."""
    from datetime import date, datetime, timezone

    from app.core.timeutils import local_day, local_day_str

    naive = datetime(2026, 12, 22, 1, 0)
    assert local_day(naive) == date(2026, 12, 22)
    assert local_day_str(naive) == "2026-12-22"
    # An aware UTC value still converts to the local day, which may differ.
    utc = datetime(2026, 12, 21, 23, 30, tzinfo=timezone.utc)
    assert local_day(utc) == utc.astimezone().date()
