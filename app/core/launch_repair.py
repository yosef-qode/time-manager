"""What to repair when the app starts from a folder it did not start from before.

The portable build is a folder, and an update is a new folder: the old one is
deleted, so everything that held the old path - the Run entry that starts the
app with Windows, and the shortcut on the desktop - points at something that is
no longer there. The app cannot stop the folder from moving, but it is the only
thing that runs early enough to notice and put the pointers right.

This module decides; it does not touch Windows. The caller performs the repair,
which keeps the rules here readable and testable on any machine:

* a move is only a move when a path was recorded before and it differs;
* the Run entry is fixed only while autostart is on, because an entry he turned
  off is his to leave off;
* a shortcut is repaired only where one already was: an update must not put a
  desktop icon back on a desktop he cleared;
* the first run records the path and repairs nothing.
"""

from __future__ import annotations

__all__ = ["moved", "same_path"]


def same_path(first: str, second: str) -> bool:
    """Whether two recorded paths are the same place.

    Compared case-insensitively and with one spelling of separators, because
    Windows records `C:\\Users\\Q\\AppData\\...` and `c:/users/q/appdata/...`
    for the same folder, and a repair that fires on that difference alone would
    rewrite the Run entry on every single launch.
    """
    def shape(text: str) -> str:
        # Folded here rather than with os.path.normcase, because the paths come
        # from a Windows profile and this has to agree with itself on any
        # machine that runs the tests.
        text = str(text or "").strip().replace("\\", "/")
        while "//" in text:
            text = text.replace("//", "/")
        return text.rstrip("/").casefold()

    if not first or not second:
        return False
    return shape(first) == shape(second)


def moved(current: str, stored: str) -> bool:
    """Whether this launch comes from a different folder than the last one.

    Empty means nothing was recorded yet - a first run under a build that
    records it - so there is nothing to compare and nothing to call a move.
    The launch still refreshes the pointers it owns; this only decides whether
    the move is worth saying out loud.
    """
    return bool(stored) and not same_path(current, stored)
