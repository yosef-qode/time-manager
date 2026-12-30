"""The classification: where it comes from, and who wins when they disagree.

The lists themselves are tested for shape (they are data), the matching order
is tested for behaviour, and the correction is tested end to end through the
database - a correction that does not survive a restart is not a correction.
"""

import os
from datetime import date
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core.tracking.categories import (  # noqa: E402
    CATEGORIES, CATEGORY_KEYS, categories_of, category_key, classify,
    load_classification,
)


def test_the_bundled_lists_are_there_and_usable():
    data = load_classification()
    assert data["domains"], "no domain lists were loaded"
    assert data["apps"], "no application rules were loaded"
    total = sum(len(entry["full"]) + len(entry["suffix"])
                for entry in data["domains"].values())
    assert total > 1000, f"only {total} domains"


def test_every_category_has_a_label_in_both_languages():
    from app.i18n import missing_keys, set_language, tr

    assert set(CATEGORY_KEYS) == set(CATEGORIES)
    assert missing_keys("ar") == []
    for category in CATEGORIES:
        try:
            set_language("en")
            english = tr(CATEGORY_KEYS[category])
            set_language("ar")
            arabic = tr(CATEGORY_KEYS[category])
        finally:
            set_language("en")
        assert english and arabic and english != arabic


def test_a_site_is_decided_by_its_domain_longest_suffix_first():
    assert classify("store.steampowered.com", "site", domain="store.steampowered.com") == "games"
    assert classify("youtube.com", "site", domain="youtube.com") == "media"
    assert classify("discord.com", "site", domain="discord.com") == "social"
    # An unknown site is not forced into a category it has no evidence for.
    assert classify("example-not-listed.invalid", "site",
                    domain="example-not-listed.invalid") == "other"


def test_an_application_is_recognised_by_name_and_title():
    assert classify("code.exe", "app", title="main.py - Visual Studio Code") == "programs"
    assert classify("Spotify.exe", "app", title="Spotify Premium") == "media"
    # A title match still works when the executable tells us nothing.
    assert classify("app.exe", "app", title="WhatsApp") == "social"


def test_his_own_game_rules_win_over_an_unknown_executable():
    games = frozenset({"leagueclientux.exe", "league of legends.exe"})
    assert classify("League of Legends.exe", "app", own_games=games) == "games"
    assert classify("LeagueClientUx.exe", "app", own_games=games) == "games"
    assert classify("notepad.exe", "app", own_games=games) == "programs"


def test_his_correction_outranks_every_list():
    overrides = {"app:discord.exe": "media", "site:reddit.com": "other"}
    assert classify("discord.exe", "app", overrides=overrides) == "media"
    assert classify("reddit.com", "site", domain="reddit.com",
                    overrides=overrides) == "other"
    # The key is the site for a site and the executable for an app.
    assert category_key("site", "Reddit.com") == "site:reddit.com"
    assert category_key("app", "Discord.EXE") == "app:discord.exe"


def test_totals_add_up_per_category():
    rows = [
        {"kind": "app", "name": "code.exe", "seconds": 600, "title": "main.py"},
        {"kind": "site", "name": "youtube.com", "domain": "youtube.com", "seconds": 300},
        {"kind": "site", "name": "youtube.com", "domain": "youtube.com", "seconds": 120},
    ]
    assert categories_of(rows) == {"programs": 600, "media": 420}


@pytest.fixture()
def service(tmp_path):
    from app.core.rules.models import Rule, RuleType
    from app.core.types import Action
    from app.database.db import Database
    from app.service import AgentService

    path = tmp_path / "categories.db"
    db = Database(path).connect()
    db.add_rule(Rule(name="League", type=RuleType.GAME, target="LeagueClientUx.exe",
                     executable="LeagueClientUx.exe",
                     extra_executables=("League of Legends.exe",),
                     daily_limit_seconds=3600, action=Action.CLOSE))
    today = date.today().isoformat()
    db.add_activity_row(day=today, started=f"{today}T10:00:00", ended=f"{today}T11:00:00",
                        seconds=3600, kind="game", name="League of Legends.exe", title="League")
    db.add_activity_row(day=today, started=f"{today}T11:00:00", ended=f"{today}T11:30:00",
                        seconds=1800, kind="site", name="youtube.com", domain="youtube.com")
    db.close()
    service = AgentService(db_path=str(path))
    service.start()
    yield service
    service.stop(backup=False)


def test_his_registered_game_is_a_game_on_the_first_install(service):
    games = service.own_game_executables()
    assert "leagueclientux.exe" in games
    assert "league of legends.exe" in games


def test_a_correction_survives_a_restart(service, tmp_path):
    assert service.set_category_override("app", "League of Legends.exe", "media") is True
    assert service.category_overrides() == {"app:league of legends.exe": "media"}
    service.stop(backup=False)

    from app.database.db import Database

    db = Database(tmp_path / "categories.db").connect()
    assert db.list_category_overrides() == {"app:league of legends.exe": "media"}
    db.close()
    service.start()


def test_an_unknown_category_is_refused(service):
    assert service.set_category_override("app", "x.exe", "not-a-category") is False
    assert service.category_overrides() == {}


def test_the_day_screen_shows_the_category_and_lets_him_change_it(service, qapp):
    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from PySide6.QtWidgets import QPushButton

    from app.ui.qt.day import DayPage

    page = DayPage(service)
    game_card = page.cards["game"]
    # A rebuilt row leaves its old widgets pending deletion, so read the set
    # of labels rather than the first one found.
    labels = {button.text() for button in game_card.findChildren(QPushButton)}
    assert labels, "the game row has no category label"
    assert "Games" in labels

    page._apply_category("League of Legends.exe", "game", "media")
    assert service.category_overrides()["app:league of legends.exe"] == "media"
    labels = {button.text() for button in page.cards["game"].findChildren(QPushButton)}
    assert "Media" in labels


def test_the_stats_screen_groups_time_by_category(service, qapp):
    pytest.importorskip("PySide6", reason="PySide6 is optional (GUI extra)")
    from PySide6.QtWidgets import QLabel

    from app.ui.qt.stats import StatsPage

    page = StatsPage(service)
    assert page.categories_title.isVisibleTo(page) is True
    words = [label.text() for label in page.categories_title.parent().findChildren(QLabel)]
    assert "Games" in words and "Media" in words
