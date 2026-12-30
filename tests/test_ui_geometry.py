"""Layout by geometry, not only by values (the standing rule from 1.8.15).

He found a chip drawn outside the session editor's field, and asked for the
tests to look at where things are, not only at what they hold. Everything here
runs headless, so it costs seconds: a widget's rect against its parent's rect,
the first item's edge in each layout direction, and a window against the screen
it opens on.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

LONG = "timemanagertray.exe"


def _drop(window, qapp) -> None:
    """Close a window and let it go: a closed one still owns its workers.

    `processEvents()` alone does not run deferred deletes, so the window (and
    its two favicon threads) would outlive the test that built it.
    """
    from PySide6.QtCore import QCoreApplication, QEvent

    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qapp.processEvents()

VERY_LONG = "averyveryverylongexecutablenameforachip.exe"


@pytest.fixture()
def chips(qapp):
    from app.ui.qt import app_picker

    made = []

    def build(names, width=260, height=180):
        chips = app_picker.AppChips(list(names))
        chips.resize(width, height)
        chips.show()
        qapp.processEvents()
        made.append(chips)
        return chips

    yield build
    for widget in made:
        widget.close()


# ------------------------------------------------------------------- the chips
def test_the_field_can_shrink_below_its_widest_chip(chips):
    field = chips([VERY_LONG], width=260)
    chip = field.chip(VERY_LONG)
    # The widest chip is not a floor for the field: it can be narrower than the
    # name it holds, and the name is elided instead.
    name_width = chip.fontMetrics().horizontalAdvance(VERY_LONG)
    assert name_width > field.width()          # the name does not fit the field
    assert field.minimumSizeHint().width() <= field.width()
    field.resize(200, 180)
    assert field.width() < name_width
    assert field.rect().contains(chip.geometry())


def test_a_long_name_stays_inside_the_field(chips):
    field = chips([LONG], width=150)
    chip = field.chip(LONG)
    assert field.rect().contains(chip.geometry()), (chip.geometry(), field.rect())
    assert chip.geometry().right() < field.width()
    # The close mark survives the elision, and the whole name is still there in
    # the tooltip.
    assert chip.text().endswith("×")
    assert LONG in chip.toolTip()


def test_a_very_long_name_is_elided_rather_than_cut(chips):
    field = chips([VERY_LONG], width=170)
    chip = field.chip(VERY_LONG)
    assert field.rect().contains(chip.geometry())
    assert "…" in chip.text() and chip.text().endswith("×")


def test_many_chips_wrap_inside_the_field(chips):
    names = ["code.exe", "chrome.exe", "notepad.exe", "excel.exe",
             "acrobat.exe", "timemanagertray.exe"]
    field = chips(names, width=300, height=220)
    shown = field.chip_widgets()
    assert len(shown) == len(names)
    assert all(field.rect().contains(chip.geometry()) for chip in shown)
    rows = {chip.geometry().y() for chip in shown}
    assert len(rows) > 1  # it wrapped instead of running off the edge
    # Reading order within a row, and no overlaps.
    for row in rows:
        line = sorted((chip for chip in shown if chip.geometry().y() == row),
                      key=lambda chip: chip.geometry().x())
        for left, right in zip(line, line[1:]):
            assert left.geometry().right() < right.geometry().x()


def test_the_first_chip_starts_at_the_right_edge_in_arabic(chips):
    from PySide6.QtCore import Qt

    field = chips(["code.exe", "chrome.exe", "notepad.exe", "excel.exe"],
                  width=300, height=220)
    field.setLayoutDirection(Qt.RightToLeft)
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()
    first = field.chip_widgets()[0]
    assert first.geometry().right() + 1 == field.width()
    assert all(field.rect().contains(chip.geometry()) for chip in field.chip_widgets())
    # The second chip is to the left of the first: the row fills leftwards.
    second = field.chip_widgets()[1]
    assert second.geometry().x() < first.geometry().x()


def test_the_session_editor_keeps_its_chips_inside_the_field(qapp):
    """The dialog he photographed, in both directions, with the long name."""
    from PySide6.QtCore import Qt

    from app.core.study.models import StudySession
    from app.ui.qt.session_editor import SessionEditDialog

    for direction in (Qt.LeftToRight, Qt.RightToLeft):
        sitting = StudySession(
            id=7, date="2026-12-27", start_time="13:00", duration_seconds=3600,
            subject="منطق", name="منطق · صفحة 1", pdf_path="المنطق.pdf",
            allowed_apps=(LONG,), counted_apps=(),
        )
        dialog = SessionEditDialog(sitting, lambda values: [])
        dialog.setLayoutDirection(direction)
        dialog.resize(620, 600)
        dialog.show()
        qapp.processEvents()
        field = dialog.allowed
        chip = field.chip(LONG)
        assert chip is not None
        assert field.rect().contains(chip.geometry()), (direction, chip.geometry(),
                                                        field.rect())
        from PySide6.QtCore import QPoint, QRect

        inside_dialog = QRect(chip.mapTo(dialog, QPoint(0, 0)), chip.size())
        assert dialog.rect().contains(inside_dialog)
        dialog.close()


# ------------------------------------------------------------------ the windows
def test_a_window_bigger_than_the_screen_is_shrunk_and_centred(qapp):
    from PySide6.QtWidgets import QWidget

    from app.ui.qt.sizing import fit_and_centre

    available = qapp.primaryScreen().availableGeometry()
    window = QWidget()
    window.setMinimumSize(available.width() + 400, available.height() + 400)
    window.resize(available.width() + 400, available.height() + 400)
    window.show()
    fit_and_centre(window)
    qapp.processEvents()
    frame = window.frameGeometry()
    assert available.contains(frame), (frame, available)
    assert abs(frame.center().x() - available.center().x()) <= 2
    assert abs(frame.center().y() - available.center().y()) <= 2
    window.close()


def test_the_main_window_is_centred_and_inside_the_screen(qapp, tmp_path):
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        window = MainWindow(service, tray=None)
        window.show()
        qapp.processEvents()
        available = window.screen().availableGeometry()
        assert available.contains(window.frameGeometry()), (window.frameGeometry(),
                                                           available)
        assert abs(window.frameGeometry().center().x() - available.center().x()) <= 2
        assert abs(window.frameGeometry().center().y() - available.center().y()) <= 2
        _drop(window, qapp)
    finally:
        service.stop(backup=False)


def test_a_size_remembered_from_a_bigger_screen_still_fits(qapp, tmp_path):
    """The stored geometry is a whole geometry: its size is kept, its place is not."""
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        first = MainWindow(service, tray=None)
        first.resize(2000, 1400)
        first.move(3000, 2000)          # as if remembered from a bigger display
        service.db.set_setting(
            "window_geometry",
            bytes(first.saveGeometry().toBase64()).decode("ascii"),
        )
        _drop(first, qapp)

        window = MainWindow(service, tray=None)
        window.show()
        qapp.processEvents()
        available = window.screen().availableGeometry()
        assert available.contains(window.frameGeometry())
        assert window.width() <= available.width()
        assert window.height() <= available.height()
        # Centred, not where the stored geometry put it.
        assert abs(window.frameGeometry().center().x() - available.center().x()) <= 2
        _drop(window, qapp)
    finally:
        service.stop(backup=False)


def test_the_block_surface_covers_the_usable_area(qapp):
    from app.ui.qt.block_surface import BlockSurface

    surface = BlockSurface()
    surface.show_target({"subject": "منطق", "remaining_seconds": 600, "exe": "discord.exe"})
    qapp.processEvents()
    available = surface.screen().availableGeometry()
    assert surface.geometry() == available
    surface.hide()


def test_rule_titles_line_up_whatever_their_status_chip_says(qapp):
    """Every card's title starts at the same x, whatever its chip says.

    The chip used to sit in a column of its own, so a long chip pushed its
    title right and the titles of a list stepped across the card. The chip now
    shares the title's line, which keeps the title column fixed.
    """
    from app.core.types import Action, Mode, RuleState, RuleType
    from app.core.rules.models import Rule
    from app.ui.qt.widgets import RuleCard
    from app.ui.viewmodel import rule_rows

    def row(name, state):
        rule = Rule(id=1, name=name, type=RuleType.APPLICATION, target=f"{name}.exe",
                    executable=f"{name}.exe", daily_limit_seconds=600,
                    action=Action.CLOSE, mode=Mode.NORMAL)
        snap = type("S", (), {"rules": [type("R", (), {
            "rule": rule, "state": state, "used_seconds": 0, "remaining_today": 600,
            "session_seconds": 0, "used_ratio": 0.0})()],
            "paused": False, "pause_exempt_rules": []})()
        return rule_rows(snap)[0]

    from PySide6.QtCore import Qt as _Qt

    cards = [RuleCard(row("a", RuleState.NORMAL)),
             RuleCard(row("bb", RuleState.WAITING_FOR_SESSION_END))]
    try:
        for card in cards:
            # The direction is stated, not inherited: whichever test ran before
            # this one may have left the app mirrored, and then the English
            # assertion below measured the Arabic rule by accident.
            card.setLayoutDirection(_Qt.LayoutDirection.LeftToRight)
            card.resize(640, 160)
            card.show()
        qapp.processEvents()
        for card in cards:
            card.updateGeometry()
        qapp.processEvents()
        xs = [card.title.mapTo(card, card.title.rect().topLeft()).x() for card in cards]
        assert xs[0] == xs[1], f"titles start at different x positions: {xs}"

        # The chip really is on the title's line, not merely beside it in the
        # layout: a card whose chip dropped to its own row would line the
        # titles up and still look wrong.
        for card in cards:
            title_y = card.title.mapTo(card, card.title.rect().topLeft()).y()
            chip_y = card.state_chip.mapTo(card, card.state_chip.rect().topLeft()).y()
            assert abs(title_y - chip_y) <= 6, (title_y, chip_y)

        # And the same in Arabic, where the row is read the other way round.
        for card in cards:
            card.setLayoutDirection(_Qt.LayoutDirection.RightToLeft)
        qapp.processEvents()
        for card in cards:
            card.updateGeometry()
        qapp.processEvents()
        # In Arabic a label hugs its text from the right edge, so it is the
        # right edge that has to line up - the same promise, read the other way.
        edges = [card.title.mapTo(card, card.title.rect().topRight()).x()
                 for card in cards]
        assert edges[0] == edges[1], f"titles end at different x in RTL: {edges}"
    finally:
        for card in cards:
            card.close()
            card.deleteLater()
        qapp.processEvents()
