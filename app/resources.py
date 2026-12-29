"""Resource locations that work from source *and* from a PyInstaller bundle.

PyInstaller (one-folder mode) extracts data files under a `_internal`
directory next to the executable and exposes it as `sys._MEIPASS` at runtime.
Everything that ships as data (the browser-extension folder, the app icon)
must therefore be resolved through this module instead of relative paths,
which only work when running from a source checkout.
"""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path

log = logging.getLogger(__name__)


def is_frozen() -> bool:
    """True when running from a PyInstaller-built executable."""
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """The folder the bundled data files live in (read-only)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    # app/resources.py -> project root
    return Path(__file__).resolve().parents[1]


def executable_dir() -> Path:
    """Folder holding the running executable (source: the project root)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def extension_dir() -> Path:
    """The unpacked browser extension (Chrome/Edge -> 'Load unpacked')."""
    return bundle_dir() / "browser-extension"


def stable_extension_dir() -> Path:
    """Where the extension lives for good: the app data dir, not the bundle.

    Chrome loads an unpacked extension from whatever folder he pointed it at
    once, and a bundle path moves with every update (a new versioned folder, or
    a staged build under the updates root). Keeping one fixed copy in the
    profile means the folder he loaded is always the current files, and a
    Reload in chrome://extensions is all he ever needs.
    """
    from app.config.settings import profile_dir

    return profile_dir() / "browser-extension"


def sync_extension() -> Path | None:
    """Copy the shipped extension into the stable folder, every launch.

    Returns the folder, or None when this build carries no extension data (a
    source checkout without the folder, which is not an error worth failing a
    launch over). The shipped files are the source of truth: the stable copy is
    overwritten, never merged, so a removed file disappears there too.
    """
    source = extension_dir()
    target = stable_extension_dir()
    if not (source / "manifest.json").is_file():
        return None
    try:
        target.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            if item.is_dir():
                shutil.copytree(item, target / item.name, dirs_exist_ok=True)
            elif item.is_file():
                shutil.copy2(item, target / item.name)
    except OSError:
        log.warning("Could not refresh the browser extension folder.", exc_info=True)
        return target
    return target


def extension_version(folder: Path | None = None) -> str:
    """The version written in the extension's manifest (the stable copy first)."""
    import json

    for candidate in (folder, stable_extension_dir(), extension_dir()):
        if candidate is None:
            continue
        manifest = Path(candidate) / "manifest.json"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        version = str(data.get("version") or "")
        if version:
            return version
    return ""


def app_icon_path() -> Path:
    """Windows executable icon asset (may not exist; the spec handles that)."""
    return bundle_dir() / "assets" / "app.ico"


def rain_loop_path() -> Path:
    """The built-in study sound: a seamless rain loop (CC0, see CREDITS.md).

    Shipped as PCM WAV rather than a compressed format on purpose: the first
    sample a player decodes is the first audio sample, so a gapless loop has
    nothing to trim. The spec bundles `assets/` for exactly this file.
    """
    return bundle_dir() / "assets" / "rain-loop.wav"


def study_questions_path() -> Path:
    """The question bank shipped with the build (may not exist in a dev tree)."""
    return bundle_dir() / "assets" / "study-questions.json"
