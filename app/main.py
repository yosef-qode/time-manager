"""Time Manager desktop agent: entry point (Phase 1: CLI foundation).

GUI/tray/monitor loop arrive in Phases 3-4. Today this verifies the
foundation end to end: config -> database -> rules -> recovery.

Commands:
    python -m app.main --init-db     create/migrate DB, recover sessions, backup
    python -m app.main --status       show rules + today's usage + states
    python -m app.main --add-sample   insert 3 sample rules (dev convenience)
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from pathlib import Path

from app import __version__
from app.config.settings import IPC_DEFAULT_PORT
from app.config.settings import (
    app_dir,
    default_db_path,
    get_or_create_token,
    load_settings,
)
from app.core.clock import SystemClock
from app.core.rules.models import Rule
from app.core.security.lifecycle import LifecycleAudit
from app.core.timeutils import format_duration, local_day_str
from app.database.db import Database

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("timemanager")


def cmd_init_db(db_path: str | None) -> int:
    settings = load_settings()
    path = db_path or str(settings.resolved_db_path)
    db = Database(path).connect()
    try:
        recovered = db.recover_open_sessions()
        backup = db.backup(app_dir() / "backups")
        get_or_create_token()  # ensure IPC token exists
        print(f"Time Manager v{__version__}")
        print(f"  app dir : {app_dir()}")
        print(f"  database: {path}")
        print(f"  recovered sessions: {recovered}")
        print(f"  backup: {backup}")
    finally:
        db.close()
    return 0


def cmd_status(db_path: str | None) -> int:
    settings = load_settings()
    path = db_path or str(settings.resolved_db_path)
    db = Database(path).connect()
    try:
        today = local_day_str()
        rules = db.list_rules()
        print(f"Time Manager v{__version__}: {today}: {len(rules)} rule(s)")
        if not rules:
            print("  (no rules yet; use --add-sample to try the demo rules)")
            return 0
        for rule in rules:
            assert rule.id is not None
            used = db.get_daily(rule.id, today)
            limit = rule.daily_limit_seconds
            if limit:
                bar = _bar(used, limit)
                print(
                    f"  [{rule.type.value:11}] {rule.name}: {bar} "
                    f"{format_duration(used)} / {format_duration(limit)} "
                    f"({format_duration(limit - used)} left)"
                )
            else:
                print(f"  [{rule.type.value:11}] {rule.name}: {format_duration(used)} today (no daily cap)")
            state = db.get_state(rule.id)
            if state:
                print(f"      state: {state[1].value} (day {state[0]})")
        tail = db.list_audit(limit=5)
        if tail:
            print("  recent security events:")
            for row in reversed(tail):
                print(f"      {row['recorded_at'][:19]} {row['kind']}: {row['detail'] or ''}")
        return 0
    finally:
        db.close()


def watchdog_status(installed: bool | None) -> str:
    """One phrase for the watchdog's three states.

    `is_installed()` answers None where the question does not apply (a
    non-Windows machine has no Task Scheduler entry to look for), so the
    caller needs three words, not a boolean.
    """
    if installed is None:
        return "unavailable (non-Windows)"
    return "installed" if installed else "not installed"


def cmd_security(db_path: str | None) -> int:
    """Phase 7: what the anti-bypass layer knows (read-only; safe any time)."""
    from app.config.settings import app_dir
    from app.core.security.floor import UsageFloor, floor_path_for
    from app.core.types import Mode
    from app.windows.watchdog import WatchdogScheduler

    settings = load_settings()
    path = Path(db_path) if db_path else settings.resolved_db_path
    db = Database(path).connect()
    try:
        rules = db.list_rules()
        strict = [r for r in rules if r.mode == Mode.STRICT and r.enabled]
        print(f"Time Manager v{__version__}, anti-bypass status")
        print(f"  strict rules armed : {len(strict)}"
              + (f" ({', '.join(r.name for r in strict)})" if strict else ""))

        floor = UsageFloor(floor_path_for(path), SystemClock())
        floor.load()
        snap = floor.snapshot()
        if snap["day"] and snap["rules"]:
            tops = ", ".join(f"rule {k}: {v}s" for k, v in list(snap["rules"].items())[:5])
            print(f"  usage floor        : {snap['day']} ({tops})")
        else:
            print("  usage floor        : none recorded yet")

        wd = WatchdogScheduler()
        print(f"  watchdog task      : {watchdog_status(wd.is_installed())}"
              f"{' (enabled in settings)' if settings.strict_watchdog else ''}")

        regressed = floor.check_clock_regression()
        if regressed:
            print(f"  !! clock is {regressed:.0f}s BEHIND the last agent run, check for tampering")

        unclean = LifecycleAudit(db, SystemClock()).detect_unclean_stop()
        if unclean:
            print(f"  !! previous run (started {unclean.last_start_at}) never shut down cleanly")

        rows = db.list_audit(limit=15)
        if rows:
            print("  audit trail (newest first):")
            for row in rows:
                print(f"    {row['recorded_at'][:19]} [{row['severity']:8}] {row['kind']}: {row['detail'] or ''}")
        else:
            print("  audit trail        : empty")
        return 0
    finally:
        db.close()


def _bar(used: int, limit: int, width: int = 14) -> str:
    filled = min(width, int(round(width * used / max(1, limit))))
    return "█" * filled + "░" * (width - filled)


def cmd_add_sample(db_path: str | None) -> int:
    settings = load_settings()
    path = db_path or str(settings.resolved_db_path)
    db = Database(path).connect()
    try:
        samples = [
            Rule(
                name="League of Legends",
                type="GAME",  # type: ignore[arg-type]
                # Executable matching is exact, so all four are listed: the
                # client UI (LeagueClientUx.exe is the real one), the launcher
                # wrapper, the Riot bootstrap and the match process.
                target="LeagueClientUx.exe",
                executable="LeagueClientUx.exe",
                extra_executables=("LeagueClient.exe", "RiotClientServices.exe",
                                   "League of Legends.exe"),
                daily_limit_seconds=2 * 3600,
                session_limit_seconds=45 * 60,
                warning_seconds=(600, 300, 60),
                action="WAIT_FOR_SESSION_END",  # type: ignore[arg-type]
                mode="STRICT",  # type: ignore[arg-type]
            ),
            Rule(
                name="YouTube",
                type="WEBSITE",  # type: ignore[arg-type]
                target="youtube.com",
                domain="youtube.com",
                daily_limit_seconds=45 * 60,
                action="BLOCK",  # type: ignore[arg-type]
            ),
            Rule(
                name="Discord",
                type="APPLICATION",  # type: ignore[arg-type]
                target="discord.exe",
                executable="discord.exe",
                daily_limit_seconds=3600,
                action="CLOSE",  # type: ignore[arg-type]
            ),
        ]
        for rule in samples:
            rule_id = db.add_rule(rule)
            print(f"  added [{rule_id}] {rule.name}")
        return 0
    finally:
        db.close()


def cmd_simulate(minutes: int, tick: int) -> int:
    """Deterministic Phase 3 demo: full pipeline on a fake machine."""
    from app.cli.simulate import run_simulation

    run_simulation(minutes, tick_seconds=tick)
    return 0


def cmd_show_token() -> int:
    """Print the pairing token + connection details for the extension options."""
    from app.config.settings import get_or_create_token, load_settings, token_path

    # The port the user configured, not the built-in default: printing 17846 to
    # someone who moved the port is how a correct token looks like a broken one.
    settings = load_settings()
    token = get_or_create_token()
    print("Browser extension pairing")
    print(f"  token : {token}")
    print(f"  stored: {token_path()}")
    print(f"  url   : ws://127.0.0.1:{settings.ipc_port}/")
    print("\nPaste the token into the extension's Options page "
          "(chrome://extensions -> Time Manager Companion -> Options).")
    print("The token is a machine secret: keep it out of screenshots.")
    return 0


def cmd_regen_token() -> int:
    from app.config.settings import regenerate_token

    print(f"New token: {regenerate_token()}")
    print("Restart the agent (--monitor) and re-paste it in the extension options.")
    return 0


def cmd_show_extension_path() -> int:
    """Where the unpacked browser extension lives for good.

    The stable copy in the profile, not the one inside this build: an update
    replaces the app folder, and an extension loaded from there dies with it.
    """
    from app.resources import extension_dir, stable_extension_dir, sync_extension

    # A build with no extension data is a broken build, whatever the profile
    # already holds: say that first, so a missing folder is never mistaken for
    # a working one.
    shipped = extension_dir()
    if not (shipped / "manifest.json").is_file():
        print(f"Browser extension folder: {shipped}")
        print("  !! manifest.json not found, this build is missing its extension data.")
        return 1
    sync_extension()
    path = stable_extension_dir()
    print(f"Browser extension folder: {path}")
    if not (path / "manifest.json").is_file():
        print("  !! the copy in the profile could not be written; using the build's own folder:")
        print(f"     {shipped}")
        return 1
    print("Install it in Chrome/Edge:")
    print("  1. Open chrome://extensions (or edge://extensions)")
    print("  2. Enable Developer mode")
    print("  3. 'Load unpacked' -> select the folder above")
    print("  4. Open the extension's Options and paste the pairing token (--show-token)")
    print("(This folder is in your Windows profile, so an update never moves it.)")
    return 0


def cmd_ipc_selftest() -> int:
    """End-to-end proof of the browser link over a real loopback socket."""
    import logging

    logging.basicConfig(level=logging.INFO, format="  · %(name)s: %(message)s")
    # The websockets library narrates every frame; keep our own story readable.
    logging.getLogger("websockets").setLevel(logging.WARNING)
    from app.cli.selftest import main as selftest_main

    return selftest_main([])


def _start_staged_build_if_newer() -> bool:
    """Hand off to a build the updater downloaded, then let this copy exit.

    His shortcut keeps pointing at the folder he first unzipped: that copy only
    ever acts as the entry point, and the newest staged build does the work. The
    staged build is newer by definition, so it cannot bounce back here.

    Frozen only: a source checkout has nothing to hand off to, and the test
    suite must never spawn a process. If the staged build dies within a few
    seconds, this copy runs instead of leaving him with nothing.
    """
    if not getattr(sys, "frozen", False):
        return False
    try:
        from app.core import update
    except Exception:  # pragma: no cover - import trouble must not block launch
        return False
    staged = update.staged_launch_target(__version__)
    if staged is None:
        return False
    # Self-check before any hand-off: an exe without its payload boots to a
    # Windows dialog and nothing else, so a folder like that is discarded and
    # this copy keeps running instead.
    if not update.is_bootable(staged):
        log.warning("Staged build %s is incomplete; discarding it.", staged)
        update.discard_staged(staged)
        return False
    for name in ("TimeManagerTray.exe", "TimeManager.exe"):
        exe = staged / name
        if not exe.is_file():
            continue
        try:
            from app.windows.spawn import no_window_kwargs

            child = subprocess.Popen([str(exe)], cwd=str(staged),
                                     **no_window_kwargs())
        except OSError:
            continue
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and child.poll() is None:
            time.sleep(0.2)
        code = child.poll()
        if code == 3:
            # It refused: a sitting is running in the copy he has open, or that
            # copy would not close. That is not success - this build keeps
            # running so he is not left with nothing, and the update waits.
            log.warning("The staged build did not take over; staying on this one.")
            return False
        if code is None or code == 0:
            # Still running, or it started and took over cleanly. Either way
            # the newest build is the one alive,
            # so the older staged copies have no reason to stay: they cost
            # disk, and one of them is what the next hand-off could reach if
            # the new copy were ever left incomplete.
            update.prune_staged(keep=staged.name)
            return True
        # It crashed inside four seconds: keep this build running.
    return False


def cmd_gui(db_path: str | None) -> int:
    """Launch the desktop app (tray + dashboard)."""
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s")
    _setup_frozen_file_logging()
    if _start_staged_build_if_newer():
        return 0
    try:
        from app.ui.qt.app import run_gui
    except ImportError as exc:
        print(f"GUI unavailable: {exc}\nInstall PySide6 (pip install -r requirements.txt).")
        return 4
    return run_gui(db_path)


def cmd_gui_shot(db_path: str | None, out_dir: str | None,
                 icon_wait: float = 0.0, theme_choice: str | None = None) -> int:
    """Render the GUI offscreen to PNGs (docs/CI; needs no display)."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from app.ui.qt.app import create_app, render_screenshots
    from app.ui.qt.demo import demo_service

    target_dir = out_dir or str(Path(__file__).resolve().parents[1] / "docs" / "screenshots")
    service = demo_service(db_path)
    service.start()
    create_app()
    written = render_screenshots(target_dir, service=service, icon_wait=icon_wait,
                                 theme_choice=theme_choice)
    service.stop()
    for path in written:
        print(f"  wrote {path}")
    return 0


def cmd_status_json(db_path: str | None, *, include_history: bool = True) -> int:
    """Machine-readable status for scripts, tests and support requests.

    Runs the agent *without* starting the monitor loop: it reads the database,
    the settings and (when another instance is live) reports that instead of
    disturbing it.
    """
    import json

    from app.config.lockfile import InstanceLock
    from app.config.settings import get_or_create_token
    from app.service import AgentService

    path = Path(db_path) if db_path else load_settings().resolved_db_path  # property
    holder = InstanceLock(path.with_suffix(".lock")).held_by_other()
    note = f"another instance is running (pid {holder}); read-only view" if holder else ""

    # Read-only: never take the profile lock and never claim the browser port
    # that the live agent owns: this command must be safe to run at any time.
    service = AgentService(db_path, concurrency_guard=False, bind_ipc=not holder,
                           read_only_note=note)
    payload: dict
    try:
        service.start()
        snapshot = service.snapshot()
        payload = snapshot.to_dict()
        if include_history:
            payload["recent_enforcement"] = service.enforcement_history(limit=20)
    finally:
        service.stop(backup=False)
    payload["token_present"] = bool(get_or_create_token())
    print(json.dumps(payload, indent=2, sort_keys=False))
    return 0


def cmd_font_selftest() -> int:
    """Prove *this* build carries the bundled typefaces and their licences.

    The font row is a promise that the face he picks exists in the copy he
    runs, not only in the source tree. This checks the files, the licence
    beside each one, and that Qt can actually register every family.
    """
    import os

    from app.resources import bundle_dir
    from app.ui.qt.fonts import FONTS, fonts_dir

    if not os.environ.get("DISPLAY") and os.name != "nt":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtGui import QFontDatabase
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # noqa: BLE001 - the whole point is to report it
        print(f"typefaces unavailable: {exc}")
        return 1
    app = QApplication.instance() or QApplication([])
    root = fonts_dir()
    print(f"typefaces: {root} (bundle {bundle_dir()})")
    if not root.is_dir():
        print("typefaces missing from this build")
        return 1

    failures = 0
    for key, label, files in FONTS:
        if not files:
            continue
        licence = root / "licenses" / f"OFL-{key.replace('_', '')}.txt"
        missing = [name for name in files if not (root / name).is_file()]
        if missing:
            print(f"{label}: MISSING {', '.join(missing)}")
            failures += 1
            continue
        if not licence.is_file():
            print(f"{label}: MISSING its licence ({licence.name})")
            failures += 1
            continue
        font_id = QFontDatabase.addApplicationFont(str(root / files[0]))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if not families:
            print(f"{label}: present but Qt could not register it")
            failures += 1
            continue
        print(f"{label}: {len(files)} file(s), licence {licence.name}, "
              f"registered as {families[0]}")
    app.processEvents()
    if failures:
        print(f"{failures} typeface(s) unusable in this build")
        return 1
    print("typefaces ok")
    return 0


def cmd_shortcut_selftest() -> int:
    """Prove this build can write a real Start-menu .lnk on this machine.

    The portable build adds a shortcut on first run, and that code is COM
    through ctypes: it cannot be exercised on a build machine without a Windows
    shell, so the frozen Windows build asks here instead. It writes into a
    throwaway folder, so a passing gate never leaves an entry behind.
    """
    import os
    import tempfile
    from pathlib import Path

    from app.windows import shortcuts

    if os.name != "nt":
        print("shortcut selftest skipped: Start menu shortcuts are Windows-only")
        return 0

    with tempfile.TemporaryDirectory(prefix="tm-shortcut-") as tmp:
        appdata = Path(tmp)
        made = shortcuts.ensure(True, appdata=appdata)
        link = shortcuts.shortcut_path(appdata=appdata)
        if not made or not link.is_file():
            print(f"shortcut selftest FAILED: no .lnk was written at {link}")
            return 1
        size = link.stat().st_size
        # A real shell link is hundreds of bytes; a stub or an empty file is not.
        if size < 128:
            print(f"shortcut selftest FAILED: {link} is {size} bytes, not a shell link")
            return 1
        # An update relaunches from a new versioned folder, so the entry has to
        # be rewritten to the exe that exists now. The old code refused to
        # touch an existing .lnk, which is what left him with a dead Start-menu
        # entry after every update.
        before = link.read_bytes()
        if not shortcuts.ensure(True, appdata=appdata):
            print("shortcut selftest FAILED: an existing shortcut was not rewritten")
            return 1
        after = link.read_bytes()
        if not after or after == b"":
            print("shortcut selftest FAILED: the rewritten shortcut is empty")
            return 1
        if not shortcuts.ensure(False, appdata=appdata):
            print("shortcut selftest FAILED: the shortcut could not be removed")
            return 1
        if link.exists():
            print("shortcut selftest FAILED: the shortcut was written but not removed")
            return 1

        # The autostart entry, against a fake registry: nothing is written to
        # the machine, and the value it would write names this build's exe.
        from app.windows import startup

        class _Key:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class _FakeWinReg:
            HKEY_CURRENT_USER = "HKCU"
            KEY_READ = 1
            KEY_SET_VALUE = 2
            REG_SZ = 1

            def __init__(self):
                self.values = {}

            def CreateKeyEx(self, root, path, reserved, access):
                return _Key()

            def SetValueEx(self, key, name, reserved, kind, value):
                self.values[name] = value

        fake = _FakeWinReg()
        if not startup.enable(winreg=fake):
            print("shortcut selftest FAILED: the autostart entry could not be written")
            return 1
        written = fake.values.get(startup.APP_NAME, "")
        if str(sys.executable) not in written:
            print(f"shortcut selftest FAILED: autostart points at {written!r}, "
                  f"not at {sys.executable!r}")
            return 1
        # The desktop icon, the same way and in the same throwaway folder: a
        # home directory that does not exist yet, so nothing lands on a real
        # desktop. It has to be written at the stable name, rewritten to the
        # running exe, and removed when the setting is off.
        home = Path(tmp) / "home"
        if not shortcuts.ensure_desktop(True, home=home):
            print("shortcut selftest FAILED: the desktop shortcut was not written")
            return 1
        desktop = shortcuts.desktop_shortcut_path(home=home)
        if not desktop.is_file():
            print(f"shortcut selftest FAILED: no desktop shortcut at {desktop}")
            return 1
        desktop_size = desktop.stat().st_size
        if desktop_size < 128:
            print(f"shortcut selftest FAILED: {desktop} is {desktop_size} bytes, "
                  "not a shell link")
            return 1
        if not shortcuts.ensure_desktop(True, home=home):
            print("shortcut selftest FAILED: the desktop shortcut was not rewritten")
            return 1
        if not shortcuts.ensure_desktop(False, home=home):
            print("shortcut selftest FAILED: the desktop shortcut could not be removed")
            return 1
        if desktop.exists():
            print("shortcut selftest FAILED: the desktop shortcut was written but "
                  "not removed")
            return 1
        print(f"shortcut selftest ok: wrote, rewrote and removed a {size}-byte .lnk "
              f"and a {desktop_size}-byte desktop .lnk, and the autostart entry "
              f"names this exe")
    return 0


def cmd_reader_selftest() -> int:
    """Prove the study reader works in *this* build.

    Exists because a frozen build once shipped without PySide6.QtPdf: the
    tests run from source, where it is installed, so only the packaged
    executable can answer this question. Checks three things in order: the
    modules import, the PDF engine loads a document, and the reader window
    builds around it. Exit 0 only when all three hold.
    """
    import os
    import tempfile
    from pathlib import Path

    try:
        from PySide6.QtPdf import QPdfDocument
        from PySide6.QtPdfWidgets import QPdfView  # noqa: F401
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # noqa: BLE001 - the whole point is to report it
        print(f"study reader unavailable: {exc}")
        return 1

    # A headless check must not need a display, and Qt allows one application
    # object per process, so make it the widget one up front.
    if not os.environ.get("DISPLAY") and os.name != "nt":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        app = QApplication.instance() or QApplication([])
    except Exception as exc:  # noqa: BLE001
        print(f"study reader unavailable: no Qt application ({exc})")
        return 1

    sample = Path(tempfile.mkdtemp(prefix="tm-reader-")) / "selftest.pdf"
    try:
        sample.write_bytes(_selftest_pdf())
        document = QPdfDocument()
        document.load(str(sample))
        for _ in range(400):
            app.processEvents()
            if document.status() != QPdfDocument.Status.Loading:
                break
        if document.pageCount() < 1:
            print(f"study reader loaded but could not read a PDF "
                  f"(status {document.status()})")
            return 1

        from app.core.study.models import StudySession
        from app.ui.qt.pdf_reader import StudyPdfWindow

        class _NoStore:
            def get_study_page(self, _path):
                return None

            def set_study_page(self, *_args, **_kwargs):
                return None

        session = StudySession(
            date="2026-12-21", start_time="16:00", duration_seconds=600,
            subject="selftest", name="selftest", pdf_path=str(sample),
        )
        window = StudyPdfWindow(session, str(sample), _NoStore())
        window.show()
        pages = 0
        for _ in range(400):
            app.processEvents()
            pages = window.document.pageCount()
            if pages >= 1:
                break
        window.close()
        if pages < 1:
            print("study reader window opened but read no pages")
            return 1
    except Exception as exc:  # noqa: BLE001 - report, never raise
        print(f"study reader unavailable: {exc}")
        return 1
    finally:
        try:
            sample.unlink(missing_ok=True)
            sample.parent.rmdir()
        except OSError:
            pass

    from PySide6 import __version__ as pyside_version

    print(f"study reader ok (PySide6 {pyside_version}, QtPdf + QtPdfWidgets, "
          f"loaded a test PDF, opened the reader window)")
    return 0


def _selftest_pdf() -> bytes:
    """A minimal one-page PDF, written here so the check needs no files."""
    page = b"BT /F1 24 Tf 72 720 Td (reader selftest) Tj ET"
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
    body += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
             f"startxref\n{start_xref}\n%%EOF\n").encode()
    return bytes(body)


def cmd_detector_selftest() -> int:
    """End-to-end proof of the game-detector fail-safe chain (Phase 6)."""
    from app.cli.detector_selftest import run

    result = run(verbose=True)
    return 0 if result["ok"] else 1


def _setup_frozen_file_logging() -> None:
    """Packaged builds log to the profile: a windowed exe has no console, and
    the monitor must leave a trail (profile/logs/agent.log, 3 x 1 MB)."""
    if not getattr(sys, "frozen", False):
        return
    from logging.handlers import RotatingFileHandler

    from app.config.settings import profile_dir

    logs_dir = profile_dir() / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        logs_dir / "agent.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    logging.getLogger().addHandler(handler)


def cmd_monitor(db_path: str | None) -> int:
    """Run the real monitor loop (Windows; Ctrl-C to stop)."""
    import logging

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    )
    _setup_frozen_file_logging()
    from app.cli.monitor import run_monitor

    return run_monitor(db_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Time Manager desktop agent")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--db", default=None, help="SQLite path (default: profile dir)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--init-db", action="store_true")
    group.add_argument("--status", action="store_true")
    group.add_argument("--add-sample", action="store_true")
    group.add_argument("--simulate", nargs="?", type=int, const=40, metavar="MINUTES",
                       help="Phase 3 end-to-end demo on a fake machine (default 40)")
    group.add_argument("--monitor", action="store_true",
                       help="run the real monitoring loop (Windows; Ctrl-C to stop)")
    group.add_argument("--show-extension-path", action="store_true",
                       help="print where the unpacked browser extension lives")
    group.add_argument("--show-token", action="store_true",
                       help="print the browser-extension pairing token")
    group.add_argument("--regen-token", action="store_true",
                       help="invalidate the old token and print a new one")
    group.add_argument("--ipc-selftest", action="store_true",
                       help="end-to-end browser-link test over a real WebSocket")
    group.add_argument("--shortcut-selftest", action="store_true",
                       help="check that this build can write a Start menu shortcut")
    group.add_argument("--reader-selftest", action="store_true",
                       help="check that this build can open the study reader")
    group.add_argument("--font-selftest", action="store_true",
                       help="check that this build carries the bundled typefaces")
    group.add_argument("--icon-selftest", action="store_true",
                       help="check that this build can read a real executable's icon")
    group.add_argument("--detector-selftest", action="store_true",
                       help="end-to-end game-detector (LoL) fail-safe test")
    group.add_argument("--gui", action="store_true",
                       help="launch the desktop app (tray + dashboard)")
    group.add_argument("--gui-shot", action="store_true",
                       help="render the GUI offscreen to PNGs (docs/CI, no display needed)")
    group.add_argument("--status-json", action="store_true",
                       help="print machine-readable agent status as JSON")
    group.add_argument("--security", action="store_true",
                       help="show anti-bypass status and the security audit trail")
    parser.add_argument("--tick", type=int, default=5, help="simulator tick seconds")
    parser.add_argument("--out", default=None, help="output directory for --gui-shot")
    parser.add_argument("--shot-theme", default=None,
                        choices=["airy", "navy", "fluent"],
                        help="render --gui-shot in this theme instead of the saved one")
    parser.add_argument("--icons-wait", type=float, default=0.0,
                        help="seconds --gui-shot gives favicon fetches to land")
    args = parser.parse_args(argv)

    try:
        if args.init_db:
            return cmd_init_db(args.db)
        if args.status:
            return cmd_status(args.db)
        if args.security:
            return cmd_security(args.db)
        if args.add_sample:
            return cmd_add_sample(args.db)
        if args.monitor:
            return cmd_monitor(args.db)
        if args.show_token:
            return cmd_show_token()
        if args.show_extension_path:
            return cmd_show_extension_path()
        if args.regen_token:
            return cmd_regen_token()
        if args.ipc_selftest:
            return cmd_ipc_selftest()
        if args.shortcut_selftest:
            return cmd_shortcut_selftest()
        if args.reader_selftest:
            return cmd_reader_selftest()
        if args.icon_selftest:
            from app.cli.icon_selftest import run_icon_selftest

            return run_icon_selftest()
        if args.font_selftest:
            return cmd_font_selftest()
        if args.detector_selftest:
            return cmd_detector_selftest()
        if args.gui:
            return cmd_gui(args.db)
        if args.gui_shot:
            return cmd_gui_shot(args.db, args.out, args.icons_wait, args.shot_theme)
        if args.status_json:
            return cmd_status_json(args.db)
        return cmd_simulate(args.simulate or 40, args.tick)
    except Exception:
        log.exception("Command failed")  # full traceback: a bare message
        return 1                          # is not debuggable from a screenshot


if __name__ == "__main__":
    sys.exit(main())
