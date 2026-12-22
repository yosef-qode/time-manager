"""app.config.settings: the profile file, the token, and one store per knob.

The conftest fixture points the profile at a temp directory, so these tests
write real files and never touch the developer's own config.
"""

from __future__ import annotations

import json
import os
import pathlib
import stat

import pytest

from app.config.settings import (
    DEFAULT_THEME,
    AppSettings,
    config_path,
    get_or_create_token,
    load_settings,
    regenerate_token,
    save_settings,
    token_path,
)


# ------------------------------------------------------------------ the file
def test_defaults_are_written_on_first_run():
    if config_path().exists():  # another test may share the profile
        config_path().unlink()
    settings = load_settings()
    assert config_path().exists()
    assert settings.theme == DEFAULT_THEME
    assert settings.ipc_port == 17846


def test_round_trip_keeps_every_field():
    settings = AppSettings(
        theme="airy",
        language="ar",
        launch_at_startup=True,
        start_minimized=True,
        notifications_enabled=False,
        ipc_port=18000,
        db_path="/tmp/custom.db",
        strict_watchdog=True,
    )
    save_settings(settings)
    back = load_settings()
    assert back == settings


def test_unknown_keys_in_the_file_are_ignored():
    # A config written by a newer build, or by a build that still carried the
    # dead copies of the behavioural knobs, must not stop the app from loading.
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({
        "theme": "fluent",
        "monitoring_interval": 2.5,
        "website_grace_seconds": 4,
        "something_from_the_future": {"nested": True},
    }), encoding="utf-8")
    settings = load_settings()
    assert settings.theme == "fluent"


def test_legacy_theme_is_migrated_on_read():
    save_settings(AppSettings(theme="navy"))
    data = json.loads(config_path().read_text(encoding="utf-8"))
    data["theme"] = "dark"
    config_path().write_text(json.dumps(data), encoding="utf-8")
    assert load_settings().theme == "navy"


def test_language_is_normalized_not_rejected():
    # A hand-edited file with a region tag must keep the rest of the settings.
    save_settings(AppSettings(theme="airy"))
    data = json.loads(config_path().read_text(encoding="utf-8"))
    data["language"] = "ar-EG"
    config_path().write_text(json.dumps(data), encoding="utf-8")
    settings = load_settings()
    assert settings.language == "ar"
    assert settings.theme == "airy"  # not thrown away with the bad field


def test_unreadable_file_falls_back_to_defaults():
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text("{not json", encoding="utf-8")
    assert load_settings().theme == DEFAULT_THEME


def test_out_of_range_port_falls_back_to_defaults():
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({"theme": "airy", "ipc_port": 80}), encoding="utf-8")
    # 80 is privileged: the whole file goes back to defaults rather than the
    # app failing to start on a port it cannot bind.
    assert load_settings().ipc_port == 17846


def test_port_zero_is_allowed_for_tests_and_the_demo():
    AppSettings(ipc_port=0).validate()


def test_save_refuses_an_invalid_port():
    with pytest.raises(ValueError):
        save_settings(AppSettings(ipc_port=70000))


# ------------------------------------------------------------- the token
def test_token_is_created_once_and_reused():
    first = get_or_create_token()
    assert len(first) == 64
    assert all(c in "0123456789abcdef" for c in first)
    assert get_or_create_token() == first


def test_token_file_is_not_world_readable_on_posix():
    get_or_create_token()
    if os.name != "posix":
        pytest.skip("POSIX permissions only")
    mode = stat.S_IMODE(token_path().stat().st_mode)
    assert mode & 0o077 == 0


def test_short_token_is_regenerated():
    token_path().parent.mkdir(parents=True, exist_ok=True)
    token_path().write_text("deadbeef", encoding="utf-8")
    assert len(get_or_create_token()) == 64


def test_regenerate_token_changes_it():
    first = get_or_create_token()
    assert regenerate_token() != first


# --------------------------------------------------------- one store per knob
def test_default_settings_has_no_duplicate_keys():
    """A duplicate key in the dict literal silently keeps the last value."""
    import re

    import app.database.db as db_module

    DEFAULT_SETTINGS = db_module.DEFAULT_SETTINGS
    source = pathlib.Path(db_module.__file__).read_text(encoding="utf-8")
    block = re.search(r"DEFAULT_SETTINGS: dict\[str, object\] = \{(.*?)\n\}", source, re.S)
    assert block is not None
    keys = re.findall(r'^ {4}"([a-z_]+)":', block.group(1), re.M)
    assert len(keys) == len(set(keys)), f"duplicate keys: {sorted(k for k in keys if keys.count(k) > 1)}"
    assert set(keys) == set(DEFAULT_SETTINGS)


def test_behavioural_knobs_are_not_shadowed_in_config_json():
    """One store per setting: the engine reads these from the database."""
    from app.database.db import DEFAULT_SETTINGS

    shadowed = {
        "monitoring_interval",
        "website_grace_seconds",
        "website_stale_seconds",
        "strict_relaunch_guard_seconds",
        "default_warning_seconds",
    }
    assert shadowed & set(AppSettings.__dataclass_fields__) == set()
    # ...and the database still has them, because that is where they are read.
    assert shadowed <= set(DEFAULT_SETTINGS)


def test_settings_dialog_interval_control_writes_the_database():
    """The interval spin box used to write a dead copy in config.json."""
    import app.ui.qt.settings_dialog as dialog_module

    source = pathlib.Path(dialog_module.__file__).read_text(encoding="utf-8")
    assert 'self._set_setting("monitoring_interval"' in source
    assert "settings.monitoring_interval" not in source


def test_the_old_seeded_away_default_moves_to_ten_minutes(tmp_path):
    """A stored 120 was the app's own seed, not a choice: it moves. Anything
    else somebody set, and it stays."""
    from app.core.study.idle_prompt import IDLE_PROMPT_SECONDS
    from app.database.db import Database

    path = tmp_path / "old.db"
    db = Database(path).connect()
    db.set_setting("study_away_pause_seconds", 120)
    db.conn.execute("DELETE FROM settings WHERE key='study_away_pause_default_migrated'")
    db.conn.commit()
    db.close()

    db = Database(path).connect()
    try:
        assert db.get_setting("study_away_pause_seconds") == IDLE_PROMPT_SECONDS
        assert db.get_setting("study_away_pause_default_migrated") == "1"
    finally:
        db.close()

    chosen = tmp_path / "chosen.db"
    db = Database(chosen).connect()
    db.set_setting("study_away_pause_seconds", 45)
    db.conn.execute("DELETE FROM settings WHERE key='study_away_pause_default_migrated'")
    db.conn.commit()
    db.close()
    db = Database(chosen).connect()
    try:
        assert db.get_setting("study_away_pause_seconds") == 45
    finally:
        db.close()


def test_a_profile_that_never_chose_a_face_gets_plex(tmp_path):
    """Absent means nobody opened the row; a stored value, even the empty one
    that means "the system font", is a choice and stays."""
    from app.config.settings import DEFAULT_FONT_KEY
    from app.database.db import Database

    fresh = Database(tmp_path / "fresh.db").connect()
    try:
        assert fresh.get_setting("ui_font") == DEFAULT_FONT_KEY
        assert fresh.get_setting("ui_font_default_migrated") == "1"
    finally:
        fresh.close()

    for chosen in ("", "tajawal"):
        path = tmp_path / f"chosen{chosen or 'system'}.db"
        db = Database(path).connect()
        db.set_setting("ui_font", chosen)
        db.conn.execute("DELETE FROM settings WHERE key='ui_font_default_migrated'")
        db.conn.commit()
        db.close()
        db = Database(path).connect()
        try:
            assert db.get_setting("ui_font") == chosen
        finally:
            db.close()


def test_the_chosen_face_reaches_the_popup_and_the_prompt(qapp):
    """The tray panel and the "still studying?" question are the two surfaces he
    sees while studying; a default that misses them is half a fix."""
    from app.ui.qt import fonts
    from app.ui.qt.still_studying import StillStudyingPrompt
    from app.ui.qt.tray_popup import TrayPopup

    family = fonts.apply(qapp, "ibm_plex_sans_arabic")
    assert family, "the bundled Plex face did not register"
    try:
        popup = TrayPopup()
        prompt = StillStudyingPrompt()
        try:
            assert popup.font().family() == family
            assert prompt.font().family() == family
            assert qapp.font().family() == family
        finally:
            popup.close()
            prompt.close()
    finally:
        fonts.apply(qapp, "")
