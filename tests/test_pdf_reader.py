"""Tests for the study PDF reader window.

Two layers:

* **Pure logic** (geometry mapping, zoom clamp, search wrap, i18n strings) --
  these live in ``app.ui.qt.pdf_reader_geometry`` with no PySide6 import at all,
  so they run anywhere, including a headless box with no OpenGL driver.
* **Integration** (build a real window, load a PDF, search, thumbnails) -- these
  need PySide6 and a display; they are skipped automatically where Qt is absent
  and run in CI. ``QT_QPA_PLATFORM=offscreen`` is set by ``tests/conftest.py``,
  so they execute without a real screen there.

The focused pure tests are what let us verify behaviour without a GUI; the
integration tests confirm the wiring holds end to end.
"""

import os
import tempfile

import pytest

from app.i18n import set_language, tr
from app.ui.qt.pdf_reader_geometry import (
    map_content_to_page,
    ordered_points,
    page_rect_to_content,
    wrap_index,
    zoom_after_step,
)


@pytest.fixture
def reader_qapp():
    """A single QApplication, skipped where PySide6 cannot be imported.

    PySide6's shared libraries need an OpenGL driver at import time; on a box
    without one (this sandbox) we skip rather than error so the suite stays
    green and CI still runs the integration tests. Only ``ImportError`` is caught
    so a genuinely broken PySide6 in CI fails loudly instead of being skipped.
    """
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        pytest.skip("PySide6 could not be imported (no OpenGL driver)")
    app = QApplication.instance() or QApplication([])
    yield app


# ----------------------------------------------------------------- pure logic


def test_map_content_to_page_finds_the_right_page() -> None:
    # Three A4-ish pages stacked vertically, no margins, 10px between pages.
    # A 595pt-wide page is centred in an 800pt viewport -> left edge at 102.5.
    sizes = [(595.0, 842.0), (595.0, 842.0), (595.0, 842.0)]
    idx, sx, sy = map_content_to_page(sizes, 800, 0, 0, 0, 10, 1.0, 400.0, 100.0)
    assert idx == 0
    assert round(sx) == 298  # 400 - 102.5
    assert round(sy) == 100
    # Click inside the second page (first page ends at y=842, gap to 852).
    idx, sx, sy = map_content_to_page(sizes, 800, 0, 0, 0, 10, 1.0, 400.0, 900.0)
    assert idx == 1
    assert round(sx) == 298
    assert round(sy) == 48  # 900 - 852
    # Click to the right of the page entirely.
    assert map_content_to_page(sizes, 800, 0, 0, 0, 10, 1.0, 5000.0, 100.0)[0] is None


def test_map_content_to_page_scales_and_centres() -> None:
    # One 100x200 point page, zoomed 2x, in a 500px-wide viewport, no margins.
    # Page renders 200px wide, centred -> left edge at 150.
    sizes = [(100.0, 200.0)]
    idx, sx, sy = map_content_to_page(sizes, 500, 0, 0, 0, 0, 2.0, 250.0, 100.0)
    assert idx == 0
    assert round(sx) == 50  # (250 - 150) / 2
    assert round(sy) == 50  # 100 / 2


def test_map_content_to_page_respects_margins() -> None:
    sizes = [(100.0, 100.0)]
    # 40px left margin, 0 right, 200px viewport -> content width 160,
    # page width 100 -> left edge = 40 + (160 - 100) / 2 = 70.
    idx, sx, sy = map_content_to_page(sizes, 200, 10, 40, 0, 0, 1.0, 120.0, 50.0)
    assert idx == 0
    assert round(sx) == 50  # (120 - 70) / 1


def test_page_rect_to_content_inverts_the_mapping() -> None:
    # One 100x200 point page at 2x in a 500px viewport, no margins: the page
    # renders 200px wide and is centred, so its left edge is at 150.
    sizes = [(100.0, 200.0)]
    box = page_rect_to_content(sizes, 500, 0, 0, 0, 0, 2.0, 0, (10.0, 20.0, 30.0, 40.0))
    assert box is not None
    x, y, w, h = box
    assert round(x) == 170  # 150 + 10 * 2
    assert round(y) == 40   # 20 * 2
    assert round(w) == 60
    assert round(h) == 80
    # The point at the middle of that rectangle maps back to the same page.
    index, sx, sy = map_content_to_page(sizes, 500, 0, 0, 0, 0, 2.0, x + w / 2, y + h / 2)
    assert index == 0
    assert round(sx) == 25  # 10 + 30 / 2
    assert round(sy) == 40  # 20 + 40 / 2


def test_page_rect_to_content_walks_to_the_right_page() -> None:
    sizes = [(100.0, 100.0), (100.0, 200.0)]
    box = page_rect_to_content(sizes, 100, 0, 0, 0, 10, 1.0, 1, (0.0, 0.0, 10.0, 10.0))
    assert box is not None
    assert round(box[1]) == 110  # one 100pt page plus the 10pt gap above it
    # A page that does not exist, and a scale that cannot be drawn with.
    assert page_rect_to_content(sizes, 100, 0, 0, 0, 10, 1.0, 2, (0, 0, 1, 1)) is None
    assert page_rect_to_content(sizes, 100, 0, 0, 0, 10, 0.0, 0, (0, 0, 1, 1)) is None


def test_ordered_points_reads_a_drag_from_either_end() -> None:
    # Forwards, backwards within one line, and upwards through the document.
    assert ordered_points((10.0, 20.0), (30.0, 40.0)) == ((10.0, 20.0), (30.0, 40.0))
    assert ordered_points((90.0, 20.0), (10.0, 20.0)) == ((10.0, 20.0), (90.0, 20.0))
    assert ordered_points((10.0, 300.0), (80.0, 40.0)) == ((80.0, 40.0), (10.0, 300.0))


def test_zoom_after_step_clamps() -> None:
    assert zoom_after_step(1.0, 1.25, 0.2, 6.0) == 1.25
    assert zoom_after_step(5.0, 1.25, 0.2, 6.0) == 6.0  # clamps to max
    assert zoom_after_step(0.21, 0.8, 0.2, 6.0) == 0.2  # clamps to min


def test_wrap_index_wraps_both_ways() -> None:
    assert wrap_index(0, 3, 1) == 1
    assert wrap_index(2, 3, 1) == 0  # forward wrap
    assert wrap_index(0, 3, -1) == 2  # backward wrap
    assert wrap_index(0, 0, 1) == 0  # empty list guard


def test_reader_i18n_strings_exist_and_format() -> None:
    set_language("en")
    assert tr("study.reader.match_count", current=2, total=5) == "2 of 5"
    assert tr("study.reader.no_matches") == "No matches"
    assert tr("study.reader.of", total=10) == "of 10"
    assert tr("study.reader.zoom_in") == "Zoom in"


# ------------------------------------------------------------- integration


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


def _session(pdf_path: str):
    from app.core.study.models import StudySession

    return StudySession(
        date="2026-12-21",
        start_time="16:00",
        duration_seconds=600,
        subject="test",
        name="test",
        pdf_path=pdf_path,
    )


def _wait_loaded(window, qapp) -> None:
    for _ in range(400):
        qapp.processEvents()
        if window.document.pageCount() >= 1:
            break


def test_window_builds_and_loads(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    assert window.document.pageCount() >= 1
    assert window.current_page() == 1
    window.close()


def test_set_remaining_updates_status(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    window.set_remaining(600)
    assert "test" in window.status_label.text()
    window.close()


def test_page_change_persists(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    db = _FakeDB()
    window = StudyPdfWindow(_session(pdf), pdf, db)
    _wait_loaded(window, reader_qapp)
    window._jump(2)
    _wait_loaded(window, reader_qapp)
    assert db.pages[window.path] == 2
    window.close()


def test_closed_signal_emitted(reader_qapp) -> None:
    from PySide6.QtTest import QSignalSpy
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    spy = QSignalSpy(window.closed)
    window.close()
    assert spy.count() >= 1


def test_zoom_persists_per_file(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    db = _FakeDB()
    window = StudyPdfWindow(_session(pdf), pdf, db)
    _wait_loaded(window, reader_qapp)
    window._zoom_in()
    _wait_loaded(window, reader_qapp)
    saved = db.settings.get("reader_zoom_by_path", {}).get(window.path, {})
    assert saved.get("mode") == "custom"
    window.close()


def test_a_failed_zoom_read_never_overwrites_the_stored_map(reader_qapp) -> None:
    """A zoom level that cannot be read is not a reason to lose every other one.

    The store used to come back as `{}` on a failed read, and the persist path
    only bailed on None, so the next zoom wrote one entry over the whole map:
    every other file's zoom level gone because one read failed.
    """
    from app.ui.qt.pdf_reader import StudyPdfWindow

    class _BrokenRead(_FakeDB):
        def __init__(self) -> None:
            super().__init__()
            self.settings["reader_zoom_by_path"] = {"/some/other/book.pdf": {"mode": "fit"}}
            self.writes: list = []

        def get_setting(self, key, default=None):
            if key == "reader_zoom_by_path":
                raise RuntimeError("the row is unreadable")
            return super().get_setting(key, default)

        def set_setting(self, key, value):
            self.writes.append((key, value))
            super().set_setting(key, value)

    pdf = _make_pdf()
    db = _BrokenRead()
    window = StudyPdfWindow(_session(pdf), pdf, db)
    _wait_loaded(window, reader_qapp)
    window._zoom_in()
    _wait_loaded(window, reader_qapp)

    assert [key for key, _value in db.writes if key == "reader_zoom_by_path"] == []
    assert db.settings["reader_zoom_by_path"] == {"/some/other/book.pdf": {"mode": "fit"}}
    window.close()


def test_a_zoom_store_that_is_not_a_map_is_left_alone(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    class _NotAMap(_FakeDB):
        def __init__(self) -> None:
            super().__init__()
            self.settings["reader_zoom_by_path"] = "not a map"
            self.writes: list = []

        def set_setting(self, key, value):
            self.writes.append((key, value))
            super().set_setting(key, value)

    pdf = _make_pdf()
    db = _NotAMap()
    window = StudyPdfWindow(_session(pdf), pdf, db)
    _wait_loaded(window, reader_qapp)
    window._zoom_in()
    _wait_loaded(window, reader_qapp)
    assert [key for key, _value in db.writes if key == "reader_zoom_by_path"] == []
    assert db.settings["reader_zoom_by_path"] == "not a map"
    window.close()


# ------------------------------------------------- what the sitting requires
def _session_with_pages(pdf_path: str):
    from app.core.study.models import StudySession

    return StudySession(
        date="2026-12-21", start_time="16:00", duration_seconds=1800,
        subject="منطق", name="صفحة 1 لصفحة 3", pdf_path=pdf_path,
    )


def test_the_strip_shows_the_subject_and_the_required_pages(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    set_language("en")
    pdf = _make_pdf()
    window = StudyPdfWindow(_session_with_pages(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    assert window.strip_subject.text() == "منطق"
    assert "1-3" in window.strip_pages.text()
    # The sitting's own name is on the strip, whole, with the full text on hover.
    assert window.strip_name.toolTip() == "صفحة 1 لصفحة 3"
    window.set_remaining(1500)
    assert "25m" in window.remaining_label.text()      # 1500s, as he reads it
    window.close()


def test_a_sitting_with_no_pages_in_its_name_shows_no_chip(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    assert not window.strip_pages.isVisibleTo(window)
    window.close()


def test_pausing_stops_the_clock_and_says_so(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    window.set_remaining(600)
    seen: list[bool] = []
    window.pause_toggled.connect(seen.append)
    window.pause_button.click()
    assert seen == [True]                 # the window asks the agent to pause

    window.set_paused(True)
    assert "Paused" in window.remaining_label.text()
    assert window.pause_button.text() != "Pause"      # it now offers resume
    window.set_paused(False)
    assert "left" in window.remaining_label.text()
    window.close()


def test_a_break_says_break_instead_of_counting_study_time(reader_qapp) -> None:
    from app.ui.qt.pdf_reader import StudyPdfWindow

    pdf = _make_pdf()
    window = StudyPdfWindow(_session(pdf), pdf, _FakeDB())
    _wait_loaded(window, reader_qapp)
    window.set_remaining(900)
    window.set_break(240)
    assert "Break" in window.remaining_label.text()
    assert "900" not in window.remaining_label.text()
    window.set_break(None)
    assert "left" in window.remaining_label.text()
    window.close()
