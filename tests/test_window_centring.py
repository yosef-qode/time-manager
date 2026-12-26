"""Where a window lands: the first open, every dialog, and the position he kept."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _screen_centre(screen):
    available = screen.availableGeometry()
    return available.center().x(), available.center().y(), available


def test_a_dialog_lands_in_the_middle_of_its_parents_screen(qapp):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QDialog

    from app.ui.qt.sizing import centre_on_screen

    parent = QDialog()
    parent.setGeometry(100, 100, 400, 300)
    dialog = QDialog(parent)
    dialog.resize(320, 200)
    centre_on_screen(dialog, reference=parent)

    cx, cy, available = _screen_centre(QGuiApplication.primaryScreen())
    frame = dialog.frameGeometry()
    # The window's own middle sits on the screen's middle, give or take the
    # window frame the platform adds.
    assert abs(frame.center().x() - cx) <= 2, (frame.center().x(), cx)
    assert abs(frame.center().y() - cy) <= 2, (frame.center().y(), cy)
    assert available.contains(frame)


def test_a_window_bigger_than_the_screen_is_pinned_inside_it(qapp):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QDialog

    from app.ui.qt.sizing import centre_on_screen

    available = QGuiApplication.primaryScreen().availableGeometry()
    dialog = QDialog()
    dialog.resize(available.width() + 400, available.height() + 400)
    centre_on_screen(dialog)
    frame = dialog.frameGeometry()
    assert frame.left() >= available.left()
    assert frame.top() >= available.top()


def test_the_main_window_is_centred_every_launch(qapp):
    """A remembered position is not honoured any more: he asked for the middle."""
    from PySide6.QtWidgets import QDialog

    from app.ui.qt.sizing import centre_main_window

    class Store:
        def __init__(self, stored=None):
            self.stored = stored

        def get_setting(self, key):
            assert key == "window_geometry"
            return self.stored

    window = QDialog()
    window.resize(300, 200)

    assert centre_main_window(window, Store(None)) is True
    assert window.pos().x() != 0 or window.pos().y() != 0

    # A profile that remembers a geometry is centred too: where it was is not
    # restored, only how big it was (the main window reads the size itself).
    remembered = QDialog()
    remembered.resize(300, 200)
    remembered.move(11, 12)
    assert centre_main_window(remembered, Store("c29tZS1nZW9tZXRyeQ==")) is True
    assert (remembered.pos().x(), remembered.pos().y()) != (11, 12)
    available = remembered.screen().availableGeometry()
    assert abs(remembered.frameGeometry().center().x() - available.center().x()) <= 2


def test_each_dialog_is_centred_once_and_then_left_where_it_is(qapp):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QDialog

    from app.ui.qt.sizing import centre_dialogs

    centre_dialogs(qapp)
    dialog = QDialog()
    dialog.resize(300, 200)
    dialog.show()
    qapp.processEvents()
    cx, cy, _ = _screen_centre(QGuiApplication.primaryScreen())
    first = dialog.frameGeometry().center()
    assert abs(first.x() - cx) <= 2 and abs(first.y() - cy) <= 2

    # He drags it somewhere; showing it again must not pull it back.
    dialog.move(5, 6)
    dialog.hide()
    dialog.show()
    qapp.processEvents()
    assert (dialog.pos().x(), dialog.pos().y()) == (5, 6)
    dialog.close()
