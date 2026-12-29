"""A Start-menu shortcut for the portable build: per-user, optional, quiet.

The portable zip unpacks anywhere and leaves nothing behind, so a man who
downloads it never gets an entry in the Start menu and has to remember where
he put the folder. The installer has always created one (`installer/
time-manager.iss`, `{group}\\Time Manager`); this gives the portable build the
same thing without an installer.

The rules, all of them learned from what this must never do:

* **Per-user only.** `%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs`.
  Never `%ProgramData%`, so nothing needs admin rights and no UAC prompt can
  appear.
* **Never in the way.** A locked file, a policy, a permission - each is logged
  and the app carries on. Startup must not fail and no error dialog is shown
  for a shortcut.
* **Windows only.** Everywhere else this is a clean no-op that a test can
  assert, because the whole module is importable without Windows.
* **Off means gone.** Turning the setting off removes the shortcut; it does not
  merely stop maintaining it.
* **No PowerShell.** `ctypes` and IShellLink are more lines than
  `WScript.Shell`, but they do not depend on what the machine allows scripts to
  run, and they cannot pop a script-host error.

Everything Windows-specific is imported inside the function and can be injected,
so the logic is unit-testable on Linux the same way `app/windows/startup.py` is.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable

from app.config.settings import APP_NAME

log = logging.getLogger(__name__)

#: Per-user Start menu programs folder, relative to %APPDATA%.
START_MENU_RELATIVE = Path("Microsoft") / "Windows" / "Start Menu" / "Programs"
LINK_NAME = f"{APP_NAME}.lnk"


def _platform_ok() -> bool:
    return os.name == "nt"


def start_menu_dir(appdata: str | os.PathLike | None = None) -> Path:
    """The per-user Start menu programs folder, or where it would be."""
    if appdata is not None:
        return Path(appdata) / START_MENU_RELATIVE
    base = os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
    return Path(base) / START_MENU_RELATIVE


def shortcut_path(*, appdata: str | os.PathLike | None = None,
                  name: str = LINK_NAME) -> Path:
    """Where the shortcut lives for this user."""
    return start_menu_dir(appdata) / name


def desktop_dir(home: str | os.PathLike | None = None) -> Path:
    r"""The user's desktop folder, or where it would be.

    `%USERPROFILE%\Desktop` first, then the OneDrive copy Windows redirects it
    to on many machines: a shortcut written to the wrong one of those two is a
    shortcut he never sees, which is how "the icon disappeared" happens.
    """
    if home is not None:
        return Path(home) / "Desktop"
    profile = os.environ.get("USERPROFILE") or str(Path.home())
    onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    candidates = []
    if onedrive:
        candidates.append(Path(onedrive) / "Desktop")
    candidates.append(Path(profile) / "Desktop")
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return candidates[-1]


def desktop_shortcut_path(*, home: str | os.PathLike | None = None,
                          name: str = LINK_NAME) -> Path:
    """Where the desktop shortcut lives for this user."""
    return desktop_dir(home) / name


def ensure_desktop(
    enabled: bool,
    *,
    home: str | os.PathLike | None = None,
    name: str = LINK_NAME,
    creator: Callable[[Path, str, str, str], bool] | None = None,
    platform_ok: bool | None = None,
    target: str | None = None,
    arguments: str | None = None,
) -> bool:
    """The same job as `ensure`, on the desktop instead of the Start menu.

    Only ever called for a desktop shortcut that already existed: an update
    repairs what is there and never adds an icon he did not ask for.
    """
    if platform_ok is None:
        platform_ok = _platform_ok()
    if not platform_ok:
        return False
    path = desktop_shortcut_path(home=home, name=name)
    try:
        if not enabled:
            if path.exists():
                path.unlink()
                return True
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        exe, args = launch_target()
        make = creator or _create_lnk
        fresh = path.with_name(path.name + ".new")
        made = bool(make(fresh, target or exe,
                         arguments if arguments is not None else args, APP_NAME))
        if made:
            os.replace(fresh, path)
            log.info("Desktop shortcut written: %s -> %s", path, target or exe)
        return made
    except Exception:  # noqa: BLE001 - never block startup over a shortcut
        log.warning("Could not update the desktop shortcut.", exc_info=True)
        return False


def launch_target() -> tuple[str, str]:
    """(executable, arguments) the shortcut should start.

    Frozen builds point at the running exe - `TimeManagerTray.exe` when the
    launcher chose it, `TimeManager.exe` otherwise - with no arguments, so a
    double-click gives the app. A source build points at the interpreter and
    asks for `-m app.main --gui`.
    """
    if getattr(sys, "frozen", False):
        return str(sys.executable), ""
    return str(sys.executable), "-m app.main --gui"


def _create_lnk(path: Path, target: str, arguments: str,
                description: str) -> bool:
    """Write a real .lnk through IShellLink. Windows only; never raises.

    Every call is typed explicitly rather than left to ctypes' defaults: a COM
    method called through a wrong prototype does not raise, it corrupts the
    stack, and this runs at startup. `--shortcut-selftest` exists so the
    Windows gate proves this code on the platform it is written for.
    """
    if os.name != "nt":
        return False
    try:  # pragma: no cover - Windows only; proven by --shortcut-selftest
        import ctypes
        from ctypes import wintypes

        HRESULT = ctypes.c_long
        ole32 = ctypes.oledll.ole32

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD),
                        ("Data4", ctypes.c_ubyte * 8)]

        def make_guid(text: str) -> GUID:
            value = GUID()
            ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))
            return value

        CLSID_SHELL_LINK = make_guid("{00021401-0000-0000-C000-000000000046}")
        IID_ISHELL_LINK_W = make_guid("{000214F9-0000-0000-C000-000000000046}")
        IID_IPERSIST_FILE = make_guid("{0000010B-0000-0000-C000-000000000046}")
        CLSCTX_INPROC_SERVER = 1

        ole32.CoInitialize(None)
        try:
            link = ctypes.c_void_p()
            ole32.CoCreateInstance(
                ctypes.byref(CLSID_SHELL_LINK), None, CLSCTX_INPROC_SERVER,
                ctypes.byref(IID_ISHELL_LINK_W), ctypes.byref(link),
            )
            if not link:
                return False
            vtable = ctypes.cast(
                link, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]

            def method(index, *argtypes):
                return ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)(
                    vtable[index])

            # IShellLinkW order: QueryInterface 0, SetDescription 7,
            # SetWorkingDirectory 9, SetArguments 11, SetPath 20.
            method(20, ctypes.c_wchar_p)(link, str(target))
            if arguments:
                method(11, ctypes.c_wchar_p)(link, str(arguments))
            method(9, ctypes.c_wchar_p)(link, str(Path(target).parent))
            method(7, ctypes.c_wchar_p)(link, str(description))

            persist = ctypes.c_void_p()
            method(0, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
                link, ctypes.byref(IID_IPERSIST_FILE), ctypes.byref(persist))
            if not persist:
                return False
            persist_vtable = ctypes.cast(
                persist, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            # IPersistFile order: QueryInterface 0 ... Save 6.
            ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_wchar_p,
                               wintypes.BOOL)(persist_vtable[6])(
                persist, str(path), True)
            return path.is_file()
        finally:
            ole32.CoUninitialize()
    except Exception:  # noqa: BLE001 - a shortcut is never worth a crash
        log.warning("Could not create the Start menu shortcut.", exc_info=True)
        return False


def ensure(
    enabled: bool,
    *,
    appdata: str | os.PathLike | None = None,
    name: str = LINK_NAME,
    creator: Callable[[Path, str, str, str], bool] | None = None,
    platform_ok: bool | None = None,
    target: str | None = None,
    arguments: str | None = None,
) -> bool:
    """Make the shortcut match `enabled`. Returns True when it did something.

    Never raises: a failure is logged and reported as False, because this runs
    during startup and a shortcut is not worth a single failed launch.
    """
    if platform_ok is None:
        platform_ok = _platform_ok()
    if not platform_ok:
        log.debug("Start menu shortcuts are Windows-only; nothing to do.")
        return False

    path = shortcut_path(appdata=appdata, name=name)
    try:
        if not enabled:
            if path.exists():
                path.unlink()
                log.info("Start menu shortcut removed: %s", path)
                return True
            return False
        # Written on every launch, not only when it is missing. An update
        # stages the new build in its own versioned folder, so the .lnk from
        # last time points at an exe that has since been deleted - and the
        # old rule ("it exists, leave it") kept that dead pointer forever.
        # Rewriting costs a few milliseconds once per start and cannot go
        # stale.
        path.parent.mkdir(parents=True, exist_ok=True)
        exe, args = launch_target()
        make = creator or _create_lnk
        fresh = path.with_name(path.name + ".new")
        made = bool(make(fresh, target or exe,
                         arguments if arguments is not None else args, APP_NAME))
        if made:
            # Replaced in one step: a failed write never leaves him with no
            # shortcut at all.
            os.replace(fresh, path)
            log.info("Start menu shortcut written: %s -> %s", path, target or exe)
        else:
            log.warning("The Start menu shortcut was not created: %s", path)
        return made
    except Exception:  # noqa: BLE001 - never block startup over a shortcut
        log.warning("Could not update the Start menu shortcut.", exc_info=True)
        return False


def sync_with_setting(enabled: bool, **kwargs: Any) -> bool:
    """The entry point startup calls: make the shortcut match the setting."""
    return ensure(bool(enabled), **kwargs)
