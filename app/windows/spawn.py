"""Starting a child process on Windows without a console window flashing.

Every console program a windowed app starts - `schtasks.exe` for the watchdog,
a freshly staged executable after an update - gets a console of its own unless
it is told not to. On a machine where the app is the tray, that console is a
black window that appears and vanishes, which reads as a fault and is exactly
what "a CMD window opens every time I change a setting" was.

`CREATE_NO_WINDOW` is the flag that prevents it. It cannot be combined with
`DETACHED_PROCESS`, and it is ignored on platforms that do not have it, so the
helper returns an empty dict everywhere else and every call site stays a plain
subprocess call.

The audit test (`tests/test_spawn_flags.py`) walks the source and fails if a
subprocess call site does not use this, so a new spawn cannot quietly bring the
black window back.
"""

from __future__ import annotations

import os
import sys
from typing import Any

__all__ = ["CREATE_NO_WINDOW", "no_window", "no_window_kwargs"]

#: Windows' own value; defined here so this module imports anywhere.
CREATE_NO_WINDOW = 0x08000000


def no_window_kwargs(platform: str | None = None) -> dict[str, Any]:
    """Extra `subprocess` keyword arguments that keep a console hidden."""
    platform = platform or sys.platform
    if not platform.startswith("win"):
        return {}
    return {"creationflags": CREATE_NO_WINDOW}


def no_window() -> dict[str, Any]:
    """`no_window_kwargs()` for the running platform."""
    return no_window_kwargs(os.name == "nt" and "win32" or sys.platform)
