"""A window takes its favicon workers with it when it goes (1.8.15 crash).

The 1.8.15 ubuntu run died in a native crash near the end of the suite, with
98 threads parked in the favicon workers. Every MainWindow builds a fetcher,
every fetcher starts two daemon threads that block on a queue forever, and
nothing stopped them: a suite that builds windows ends up holding a hundred
threads that outlive the tests that made them.

These tests hold the leak shut: the fetcher can stop, a destroyed window stops
its own, and building windows one after another does not grow the count.
"""

import threading

import pytest


def _drop(window, qapp) -> None:
    """Close a window, delete it, and let Qt run the deletion now.

    `processEvents()` alone does not run deferred deletes, so a suite that only
    closes windows keeps every one of them - and its threads - alive.
    """
    from PySide6.QtCore import QCoreApplication, QEvent

    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qapp.processEvents()


def favicon_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("favicon-")]


@pytest.fixture(autouse=True)
def _settle(qapp):
    """Let the threads that were told to stop actually leave."""
    yield
    for _ in range(20):
        if not favicon_threads():
            break
        qapp.processEvents()
        threading.Event().wait(0.01)


def test_a_fetcher_starts_two_workers_and_stop_ends_them(qapp):
    from app.ui.qt.icons import FaviconFetcher, IconCache

    before = len(favicon_threads())
    fetcher = FaviconFetcher(IconCache())
    assert len(favicon_threads()) == before + 2
    fetcher.stop()
    assert len(favicon_threads()) == before
    # Idempotent, and asking for an icon afterwards is a no-op rather than a
    # queue with nobody reading it.
    fetcher.stop()
    fetcher.request("exe:code.exe", "code.exe")
    assert fetcher.poll() == []


def test_a_destroyed_window_stops_its_own_fetcher(qapp):
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        before = len(favicon_threads())
        window = MainWindow(service, tray=None)
        assert len(favicon_threads()) == before + 2
        _drop(window, qapp)
        assert len(favicon_threads()) == before
    finally:
        service.stop(backup=False)


def test_windows_do_not_pile_up_threads(qapp):
    """The shape of the crash: a suite builds windows, one after another."""
    from app.ui.qt.demo import demo_service
    from app.ui.qt.main_window import MainWindow

    service = demo_service()
    service.start()
    try:
        before = len(favicon_threads())
        for _ in range(4):
            window = MainWindow(service, tray=None)
            _drop(window, qapp)
        assert len(favicon_threads()) == before
    finally:
        service.stop(backup=False)
