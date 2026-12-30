"""Real Windows calls, on the real runner, with nothing faked.

Faking the two DLL calls is what let the idle-time bug through: the fakes
returned what the code expected, so the code was never asked to talk to Windows.
These tests only run on Windows, and they call the same functions the app calls.
"""

import ctypes
import socket

import pytest

from app.windows import api

pytestmark = pytest.mark.skipif(not api.IS_WINDOWS, reason="real Windows only")


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_ulong)]


def _raw_idle_available() -> bool:
    """Ask Windows directly, so a broken wrapper can be told from a quiet runner."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        info = _LastInputInfo()
        info.cbSize = ctypes.sizeof(info)
        return bool(user32.GetLastInputInfo(ctypes.byref(info)))
    except Exception:  # noqa: BLE001 - a runner with no interactive session
        return False


def test_the_idle_counter_answers_on_a_real_windows_machine():
    if not _raw_idle_available():
        pytest.skip("this runner has no input queue to read")
    value = api.idle_seconds()
    # None here means our code could not read what Windows just answered.
    assert value is not None, "idle_seconds() returned its unknown value"
    assert value >= 0


def test_the_foreground_window_answers_or_says_there_is_none():
    pid = api.foreground_pid()
    assert pid is None or pid > 0


def test_the_configured_port_can_be_bound():
    from app.core import health

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert health.check_browser_link(port).ok is True


def test_the_health_checks_pass_on_a_real_machine():
    """The whole set, as the diagnostics row runs it."""
    from app.core import health

    checks = health.run(port=0)
    idle = next(c for c in checks if c.key == "idle")
    assert idle.ok is True, idle.detail
