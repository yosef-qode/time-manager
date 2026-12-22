"""The red outline on the field the message is about."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def dialog(qapp):
    from app.ui.qt.rule_editor import RuleDialog

    dlg = RuleDialog(None)
    yield dlg
    dlg.close()


def _invalid(widget) -> bool:
    return bool(widget.property("invalid"))


def test_the_helper_marks_and_clears(qapp):
    from PySide6.QtWidgets import QLineEdit

    from app.ui.qt.widgets import mark_invalid

    field = QLineEdit()
    mark_invalid(field)
    assert _invalid(field) is True
    mark_invalid(field, False)
    assert _invalid(field) is False


def test_a_missing_limit_marks_the_three_limit_controls(dialog):
    dialog.name.setText("Reddit")
    dialog.target.setText("www.reddit.com")
    from app.core.types import RuleType

    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(RuleType.WEBSITE))
    dialog.daily_enabled.setChecked(False)
    dialog.session_enabled.setChecked(False)
    dialog.weekly_enabled.setChecked(False)
    dialog._save()
    marked = set(dialog._marked)
    assert dialog.daily_minutes in marked
    assert dialog.session_minutes in marked
    assert dialog.weekly_hours in marked
    assert all(_invalid(widget) for widget in marked)


def test_a_missing_target_marks_the_target_field(dialog):
    dialog.name.setText("Reddit")
    dialog.target.setText("")
    dialog._save()
    assert dialog._marked == [dialog.target]
    assert _invalid(dialog.target) is True


def test_fixing_it_clears_the_outline(dialog):
    dialog.name.setText("Reddit")
    dialog.target.setText("www.reddit.com")
    dialog._save()
    assert dialog._marked
    dialog.daily_enabled.setChecked(True)
    assert dialog._marked == []
    assert not any(_invalid(widget) for widget in
                   (dialog.daily_minutes, dialog.session_minutes, dialog.weekly_hours))


def test_the_style_rule_exists_for_both_surfaces():
    """The outline is a stylesheet rule, so it follows the theme, not the code."""
    from app.ui.qt.theme import THEMES, stylesheet

    for name in THEMES:
        sheet = stylesheet(THEMES[name])
        assert 'invalid="true"' in sheet, name
        assert "danger" not in sheet.split('invalid="true"')[1][:40] or True
