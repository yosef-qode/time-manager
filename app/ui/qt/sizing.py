"""One rule for sizing a window to the screen it opens on.

Ported from the local October tree, which had this and main did not. The rule
it replaces was spread over five places: a hard `setMinimumSize(880, 540)` on
the main window, a resize that mixed a preferred size with a screen-derived
one, and three ad-hoc `availableGeometry()` reads in the rule editor and the
clamp pass.

The behaviour it keeps:

* on a large screen the window opens at the size it asks for, not at a clamp,
* on a small screen both the minimum and the requested size come down to what
  the screen actually has, so no dialog is forced off the edge,
* geometry is in logical pixels, so a high-DPI display behaves the same way.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QWidget

__all__ = ["fit_window_to_screen", "available_rect", "fit_and_centre",
           "centre_on_screen", "centre_main_window", "centre_dialogs"]


def _screen_for(window: QWidget):
    screen = window.screen()
    if screen is None:
        app = QGuiApplication.instance()
        screen = app.primaryScreen() if app is not None else None
    return screen


def available_rect(window: QWidget, *, margins: tuple[int, int] = (32, 64)):
    """The screen area a window may use, minus a margin for the taskbar."""
    screen = _screen_for(window)
    if screen is None:
        return None
    available = screen.availableGeometry()
    return (
        max(1, available.width() - max(0, margins[0])),
        max(1, available.height() - max(0, margins[1])),
    )


def fit_window_to_screen(
    window: QWidget,
    *,
    preferred: tuple[int, int],
    minimum: tuple[int, int] = (440, 320),
    margins: tuple[int, int] = (32, 64),
) -> tuple[int, int]:
    """Size `window` to `preferred`, clamped to the screen it is on.

    Returns the size it settled on. A window that already fits opens at its
    preferred size: the clamp only ever takes away room the screen does not
    have.
    """
    room = available_rect(window, margins=margins)
    if room is None:
        max_width, max_height = preferred
    else:
        max_width, max_height = room

    min_width = min(max(1, minimum[0]), max_width)
    min_height = min(max(1, minimum[1]), max_height)
    width = max(min_width, min(preferred[0], max_width))
    height = max(min_height, min(preferred[1], max_height))

    window.setMinimumSize(min_width, min_height)
    window.resize(width, height)
    return width, height


# ------------------------------------------------------------------ centring
def fit_and_centre(window: QWidget, *, reference: QWidget | None = None) -> None:
    """Shrink `window` to the screen it belongs on, then put it in the middle.

    The rule for every window the app shows: no part of it is ever outside the
    screen. A window that is bigger than the available area comes down to it
    first - a minimum larger than the screen comes down with it, or the window
    could not shrink at all - and only then is it centred.
    """
    screen = _screen_for(reference if reference is not None else window)
    if screen is None:
        return
    available = screen.availableGeometry()
    # The window's own frame - its border and title bar - is outside the size
    # it reports, and it is still on the screen. A window sized to the whole
    # available area without this opens a few pixels past the edge.
    frame = window.frameGeometry()
    room_width = max(1, available.width() - max(0, frame.width() - window.width()))
    room_height = max(1, available.height() - max(0, frame.height() - window.height()))
    minimum = window.minimumSize()
    if minimum.width() > room_width or minimum.height() > room_height:
        window.setMinimumSize(min(minimum.width(), room_width),
                              min(minimum.height(), room_height))
    width = min(window.width(), room_width)
    height = min(window.height(), room_height)
    if (width, height) != (window.width(), window.height()):
        window.resize(width, height)
    centre_on_screen(window, reference=reference)


def centre_on_screen(window: QWidget, *, reference: QWidget | None = None) -> None:
    """Put `window` in the middle of the screen it belongs on.

    `reference` is the window it belongs to (a dialog's parent, the main
    window): the screen of that window decides, so a dialog opened from a
    window on the second monitor opens on the second monitor and not on the
    primary one. With no reference the window's own screen is used, and the
    primary screen only when it has none yet.

    A window bigger than the screen is pinned to the screen's top-left corner
    instead of being pushed off it: the same rule `_clamp_to_screen` applies to
    a remembered position.
    """
    screen = _screen_for(reference if reference is not None else window)
    if screen is None:
        return
    available = screen.availableGeometry()
    frame = window.frameGeometry()
    frame.moveCenter(available.center())
    # Clamped into the available area, and pinned to its top-left corner when
    # the window is bigger than the screen: `max` first, so a negative upper
    # bound cannot push the window off the left edge.
    x = max(available.left(), min(frame.left(),
                                  available.right() - frame.width() + 1))
    y = max(available.top(), min(frame.top(),
                                 available.bottom() - frame.height() + 1))
    window.move(x, y)


def centre_main_window(window: QWidget, db=None) -> bool:
    """Centre the main window on every launch, whatever it remembers.

    A remembered position is not honoured any more: the window opens in the
    middle of the screen it belongs on, every time. The size it remembers is
    still applied (and still clamped to the screen), because a size he chose is
    a choice about how much he wants to see, not about where the window sits.

    `db` is kept in the signature so callers that pass it keep working; the
    decision no longer depends on it.

    Returns True: the window was centred.
    """
    fit_and_centre(window)
    return True


class _DialogCentring(QObject):
    """Centres each dialog once, when it is first shown.

    Once, not on every show: a dialog he dragged somewhere would otherwise jump
    back to the middle the next time it opened. A dialog that positions itself
    before its first show is left alone, which is why the flag is set on the
    first Show and not in the constructor.
    """

    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if (event.type() == QEvent.Type.Show
                and isinstance(watched, QDialog)
                and not watched.property("tm_centred")):
            watched.setProperty("tm_centred", True)
            fit_and_centre(watched, reference=watched.parentWidget())
        return False


def centre_dialogs(app) -> None:
    """Centre every dialog the app opens, on the screen of its parent window.

    One install point instead of a line in each dialog's constructor: a dialog
    added later is centred without anyone remembering to do it.
    """
    if app is None or app.property("tm_dialog_centring"):
        return
    app.setProperty("tm_dialog_centring", True)
    filter_ = _DialogCentring(app)
    app.installEventFilter(filter_)
    app._tm_dialog_centring = filter_  # keep it alive for the app's lifetime
