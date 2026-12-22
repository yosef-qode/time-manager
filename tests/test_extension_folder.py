"""The browser extension lives in one stable folder and says when it is stale.

It used to ship inside the app bundle: Chrome loaded whatever folder he picked
once, every update moved the files, and nothing ever told him the copy was old.
The extension version was pinned at 0.2.0 across real changes, so the app could
not have told him even if it looked.
"""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_the_manifest_version_follows_the_app():
    from app import __version__
    from app.resources import extension_version

    assert extension_version() == __version__


def test_the_stable_folder_is_refreshed_on_every_launch(tmp_path, monkeypatch):
    from app import resources

    shipped = tmp_path / "bundle" / "browser-extension"
    shipped.mkdir(parents=True)
    (shipped / "manifest.json").write_text(json.dumps({"version": "9.9.9"}), encoding="utf-8")
    (shipped / "popup.js").write_text("// v1", encoding="utf-8")
    stable = tmp_path / "profile" / "browser-extension"

    monkeypatch.setattr(resources, "extension_dir", lambda: shipped)
    monkeypatch.setattr(resources, "stable_extension_dir", lambda: stable)
    assert resources.sync_extension() == stable
    assert (stable / "popup.js").read_text(encoding="utf-8") == "// v1"
    assert resources.extension_version() == "9.9.9"

    # A new build replaces the files in place: same folder, current contents.
    (shipped / "popup.js").write_text("// v2", encoding="utf-8")
    (shipped / "extra.js").write_text("// new", encoding="utf-8")
    resources.sync_extension()
    assert (stable / "popup.js").read_text(encoding="utf-8") == "// v2"
    assert (stable / "extra.js").is_file()


def test_a_build_without_extension_data_does_not_fail_a_launch(tmp_path, monkeypatch):
    from app import resources

    monkeypatch.setattr(resources, "extension_dir", lambda: tmp_path / "nothing")
    monkeypatch.setattr(resources, "stable_extension_dir", lambda: tmp_path / "stable")
    assert resources.sync_extension() is None


def test_the_panel_says_when_the_loaded_copy_is_older():
    from app.ui.viewmodel import browser_lines

    snapshot = type("S", (), {
        "browsers_connected": True,
        "ipc_clients": [{"browser": "chrome", "version": "0.2.0"}],
        "browser_domains": [],
    })()
    text = "\n".join(browser_lines(snapshot))
    assert "out of date" in text
    assert "chrome://extensions" in text


def test_the_panel_is_quiet_when_the_loaded_copy_is_current():
    from app import __version__
    from app.ui.viewmodel import browser_lines

    snapshot = type("S", (), {
        "browsers_connected": True,
        "ipc_clients": [{"browser": "chrome", "version": __version__}],
        "browser_domains": [],
    })()
    text = "\n".join(browser_lines(snapshot))
    assert "out of date" not in text
    assert __version__ in text


def test_the_extension_js_version_matches_the_manifest_and_the_app():
    """The extension states its version twice; both follow the app.

    It was pinned at 0.2.0 through real changes, so neither the app nor the
    user could tell an old copy from a new one.
    """
    import json
    import re
    from pathlib import Path

    from app import __version__

    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "browser-extension" / "manifest.json")
                          .read_text(encoding="utf-8"))["version"]
    protocol = re.search(
        r'EXTENSION_VERSION = "([^"]+)"',
        (root / "browser-extension" / "shared" / "protocol.js").read_text(encoding="utf-8"),
    ).group(1)
    assert manifest == __version__
    assert protocol == __version__
