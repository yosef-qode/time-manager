"""Every console child the app starts must be told not to show a window.

A console program started by a windowed app gets its own console unless
`CREATE_NO_WINDOW` is passed. That is the black window that flashed on every
settings save, because a save touches the watchdog and the watchdog runs
`schtasks.exe`. This test walks the source so a new call site cannot bring it
back.
"""

import ast
from pathlib import Path

import pytest

from app.windows.spawn import CREATE_NO_WINDOW, no_window_kwargs

APP = Path(__file__).resolve().parent.parent / "app"


def _call_sites():
    """Every `subprocess.run/Popen/call/check_output/check_call` in app/."""
    found = []
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess"):
                found.append((path, node))
    return found


def test_the_helper_is_empty_off_windows_and_a_flag_on_it():
    assert no_window_kwargs("linux") == {}
    assert no_window_kwargs("win32") == {"creationflags": CREATE_NO_WINDOW}
    assert CREATE_NO_WINDOW == 0x08000000


def test_every_subprocess_call_site_hides_its_window():
    offenders = []
    for path, node in _call_sites():
        keywords = {kw.arg for kw in node.keywords}
        source = ast.get_source_segment(path.read_text(encoding="utf-8"), node) or ""
        # Either the helper is expanded here, or the flag is passed by name.
        if "no_window_kwargs()" in source or "no_window()" in source:
            continue
        if "creationflags" in keywords:
            continue
        offenders.append(f"{path.relative_to(APP.parent)}:{node.lineno}")
    assert not offenders, (
        "these spawn a console program without CREATE_NO_WINDOW, which flashes a "
        "window on Windows: " + ", ".join(offenders)
    )


def test_the_audit_actually_finds_the_call_sites():
    """A test that walks nothing passes for the wrong reason."""
    sites = _call_sites()
    assert len(sites) >= 2
    names = {path.name for path, _node in sites}
    assert {"main.py", "watchdog.py"} <= names


def test_the_watchdog_runner_passes_the_flag_on_windows(monkeypatch):
    from app.windows import watchdog

    seen = {}

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return _Done()

    monkeypatch.setattr(watchdog.subprocess, "run", fake_run)
    monkeypatch.setattr(watchdog, "no_window_kwargs",
                        lambda: {"creationflags": CREATE_NO_WINDOW})
    watchdog._subprocess_runner(["schtasks", "/Query"])
    assert seen.get("creationflags") == CREATE_NO_WINDOW
