"""The allowed-apps picker (1.8.11).

He asked how to exclude an app from a sitting and was told to type
`code.exe, chrome.exe` into a field. He said "make it easier". These tests hold
the two things that make it easier: the allowed apps as chips he can click
away, and a picker that lists what is running so he never types a name. The
typed field stays as the fallback, and an app that is not running is never
dropped from a sitting behind his back.
"""

from __future__ import annotations

import pytest

from app.core.rules.matcher import normalize_executable
from app.core.study.models import StudySession
from app.ui.qt import app_picker
from app.ui.qt.app_picker import AppChips, running_choices
from app.ui.qt.session_editor import SessionEditDialog


@pytest.fixture(autouse=True)
def english():
    """The picker's own words, whatever language another test left behind."""
    from app.i18n import set_language

    set_language("en")
    yield
    set_language("en")


@pytest.fixture
def running(monkeypatch):
    """What the machine reports as running, fixed for the test."""
    table = {
        "code.exe": r"C:\Users\y\AppData\Local\Programs\Microsoft VS Code\Code.exe",
        "chrome.exe": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "excel.exe": r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
    }
    monkeypatch.setattr(app_picker, "running_executable_paths", lambda: dict(table))
    return table


def _chip_names(chips: AppChips) -> list[str]:
    return [chip.text().split("  ×")[0] for chip in chips.chip_widgets()]


def test_the_allowed_apps_are_chips_he_can_click_away(qapp, running):
    chips = AppChips(["code.exe", "chrome.exe"])
    assert chips.values() == ("code.exe", "chrome.exe")
    assert _chip_names(chips) == ["code.exe", "chrome.exe"]
    chips.remove("code.exe")
    assert chips.values() == ("chrome.exe",)
    assert _chip_names(chips) == ["chrome.exe"]


def test_clicking_a_chip_removes_that_app(qapp, running):
    chips = AppChips(["code.exe", "chrome.exe"])
    chips.chip("code.exe").click()
    assert chips.values() == ("chrome.exe",)


def test_the_picker_lists_what_is_running_with_its_own_name(qapp, running):
    chips = AppChips([])
    menu = chips.picker_menu()
    from app.i18n import tr

    names = [action.text().strip() for action in menu.actions()
             if action.text().strip() and action.text().strip() != tr("study.apps_type")]
    assert names == ["chrome.exe", "code.exe", "excel.exe"]
    assert [item[0] for item in running_choices()] == ["chrome.exe", "code.exe", "excel.exe"]


def test_picking_an_app_adds_it_and_ticks_it(qapp, running):
    chips = AppChips([])
    menu = chips.picker_menu()
    action = next(a for a in menu.actions() if a.text().strip() == "chrome.exe")
    assert not action.isChecked()
    action.setChecked(True)  # one click on the row
    assert chips.values() == ("chrome.exe",)
    assert "chrome.exe" in action.text()
    assert action.text().startswith("✓")
    # Opening the popup again shows it already ticked.
    again = next(a for a in chips.picker_menu().actions()
                 if a.text().strip().endswith("chrome.exe"))
    assert again.isChecked()


def test_clearing_the_tick_removes_the_app(qapp, running):
    chips = AppChips(["chrome.exe"])
    action = next(a for a in chips.picker_menu().actions()
                  if a.text().strip().endswith("chrome.exe"))
    assert action.isChecked()
    action.setChecked(False)
    assert chips.values() == ()


def test_an_allowed_app_that_is_not_running_is_kept_and_shown(qapp, running):
    chips = AppChips(["notepad.exe", "code.exe"])
    # Notepad is closed right now: it stays allowed, and it is not offered by
    # the picker, which only shows what is running.
    assert chips.values() == ("notepad.exe", "code.exe")
    assert _chip_names(chips) == ["notepad.exe", "code.exe"]
    offered = [a.text().strip() for a in chips.picker_menu().actions()]
    assert not any(text.endswith("notepad.exe") for text in offered)


def test_a_name_typed_by_hand_is_canonicalised(qapp, running):
    chips = AppChips([])
    chips.show_typed()
    chips.typed.setText(r"C:\Program Files\Notepad++\notepad++.exe")
    chips.add_typed()
    assert chips.values() == ("notepad++.exe",)
    assert chips.typed.isHidden()
    chips.show_typed()
    chips.typed.setText("Steam")
    chips.add_typed()
    assert chips.values() == ("notepad++.exe", "steam.exe")


def test_the_same_app_twice_is_stored_once(qapp, running):
    chips = AppChips(["code.exe"])
    chips.add("CODE.EXE")
    chips.add(r"D:\Elsewhere\Code.exe")
    assert chips.values() == ("code.exe",)


def test_nothing_allowed_says_so(qapp, running):
    chips = AppChips([])
    assert not chips.empty_label.isHidden()
    chips.add("code.exe")
    assert chips.empty_label.isHidden()
    chips.remove("code.exe")
    assert chips.values() == ()


def test_the_picker_says_when_nothing_is_running(qapp, monkeypatch):
    monkeypatch.setattr(app_picker, "running_executable_paths", lambda: {})
    chips = AppChips([])
    menu = chips.picker_menu()
    first = menu.actions()[0]
    assert not first.isEnabled()


def test_a_long_list_scrolls_instead_of_running_off_the_screen(qapp, monkeypatch):
    monkeypatch.setattr(app_picker, "running_executable_paths",
                        lambda: {f"app{index:03d}.exe": f"C:/apps/app{index:03d}.exe"
                                 for index in range(120)})
    chips = AppChips([])
    menu = chips.picker_menu()
    menu.show()
    qapp.processEvents()
    available = qapp.primaryScreen().availableGeometry().height()
    assert menu.height() <= available
    menu.close()


def _sitting() -> StudySession:
    return StudySession(
        id=7, date="2026-12-27", start_time="16:00", duration_seconds=3600,
        subject="Logic", name="Logic · page 1", pdf_path="Logic.pdf",
        allowed_apps=("code.exe",), counted_apps=("code.exe",),
    )


def test_the_session_editor_saves_the_chips(qapp, running):
    saved: list[dict] = []
    dialog = SessionEditDialog(_sitting(), lambda values: saved.append(values) or [])
    dialog.allowed.add("chrome.exe")
    dialog.allowed.remove("code.exe")
    dialog._save()
    assert saved[-1]["allowed_apps"] == ["chrome.exe"]


def test_the_editor_keeps_an_allowed_app_that_is_not_running(qapp, running):
    saved: list[dict] = []
    sitting = StudySession(
        id=8, date="2026-12-27", start_time="16:00", duration_seconds=3600,
        subject="Logic", name="Logic · page 1", pdf_path="Logic.pdf",
        allowed_apps=("sumatrapdf.exe",), counted_apps=(),
    )
    dialog = SessionEditDialog(sitting, lambda values: saved.append(values) or [])
    dialog.allowed.add("chrome.exe")
    dialog._save()
    assert saved[-1]["allowed_apps"] == ["sumatrapdf.exe", "chrome.exe"]


def test_the_label_no_longer_asks_for_commas(qapp):
    from app.i18n import tr

    from app.i18n import set_language

    for language in ("en", "ar"):
        set_language(language)
        assert "," not in tr("study.edit_allowed")
        assert tr("study.apps_pick") and tr("study.apps_type")
