"""The waiting prompt: big, above everything, and it leaves by itself (1.8.20).

His words: the Continue / Start button should be big, in a window with no
controls, above everything, because its job is to stop him wasting time. So the
tests check the properties he asked for - no frame, no close box, always on top,
cannot take focus - and that the window is only there while a sitting waits.
"""

import pytest
from PySide6.QtCore import Qt

from app.i18n import AR, EN, tr


@pytest.fixture()
def prompt(qapp):
    from app.ui.qt.waiting_prompt import WaitingPrompt

    window = WaitingPrompt()
    yield window
    window.clear()
    window.deleteLater()


def test_it_has_no_controls_and_sits_above_everything(prompt):
    flags = prompt.windowFlags()
    assert flags & Qt.FramelessWindowHint          # no title bar, no close box
    assert flags & Qt.WindowStaysOnTopHint
    assert flags & Qt.WindowDoesNotAcceptFocus     # never steals his typing
    assert prompt.testAttribute(Qt.WA_ShowWithoutActivating)
    assert not (flags & Qt.WindowCloseButtonHint)


def test_one_big_button_and_nothing_else_to_press(prompt):
    from PySide6.QtWidgets import QPushButton

    buttons = prompt.findChildren(QPushButton)
    assert buttons == [prompt.button]
    assert prompt.button.minimumHeight() >= 90     # big, as he asked
    assert prompt.button.font().pointSize() >= 20


def test_it_says_start_for_a_sitting_that_has_not_begun(prompt):
    prompt.show_for({"name": "فلسفة عامة · صفحة 1", "ready": True, "waiting": False})
    assert prompt.button.text() == tr("study.waiting_prompt_start")
    assert "فلسفة" in prompt.subject.text()


def test_it_says_continue_after_a_break(prompt):
    prompt.show_for({"name": "فقه", "ready": False, "waiting": True})
    assert prompt.button.text() == tr("study.waiting_prompt_continue")


def test_the_words_are_his_language_too():
    assert AR["study.waiting_prompt_start"] == "ابدأ"
    assert AR["study.waiting_prompt_continue"] == "كمّل"
    assert EN["study.waiting_prompt_start"] == "Start"


def test_it_fits_on_the_screen_and_is_centred(prompt, qapp):
    prompt.show_for({"name": "منطق", "ready": True})
    qapp.processEvents()
    available = prompt.screen().availableGeometry()
    assert available.contains(prompt.frameGeometry()), (prompt.frameGeometry(), available)
    assert abs(prompt.frameGeometry().center().x() - available.center().x()) <= 2
    assert abs(prompt.frameGeometry().center().y() - available.center().y()) <= 2
    # A window, not a full-screen cover: it leaves his desktop visible.
    assert prompt.height() < available.height() / 2


def test_clear_leaves_nothing_on_the_desktop(prompt, qapp):
    prompt.show_for({"name": "منطق", "ready": True})
    qapp.processEvents()
    assert prompt.isVisible()
    prompt.clear()
    qapp.processEvents()
    assert not prompt.isVisible()


# ------------------------------------------------------------ the main window
@pytest.fixture()
def window(qapp):
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    made = MainWindow(service, tray=None)
    yield made, service
    made.close()
    service.stop(backup=False)


def test_the_window_shows_it_only_while_a_sitting_waits(window, qapp):
    made, service = window
    made._sync_waiting_prompt({"name": "منطق", "ready": True, "waiting": False})
    qapp.processEvents()
    assert made._waiting_prompt is not None
    assert made._waiting_prompt.isVisible()

    # He pressed it: the next tick has nothing waiting, and it goes.
    made._sync_waiting_prompt(None)
    qapp.processEvents()
    assert not made._waiting_prompt.isVisible()


def test_a_running_sitting_does_not_show_it(window, qapp):
    made, service = window
    made._sync_waiting_prompt({"name": "منطق", "ready": False, "waiting": False,
                               "remaining_seconds": 600})
    qapp.processEvents()
    assert made._waiting_prompt is None or not made._waiting_prompt.isVisible()


def test_pressing_it_presses_the_sitting(window, qapp, monkeypatch):
    made, service = window
    calls: list[int] = []
    monkeypatch.setattr(service, "press_study", lambda: calls.append(1) or True)
    made._sync_waiting_prompt({"name": "منطق", "ready": True})
    qapp.processEvents()
    made._waiting_prompt.button.click()
    qapp.processEvents()
    assert calls == [1]
    assert not made._waiting_prompt.isVisible()


def test_it_never_stacks(window, qapp):
    made, service = window
    made._sync_waiting_prompt({"name": "منطق", "ready": True})
    first = made._waiting_prompt
    made._sync_waiting_prompt({"name": "فقه", "ready": True})
    qapp.processEvents()
    assert made._waiting_prompt is first          # one window, new text
    assert "فقه" in first.subject.text()
