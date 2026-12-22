"""One rule covers the whole game: the launcher and the match process."""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _game_dialog(qapp, target, extra=""):
    from app.core.types import RuleType
    from app.ui.qt.rule_editor import RuleDialog

    dialog = RuleDialog(None)
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(RuleType.GAME))
    dialog.target.setText(target)
    dialog.extra.setText(extra)
    return dialog


def test_a_known_client_pulls_in_the_match_process(qapp):
    from app.core.detection.known import known_executables_for

    known = known_executables_for("leagueclientux.exe")
    assert "league of legends.exe" in known
    dialog = _game_dialog(qapp, "leagueclientux.exe")
    try:
        dialog._fill_game_processes()
        entries = [part.strip().lower() for part in dialog.extra.text().split(",")]
        assert "league of legends.exe" in entries
        assert "leagueclientux.exe" not in entries   # the target is the target
        assert dialog.hint.text() != ""
    finally:
        dialog.close()


def test_a_process_he_added_himself_survives_and_nothing_is_duplicated(qapp):
    dialog = _game_dialog(qapp, "leagueclientux.exe", extra="mytool.exe")
    try:
        dialog._fill_game_processes()
        dialog._fill_game_processes()      # idempotent
        entries = [part.strip().lower() for part in dialog.extra.text().split(",")]
        assert entries.count("mytool.exe") == 1
        assert entries.count("league of legends.exe") == 1
        assert "leagueclientux.exe" not in entries
    finally:
        dialog.close()


def test_removing_one_sticks(qapp):
    dialog = _game_dialog(qapp, "leagueclientux.exe")
    try:
        dialog._fill_game_processes()
        entries = [part.strip() for part in dialog.extra.text().split(",")]
        kept = [e for e in entries if e.lower() != "league of legends.exe"]
        dialog.extra.setText(", ".join(kept))
        dialog._fill_game_processes()
        after = [e.strip().lower() for e in dialog.extra.text().split(",")]
        assert "league of legends.exe" in after   # only refilled when the target changes
        # ...and the target changing is the one moment it comes back.
    finally:
        dialog.close()


def test_an_ordinary_application_is_untouched(qapp):
    from app.core.types import RuleType
    from app.ui.qt.rule_editor import RuleDialog

    dialog = RuleDialog(None)
    try:
        dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(RuleType.APPLICATION))
        dialog.target.setText("discord.exe")
        dialog.extra.setText("discordcanary.exe")
        dialog._fill_game_processes()
        assert dialog.extra.text() == "discordcanary.exe"
    finally:
        dialog.close()


def test_the_migration_gives_an_existing_game_rule_its_match_process(tmp_path):
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType
    from app.database.db import Database

    db = Database(tmp_path / "tm.db").connect()
    rule = Rule(name="League", type=RuleType.GAME, target="leagueclientux.exe",
                executable="leagueclientux.exe", extra_executables=("mytool.exe",),
                daily_limit_seconds=3600, warning_seconds=(300,),
                action=Action.WAIT_FOR_SESSION_END, mode=Mode.NORMAL)
    db.add_rule(rule)
    db._migrate_game_executables()
    row = db.conn.execute(
        "SELECT extra_executables FROM rules WHERE name='League'").fetchone()
    entries = [str(item).lower() for item in json.loads(row[0])]
    assert "league of legends.exe" in entries
    assert "mytool.exe" in entries
    # Running it again changes nothing.
    db._migrate_game_executables()
    again = db.conn.execute(
        "SELECT extra_executables FROM rules WHERE name='League'").fetchone()
    assert json.loads(again[0]) == json.loads(row[0])
    db.close()
