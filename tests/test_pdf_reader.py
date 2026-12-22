"""Focused tests for the study PDF reader window.

These exercise the contract the rest of the app depends on -- the constructor
shape, the ``closed`` signal, ``set_remaining``, ``current_page``, and the
opening-page persistence -- under the shared offscreen ``qapp`` fixture, with a
tiny in-memory PDF so no file or display is required.

They are skipped automatically where PySide6 is not installed (the GUI extra).
"""

import tempfile

from PySide6.QtCore import QSignalSpy

from app.core.study.models import StudySession
from app.ui.qt.pdf_reader import StudyPdfWindow


def _make_pdf() -> str:
    """Write a minimal one-page PDF and return its path."""
    page = b"BT /F1 24 Tf 72 720 Td (reader test) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(page)).encode() + b" >>\nstream\n" + page
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    start_xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        body += f"{offset:010d} 00000 n \n".encode()
    body += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{start_xref}\n%%EOF\n"
    ).encode()
    import os

    path = os.path.join(tempfile.mkdtemp(prefix="tm-reader-test-"), "sample.pdf")
    with open(path, "wb") as fh:
        fh.write(bytes(body))
    return path


class _FakeDB:
    """An in-memory stand-in for the study database."""

    def __init__(self) -> None:
        self.pages: dict = {}
        self.settings: dict = {}

    def get_study_page(self, path):
        return self.pages.get(path)

    def set_study_page(self, path, subject, page):
        self.pages[path] = page

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value


def _session(pdf_path: str) -> StudySession:
    return StudySession(
        date="2026-12-21",
        start_time="16:00",
        duration_seconds=600,
        subject="test",
        name="test",
        pdf_path=pdf_path,
    )


def _wait_loaded(window: StudyPdfWindow, qapp) -> None:
    for _ in range(400):
        qapp.processEvents()
        if window.document.pageCount() >= 1:
            break


def test_window_builds_and_loads(qapp) -> None:
    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, qapp)
    assert window.document.pageCount() >= 1
    assert window.current_page() == 1
    window.close()


def test_set_remaining_updates_status(qapp) -> None:
    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, qapp)
    window.set_remaining(600)
    assert "test" in window.status_label.text()
    window.close()


def test_page_change_persists(qapp) -> None:
    pdf = _make_pdf()
    db = _FakeDB()
    window = StudyPdfWindow(_session(pdf), pdf, db)
    _wait_loaded(window, qapp)
    window._jump(2)
    _wait_loaded(window, qapp)
    assert db.pages[window.path] == 2
    window.close()


def test_closed_signal_emitted(qapp) -> None:
    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, qapp)
    spy = QSignalSpy(window.closed)
    window.close()
    assert spy.count() >= 1
