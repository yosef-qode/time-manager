"""The port field and the live port must never disagree.

He set 17828, the page said "listening on 127.0.0.1:61950", he paired the
extension with 17828 and got a token rejection. The field was only applied on
Save, so it showed a number the agent was not using.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def page(qapp, tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.settings_dialog import SettingsPage

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None), bind_ipc=False)
    service.start_background()
    widget = SettingsPage(service)
    yield widget
    widget.close()
    service.stop()


def test_changing_the_field_moves_the_listener_without_save(page, monkeypatch):
    from PySide6.QtWidgets import QApplication

    moved = []

    def fake_set_port(port):
        moved.append(port)
        return True, ""

    monkeypatch.setattr(page.service, "set_ipc_port", fake_set_port)
    page.port.setValue(18200)
    assert page._port_timer.isActive() is True
    page._port_timer.timeout.emit()          # what the 400 ms debounce does
    QApplication.processEvents()
    assert moved == [18200]
    assert "18200" in page.link_state.text() or page.link_state.text() != ""


def test_a_port_that_cannot_be_opened_puts_the_field_back(page, monkeypatch):
    def refuse(port):
        return False, "busy"

    monkeypatch.setattr(page.service, "set_ipc_port", refuse)
    monkeypatch.setattr(page.service, "ipc_listening_port", lambda: 17846)
    page.port.setValue(18200)
    page._port_timer.timeout.emit()
    assert page.port.value() == 17846, "the field kept a port nothing listens on"
    assert page.link_state.text() != ""


def test_the_field_follows_the_live_port_never_the_other_way(page, monkeypatch):
    """One rule: the control shows what the agent is on, at all times."""
    monkeypatch.setattr(page.service, "ipc_listening_port", lambda: 61950)
    page.port.blockSignals(True)
    page.port.setValue(17828)
    page.port.blockSignals(False)
    page.refresh_link_state()
    assert page.port.value() == 61950
    assert "61950" in page.link_state.text()


def test_the_pairing_block_carries_the_live_port(page, monkeypatch):
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(page.service, "ipc_listening_port", lambda: 61950)
    page.port.blockSignals(True)
    page.port.setValue(17828)
    page.port.blockSignals(False)
    page._copy_pairing()
    block = QApplication.clipboard().text()
    assert "61950" in block
    assert "17828" not in block


def test_save_uses_the_same_port_step(page, monkeypatch):
    calls = []
    monkeypatch.setattr(page.service, "set_ipc_port",
                        lambda port: calls.append(port) or (True, ""))
    page.save_button.click()
    assert calls, "Save did not go through the same port step"


# ---------------------------------------- typing a port and copying immediately
def test_typing_a_port_and_copying_at_once_copies_what_the_server_uses(page, monkeypatch):
    """The debounce window is not a licence to copy a number that is not live."""
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(page.service, "set_ipc_port", lambda port: (True, ""))
    monkeypatch.setattr(page.service, "ipc_listening_port", lambda: 19001)
    page.port.blockSignals(True)
    page.port.setValue(19002)          # typed, not yet applied
    page.port.blockSignals(False)
    page._port_timer.start()           # the debounce is still pending
    page._copy_pairing()               # he presses Copy straight away
    block = QApplication.clipboard().text()
    assert "19001" in block
    assert "19002" not in block


def test_copy_refuses_when_the_port_could_not_be_opened(page, monkeypatch):
    from PySide6.QtWidgets import QApplication

    QApplication.clipboard().setText("untouched")
    monkeypatch.setattr(page.service, "set_ipc_port", lambda port: (False, "busy"))
    monkeypatch.setattr(page.service, "ipc_listening_port", lambda: 17846)
    page.port.blockSignals(True)
    page.port.setValue(19999)
    page.port.blockSignals(False)
    page._port_timer.start()
    page._copy_pairing()
    assert QApplication.clipboard().text() == "untouched", "it copied a port that will not connect"
    assert "17846" in page.message.text()


def test_copy_refuses_when_nothing_is_listening(page, monkeypatch):
    from PySide6.QtWidgets import QApplication

    QApplication.clipboard().setText("untouched")
    monkeypatch.setattr(page.service, "ipc_listening_port", lambda: None)
    page._copy_pairing()
    assert QApplication.clipboard().text() == "untouched"
    assert page.message.text() != ""
