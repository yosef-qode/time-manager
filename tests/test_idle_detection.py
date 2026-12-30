"""The machine's idle counter, which is what "he left the desk" is built on.

`idle_seconds()` reads GetLastInputInfo. It used to build its argument from
`ctypes.wintypes.LASTINPUTINFO`, which does not exist: the AttributeError was
caught by the function's own guard, so idle time came back as None on every
Windows machine and a study sitting kept counting in front of an empty chair.
The struct and the arithmetic are tested here, on any host.
"""

import ctypes
from types import SimpleNamespace

import pytest

from app.windows import api


def test_the_argument_struct_exists_where_the_os_call_needs_it():
    """Not `ctypes.wintypes`: that module has no LASTINPUTINFO at all."""
    assert hasattr(ctypes.wintypes, "LASTINPUTINFO") is False
    assert issubclass(api._LASTINPUTINFO, ctypes.Structure)
    assert [name for name, _ in api._LASTINPUTINFO._fields_] == ["cbSize", "dwTime"]


def test_a_quiet_minute_reads_as_sixty_seconds():
    assert api._idle_seconds_from(70_000, 10_000) == 60.0


def test_the_counter_wrap_does_not_become_two_months_of_idle():
    """Both stamps are 32-bit and wrap every 49.7 days."""
    wrapped = api._idle_seconds_from(5_000, api._TICK_MASK - 4_999)
    assert wrapped == 10.0


def test_idle_seconds_asks_the_os_and_reports_what_it_says(monkeypatch):
    """The whole function, with the two DLL calls faked."""
    seen = {}

    def get_last_input_info(pointer):
        info = ctypes.cast(pointer, ctypes.POINTER(api._LASTINPUTINFO)).contents
        seen["cbSize"] = info.cbSize
        info.dwTime = 40_000
        return 1

    monkeypatch.setattr(api, "IS_WINDOWS", True)
    monkeypatch.setattr(api, "_u32",
                        lambda: SimpleNamespace(GetLastInputInfo=get_last_input_info))
    monkeypatch.setattr(api, "_k32",
                        lambda: SimpleNamespace(GetTickCount64=lambda: 100_000))
    assert api.idle_seconds() == 60.0
    assert seen["cbSize"] == ctypes.sizeof(api._LASTINPUTINFO)


def test_a_failing_os_call_is_unknown_rather_than_zero(monkeypatch):
    """None means "no idea"; 0 would mean "he is typing right now"."""
    monkeypatch.setattr(api, "IS_WINDOWS", True)
    monkeypatch.setattr(api, "_u32",
                        lambda: SimpleNamespace(GetLastInputInfo=lambda pointer: 0))
    monkeypatch.setattr(api, "_k32",
                        lambda: SimpleNamespace(GetTickCount64=lambda: 1))
    assert api.idle_seconds() is None


@pytest.mark.skipif(api.IS_WINDOWS, reason="off-Windows hosts have no idle counter")
def test_a_host_without_windows_says_unknown():
    assert api.idle_seconds() is None
