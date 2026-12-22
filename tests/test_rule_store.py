"""A rule is stored before the dialog says it was stored.

He made a rule, read "created", and found nothing in the list: the dialog
confirmed first and the caller stored afterwards, so a failing store was
invisible and the rule was gone. These tests pin the order and the failure.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _pick_website(dialog):
    from app.core.types import RuleType

    index = dialog.type_combo.findData(RuleType.WEBSITE)
    assert index >= 0
    dialog.type_combo.setCurrentIndex(index)


def _rule():
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    return Rule(name="Reddit", type=RuleType.WEBSITE,
                target="https://www.reddit.com/",
                domain="https://www.reddit.com/", daily_limit_seconds=900,
                warning_seconds=(300,), action=Action.WARN_ONLY, mode=Mode.NORMAL)


@pytest.fixture()
def dialog(qapp):
    from app.ui.qt.rule_editor import RuleDialog

    dlg = RuleDialog(None)
    yield dlg
    dlg.close()


def test_the_store_runs_before_the_confirmation(dialog, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    order = []
    dialog.name.setText("Reddit")
    dialog.target.setText("www.reddit.com")
    _pick_website(dialog)
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(15)

    def store(rule):
        order.append(("store", rule.name))
        return rule

    monkeypatch.setattr(QMessageBox, "information",
                        lambda *a, **k: order.append(("confirm", "")))
    dialog.store = store
    dialog._save()
    assert order == [("store", "Reddit"), ("confirm", "")]
    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.stored_rule is not None and dialog.stored_rule.name == "Reddit"


def test_a_failing_store_keeps_the_dialog_open_and_says_why(dialog, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    confirmed = []
    dialog.name.setText("Reddit")
    dialog.target.setText("www.reddit.com")
    _pick_website(dialog)
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(15)

    def store(rule):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(QMessageBox, "information",
                        lambda *a, **k: confirmed.append(True))
    dialog.store = store
    dialog._save()
    assert confirmed == [], "it must not claim a rule was saved"
    assert dialog.result() != dialog.DialogCode.Accepted
    assert dialog.error.isVisibleTo(dialog)
    assert "database is locked" in dialog.error.text()
    assert dialog.stored_rule is None


def test_without_a_store_the_dialog_still_hands_the_rule_back(dialog, monkeypatch):
    """Existing callers and tests that only want validation keep working."""
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    dialog.name.setText("Reddit")
    dialog.target.setText("www.reddit.com")
    _pick_website(dialog)
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(15)
    dialog._save()
    assert dialog.stored_rule is not None


def test_the_window_hands_its_store_to_the_dialog(qapp, tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.main_window import MainWindow

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    window = MainWindow(service, tray=None)
    seen = []
    try:
        import app.ui.qt.main_window as mw

        class FakeDialog:
            def __init__(self, rule=None, parent=None):
                self.store = None
                self.exec = lambda: seen.append(self.store) or 0

        original = mw.RuleDialog
        mw.RuleDialog = FakeDialog
        try:
            window._new_rule()
        finally:
            mw.RuleDialog = original
        assert seen and seen[0] is not None
        assert seen[0] == service.save_rule
    finally:
        window.close()
        service.stop()
