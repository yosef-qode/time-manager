"""Notice a newer build and stage it, without touching the running app.

The build workflow publishes two files next to every build:

    version.json                      version, url, sha256, size, commit, built
    TimeManager-windows-portable.zip  the app itself

both under a release whose address never changes, so this module needs no API,
no token and no account: one GET of a small JSON file, and only if the user
says yes, one GET of the zip.

Qt-free and thread-free on purpose. The UI calls `fetch_feed` from a worker
thread, compares with `is_newer`, and calls `download` then `stage` only when
the user presses the button. Swapping the staged build in is the next launch's
job, not this module's: a running exe cannot replace its own folder on Windows.

Nothing here ever raises on a bad network: every failure comes back as
`UpdateError`, which the UI turns into one short sentence or into silence.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "FEED_URL",
    "ASSET_URL",
    "ReleaseInfo",
    "UpdateError",
    "download",
    "fetch_feed",
    "is_newer",
    "parse_feed",
    "parse_version",
    "stage",
    "staged_launch_target",
    "PAYLOAD_DIR",
    "discard_staged",
    "holds_running_executable",
    "is_bootable",
    "prune_staged",
    "updates_root",
]

# Both addresses are permanent: the "latest" release is overwritten by every
# build, so the version never appears in the URL.
FEED_URL = "https://github.com/yosef-qode/time-manager/releases/download/latest/version.json"
ASSET_URL = "https://github.com/yosef-qode/time-manager/releases/download/latest/TimeManager-windows-portable.zip"

USER_AGENT = "TimeManager-Updater"
CHUNK = 64 * 1024

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class UpdateError(Exception):
    """Something went wrong checking for, fetching or unpacking an update."""


@dataclass(frozen=True)
class ReleaseInfo:
    """What version.json says about the newest published build."""

    version: str
    sha256: str
    url: str = ASSET_URL
    size: int = 0
    commit: str = ""
    built: str = ""
    #: What changed in this build, one line per item, per language. Empty when
    #: the feed says nothing: the card then says so instead of inventing a
    #: summary. Two fields rather than a dict because this is a frozen record
    #: read from a JSON feed, and a missing key must not be an error.
    notes_ar: tuple[str, ...] = ()
    notes_en: tuple[str, ...] = ()

    def notes_for(self, language: object) -> tuple[str, ...]:
        """The notes in `language`, falling back to the other one.

        A release whose English section was never written still has something
        to say, and saying it in the wrong language beats saying nothing.
        """
        arabic = str(language or "").lower().startswith("ar")
        primary = self.notes_ar if arabic else self.notes_en
        return primary or (self.notes_en if arabic else self.notes_ar)


def parse_version(text: object) -> tuple[int, int, int] | None:
    """`"1.0.2"` -> `(1, 0, 2)`; anything without three numbers -> None."""
    if not isinstance(text, str):
        return None
    match = _VERSION.search(text)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer(remote: object, local: object) -> bool:
    """True when `remote` is a strictly newer version than `local`."""
    remote_parts = parse_version(remote)
    local_parts = parse_version(local)
    if remote_parts is None or local_parts is None:
        return False
    return remote_parts > local_parts


def _clean_notes(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return ()
    items: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            continue
        # One entry may itself be several lines: the feed used to be built from
        # a block of text, and splitting only the outer string lost that.
        for line in entry.splitlines():
            text = line.strip().lstrip("-\u2022*\u00b7").strip()
            if text:
                items.append(text)
    return tuple(items)


def parse_notes(value: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The feed's `notes` as (arabic, english) clean one-line items.

    The current shape is `{"ar": [...], "en": [...]}`. The older shape was one
    plain list, which was Arabic, so it is read as Arabic and the English side
    falls back to it. Anything else - a number, a nested object, a language
    nobody speaks - is nothing at all: an app that refused a whole feed over a
    cosmetic field would stop updating over a cosmetic field.
    """
    if isinstance(value, dict):
        return _clean_notes(value.get("ar")), _clean_notes(value.get("en"))
    return _clean_notes(value), ()


def parse_feed(payload: object) -> ReleaseInfo:
    """Turn the decoded JSON into a `ReleaseInfo`, or raise `UpdateError`."""
    if not isinstance(payload, dict):
        raise UpdateError("version feed is not an object")
    version = payload.get("version")
    if parse_version(version) is None:
        raise UpdateError("version feed has no usable version")
    digest = payload.get("sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        raise UpdateError("version feed has no usable sha256")
    url = payload.get("url")
    if not isinstance(url, str) or not url.startswith("https://"):
        url = ASSET_URL
    size = payload.get("size")
    if not isinstance(size, int) or size < 0:
        size = 0
    arabic_notes, english_notes = parse_notes(payload.get("notes"))
    return ReleaseInfo(
        version=str(version),
        sha256=digest.lower(),
        url=url,
        size=size,
        commit=str(payload.get("commit") or ""),
        built=str(payload.get("built") or ""),
        notes_ar=arabic_notes,
        notes_en=english_notes,
    )


def fetch_feed(url: str = FEED_URL, timeout: float = 8.0, opener=None) -> ReleaseInfo:
    """Read and parse the version feed. Raises `UpdateError` on any failure."""
    open_url = opener or urllib.request.urlopen
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with open_url(request, timeout=timeout) as response:
            raw = response.read()
    except Exception as exc:  # network, DNS, TLS, HTTP status, timeout
        raise UpdateError(f"could not read the version feed: {exc}") from exc
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise UpdateError("version feed is not JSON") from exc
    return parse_feed(payload)


def download(
    url: str,
    destination: Path,
    expected_sha256: str,
    expected_size: int = 0,
    opener=None,
    timeout: float = 30.0,
) -> Path:
    """Fetch the zip to `destination`, verifying size and sha256.

    A partial or wrong file is removed before raising, so a later attempt never
    unpacks half a build.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    open_url = opener or urllib.request.urlopen
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    written = 0
    try:
        with open_url(request, timeout=timeout) as response, destination.open("wb") as handle:
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                written += len(chunk)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise UpdateError(f"could not download the update: {exc}") from exc

    if expected_size and written != expected_size:
        destination.unlink(missing_ok=True)
        raise UpdateError("the download was cut short")
    if digest.hexdigest() != expected_sha256.lower():
        destination.unlink(missing_ok=True)
        raise UpdateError("the download does not match its checksum")
    return destination


def stage(zip_path: Path, target_dir: Path) -> Path:
    """Unpack the verified zip into an empty `target_dir` and return it."""
    zip_path = Path(zip_path)
    target_dir = Path(target_dir)
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True)
    root = target_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for member in archive.infolist():
                name = member.filename.replace("\\", "/")
                if name.startswith("/") or ".." in Path(name).parts:
                    raise UpdateError("the update archive has an unsafe path")
                destination = (root / name).resolve()
                if root not in destination.parents and destination != root:
                    raise UpdateError("the update archive has an unsafe path")
            archive.extractall(root)
    except UpdateError:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise UpdateError(f"could not unpack the update: {exc}") from exc
    return target_dir


def updates_root() -> Path:
    """Where a downloaded build waits for the next launch."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if not base:
        base = str(Path.home() / ".local" / "share")
    return Path(base) / "TimeManager" / "updates"


#: PyInstaller's one-folder payload. An exe without this boots to a Windows
#: dialog ("Failed to start embedded python interpreter!") before any of our
#: code runs, so a folder missing it is not a build at all.
PAYLOAD_DIR = "_internal"


def _complete(folder: Path, exe_names: tuple[str, ...]) -> bool:
    """A staged folder we would trust to boot: exe *and* its payload.

    The exe alone is not enough. That is how he got the bootloader dialog this
    morning: a folder that carried an exe but no `_internal` was treated as a
    finished build and handed the next launch.
    """
    if not folder.is_dir():
        return False
    if not any((folder / name).is_file() for name in exe_names):
        return False
    payload = folder / PAYLOAD_DIR
    try:
        return payload.is_dir() and any(payload.iterdir())
    except OSError:
        return False


def is_bootable(folder: Path | None,
                exe_names: tuple[str, ...] = ("TimeManagerTray.exe", "TimeManager.exe")) -> bool:
    """Public check, used before any hand-off to a staged build."""
    return folder is not None and _complete(Path(folder), exe_names)


def holds_running_executable(folder: Path) -> bool:
    """Is this the folder the process running this code lives in?"""
    try:
        exe = Path(sys.executable).resolve()
        target = Path(folder).resolve()
    except (OSError, RuntimeError):
        return True          # cannot tell: refuse to delete
    return exe.parent == target or target in exe.parents


def _delete_folder(folder: Path) -> bool:
    """Remove a folder so it can never be left half-deleted under its own name.

    Rename first: a rename is atomic, so from the moment it succeeds nothing
    looks at that path again. If the delete then dies, what is left is a
    `.deleting` folder with no exe in the place a launch would look.
    """
    trash = folder.with_name(folder.name + ".deleting")
    try:
        if trash.exists():
            shutil.rmtree(trash, ignore_errors=True)
        folder.rename(trash)
    except OSError:
        return False
    shutil.rmtree(trash, ignore_errors=True)
    return True


def discard_staged(folder: Path | None) -> bool:
    """Throw away one staged folder, unless it is the one we are running from."""
    if folder is None:
        return False
    folder = Path(folder)
    if not folder.is_dir() or holds_running_executable(folder):
        return False
    return _delete_folder(folder)


def staged_launch_target(
    current_version: str,
    root: Path | None = None,
    exe_names: tuple[str, ...] = ("TimeManagerTray.exe", "TimeManager.exe"),
    *,
    prefer: str | None = None,
) -> Path | None:
    """The staged build to start, or None.

    `prefer` names the exact version that was just staged: when he presses
    Restart he must get *that* build, not whichever folder happens to be newest.
    That was the loop - a half-unpacked folder was skipped and an older intact
    one started instead, which then offered the same update again, forever.

    With no `prefer` the newest complete folder that is newer than the running
    build wins, which is what the launch-time hand-off wants. A folder named
    after a version but missing its executable is never a launch target.
    """
    root = Path(root) if root is not None else updates_root()
    if not root.is_dir():
        return None
    if prefer:
        # Strict on purpose: he asked for *this* build. Starting some other
        # folder instead is the loop, so an incomplete target means "failed"
        # and the bar says so, not "start something older".
        exact = root / str(prefer)
        if _complete(exact, exe_names) and is_newer(str(prefer), current_version):
            return exact
        return None
    best: Path | None = None
    best_version: tuple[int, int, int] | None = None
    for child in root.iterdir():
        if not _complete(child, exe_names):
            continue
        parts = parse_version(child.name)
        if parts is None or not is_newer(child.name, current_version):
            continue
        if best_version is None or parts > best_version:
            best, best_version = child, parts
    return best


def prune_staged(root: Path | None = None, keep: str | None = None) -> list[str]:
    """Delete staged builds other than `keep` (or all but the newest).

    They are full copies of the app, so leaving every one of them behind costs
    hundreds of megabytes, and an old one that still starts is exactly how the
    updater used to bounce back to a build he had already replaced. Returns the
    versions that were removed.
    """
    root = Path(root) if root is not None else updates_root()
    if not root.is_dir():
        return []
    # A run that died mid-delete leaves these behind: they carry no exe in a
    # path any launch looks at, so clearing them is always safe.
    for leftover in root.glob("*.deleting"):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
    folders = [child for child in root.iterdir()
               if child.is_dir() and not child.name.endswith(".deleting")]
    removed: list[str] = []
    if keep:
        for child in folders:
            if child.name == str(keep) or holds_running_executable(child):
                continue
            if _delete_folder(child):
                removed.append(child.name)
        return removed
    versions = [(parse_version(child.name), child) for child in folders]
    versions = [(parts, child) for parts, child in versions if parts is not None]
    if len(versions) < 2:
        return []
    versions.sort()
    for _parts, child in versions[:-1]:
        if holds_running_executable(child):
            continue
        if _delete_folder(child):
            removed.append(child.name)
    return removed
