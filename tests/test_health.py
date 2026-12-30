"""The platform checks, and the rule that "unknown" is a failure.

The idle-time bug survived because a platform call that could not answer was
indistinguishable from one that answered "nothing". These tests hold that line:
a call returning its unknown value fails its check, and a check that raises is
reported rather than dropped.
"""

from types import SimpleNamespace

import pytest

from app.core import health


def _check(checks, key):
    return next(c for c in checks if c.key == key)


def test_run_reports_every_check_even_where_it_cannot_answer():
    from app.windows import api

    checks = health.run(port=0)
    assert [c.key for c in checks] == ["idle", "foreground", "extension",
                                       "browser", "database"]
    if api.IS_WINDOWS:
        # On a real Windows machine the two desktop checks must answer, not
        # shrug: "not applicable" there would be the 1.8.29 bug all over again.
        for key in ("idle", "foreground"):
            assert _check(checks, key).unsupported is False, key
    else:
        # Off Windows they say "not applicable", not "passed".
        for key in ("idle", "foreground"):
            check = _check(checks, key)
            assert check.unsupported is True
            assert check.ok is False


def test_unknown_idle_is_a_failed_check_not_a_quiet_pass(monkeypatch):
    """The exact regression: None used to be accepted as an answer."""
    from app.windows import api

    monkeypatch.setattr(api, "IS_WINDOWS", True)
    monkeypatch.setattr(api, "idle_seconds", lambda: None)
    check = health.check_idle()
    assert check.ok is False
    assert check.unsupported is False
    assert "None" in check.detail


def test_a_real_idle_number_passes(monkeypatch):
    from app.windows import api

    monkeypatch.setattr(api, "IS_WINDOWS", True)
    monkeypatch.setattr(api, "idle_seconds", lambda: 12.5)
    check = health.check_idle()
    assert check.ok is True and "12.5" in check.detail


def test_unknown_foreground_is_a_failed_check(monkeypatch):
    from app.windows import api

    monkeypatch.setattr(api, "IS_WINDOWS", True)
    monkeypatch.setattr(api, "foreground_pid", lambda: None)
    assert health.check_foreground().ok is False


def test_a_check_that_raises_is_reported_not_swallowed(monkeypatch):
    def boom():
        raise AttributeError("LASTINPUTINFO")

    monkeypatch.setattr(health, "check_idle", boom)
    checks = health.run(port=0)
    idle = _check(checks, "idle")
    assert idle.ok is False
    assert "AttributeError" in idle.detail


def test_the_port_check_binds_for_real():
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    # Free right now, so the check must say so.
    assert health.check_browser_link(port).ok is True
    # And a port held by someone else must fail rather than assume.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("127.0.0.1", port))
        held.listen(1)
        assert health.check_browser_link(port).ok is False


def test_only_supported_study_failures_are_critical():
    checks = [
        health.Check("idle", health.STUDY, ok=False),
        health.Check("foreground", health.STUDY, ok=False, unsupported=True),
        health.Check("browser", health.BROWSER, ok=False),
        health.Check("database", health.APP, ok=False),
        health.Check("extension", health.BROWSER, ok=True),
    ]
    critical = health.critical_failures(checks)
    assert [c.key for c in critical] == ["idle"]


def test_the_database_check_writes_and_reads_back(tmp_path):
    from app.database.db import Database

    db = Database(tmp_path / "h.db").connect()
    try:
        assert health.check_database(db).ok is True
    finally:
        db.close()
    assert health.check_database(None).ok is False
