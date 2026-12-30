"""The browser-link panel: plain words instead of a Python exception.

The line under «رابط الوكيل» used to be whatever the server last said, in
English, exception and all. It is classified now, and the classification is
what decides whether the panel offers a control that can actually help.
"""

import socket

from app.ui import viewmodel


def _snapshot(error, running=False):
    from types import SimpleNamespace
    return SimpleNamespace(ipc_running=running, ipc_last_error=error,
                           ipc_port=0, ipc_messages_in=0, ipc_messages_out=0,
                           ipc_rate_limited=0)


def test_a_missing_dependency_is_a_missing_piece_not_a_traceback():
    kind, _port = viewmodel.link_failure(
        "websockets unavailable: ModuleNotFoundError(\"No module named 'websockets'\")"
    )
    assert kind == viewmodel.LINK_MISSING


def test_a_taken_port_is_recognised_with_its_number():
    kind, port = viewmodel.link_failure(
        "browser link unavailable: port 17846 is in use ([Errno 98] address "
        "already in use)"
    )
    assert kind == viewmodel.LINK_BUSY
    assert port == 17846


def test_a_stale_copy_holding_the_port_is_the_same_kind_of_busy():
    kind, port = viewmodel.link_failure(
        "port 17846 is held by Time Manager 1.8.27, which is still running"
    )
    assert kind == viewmodel.LINK_BUSY
    assert port == 17846


def test_anything_else_is_one_generic_sentence():
    assert viewmodel.link_failure("IPC server did not become ready in time")[0] == (
        viewmodel.LINK_OTHER)
    assert viewmodel.link_failure("")[0] == viewmodel.LINK_OTHER


def test_no_raw_error_text_reaches_the_panel():
    from app.i18n import tr

    error = "websockets unavailable: ModuleNotFoundError(\"No module named 'websockets'\")"
    lines = viewmodel.link_lines(_snapshot(error))
    assert lines == [tr("link.missing_piece")]
    assert "ModuleNotFoundError" not in " ".join(lines)
    assert "websockets" not in " ".join(lines)


def test_the_busy_line_names_the_port():
    from app.i18n import tr

    lines = viewmodel.link_lines(_snapshot("port 17846 is in use", running=False))
    assert lines == [tr("link.port_busy", port=17846)]


def test_a_working_link_still_reports_what_it_hears():
    from app.i18n import tr

    lines = viewmodel.link_lines(_snapshot("", running=True))
    assert lines[0] == tr("link.listening", port=0)


def test_the_free_port_it_picks_can_actually_be_bound():
    from app.service import AgentService

    port = AgentService._pick_free_port()
    assert 1024 <= port <= 65535
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", port))
