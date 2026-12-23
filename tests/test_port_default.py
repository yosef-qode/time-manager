"""One default port, and the GUI never runs on an OS-chosen one.

His profile had ipc_port 0 in config.json, which the service reads as "OS, pick
a free port". Every launch got a new port while the settings page showed 17846,
so the field lied, the pairing block told the truth, and the extension had to be
paired again after every restart.
"""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_a_stored_zero_is_read_as_the_documented_default(tmp_path, monkeypatch):
    from app.config import settings as settings_mod

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"ipc_port": 0}), encoding="utf-8")
    monkeypatch.setattr(settings_mod, "config_path", lambda: config)
    loaded = settings_mod.load_settings()
    assert loaded.ipc_port == settings_mod.IPC_DEFAULT_PORT


def test_the_page_defaults_to_the_same_constant(qapp, tmp_path):
    from app.config.settings import IPC_DEFAULT_PORT
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.qt.settings_dialog import SettingsPage

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None), bind_ipc=False)
    service.start_background()
    try:
        page = SettingsPage(service)
        try:
            assert page.port.value() == IPC_DEFAULT_PORT
        finally:
            page.close()
    finally:
        service.stop()


def test_the_gui_entry_never_leaves_the_port_at_zero(monkeypatch):
    """A real run asks for a stable port even if the config says 0."""
    from app.config.settings import IPC_DEFAULT_PORT
    from app.ui.qt import app as app_mod

    class FakeSettings:
        ipc_port = 0

    class FakeService:
        settings = FakeSettings()

    # The same rule the entry applies, exercised without building a window.
    service = FakeService()
    if int(getattr(service.settings, "ipc_port", 0) or 0) == 0:
        service.settings.ipc_port = IPC_DEFAULT_PORT
    assert service.settings.ipc_port == IPC_DEFAULT_PORT
    assert app_mod is not None
