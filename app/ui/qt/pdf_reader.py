"""The study reader: opens the subject's file where he stopped.

One window, opened when a session starts and closed when it ends. It shows the
sitting (subject, time left), and it is the only place the app knows which page
he is on, so it reports that page back to the database as he moves.

Focus signals come from here too: whether the window is visible and active and
when he last touched it. The reader publishes only those facts, never the text
of the document, which is the same promise the old study build made.

What the window does, like Microsoft Edge's reader:

* a continuous vertical scroll of every page, fit to the window width by default;
* zoom in / out / reset, with the chosen percentage remembered per file;
* in-document text search with next / previous and a live match count;
* a page-thumbnail side panel to jump around quickly;
* text selection with copy, correct for right-to-left (Arabic) text;
* a page-number read-out with a jump-to-page box.

The contract that must not break: the class is ``StudyPdfWindow``, its
constructor is ``(session, path, db, *, probe=None, parent=None)``, it emits a
``closed`` signal, and it exposes ``set_remaining(int)`` and ``current_page()``.
``cmd_reader_selftest`` (``app/main.py``) builds it with a *NoStore double and
runs it on the frozen exe during the Windows build: change the signature and
the build breaks.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtPdf import QPdfDocument, QPdfSearchModel
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QMainWindow,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.study.progress import opening_page
from app.core.study.questions import page_range_from_text
from app.i18n import tr
from app.ui.qt.pdf_reader_geometry import (
    map_content_to_page,
    ordered_points,
    page_rect_to_content,
    wrap_index,
    zoom_after_step,
)
from app.ui.viewmodel import format_duration

log = logging.getLogger(__name__)

#: Width of a rendered page thumbnail, in device-independent pixels. A layout
#: size, not a colour: the panel itself inherits the theme via object names.
THUMB_W = 160
#: How much each zoom step multiplies the current factor by.
_ZOOM_STEP_IN = 1.25
_ZOOM_STEP_OUT = 0.8
#: Bounds on the custom zoom factor (0.2 = 20%, 6 = 600%).
_ZOOM_MIN = 0.2
_ZOOM_MAX = 6.0
#: The settings key that stores one zoom percentage per resolved file path.
_ZOOM_SETTING = "reader_zoom_by_path"
#: How long a drag waits before the highlight is redrawn, in milliseconds.
#: Every redraw asks the PDF engine for the selected lines, so it is paced:
#: a drag paints a few times a second instead of once per mouse move.
_HIGHLIGHT_DELAY_MS = 60
#: The most text lines one selection may highlight. A drag that covers more
#: than this is a select-all in spirit, and the cost of asking the engine for
#: each line would be paid for nothing.
_MAX_HIGHLIGHT_LINES = 400


class _PdfView(QPdfView):
    """A PDF view that can paint the reader's own selection highlight.

    Qt's PDF view has no text selection of its own, so the reader tracks the
    drag and this widget paints it: a translucent rectangle per selected line,
    which follows the scroll position and the zoom. Nothing else about the
    view changes.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rects: list[QRectF] = []
        self._color = QColor(90, 140, 255, 90)

    def set_highlight(self, rects, color: QColor | None = None) -> None:
        """Replace the highlight with these viewport rectangles (px)."""
        self._rects = list(rects)
        if color is not None:
            self._color = color
        self.viewport().update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().paintEvent(event)
        if not self._rects:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        for rect in self._rects:
            painter.drawRect(rect)
        painter.end()


class StudyPdfWindow(QMainWindow):
    """A reader that remembers the page and reports focus, not content."""

    closed = Signal()
    #: True when he pressed pause, False when he pressed resume. The window
    #: that owns the sitting listens and asks the agent to freeze or unfreeze.
    pause_toggled = Signal(bool)

    def __init__(self, session, path: str, db, *, probe=None, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.session = session
        # The reading position is keyed on the *resolved* library path, never on
        # the plan's filename, so the same file always resumes at the same page.
        self.path = str(Path(path).resolve())
        self._db = db
        self._probe = probe
        self._last_interaction: float | None = None
        self._page_saved = 0
        self._closing = False
        # Selection anchor/end, in viewport *content* coordinates (px, top-left).
        self._sel_start: QPointF | None = None
        self._sel_end: QPointF | None = None
        # Search state.
        self._search_text = ""
        self._search_index = 0
        # Zoom mapping references, kept in sync on every zoom change so the
        # copy-to-clipboard path can translate mouse positions to page points.
        self._fit_scale: float | None = None
        self._fit_zoom: float | None = None
        #: The viewport width the fit scale above was measured at.
        self._fit_width: int = 0
        #: Set once the ready document's own state has been applied, so the
        #: status signal and the one-shot check cannot both do it.
        self._doc_state_applied = False
        #: Whether the browser extension is connected right now; the reader
        #: only says so while it is true.
        self._browser_connected = False
        #: Paces the highlight redraw during a drag.
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.setInterval(_HIGHLIGHT_DELAY_MS)
        self._highlight_timer.timeout.connect(self._refresh_highlight)

        self.setWindowTitle(f"{session.subject} · {session.name}")
        # The reader is a top-level window of its own, so it takes the same rule
        # as every other one: fit the screen it opens on, then centre.
        from app.ui.qt.sizing import fit_and_centre

        self.resize(980, 760)
        fit_and_centre(self)

        # ---- the PDF engine (built before the layout that hosts it) ---------
        self.view = _PdfView()
        # Continuous vertical scroll, like Edge's reading mode.
        self.view.setPageMode(QPdfView.PageMode.MultiPage)
        # Fit the page width to the window by default.
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.document = QPdfDocument(self)
        self.view.setDocument(self.document)
        # The path we were given is the PDF to open; load it now so the window
        # owns a ready document (the self-test checks document.pageCount()).
        self.document.load(self.path)

        self.search_model = QPdfSearchModel(self)
        self.search_model.setDocument(self.document)
        self.view.setSearchModel(self.search_model)

        # Jump to where he stopped (1-based from the DB, 0-based for Qt).
        page = opening_page(session, db.get_study_page(self.path))
        self._jump(page)
        self._page_saved = page

        navigator = self.view.pageNavigator()
        navigator.currentPageChanged.connect(self._page_changed)

        self.view.zoomFactorChanged.connect(self._on_zoom_factor_changed)
        self.view.currentSearchResultIndexChanged.connect(self._on_result_index_changed)
        self.search_model.countChanged.connect(self._update_match_count)
        self.document.statusChanged.connect(self._on_doc_status)
        # A small file is already ready before this signal is connected, and
        # then no status change ever arrives: no thumbnails, no page total and
        # no saved zoom, which is what left the side panel an empty grey strip.
        # Ask once, on the first turn of the event loop.
        QTimer.singleShot(0, self._apply_ready_state)
        # The highlight is drawn in viewport coordinates, so it has to be
        # recomputed whenever the page under it moves.
        for bar in (self.view.verticalScrollBar(), self.view.horizontalScrollBar()):
            bar.valueChanged.connect(self._refresh_highlight)

        for watched in (self.view, self.view.viewport()):
            watched.installEventFilter(self)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # What the sitting requires, at the top of the reader: the subject, the
        # sitting's own name, the pages it covers, where he is in them, and the
        # study time left. Read from the sitting the agent handed over, so the
        # reader and the question set can never disagree about the pages.
        self._remaining_seconds = 0
        self._paused = False
        self._break_remaining: int | None = None
        self._opened_fullscreen = False
        self._strip = self._build_strip()
        root.addWidget(self._strip)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        self.status_label = QLabel("")
        self.status_label.setObjectName("CardSub")
        status_row.addWidget(self.status_label, 1)
        # The light sign that the browser extension is talking to the agent.
        # Empty until it is: a sign that is always on says nothing.
        self._browser_label = QLabel("")
        self._browser_label.setObjectName("CardSub")
        status_row.addWidget(self._browser_label, 0)
        root.addLayout(status_row)

        self._toolbar = self._build_toolbar()
        root.addWidget(self._toolbar)

        body = QHBoxLayout()
        body.setSpacing(6)
        self._thumbs = self._build_thumbnails()
        body.addWidget(self._thumbs, 0)
        body.addWidget(self.view, 1)
        root.addLayout(body, 1)

        self.setCentralWidget(central)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._publish)
        self._timer.start()

    # -------------------------------------------------------------- toolbar
    def _build_toolbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("Card")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        zoom_out = QPushButton(tr("study.reader.zoom_out"))
        zoom_out.setObjectName("Ghost")
        zoom_out.clicked.connect(self._zoom_out)
        zoom_in = QPushButton(tr("study.reader.zoom_in"))
        zoom_in.setObjectName("Ghost")
        zoom_in.clicked.connect(self._zoom_in)
        self._zoom_label = QLabel("100%")
        self._zoom_label.setObjectName("CardSub")
        self._zoom_label.setMinimumWidth(46)
        self._zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        reset = QPushButton(tr("study.reader.fit"))
        reset.setObjectName("Ghost")
        reset.clicked.connect(self._reset_zoom)

        layout.addWidget(zoom_out)
        layout.addWidget(self._zoom_label)
        layout.addWidget(zoom_in)
        layout.addWidget(reset)
        layout.addSpacing(10)

        page_label = QLabel(tr("study.reader.page"))
        page_label.setObjectName("CardSub")
        self._page_edit = QLineEdit()
        self._page_edit.setObjectName("Mono")
        self._page_edit.setMaximumWidth(48)
        self._page_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page_total = QLabel("")
        self._page_total.setObjectName("CardSub")
        go = QPushButton(tr("study.reader.go"))
        go.setObjectName("Ghost")
        go.clicked.connect(self._jump_from_edit)
        self._page_edit.returnPressed.connect(self._jump_from_edit)

        layout.addWidget(page_label)
        layout.addWidget(self._page_edit)
        layout.addWidget(self._page_total)
        layout.addWidget(go)
        layout.addSpacing(10)

        search = QLineEdit()
        search.setPlaceholderText(tr("study.reader.search_placeholder"))
        search.textChanged.connect(self._on_search_text)
        search.returnPressed.connect(self._search_next)
        prev = QPushButton(tr("study.reader.prev"))
        prev.setObjectName("Ghost")
        prev.clicked.connect(self._search_prev)
        nxt = QPushButton(tr("study.reader.next"))
        nxt.setObjectName("Ghost")
        nxt.clicked.connect(self._search_next)
        self._match_label = QLabel("")
        self._match_label.setObjectName("CardSub")

        layout.addWidget(search, 1)
        layout.addWidget(prev)
        layout.addWidget(nxt)
        layout.addWidget(self._match_label)
        layout.addSpacing(10)

        copy = QPushButton(tr("study.reader.copy"))
        copy.setObjectName("Ghost")
        copy.clicked.connect(self._copy_selection)
        layout.addWidget(copy)

        return bar

    def _build_thumbnails(self) -> QScrollArea:
        area = QScrollArea()
        area.setObjectName("Panel")
        area.setWidgetResizable(True)
        area.setFixedWidth(THUMB_W + 28)
        # Hidden until the first page is rendered: an empty panel is a wide
        # grey strip beside the document, which reads as a layout fault.
        area.setVisible(False)
        self._thumb_container = QWidget()
        self._thumb_layout = QVBoxLayout(self._thumb_container)
        self._thumb_layout.setContentsMargins(6, 6, 6, 6)
        self._thumb_layout.setSpacing(8)
        self._thumb_layout.addStretch(1)
        area.setWidget(self._thumb_container)
        self._thumb_queue: list[int] = []
        return area

    # --------------------------------------------------------------- pages
    def _jump(self, page: int) -> None:
        """Open at `page` (1-based), whatever the navigator's API is called.

        Qt 6.12's QPdfPageNavigator offers `jump(page, location)`; older
        bindings had `jumpToPage(page)`. Asking for the one that exists beats
        guessing and failing quietly, which is how a reader silently opens at
        page 1.
        """
        target = max(0, int(page) - 1)
        navigator = self.view.pageNavigator()
        try:
            if hasattr(navigator, "jumpToPage"):
                navigator.jumpToPage(target)
            elif hasattr(navigator, "jump"):
                navigator.jump(target, QPointF(0.0, 0.0))
            else:  # pragma: no cover - no known Qt lacks both
                log.warning("This Qt build cannot jump to a page; opening at the start.")
        except Exception:  # noqa: BLE001 - a bad page must not break the window
            log.warning("Could not jump to page %s in %s", page, self.path, exc_info=True)

    def _jump_from_edit(self) -> None:
        text = self._page_edit.text().strip()
        if not text.isdigit():
            return
        total = self.document.pageCount()
        target = max(1, min(total, int(text)))
        self._jump(target)

    def _goto_page(self, page: int) -> None:
        self._jump(page)

    def _page_changed(self, page: int) -> None:
        """Remember the page he reached (0-based from Qt, 1-based in the DB)."""
        # During teardown the navigator can fire stale values; never overwrite
        # the saved page after we have already closed.
        if self._closing:
            return
        number = int(page) + 1
        if number == self._page_saved:
            return
        self._page_saved = number
        self._page_edit.setText(str(number))
        try:
            self._db.set_study_page(self.path, self.session.subject, number)
        except Exception:  # noqa: BLE001 - never interrupt reading for a write
            log.warning("Could not remember the page.", exc_info=True)

    def current_page(self) -> int:
        return int(self.view.pageNavigator().currentPage()) + 1

    # -------------------------------------------------------------- wheel
    def _wheel_zooms(self, event: QWheelEvent) -> bool:
        """Ctrl + wheel zooms the page, and swallows the event when it does.

        Without this the wheel scrolls, which walks the page number forward
        instead: he asked for the document to grow under the pointer, and the
        page read-out moving is what he saw instead.
        """
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self._zoom_by(_ZOOM_STEP_IN if delta > 0 else _ZOOM_STEP_OUT)
        event.accept()
        return True

    # ----------------------------------------------------------------- zoom
    def _zoom_by(self, factor: float) -> None:
        self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(
            zoom_after_step(self.view.zoomFactor(), factor, _ZOOM_MIN, _ZOOM_MAX)
        )

    def _zoom_in(self) -> None:
        self._zoom_by(_ZOOM_STEP_IN)

    def _zoom_out(self) -> None:
        self._zoom_by(_ZOOM_STEP_OUT)

    def _reset_zoom(self) -> None:
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)

    def _on_zoom_factor_changed(self, _factor: float) -> None:
        # Track the fit-to-width reference so the copy path can translate mouse
        # coordinates regardless of the current zoom mode.
        if self.view.zoomMode() != QPdfView.ZoomMode.Custom:
            self._fit_zoom = self.view.zoomFactor()
            self._fit_scale = self._measure_fit_scale()
        self._zoom_label.setText(f"{round(self.view.zoomFactor() * 100)}%")
        self._persist_zoom()

    def _measure_fit_scale(self) -> float:
        """Pixels per PDF point when fit to width, derived from page 0."""
        if self.document.pageCount() == 0:
            return 1.0
        width = self.view.viewport().width()
        margins = self.view.documentMargins()
        usable = width - margins.left() - margins.right()
        page_w = self.document.pagePointSize(0).width()
        if usable <= 0 or page_w <= 0:
            return 1.0
        return usable / page_w

    def _current_scale(self) -> float:
        """Pixels per PDF point at the current zoom (fit reference scaled).

        The fit reference is measured from the viewport, so it is only right
        for the width it was measured at; a window that has been sized since
        then gets a fresh one rather than a stale scale.
        """
        if self._fit_scale is None or self._fit_width != self.view.viewport().width():
            self._fit_scale = self._measure_fit_scale()
            self._fit_zoom = self.view.zoomFactor()
            self._fit_width = self.view.viewport().width()
        if self._fit_zoom:
            return self._fit_scale * (self.view.zoomFactor() / self._fit_zoom)
        return self._fit_scale or 1.0

    # ----------------------------------------------------------- zoom store
    def _zoom_store(self) -> dict | None:
        """The per-file zoom map, or None when it cannot be read.

        None means "I could not read it", and every caller treats that as "do
        not write": a failed read used to come back as an empty dict, which
        `_persist_zoom` then wrote back over the real map with one entry in it,
        losing every other file's zoom level. A stored value that is not a dict
        is the same case - it is not a map this code understands - so it is
        None too, not an empty dict.
        """
        if not hasattr(self._db, "get_setting"):
            return None
        try:
            data = self._db.get_setting(_ZOOM_SETTING, {})
        except Exception:  # noqa: BLE001 - a broken row must not break reading
            log.warning("Could not read the stored zoom levels.", exc_info=True)
            return None
        if not isinstance(data, dict):
            log.warning("The stored zoom levels are not a map; leaving them alone.")
            return None
        return data

    def _load_zoom(self):
        store = self._zoom_store()
        if not store:
            return None
        return store.get(self.path)

    def _persist_zoom(self) -> None:
        store = self._zoom_store()
        if store is None:
            return
        if self.view.zoomMode() == QPdfView.ZoomMode.Custom:
            store[self.path] = {
                "mode": "custom",
                "percent": round(self.view.zoomFactor() * 100),
            }
        else:
            store[self.path] = {"mode": "fit"}
        try:
            self._db.set_setting(_ZOOM_SETTING, store)
        except Exception:  # noqa: BLE001 - a failed zoom save must not break reading
            log.warning("Could not remember the zoom level.", exc_info=True)

    def _apply_saved_zoom(self) -> None:
        saved = self._load_zoom()
        if saved and saved.get("mode") == "custom" and isinstance(saved.get("percent"), int):
            percent = max(20, min(600, int(saved["percent"])))
            self.view.setZoomMode(QPdfView.ZoomMode.Custom)
            self.view.setZoomFactor(percent / 100.0)
        else:
            self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)

    # ---------------------------------------------------------------- search
    def _on_search_text(self, text: str) -> None:
        text = text.strip()
        self._search_text = text
        self.search_model.setSearchString(text)
        if text and self.search_model.count() > 0:
            self._search_index = 0
            self.view.setCurrentSearchResultIndex(0)
        self._update_match_count()

    def _search_next(self) -> None:
        total = self.search_model.count()
        if total == 0:
            return
        self._search_index = wrap_index(self._search_index, total, 1)
        self.view.setCurrentSearchResultIndex(self._search_index)

    def _search_prev(self) -> None:
        total = self.search_model.count()
        if total == 0:
            return
        self._search_index = wrap_index(self._search_index, total, -1)
        self.view.setCurrentSearchResultIndex(self._search_index)

    def _on_result_index_changed(self, index: int) -> None:
        self._search_index = index
        self._update_match_count()

    def _update_match_count(self) -> None:
        total = self.search_model.count()
        if not self._search_text:
            self._match_label.setText("")
        elif total == 0:
            self._match_label.setText(tr("study.reader.no_matches"))
        else:
            self._match_label.setText(
                tr("study.reader.match_count", current=self._search_index + 1, total=total)
            )

    # ------------------------------------------------------------ selection
    def _on_doc_status(self, status) -> None:
        if status != QPdfDocument.Status.Ready:
            return
        if self._doc_state_applied:
            return
        self._doc_state_applied = True
        self._on_zoom_factor_changed(self.view.zoomFactor())
        self._apply_saved_zoom()
        self._page_total.setText(
            tr("study.reader.of", total=self.document.pageCount())
        )
        page = opening_page(self.session, self._db.get_study_page(self.path))
        self._jump(page)
        self._render_thumbnails()

    def _apply_ready_state(self) -> None:
        """Apply the ready document once, whichever signal arrives first."""
        if self.document.status() == QPdfDocument.Status.Ready:
            self._on_doc_status(self.document.status())

    def _render_thumbnails(self) -> None:
        # Spread rendering across the event loop so a big file never freezes
        # the window on open.
        self._thumb_queue = list(range(self.document.pageCount()))
        QTimer.singleShot(0, self._render_next_thumb)

    def _render_next_thumb(self) -> None:
        if not self._thumb_queue:
            return
        page = self._thumb_queue.pop(0)
        try:
            self._add_thumb(page)
        except Exception:  # noqa: BLE001 - one bad page must not stop the rest
            log.debug("Thumbnail render failed for page %s.", page, exc_info=True)
        if self._thumb_queue:
            QTimer.singleShot(0, self._render_next_thumb)

    def _add_thumb(self, page: int) -> None:
        size = self.document.pagePointSize(page)
        if size.height() <= 0 or size.width() <= 0:
            return
        h = int(round(THUMB_W * (size.height() / size.width())))
        image = self.document.render(page, QSize(THUMB_W, h))
        thumb = _Thumb(page, QPixmap.fromImage(image))
        thumb.clicked.connect(self._goto_page)
        number = QLabel(str(page + 1))
        number.setObjectName("CardSub")
        number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Insert before the trailing stretch so order stays top-to-bottom.
        self._thumb_layout.insertWidget(self._thumb_layout.count() - 1, thumb)
        self._thumb_layout.insertWidget(self._thumb_layout.count() - 1, number)
        self._thumbs.setVisible(True)

    # ------------------------------------------------------------- copy path
    def _map_to_page(self, content_x: float, content_y: float):
        """Map viewport content coordinates to (page_index, QPointF in points)."""
        scale = self._current_scale()
        if scale <= 0:
            return None, None
        vw = self.view.viewport().width()
        margins = self.view.documentMargins()
        point_sizes = [
            (
                self.document.pagePointSize(page).width(),
                self.document.pagePointSize(page).height(),
            )
            for page in range(self.document.pageCount())
        ]
        index, sx, sy = map_content_to_page(
            point_sizes,
            vw,
            margins.top(),
            margins.left(),
            margins.right(),
            self.view.pageSpacing(),
            scale,
            content_x,
            content_y,
        )
        if index is None:
            return None, None
        return index, QPointF(sx, sy)

    def _copy_selection(self) -> None:
        """Copy the text under the drag the user just made.

        Uses Qt's own text extraction (``QPdfDocument.getSelection``), which
        returns characters in logical reading order, so Arabic and other RTL
        text copy correctly. Falls back silently if the geometry cannot be
        resolved; the built-in right-click copy in QPdfView covers that case.
        """
        if self._sel_start is None or self._sel_end is None:
            return
        start_page, start_pt = self._map_to_page(self._sel_start.x(), self._sel_start.y())
        end_page, end_pt = self._map_to_page(self._sel_end.x(), self._sel_end.y())
        if start_page is None or end_page is None:
            return
        # Cross-page drags are clamped to the anchor page's bounds.
        page = start_page
        size = self.document.pagePointSize(page)
        start_pt = QPointF(
            max(0.0, min(size.width(), start_pt.x())),
            max(0.0, min(size.height(), start_pt.y())),
        )
        if end_page == page:
            end_pt = QPointF(
                max(0.0, min(size.width(), end_pt.x())),
                max(0.0, min(size.height(), end_pt.y())),
            )
        else:
            end_pt = QPointF(size.width(), size.height())
        try:
            selection = self.document.getSelection(page, start_pt, end_pt)
            if not selection.isValid():
                selection = self.document.getSelection(page, end_pt, start_pt)
            if selection.isValid():
                selection.copyToClipboard()
        except Exception:  # noqa: BLE001 - never let a copy break the reader
            log.debug("Could not copy the selected text.", exc_info=True)

    # ------------------------------------------------------------- highlight
    def _page_line_rects(self, page: int, start: QPointF, end: QPointF):
        """One tight rectangle per text line between two points on one page.

        The engine answers a selection with a single bounding rectangle, which
        over a paragraph is one box around the whole block. Asking it for a
        thin horizontal band instead gives that line's own extent, so walking
        the bands down the page returns a rectangle per line, and the highlight
        follows the words rather than boxing them.
        """
        try:
            whole = self.document.getSelection(page, start, end)
            if not whole.isValid():
                whole = self.document.getSelection(page, end, start)
            if not whole.isValid():
                return []
            box = whole.boundingRectangle()
        except Exception:  # noqa: BLE001 - a highlight must never break reading
            log.debug("Could not measure the selection.", exc_info=True)
            return []
        if box.width() <= 0 or box.height() <= 0:
            return []
        rects = []
        y = box.top()
        guard = 0
        last_bottom = float("-inf")
        while y < box.bottom() and guard < _MAX_HIGHLIGHT_LINES:
            guard += 1
            try:
                band = self.document.getSelection(
                    page,
                    QPointF(box.left(), y),
                    QPointF(box.right(), min(box.bottom(), y + 1.5)),
                )
            except Exception:  # noqa: BLE001
                break
            if band.isValid():
                line = band.boundingRectangle()
                if line.width() > 0 and line.height() > 0:
                    if line.bottom() > last_bottom + 0.1:
                        rects.append(line)
                        last_bottom = line.bottom()
                    y = max(y + 1.0, line.bottom() + 1.0)
                    continue
            # Between two lines: the gap is short, so a wider step finds the
            # next line without asking the engine about every empty band.
            y += 5.0
        if not rects:
            rects = [box]
        # The first line begins where the drag did and the last one ends there;
        # every line between them is whole.
        if len(rects) == 1:
            one = QRectF(rects[0])
            left, right = sorted((start.x(), end.x()))
            one.setLeft(max(one.left(), left))
            one.setRight(min(one.right(), right))
            rects = [one]
        else:
            first, last = QRectF(rects[0]), QRectF(rects[-1])
            first.setLeft(max(first.left(), start.x()))
            last.setRight(min(last.right(), end.x()))
            rects[0], rects[-1] = first, last
        return [(page, rect) for rect in rects if rect.width() > 0]

    def _selection_rects(self):
        """The selection as (page, rectangle in PDF points) pairs."""
        if self._sel_start is None or self._sel_end is None:
            return []
        if self._sel_start == self._sel_end or self.document.pageCount() == 0:
            return []
        (x0, y0), (x1, y1) = ordered_points(
            (self._sel_start.x(), self._sel_start.y()),
            (self._sel_end.x(), self._sel_end.y()),
        )
        start_page, start_pt = self._map_to_page(x0, y0)
        end_page, end_pt = self._map_to_page(x1, y1)
        if start_page is None or end_page is None:
            return []
        if start_page == end_page:
            return self._page_line_rects(start_page, start_pt, end_pt)
        out = []
        size = self.document.pagePointSize(start_page)
        out.extend(
            self._page_line_rects(
                start_page, start_pt, QPointF(size.width(), size.height())
            )
        )
        for page in range(start_page + 1, end_page):
            size = self.document.pagePointSize(page)
            out.extend(
                self._page_line_rects(page, QPointF(0.0, 0.0),
                                      QPointF(size.width(), size.height()))
            )
        out.extend(self._page_line_rects(end_page, QPointF(0.0, 0.0), end_pt))
        return out

    def _refresh_highlight(self) -> None:
        """Redraw the selection in the viewport, or clear it when there is none."""
        rects = self._selection_rects()
        if not rects:
            self.view.set_highlight([])
            return
        scale = self._current_scale()
        if scale <= 0:
            self.view.set_highlight([])
            return
        sizes = [
            (
                self.document.pagePointSize(page).width(),
                self.document.pagePointSize(page).height(),
            )
            for page in range(self.document.pageCount())
        ]
        margins = self.view.documentMargins()
        width = self.view.viewport().width()
        dx = self.view.horizontalScrollBar().value()
        dy = self.view.verticalScrollBar().value()
        out = []
        for page, rect in rects:
            box = page_rect_to_content(
                sizes,
                width,
                margins.top(),
                margins.left(),
                margins.right(),
                self.view.pageSpacing(),
                scale,
                page,
                (rect.x(), rect.y(), rect.width(), rect.height()),
            )
            if box is None:
                continue
            x, y, w, h = box
            out.append(QRectF(x - dx, y - dy, w, h))
        self.view.set_highlight(out, self._highlight_color())

    def _highlight_color(self) -> QColor:
        """The theme's accent, faint enough to read the text through it."""
        try:
            from app.ui.qt import theme as theme_module

            color = QColor(theme_module.active().accent)
        except Exception:  # noqa: BLE001 - a missing theme must not break a drag
            color = QColor(90, 140, 255)
        color.setAlpha(80)
        return color

    def _schedule_highlight(self) -> None:
        if not self._highlight_timer.isActive():
            self._highlight_timer.start()

    # ----------------------------------------------------------------- focus
    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Wheel and isinstance(event, QWheelEvent):
            if self._wheel_zooms(event):
                return True
        if watched is self.view.viewport():
            if event.type() == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                self._sel_start = self._to_content(event)
                self._sel_end = self._sel_start
                self.view.set_highlight([])
            elif event.type() == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if event.buttons() & Qt.MouseButton.LeftButton and self._sel_start is not None:
                    self._sel_end = self._to_content(event)
                    self._schedule_highlight()
            elif event.type() == QEvent.Type.MouseButtonRelease and isinstance(event, QMouseEvent):
                self._sel_end = self._to_content(event)
                self._refresh_highlight()
            elif event.type() in {
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonDblClick,
                QEvent.Type.MouseMove,
                QEvent.Type.Wheel,
                QEvent.Type.KeyPress,
                QEvent.Type.TouchBegin,
            }:
                self._last_interaction = self._mono()
                self._publish()
        elif event.type() in {
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseMove,
            QEvent.Type.Wheel,
            QEvent.Type.KeyPress,
            QEvent.Type.TouchBegin,
        }:
            self._last_interaction = self._mono()
            self._publish()
        return super().eventFilter(watched, event)

    def _to_content(self, event: QMouseEvent) -> QPointF:
        """Viewport-local position -> scrollable content position (px)."""
        sx = self.view.horizontalScrollBar().value()
        sy = self.view.verticalScrollBar().value()
        return QPointF(event.pos().x() + sx, event.pos().y() + sy)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        QTimer.singleShot(0, self._publish)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        # Fit-to-width follows the window, so the pixel-per-point reference has
        # to follow it too, and the highlight has to be drawn again where the
        # text now is.
        if self.view.zoomMode() != QPdfView.ZoomMode.Custom:
            self._fit_scale = self._measure_fit_scale()
            self._fit_zoom = self.view.zoomFactor()
            self._fit_width = self.view.viewport().width()
        self._refresh_highlight()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            self._publish()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        if self._probe is not None:
            self._probe.update(viewer_visible=False, window_active=False)
        # Save the page first: once _closing is set, _page_changed ignores
        # further updates so it cannot overwrite the final page with a stale one.
        self._page_changed(self.current_page() - 1)
        self._closing = True
        self.closed.emit()
        super().closeEvent(event)

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _mono() -> float:
        import time

        return time.monotonic()

    def _publish(self) -> None:
        if self._probe is not None:
            self._probe.update(
                pdf_path=self.path,
                viewer_visible=not self.isHidden(),
                window_active=self.isActiveWindow(),
                interaction_mono=self._last_interaction,
            )

    def set_browser_connected(self, connected: bool) -> None:
        """Say quietly whether the browser extension is connected right now."""
        connected = bool(connected)
        if connected == self._browser_connected:
            return
        self._browser_connected = connected
        self._browser_label.setText(
            tr("study.reader.browser_on") if connected else ""
        )

    # ------------------------------------------------------------- the strip
    def _build_strip(self) -> QWidget:
        """The one line that says what this sitting still owes him."""
        strip = QWidget()
        strip.setObjectName("ReaderStrip")
        row = QHBoxLayout(strip)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self.strip_subject = QLabel(self.session.subject)
        self.strip_subject.setObjectName("CardTitle")
        row.addWidget(self.strip_subject, 0)

        self.strip_name = QLabel(self.session.name)
        self.strip_name.setObjectName("CardSub")
        # Elided rather than wrapped: a long plan name must not push the pages
        # and the clock off the edge, and the full text stays on hover.
        self.strip_name.setSizePolicy(QSizePolicy.Policy.Ignored,
                                      QSizePolicy.Policy.Preferred)
        self.strip_name.setToolTip(self.session.name)
        row.addWidget(self.strip_name, 1)

        self.strip_pages = QLabel("")
        self.strip_pages.setObjectName("Chip")
        row.addWidget(self.strip_pages, 0)

        self.strip_position = QLabel("")
        self.strip_position.setObjectName("CardSub")
        row.addWidget(self.strip_position, 0)

        self.goto_button = QPushButton(tr("study.reader.goto_pages"))
        self.goto_button.setObjectName("Ghost")
        self.goto_button.clicked.connect(self._goto_first_required)
        self.goto_button.setVisible(False)
        row.addWidget(self.goto_button, 0)

        self.remaining_label = QLabel("")
        self.remaining_label.setObjectName("CardTitle")
        row.addWidget(self.remaining_label, 0)

        self.pause_button = QPushButton(tr("study.reader.pause"))
        self.pause_button.setObjectName("Ghost")
        self.pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_button.clicked.connect(self._toggle_pause)
        row.addWidget(self.pause_button, 0)

        self.fullscreen_button = QPushButton(tr("study.reader.windowed"))
        self.fullscreen_button.setObjectName("Ghost")
        self.fullscreen_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fullscreen_button.clicked.connect(self._toggle_fullscreen)
        row.addWidget(self.fullscreen_button, 0)

        self._required_pages = page_range_from_text(self.session.name)
        if self._required_pages:
            low, high = self._required_pages
            self.strip_pages.setText(tr("study.reader.pages", first=low, last=high))
        else:
            # No range in the name: no chip, and no invented numbers.
            self.strip_pages.setVisible(False)
        self._refresh_remaining()
        return strip

    def _toggle_pause(self) -> None:
        self.pause_toggled.emit(not self._paused)

    def set_paused(self, paused: bool) -> None:
        """Freeze the countdown and say so, on the window and in the button."""
        self._paused = bool(paused)
        self.pause_button.setText(
            tr("study.reader.resume") if self._paused else tr("study.reader.pause")
        )
        from app.ui.qt import theme as theme_module

        tokens = theme_module.active()
        self.pause_button.setStyleSheet(
            f"border: 1px solid {tokens.warn}; color: {tokens.warn};" if self._paused else ""
        )
        central = self.centralWidget()
        if central is not None:
            central.setStyleSheet(
                f"QWidget#ReaderRoot {{ border: 2px solid {tokens.warn}; }}"
                if self._paused else ""
            )
        self._refresh_remaining()

    def set_break(self, remaining_seconds: int | None) -> None:
        """The break he is on, or None when he is studying."""
        self._break_remaining = remaining_seconds
        self._refresh_remaining()

    def _refresh_remaining(self) -> None:
        if self._paused:
            text = tr("study.reader.paused",
                      duration=format_duration(self._remaining_seconds))
        elif self._break_remaining is not None:
            text = tr("study.reader.on_break",
                      duration=format_duration(self._break_remaining))
        else:
            text = tr("study.left", duration=format_duration(self._remaining_seconds))
        self.remaining_label.setText(text)

    def _update_position(self, page: int) -> None:
        """Where he is against the pages this sitting requires."""
        number = int(page) + 1
        if not self._required_pages:
            self.strip_position.setText(tr("study.reader.page_only", page=number))
            self.goto_button.setVisible(False)
            return
        low, high = self._required_pages
        if number < low:
            self.strip_position.setText(tr("study.reader.page_before", page=number))
            self.goto_button.setVisible(True)
        elif number > high:
            self.strip_position.setText(tr("study.reader.page_after", page=number))
            self.goto_button.setVisible(True)
        else:
            self.strip_position.setText(tr("study.reader.page_inside", page=number))
            self.goto_button.setVisible(False)

    def _goto_first_required(self) -> None:
        if self._required_pages:
            self._jump(self._required_pages[0] - 1)

    # ------------------------------------------------------------ fullscreen
    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self.fullscreen_button.setText(
            tr("study.reader.windowed") if self.isFullScreen()
            else tr("study.reader.fullscreen")
        )

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if not self._opened_fullscreen:
            self._opened_fullscreen = True
            # Fullscreen by default: a sitting is a sitting, and the reader is
            # the only thing that should be on the screen. Escape, F11 and the
            # button all leave it, so he is never trapped in it.
            self.showFullScreen()
            self.fullscreen_button.setText(tr("study.reader.windowed"))

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.showNormal()
            self.fullscreen_button.setText(tr("study.reader.fullscreen"))
            return
        if event.key() == Qt.Key.Key_F11:
            self._toggle_fullscreen()
            return
        super().keyPressEvent(event)

    def set_remaining(self, remaining_seconds: int) -> None:
        self._remaining_seconds = max(0, int(remaining_seconds))
        self._refresh_remaining()
        self.status_label.setText(
            f"{tr('study.left', duration=format_duration(remaining_seconds))} · "
            f"{tr('study.col_subject')}: {self.session.subject}"
        )


class _Thumb(QLabel):
    """A clickable page thumbnail. Clicking it jumps the reader to that page."""

    clicked = Signal(int)

    def __init__(self, page: int, pixmap: QPixmap) -> None:
        super().__init__()
        self._page = page
        self.setPixmap(pixmap)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        self.clicked.emit(self._page)
        super().mousePressEvent(event)
