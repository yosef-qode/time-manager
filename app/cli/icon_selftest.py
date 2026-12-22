"""`--icon-selftest`: prove this build can read a real executable's icon.

The rule rows show an app's own icon, extracted from the executable with
Qt's shell icon provider and cached under the profile. That path cannot be
exercised by a unit test on a build machine without a Windows shell, and a
screenshot from Linux would only ever prove the letter fallback renders. So
the frozen Windows build runs this instead:

* it takes a real executable (the frozen `TimeManager.exe` itself),
* extracts its icon and asserts it is a real image, not an empty one,
* asserts the icon was written to the cache directory and reads back from it,
* extracts a second, different executable and asserts the two icons differ,
  which is what catches a provider that silently hands back one generic mark.

On a platform without Windows shell icons it prints that it skipped, and why,
and exits 0: the machinery is checked, the real icon is explicitly not claimed.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def _image_bytes(pixmap) -> bytes:
    """The pixels as raw RGBA, for comparing two icons.

    The format is named through the enum, not by number: `convertToFormat(4)`
    raised a TypeError on Windows, where the binding wants a QImage.Format, and
    because this line only runs on Windows the Linux suite never saw it.
    """
    from PySide6.QtGui import QImage

    image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    return bytes(image.constBits())


def run_icon_selftest() -> int:
    """0 when the build can extract and cache a real executable icon."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])

    from app.ui.qt.icons import (IconCache, executable_icon_key,
                                 resolve_executable)

    print(f"icon selftest: {sys.platform}")

    windows = sys.platform.startswith("win")
    if not windows:
        # Honest about the limit: this machine's icon provider returns a
        # generic document mark for a binary, not the icon Windows draws for
        # the same file, so extracting one here would prove nothing about his
        # machine. The Windows build gate runs the real check.
        print("icon selftest skipped: no Windows shell icons on this platform, "
              "so a real executable icon cannot be verified here")
        return 0

    candidates = [Path(sys.executable)]
    windir = os.environ.get("WINDIR", r"C:\Windows")
    candidates.append(Path(windir) / "System32" / "notepad.exe")
    found = [path for path in candidates if path.is_file()]
    if len(found) < 2:
        print(f"icon selftest FAILED: need two real executables, found {found}")
        return 1

    cache_dir = Path(tempfile.mkdtemp(prefix="tm-icons-"))
    cache = IconCache(cache_dir)
    icons = []
    for path in found[:2]:
        key = executable_icon_key(str(path))
        pixmap = cache.store_executable(key, str(path))
        if pixmap is None or pixmap.isNull() or pixmap.width() == 0:
            print(f"icon selftest FAILED: no icon extracted from {path}")
            return 1
        stored = cache._file(key)
        if not stored.is_file():
            print(f"icon selftest FAILED: the icon for {path} was not cached")
            return 1
        again = IconCache(cache_dir).get(key)
        if again is None or again.isNull():
            print(f"icon selftest FAILED: the cached icon for {path} did not read back")
            return 1
        print(f"  {path.name}: {pixmap.width()}x{pixmap.height()}px, cached and read back")
        icons.append(pixmap)

    if _image_bytes(icons[0]) == _image_bytes(icons[1]):
        print("icon selftest FAILED: two different executables gave the same icon "
              "(the provider is handing back one generic mark)")
        return 1

    print("icon selftest ok: real executable icons extract, differ and cache")
    return 0
