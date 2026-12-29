"""Icons: the ones drawn here, and the real ones a target brings with it.

The drawn icons are the app's own identity (tray, window). `IconCache` is for
the rule rows: a website's favicon as the browser reported it, or an
executable's own icon, both cached under the profile. Nothing is fetched.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import queue
import threading
import urllib.request
from pathlib import Path

from PySide6.QtCore import QFileInfo, QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QIcon, QPainter, QPen,
                           QPixmap)
from PySide6.QtWidgets import QFileIconProvider

from app.config.settings import profile_dir
from app.ui.qt.theme import TRAY_ICON_COLORS

log = logging.getLogger(__name__)


def nav_pixmap(kind: str, color: str, size: int = 18) -> QPixmap:
    """One sidebar glyph, drawn in `color`.

    Drawn rather than shipped as assets: a nav icon has to be the sidebar's
    own colour in every theme (dim when the page is closed, white on the blue
    pill when it is open), and a bitmap would have to be recoloured anyway.
    """
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    ink = QColor(color)
    pen = QPen(ink, max(1.4, size * 0.09))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    s = float(size)

    if kind == "dashboard":
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        gap = s * 0.14
        cell = (s - 2 * s * 0.16 - gap) / 2
        for row in range(2):
            for column in range(2):
                painter.drawRoundedRect(
                    QRectF(s * 0.16 + column * (cell + gap),
                           s * 0.16 + row * (cell + gap), cell, cell),
                    cell * 0.32, cell * 0.32,
                )
    elif kind == "day":                 # a day as a line: one stretch, one gap
        painter.drawLine(QPointF(s * 0.14, s * 0.5), QPointF(s * 0.86, s * 0.5))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        painter.drawRoundedRect(QRectF(s * 0.16, s * 0.36, s * 0.26, s * 0.28),
                                s * 0.06, s * 0.06)
        painter.drawRoundedRect(QRectF(s * 0.58, s * 0.36, s * 0.26, s * 0.28),
                                s * 0.06, s * 0.06)
    elif kind == "stats":               # three bars, shortest first
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        for index, height in enumerate((0.30, 0.52, 0.74)):
            painter.drawRoundedRect(
                QRectF(s * (0.18 + index * 0.24), s * (0.86 - height),
                       s * 0.16, s * height),
                s * 0.04, s * 0.04,
            )
    elif kind == "sessions":            # a clock face
        radius = s * 0.34
        painter.drawEllipse(QRectF(s / 2 - radius, s / 2 - radius,
                                   radius * 2, radius * 2))
        painter.drawLine(QPointF(s / 2, s / 2), QPointF(s / 2, s / 2 - radius * 0.55))
        painter.drawLine(QPointF(s / 2, s / 2),
                         QPointF(s / 2 + radius * 0.45, s / 2 + radius * 0.18))
    elif kind == "reports":             # three bars
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        width = s * 0.15
        base = s * 0.84
        for index, height in enumerate((0.34, 0.58, 0.44)):
            painter.drawRoundedRect(
                QRectF(s * 0.16 + index * (width + s * 0.15), base - s * height,
                       width, s * height), width * 0.4, width * 0.4)
    elif kind == "rules":               # a list: bullets and lines
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        for index in range(3):
            painter.drawEllipse(QPointF(s * 0.2, s * (0.26 + index * 0.24)),
                                s * 0.06, s * 0.06)
        painter.setPen(pen)
        for index in range(3):
            y = s * (0.26 + index * 0.24)
            painter.drawLine(QPointF(s * 0.38, y), QPointF(s * 0.84, y))
    elif kind == "settings":            # two sliders
        for index, knob in enumerate((0.34, 0.62)):
            y = s * (0.3 + index * 0.4)
            painter.drawLine(QPointF(s * 0.14, y), QPointF(s * 0.86, y))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(ink))
            painter.drawEllipse(QPointF(s * knob, y), s * 0.11, s * 0.11)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
    elif kind == "guide":               # a question mark in a ring
        radius = s * 0.36
        painter.drawEllipse(QRectF(s / 2 - radius, s / 2 - radius,
                                   radius * 2, radius * 2))
        painter.drawArc(QRectF(s * 0.34, s * 0.28, s * 0.32, s * 0.3),
                        30 * 16, 250 * 16)
        painter.drawLine(QPointF(s / 2, s * 0.52), QPointF(s / 2, s * 0.62))
        painter.drawPoint(QPointF(s / 2, s * 0.72))
    elif kind == "theme":               # a half-filled disc
        painter.drawEllipse(QRectF(s * 0.15, s * 0.15, s * 0.7, s * 0.7))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        painter.drawPie(QRectF(s * 0.15, s * 0.15, s * 0.7, s * 0.7),
                        90 * 16, 180 * 16)
    elif kind == "language":            # a globe
        radius = s * 0.36
        painter.drawEllipse(QRectF(s / 2 - radius, s / 2 - radius,
                                   radius * 2, radius * 2))
        painter.drawEllipse(QRectF(s * 0.37, s * 0.14, s * 0.26, s * 0.72))
        painter.drawLine(QPointF(s * 0.14, s / 2), QPointF(s * 0.86, s / 2))
    painter.end()
    return pix


def nav_icon(kind: str, off: str, on: str, size: int = 18) -> QIcon:
    """A sidebar icon: dim when its page is closed, white on the blue pill."""
    icon = QIcon()
    icon.addPixmap(nav_pixmap(kind, off, size), QIcon.Normal, QIcon.Off)
    icon.addPixmap(nav_pixmap(kind, off, size), QIcon.Active, QIcon.Off)
    for mode in (QIcon.Normal, QIcon.Active, QIcon.Selected):
        icon.addPixmap(nav_pixmap(kind, on, size), mode, QIcon.On)
    return icon


def app_icon(size: int = 128, role: str = "ok", badge: str = "") -> QIcon:
    """A rounded square with a clock face (and an optional status dot)."""
    return QIcon(pixmap(size, role=role, badge=badge))


def pixmap(size: int = 64, *, role: str = "ok", badge: str = "") -> QPixmap:
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)

    base = QColor(TRAY_ICON_COLORS.get(role, TRAY_ICON_COLORS["ok"]))
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(base))
    margin = size * 0.06
    painter.drawRoundedRect(
        QRectF(margin, margin, size - 2 * margin, size - 2 * margin),
        size * 0.22, size * 0.22,
    )

    # clock face
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor(255, 255, 255, 235), max(1.4, size * 0.075)))
    radius = size * 0.28
    painter.drawEllipse(QRectF(size / 2 - radius, size / 2 - radius, radius * 2, radius * 2))
    # hands (10:10)
    painter.drawLine(
        int(size / 2), int(size / 2), int(size / 2), int(size / 2 - radius * 0.6)
    )
    painter.drawLine(
        int(size / 2), int(size / 2),
        int(size / 2 + radius * 0.5), int(size / 2 + radius * 0.28),
    )

    if badge:
        font = QFont()
        font.setBold(True)
        font.setPixelSize(int(size * 0.42))
        painter.setFont(font)
        painter.setPen(QPen(QColor(255, 255, 255)))
        painter.drawText(
            QRectF(0, size * 0.52, size, size * 0.42),
            Qt.AlignHCenter | Qt.AlignVCenter, badge,
        )
    painter.end()
    return pix


# --------------------------------------------------------------- real icons
class IconCache:
    """The target's own icon, cached in the profile.

    Website icons arrive from the extension as a data: URL (the browser reads
    the favicon of the tab it is already on, so nothing is fetched by the
    agent). Application icons are read from the executable with Qt's
    QFileIconProvider. Both are written to `icons/` under the profile, keyed by
    target, so a restart reads a file instead of re-reading the executable, and
    a changed icon replaces it. Nothing is invented: a target with no icon gets
    the rule's initial from the widget, never a stand-in brand mark.
    """

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or (profile_dir() / "icons")
        self._memory: dict[str, QPixmap] = {}

    def _file(self, key: str) -> Path:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return self.directory / f"{digest}.png"

    def get(self, key: str) -> QPixmap | None:
        if key in self._memory:
            return self._memory[key]
        path = self._file(key)
        if path.is_file():
            pixmap = QPixmap(str(path))
            if not pixmap.isNull():
                self._memory[key] = pixmap
                return pixmap
        return None

    def _store(self, key: str, pixmap: QPixmap | None) -> QPixmap | None:
        if pixmap is None or pixmap.isNull():
            return None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            pixmap.save(str(self._file(key)), "PNG")
        except OSError:
            log.debug("Could not cache the icon for %s.", key, exc_info=True)
        self._memory[key] = pixmap
        return pixmap

    def store_data_url(self, key: str, data_url: str) -> QPixmap | None:
        """A browser's favicon, already validated as an inline image."""
        if not data_url:
            return None
        _, _, payload = data_url.partition(",")
        try:
            raw = base64.b64decode(payload, validate=False)
        except (ValueError, binascii.Error):
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(raw):
            return None
        return self._store(key, pixmap)

    def store_bytes(self, key: str, data: bytes) -> QPixmap | None:
        """An image the app fetched itself (a site's own favicon)."""
        if not data:
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            return None
        return self._store(key, pixmap)

    def store_executable(self, key: str, executable_path: str) -> QPixmap | None:
        """The executable's own icon, as Windows draws it."""
        if not executable_path:
            return None
        path = Path(executable_path)
        if not path.is_file():
            return None
        try:
            icon = QFileIconProvider().icon(QFileInfo(str(path)))
        except Exception:  # noqa: BLE001 - a missing shell is not an error here
            log.debug("No icon provider for %s.", executable_path, exc_info=True)
            return None
        if icon.isNull():
            return None
        return self._store(key, icon.pixmap(64, 64))


def resolve_executable(target: str, running: dict[str, str] | None = None) -> str:
    """The full path of a rule's target, or "" when it cannot be resolved.

    A rule may already hold a full path (picked with Browse); otherwise the
    running process table answers. Nothing is guessed: an executable that is
    neither on disk at the given path nor running has no path, and the caller
    keeps the letter fallback.
    """
    text = (target or "").strip().strip('"')
    if not text:
        return ""
    candidate = Path(text)
    if candidate.is_file():
        return str(candidate)
    name = text.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not name:
        return ""
    for exe_name, path in (running or {}).items():
        if exe_name == name and path:
            return path
    return ""


def executable_icon_key(path: str, target: str = "") -> str:
    """The cache key for an executable's icon: its path, not its name.

    Two builds can share an image name (a PBE client, a portable copy, two
    versions of the same app) and each has its own icon, so the path is what
    the cache is keyed on. A target with no resolvable path falls back to its
    name, which at least keeps one entry per rule.
    """
    if path:
        # One spelling per file: separators normalised, runs collapsed, case
        # folded. Without the collapse, `C:\\Tools\\app.exe` and
        # `c:/tools/app.exe` were two entries for one file.
        normalised = path.replace(chr(92), "/").lower()
        while "//" in normalised:
            normalised = normalised.replace("//", "/")
        return f"exe:{normalised}"
    return f"exe:{(target or '').lower()}"


def running_executable_paths() -> dict[str, str]:
    """Image name (lowercase) -> full path, for what is running right now."""
    try:
        import psutil
    except ImportError:  # pragma: no cover - psutil is a hard dependency
        return {}
    out: dict[str, str] = {}
    for process in psutil.process_iter(["exe"]):
        try:
            path = process.info.get("exe") or ""
        except (psutil.Error, OSError):  # pragma: no cover - races are normal
            continue
        if not path:
            continue
        name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
        out.setdefault(name, path)
    return out


class FaviconFetcher:
    """Fetch a site's own `/favicon.ico`, off the UI thread, and cache it.

    Privacy is the point of doing this here rather than through a favicon
    service: the only request is to the domain being limited. No list of the
    sites someone watches ever leaves the machine, and nothing is fetched for a
    target that already has an icon.

    Two worker threads, a bounded read, a short timeout, and results handed
    back through `poll()` on the UI thread: no caller ever waits on the network.
    """

    MAX_BYTES = 256 * 1024
    TIMEOUT = 6.0
    USER_AGENT = "TimeManager/1.7 (favicon; local only)"

    def __init__(self, cache: IconCache) -> None:
        self.cache = cache
        self._queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
        self._results: "queue.Queue[tuple[str, bytes]]" = queue.Queue()
        self._inflight: set[str] = set()
        self._seen: set[str] = set()
        self._lock = threading.Lock()
        self._stopped = False
        self._threads = [
            threading.Thread(target=self._work, name=f"favicon-{index}", daemon=True)
            for index in range(2)
        ]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        """Stop the workers and let them go.

        They are daemons blocked on a queue, so a run that builds a window and
        walks away leaves two live threads behind for every window it built.
        On 26 Dec that was 98 threads by the end of the suite, and the run died
        in a native crash. Idempotent, and safe to call from a destroyed
        signal: nothing here touches Qt.
        """
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        for _ in self._threads:
            self._queue.put(None)
        for thread in self._threads:
            thread.join(timeout)
        self._threads = []

    # ------------------------------------------------------------------ api
    def request(self, key: str, domain: str) -> None:
        """Ask for one site's icon, at most once per run per target."""
        if self._stopped:
            return
        domain = (domain or "").strip().lower()
        if not domain or "." not in domain:
            return
        if self.cache.get(key) is not None:
            return
        with self._lock:
            if key in self._inflight or key in self._seen:
                return
            self._seen.add(key)
            self._inflight.add(key)
        self._queue.put((key, domain))

    def busy(self) -> bool:
        with self._lock:
            return bool(self._inflight)

    def poll(self) -> list[tuple[str, QPixmap]]:
        """Icons that arrived since the last call, ready to paint."""
        out: list[tuple[str, QPixmap]] = []
        while True:
            try:
                key, data = self._results.get_nowait()
            except queue.Empty:
                return out
            pixmap = self.cache.store_bytes(key, data)
            if pixmap is not None:
                out.append((key, pixmap))

    # -------------------------------------------------------------- workers
    def _work(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:      # stop(): the worker's turn is over
                return
            key, domain = item
            data = b""
            try:
                data = self._download(domain)
            except Exception:  # noqa: BLE001 - offline is a normal state
                log.debug("No favicon from %s.", domain, exc_info=True)
            with self._lock:
                self._inflight.discard(key)
            if data:
                self._results.put((key, data))

    def _download(self, domain: str) -> bytes:
        request = urllib.request.Request(
            f"https://{domain}/favicon.ico", headers={"User-Agent": self.USER_AGENT}
        )
        with urllib.request.urlopen(request, timeout=self.TIMEOUT) as response:
            return response.read(self.MAX_BYTES)
