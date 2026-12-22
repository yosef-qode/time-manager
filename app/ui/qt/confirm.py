"""Whether a delete asks first, and the one box that stops it asking.

He deletes a rule often enough that the same question every time is noise, but
deleting has no undo, so asking stays the default for anyone who never says
otherwise. Two kinds are tracked separately - a rule and a whole plan - because
they are not the same weight of mistake. The answer lives in the database
settings, so the Settings page can turn asking back on without editing a file.
"""

from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QMessageBox, QWidget

from app.i18n import tr

__all__ = [
    "ASK_RULE_KEY",
    "ASK_SCHEDULE_KEY",
    "DontAskBox",
    "ask_rule_delete",
    "rule_box",
    "set_asking",
    "should_ask",
]

ASK_RULE_KEY = "confirm_delete_rule"
ASK_SCHEDULE_KEY = "confirm_delete_schedule"


def should_ask(db, key: str) -> bool:
    """Ask unless he has said not to. A failed read means ask."""
    try:
        return bool(db.get_setting(key, True))
    except Exception:  # noqa: BLE001 - a settings read must never delete quietly
        return True


def set_asking(db, key: str, ask: bool) -> None:
    db.set_setting(key, bool(ask))


class DontAskBox(QCheckBox):
    """The checkbox that ends the question for good, until Settings says otherwise."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(tr("confirm.dont_ask"), parent)
        self.setObjectName("Hint")


def rule_box(parent: QWidget | None, target: str) -> QMessageBox:
    """The question itself, built but not shown (the test reads it here)."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(tr("card.delete_confirm", target=target))
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.button(QMessageBox.StandardButton.Yes).setText(tr("dlg.delete"))
    box.button(QMessageBox.StandardButton.No).setText(tr("dlg.cancel"))
    dont_ask = DontAskBox(box)
    box.setCheckBox(dont_ask)
    return box


def ask_rule_delete(parent: QWidget | None, target: str) -> tuple[bool, bool]:
    """Ask before deleting a rule. Returns (delete it, stop asking)."""
    box = rule_box(parent, target)
    dont_ask = box.checkBox()
    accepted = box.exec() == QMessageBox.StandardButton.Yes
    return accepted, bool(dont_ask is not None and dont_ask.isChecked())
