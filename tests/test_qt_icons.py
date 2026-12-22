"""Rule-row icons: the target's real one, cached, with an honest fallback.

A website icon arrives from the extension as a data: URL; an executable icon
is read from the running process's own file. Neither path fetches anything,
and a target with no icon keeps the row's initial instead of a stand-in mark.
"""

import base64
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")

from PySide6.QtCore import QBuffer, QByteArray, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPixmap  # noqa: E402

from app.ui import viewmodel  # noqa: E402
from app.ui.qt.demo import demo_service  # noqa: E402
from app.ui.qt.icons import IconCache  # noqa: E402
from app.ui.qt.main_window import MainWindow  # noqa: E402


def png_data_url(colour: str = "#2F6BFF", size: int = 16) -> str:
    """A tiny real PNG, base64 encoded, the way the extension sends one."""
    pixmap = QPixmap(size, size)
    pixmap.fill(QColor(colour))
    data = QByteArray()  # must outlive the QBuffer: Qt writes into it
    buffer = QBuffer(data)
    buffer.open(QBuffer.WriteOnly)
    assert pixmap.save(buffer, "PNG")
    payload = bytes(buffer.data().toBase64()).decode("ascii")
    return f"data:image/png;base64,{payload}"


@pytest.fixture()
def service(qapp):
    svc = demo_service()
    svc.start()
    yield svc
    svc.stop(backup=False)


@pytest.fixture()
def window(qapp, service):
    win = MainWindow(service, tray=None)
    win.icons = IconCache(service.db_path.parent / "icons")
    win.show()
    yield win
    win.close()


# ------------------------------------------------------------------ the cache
def test_a_browser_icon_is_stored_and_read_back_from_disk(qapp, tmp_path):
    first = IconCache(tmp_path / "icons")
    stored = first.store_data_url("web:youtube.com", png_data_url())
    assert stored is not None and not stored.isNull()

    # A restart is a new cache over the same profile directory.
    again = IconCache(tmp_path / "icons")
    assert again.get("web:youtube.com") is not None
    assert again.get("web:unknown.example") is None


def test_a_broken_or_empty_payload_stores_nothing(qapp, tmp_path):
    cache = IconCache(tmp_path / "icons")
    assert cache.store_data_url("web:x", "") is None
    assert cache.store_data_url("web:x", "data:image/png;base64,bm90YW5pbWFnZQ==") is None
    assert cache.get("web:x") is None
    assert cache.store_executable("exe:discord.exe", "") is None
    assert not (tmp_path / "icons").exists()


def test_an_executable_icon_comes_from_the_file_itself(qapp, tmp_path):
    cache = IconCache(tmp_path / "icons")
    # The interpreter running these tests is a real executable with a real icon
    # on Windows; elsewhere Qt may have none, which must stay a clean None.
    icon = cache.store_executable("exe:python", os.sys.executable)
    if icon is not None:
        assert not icon.isNull()


# ---------------------------------------------------------------- the window
def test_a_website_rule_paints_the_favicon_the_browser_reported(window, service):
    snapshot = service.snapshot()
    rows = viewmodel.rule_rows(snapshot)
    web_row = next(row for row in rows if row.is_website)
    snapshot.web_icons = {web_row.target: png_data_url()}

    window.service.snapshot = lambda: snapshot
    window.refresh()

    glyph = window.cards[web_row.rule_id].glyph
    assert glyph.pixmap() is not None and not glyph.pixmap().isNull()
    assert glyph.text() == ""


def test_a_rule_without_an_icon_keeps_its_initial(window, service):
    snapshot = service.snapshot()
    rows = viewmodel.rule_rows(snapshot)
    web_row = next(row for row in rows if row.is_website)
    snapshot.web_icons = {}

    window.service.snapshot = lambda: snapshot
    window.refresh()

    glyph = window.cards[web_row.rule_id].glyph
    assert glyph.pixmap().isNull()
    assert glyph.text() == (web_row.title or web_row.name)[:1].upper()


def test_a_row_keeps_its_icon_when_the_browser_reports_none_next_time(window, service):
    snapshot = service.snapshot()
    rows = viewmodel.rule_rows(snapshot)
    web_row = next(row for row in rows if row.is_website)

    snapshot.web_icons = {web_row.target: png_data_url()}
    window.service.snapshot = lambda: snapshot
    window.refresh()
    first = window.cards[web_row.rule_id].glyph.pixmap()
    assert not first.isNull()

    snapshot.web_icons = {}
    window.refresh()
    again = window.cards[web_row.rule_id].glyph.pixmap()
    assert not again.isNull(), "the cached icon is still the target's own"


# ------------------------------------------- executable icons (path-keyed)
def test_the_executable_icon_is_keyed_by_its_path_not_its_name():
    """Two builds can share an image name; each keeps its own icon."""
    from app.ui.qt.icons import executable_icon_key

    one = executable_icon_key(r"C:\\Games\\PBE\\League of Legends.exe")
    two = executable_icon_key(r"C:\\Riot Games\\League of Legends.exe")
    assert one != two
    # The same file written two ways is the same entry, or the cache would
    # grow a copy per spelling.
    one_way = executable_icon_key(r"C:\\Tools\\app.exe")
    other_way = executable_icon_key("c:/tools/APP.EXE")
    assert one_way == other_way


def test_a_target_resolves_to_its_path_or_to_nothing():
    """A path that exists resolves; a bare name resolves through the running
    table; anything else resolves to nothing and keeps the letter.

    The file is the interpreter running this test, not a fixed POSIX path: the
    first version of this test hard-coded `/usr/bin/ls` and failed the Windows
    gate for a reason that had nothing to do with the code under test.
    """
    import sys
    from pathlib import Path

    from app.ui.qt.icons import resolve_executable

    real = str(Path(sys.executable).resolve())
    assert Path(real).is_file()
    assert resolve_executable(real) == real
    name = Path(real).name.lower()
    assert resolve_executable(name, {name: real}) == real
    assert resolve_executable("nothing-here.exe") == ""
    assert resolve_executable("") == ""


def test_an_executable_icon_caches_on_disk_and_reads_back(qapp, tmp_path):
    """What the Windows path relies on, exercised with a real file here.

    The icon *content* is only the shell's on Windows; the machinery around it
    - extract, write to the profile, read back without touching the file again
    - is the same everywhere, and that is what this holds.
    """
    import sys
    from pathlib import Path

    from app.ui.qt.icons import IconCache, executable_icon_key

    # A real executable on whichever platform is running: on Windows this is a
    # genuine shell icon, on Linux a generic one. Both must extract, cache and
    # read back, and the Windows gate is where the real icon is proven.
    target = str(Path(sys.executable).resolve())
    key = executable_icon_key(target)
    cache = IconCache(tmp_path / "icons")
    first = cache.store_executable(key, target)
    assert first is not None and not first.isNull()
    assert cache._file(key).is_file()
    fresh = IconCache(tmp_path / "icons")
    again = fresh.get(key)
    assert again is not None and again.width() == first.width()


def test_the_icon_selftest_is_honest_about_its_platform(capsys):
    """The gate script greps this output: ok on native Windows, skipped elsewhere.

    It must say one of the two and never nothing: a silent pass is how a build
    that cannot read a real icon would ship. Every assertion carries the
    selftest's own words, because a bare `assert code == 0` is what hid which
    of its exits it took on the 1.7.1 Windows gate.
    """
    import sys

    from app.cli.icon_selftest import run_icon_selftest

    code = run_icon_selftest()
    printed = capsys.readouterr().out
    assert code == 0, printed

    from PySide6.QtGui import QGuiApplication

    native = sys.platform.startswith("win") and QGuiApplication.platformName() == "windows"
    if native:
        assert "icon selftest ok" in printed, printed
    else:
        assert "skipped" in printed, printed


def test_the_selftest_skips_windows_without_the_windows_platform(monkeypatch, capsys):
    """Windows under offscreen is a skip, not a failure.

    The offscreen platform has no file icon, so Qt's QFileIconProvider falls
    back to one generic QStyle::SP_FileIcon for every file and the "two icons
    differ" comparison would fail on a build that is fine. That is exactly what
    failed the 1.7.1 Windows gate. The branch is driven here by pretending to
    be Windows, so it runs on a machine with no Windows shell at all.
    """
    import sys

    from app.cli import icon_selftest

    monkeypatch.setattr(sys, "platform", "win32")
    code = icon_selftest.run_icon_selftest()
    printed = capsys.readouterr().out
    assert code == 0, printed
    assert "skipped" in printed, printed
    assert "platform" in printed, printed


def test_the_icon_comparison_reads_pixels_on_every_platform(qapp):
    """`_image_bytes` is the Windows-only comparison, so its signature is
    checked here: it used to pass an int where the binding wants QImage.Format,
    and nothing on Linux ever ran that line."""
    from PySide6.QtGui import QPixmap

    from app.cli.icon_selftest import _image_bytes

    pixmap = QPixmap(4, 4)
    pixmap.fill()
    data = _image_bytes(pixmap)
    assert len(data) == 4 * 4 * 4  # RGBA, four bytes per pixel
