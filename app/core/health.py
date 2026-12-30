"""The machine checks the app depends on, run for real and reported honestly.

1.8.29 shipped an idle-time reader that could never work: it built its argument
from `ctypes.wintypes.LASTINPUTINFO`, which does not exist, and the AttributeError
was swallowed by the function's own guard. Every platform call in `app.windows`
returns a safe default instead of raising - which is right for the monitor loop
and wrong for the person using it, because "unknown" and "nothing happened" look
identical from the outside.

So: every check here calls the real function and says what came back. Nothing is
faked, and a check that cannot answer says so instead of passing. `run()` is what
the diagnostics row in Settings calls, and `critical_failures()` is what the
window watches to warn that a study session is running without the signals it
needs.
"""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass

log = logging.getLogger(__name__)

#: What a failing check costs. "study" checks are the ones a sitting depends on:
#: without them the clock counts in front of an empty chair, or the allow-list
#: cannot see which app is in front.
STUDY = "study"
BROWSER = "browser"
APP = "app"


@dataclass(frozen=True)
class Check:
    """One check: what was tested, whether it answered, and the raw detail."""

    key: str                 # i18n suffix: health.idle, health.foreground, ...
    area: str                # STUDY, BROWSER or APP
    ok: bool
    detail: str = ""         # the technical answer, for the tooltip and the log
    unsupported: bool = False  # not a failure: this host cannot answer at all


def check_idle() -> Check:
    """The machine's idle counter, which "he left the desk" is built on."""
    from app.windows import api

    if not api.IS_WINDOWS:
        return Check("idle", STUDY, ok=False, unsupported=True,
                     detail="no idle counter off Windows")
    value = api.idle_seconds()
    if value is None:
        return Check("idle", STUDY, ok=False,
                     detail="idle_seconds() returned None (unknown)")
    return Check("idle", STUDY, ok=True, detail=f"{value:.1f}s")


def check_foreground() -> Check:
    """Which window is in front: the allow-list and the reader both read it."""
    from app.windows import api

    if not api.IS_WINDOWS:
        return Check("foreground", STUDY, ok=False, unsupported=True,
                     detail="no foreground window off Windows")
    pid = api.foreground_pid()
    if pid is None:
        return Check("foreground", STUDY, ok=False,
                     detail="foreground_pid() returned None (unknown)")
    return Check("foreground", STUDY, ok=True, detail=f"pid {pid}")


def check_browser_link(port: int) -> Check:
    """The loopback port the extension connects to, bound for real."""
    from app.ipc.server import websockets_available

    available, detail = websockets_available()
    if not available:
        return Check("browser", BROWSER, ok=False, detail=detail)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", int(port)))
    except OSError as exc:
        return Check("browser", BROWSER, ok=False, detail=f"port {port}: {exc}")
    return Check("browser", BROWSER, ok=True, detail=f"port {port} free")


def check_extension() -> Check:
    """The folder the browser loads: without it the rules cannot be enforced."""
    from app.resources import stable_extension_dir

    folder = stable_extension_dir()
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        return Check("extension", BROWSER, ok=False, detail=f"missing: {manifest}")
    return Check("extension", BROWSER, ok=True, detail=str(folder))


def check_database(db) -> Check:
    """The profile can be written: a read-only profile loses every session."""
    if db is None:
        return Check("database", APP, ok=False, detail="no database")
    try:
        db.set_setting("health_check_stamp", "ok")
        stored = db.get_setting("health_check_stamp", "")
    except Exception as exc:  # noqa: BLE001 - the answer is the point
        return Check("database", APP, ok=False, detail=f"{type(exc).__name__}: {exc}")
    if stored != "ok":
        return Check("database", APP, ok=False, detail="write did not come back")
    return Check("database", APP, ok=True, detail="read/write ok")


def run(port: int = 0, db=None) -> list[Check]:
    """Every check, in the order a person would want to read them.

    A check that raises is reported as failed rather than dropped: a diagnostic
    that hides its own crash is the bug it was written to catch.
    """
    checks: list[Check] = []
    # Keyed by name, not by the function's own __name__: a check that is
    # patched in a test must still report itself under the key the UI knows.
    for key, factory in (("idle", check_idle),
                         ("foreground", check_foreground),
                         ("extension", check_extension)):
        try:
            checks.append(factory())
        except Exception as exc:  # noqa: BLE001
            log.warning("Health check %s raised.", key, exc_info=True)
            checks.append(Check(key, STUDY if key != "extension" else BROWSER,
                                ok=False, detail=f"{type(exc).__name__}: {exc}"))
    try:
        checks.append(check_browser_link(port))
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("browser", BROWSER, ok=False,
                            detail=f"{type(exc).__name__}: {exc}"))
    try:
        checks.append(check_database(db))
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("database", APP, ok=False,
                            detail=f"{type(exc).__name__}: {exc}"))
    return checks


def critical_failures(checks: list[Check]) -> list[Check]:
    """The failed checks a running sitting cannot do without."""
    return [c for c in checks if not c.ok and not c.unsupported and c.area == STUDY]


__all__ = ["Check", "STUDY", "BROWSER", "APP", "run", "critical_failures",
           "check_idle", "check_foreground", "check_browser_link",
           "check_extension", "check_database"]
