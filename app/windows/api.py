"""Thin, defensive win32 wrappers.

Every function here returns a safe default (None/False/0) instead of raising
when win32 is unavailable or a call fails, the monitor must keep running even
if one OS call misbehaves. Nothing in this module is imported at app start on
non-Windows hosts (callers import it lazily).

Handles are 64-bit on 64-bit Windows, so `user32`/`kernel32` prototypes are
declared explicitly (ctypes' default int restype would truncate HWNDs).

NOTE: these wrappers can only be verified on a real Windows box; docs/PHASE3.md
lists exactly what to confirm by hand.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"

_WM_CLOSE = 0x0010
_WM_GETTEXT = 0x000D
_SMTO_BLOCK = 0x0001
_SMTO_ABORTIFHUNG = 0x0002
#: How long the foreground window gets to answer with its title. Long enough
#: for a healthy app, short enough that a hung one cannot stall the tick.
_TITLE_TIMEOUT_MS = 150
_GA_ROOT = 2
_PROCESS_TERMINATE = 0x0001

_user32: Any = None
_kernel32: Any = None


class _LASTINPUTINFO(ctypes.Structure):
    """`GetLastInputInfo`'s argument.

    Defined here on purpose: `ctypes.wintypes` does not have LASTINPUTINFO, and
    reaching for one there raised AttributeError inside `idle_seconds`, which the
    guard below swallowed. The result was that idle time was reported as
    "unknown" on every Windows machine, the study machine never saw anyone leave
    the desk, and a sitting kept counting with an empty chair in front of it.
    """

    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


#: The last-input stamp and GetTickCount are 32-bit and wrap every 49.7 days.
_TICK_MASK = 0xFFFFFFFF


def _idle_seconds_from(tick: int, last_input: int) -> float:
    """Seconds between the last input and now, correct across the 32-bit wrap."""
    return ((int(tick) - int(last_input)) & _TICK_MASK) / 1000.0


def is_windows() -> bool:
    return IS_WINDOWS


def _u32() -> Any:
    global _user32
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetForegroundWindow.restype = wt.HWND
        u.GetForegroundWindow.argtypes = []
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.IsWindowVisible.restype = wt.BOOL
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.GetAncestor.restype = wt.HWND
        u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        u.SendMessageTimeoutW.restype = wt.LPARAM
        u.SendMessageTimeoutW.argtypes = [
            wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
            ctypes.POINTER(ctypes.c_ulonglong),
        ]
        u.EnumWindows.restype = wt.BOOL
        u.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
        u.GetLastInputInfo.restype = wt.BOOL
        u.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
        # Declared explicitly: an HWND passed to an undeclared function is
        # marshalled as a C int, which truncates it on 64-bit Windows, so the
        # call fails and the title comes back empty on every real machine.
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextLengthW.argtypes = [wt.HWND]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        _user32 = u
    return _user32


def _k32() -> Any:
    global _kernel32
    if _kernel32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetTickCount64.restype = ctypes.c_ulonglong
        k.GetTickCount64.argtypes = []
        k.OpenProcess.restype = wt.HANDLE
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.TerminateProcess.restype = wt.BOOL
        k.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
        k.CloseHandle.restype = wt.BOOL
        k.CloseHandle.argtypes = [wt.HANDLE]
        _kernel32 = k
    return _kernel32


# --------------------------------------------------------------------- windows
def foreground_pid() -> int | None:
    """PID owning the foreground window, or None if unavailable.

    None is a legitimate answer (UAC/secure desktop, lock screen, no window):
    callers treat it as "no app is being used right now" (nothing counted),
    never as "the previous app is still in use".
    """
    if not IS_WINDOWS:
        return None
    try:
        hwnd = _u32().GetForegroundWindow()
        if not hwnd:
            return None
        pid = wt.DWORD(0)
        _u32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:  # noqa: BLE001
        log.debug("GetForegroundWindow failed.", exc_info=True)
        return None


def foreground_title() -> str:
    """Title of the window that has focus, or "" when there is none.

    The day log keeps this beside the app name: "Chrome" says little, "مسائل
    الفقه — Google Chrome" says what the hour was. It is read from the window,
    not from the process, so a locked screen or a secure desktop answers "".

    Read through SendMessageTimeoutW rather than GetWindowTextW, because the
    title lives in the other process: GetWindowText sends it WM_GETTEXT and
    waits for as long as that process takes to answer. A hung browser would
    therefore freeze the caller - and the caller is the monitor's tick, which
    is every limit in the app, not just the day log. SMTO_ABORTIFHUNG with a
    short timeout answers "" instead and the tick keeps its schedule.
    """
    if not IS_WINDOWS:
        return ""
    try:
        u = _u32()
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return ""
        length = int(u.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        address = ctypes.cast(buffer, ctypes.c_void_p).value or 0
        result = ctypes.c_ulonglong(0)
        ok = u.SendMessageTimeoutW(
            hwnd, _WM_GETTEXT, wt.WPARAM(length + 1), wt.LPARAM(address),
            _SMTO_ABORTIFHUNG | _SMTO_BLOCK, _TITLE_TIMEOUT_MS,
            ctypes.byref(result),
        )
        if not ok:
            return ""
        return str(buffer.value or "").strip()
    except Exception:  # noqa: BLE001
        log.debug("Reading the foreground window's title failed.", exc_info=True)
        return ""


def idle_seconds() -> float | None:
    """Seconds since the last keyboard/mouse input, or None if unavailable."""
    if not IS_WINDOWS:
        return None
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not _u32().GetLastInputInfo(ctypes.byref(info)):
            return None
        # Both counters are 32-bit and wrap every 49.7 days, so the difference
        # is taken in 32-bit space: a machine left on for two months must not
        # report two months of idle the moment it is touched.
        return _idle_seconds_from(int(_k32().GetTickCount64()), int(info.dwTime))
    except Exception:  # noqa: BLE001
        log.debug("GetLastInputInfo failed.", exc_info=True)
        return None


# ------------------------------------------------------------------ processes
def post_wm_close(pid: int) -> int:
    """Politely ask every top-level window of `pid` to close (the X button).

    Returns how many windows a WM_CLOSE was delivered to. 0 means the process
    has no visible message-handling window (tray apps, services, a frozen UI)
    and the caller should escalate to a forced terminate.
    """
    if not IS_WINDOWS:
        return 0
    try:
        u = _u32()
    except Exception:  # noqa: BLE001
        return 0

    target = int(pid)
    sent = 0
    wndproc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        nonlocal sent
        try:
            wpid = wt.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if int(wpid.value) != target:
                return True
            # Visible top-level windows only: hidden helper windows are noise,
            # and WM_CLOSE to a child can hang behind a modal dialog.
            if not u.IsWindowVisible(hwnd):
                return True
            if u.GetAncestor(hwnd, _GA_ROOT) != hwnd:
                return True
            result = ctypes.c_ulonglong(0)
            u.SendMessageTimeoutW(
                hwnd, _WM_CLOSE, 0, 0, _SMTO_ABORTIFHUNG, 1000, ctypes.byref(result)
            )
            sent += 1
        except Exception:  # noqa: BLE001 - one bad window must not stop the rest
            log.debug("WM_CLOSE failed for a window of pid %s.", pid, exc_info=True)
        return True

    try:
        u.EnumWindows(wndproc(_callback), 0)
    except Exception:  # noqa: BLE001
        log.debug("EnumWindows failed for pid %s.", pid, exc_info=True)
    return sent


def force_terminate(pid: int) -> bool:
    """TerminateProcess via OpenProcess (what Task Manager's 'End task' does)."""
    if not IS_WINDOWS:
        return False
    try:
        k = _k32()
        handle = k.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
        if not handle:
            return False
        try:
            return bool(k.TerminateProcess(handle, 1))
        finally:
            k.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        log.debug("TerminateProcess failed for pid %s.", pid, exc_info=True)
        return False


# -------------------------------------------------------------------- helpers
def app_launch_command() -> str:
    """Command line used for the Run registry entry (see startup.py)."""
    if getattr(sys, "frozen", False):  # PyInstaller build
        return f'"{sys.executable}" --monitor'
    return f'"{sys.executable}" -m app.main --monitor'


def current_exe_path() -> Path:
    return Path(sys.executable)
