"""Pick up a profile that ended up outside the user's data folder.

The profile belongs in `%APPDATA%\\TimeManager`. It has not always been there
in practice: a stored database path, an old launcher that passed `--db`, or a
build that ran from a folder someone kept a copy of can leave a real profile
sitting next to an exe or inside a staged update folder. When that happens the
app starts on an empty profile and looks like it forgot everything - his rules,
his plan, his sittings, his answers.

So before the database is opened, if the profile it is about to use does not
exist yet, look for one that does. Adoption is a copy, never a move: the
original stays where it was, so nothing is destroyed by a wrong guess. It
happens once per profile (a marker file next to the database records it) and it
is logged, because a profile appearing out of an old folder is something he
should be able to see in the log if he ever asks.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

__all__ = ["candidate_profiles", "adopt_stray_profile"]

log = logging.getLogger(__name__)

#: The name the database always has, wherever it ended up.
DB_NAME = "timemanager.db"
#: Written next to the adopted database so it happens once, not every launch.
MARKER = ".adopted-from"


def _staged_roots() -> list[Path]:
    """Folders an in-app update may have unpacked a build into."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if not base:
        base = str(Path.home() / ".local" / "share")
    root = Path(base) / "TimeManager" / "updates"
    try:
        return [child for child in root.iterdir() if child.is_dir()]
    except OSError:
        return []


def _recorded_previous_folder() -> Path | None:
    """The folder the app last ran from, if it kept a note of it."""
    try:
        from app.config.settings import app_dir

        note = app_dir() / "last_exe_path"
        text = note.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if not text:
        return None
    try:
        return Path(text).parent
    except (OSError, ValueError):
        return None


def candidate_profiles(*, extra: list[Path] | None = None) -> list[Path]:
    """Every place a real profile could be sitting, newest first."""
    from app.resources import executable_dir

    folders: list[Path] = []
    if extra:
        folders.extend(extra)
    folders.append(executable_dir())
    previous = _recorded_previous_folder()
    if previous is not None:
        folders.append(previous)
    folders.extend(_staged_roots())

    found: list[tuple[float, Path]] = []
    seen: set[str] = set()
    for folder in folders:
        for candidate in (folder / DB_NAME, folder / "TimeManager" / DB_NAME):
            try:
                key = str(candidate.resolve())
            except OSError:
                continue
            if key in seen or not candidate.is_file():
                continue
            seen.add(key)
            try:
                found.append((candidate.stat().st_mtime, candidate))
            except OSError:
                continue
    found.sort(key=lambda item: item[0], reverse=True)
    return [path for _stamp, path in found]


def adopt_stray_profile(db_path: Path, *, extra: list[Path] | None = None) -> Path | None:
    """Copy a stray profile into `db_path` when there is nothing there yet.

    Returns the file it copied from, or None when there was nothing to adopt -
    which is the normal case, not an error.
    """
    target = Path(db_path)
    try:
        if target.exists() and target.stat().st_size > 0:
            return None
        if (target.parent / MARKER).exists():
            return None
    except OSError:
        return None

    candidates = [
        path for path in candidate_profiles(extra=extra)
        if str(path) != str(target)
    ]
    if not candidates:
        return None

    source = candidates[0]
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        (target.parent / MARKER).write_text(str(source), encoding="utf-8")
    except OSError:
        log.warning("Could not adopt the profile at %s.", source, exc_info=True)
        return None
    log.info("Adopted the profile from %s into %s.", source, target)
    return source
