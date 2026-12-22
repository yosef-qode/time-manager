"""A website rule's target is its domain: the card title, the icon, and the
stored row.

He made a rule from "https://www.reddit.com/" and the card kept its letter: the
favicon path was built from the raw target, so it asked for
https://https://www.reddit.com//favicon.ico. The domain was normalized all
along; only the display and the icon path used the wrong field.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def db(tmp_path):
    from app.database.db import Database

    return Database(tmp_path / "tm.db").connect()


def _website_rule(target="https://www.reddit.com/"):
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    rule = Rule(name="Reddit", type=RuleType.WEBSITE, target=target,
                domain=target, daily_limit_seconds=900, warning_seconds=(300,),
                action=Action.WARN_ONLY, mode=Mode.NORMAL)
    rule.validate()
    return rule


def test_the_row_carries_the_domain_and_titles_the_card_with_it(tmp_path):
    """Through the real snapshot: the card is titled by the domain, not the URL."""
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    from app.ui.viewmodel import rule_rows

    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    try:
        rule = _website_rule()
        rule.name = "Reddit"
        service.save_rule(rule)
        # What an older build left on disk: URL in target.
        service.db.conn.execute("UPDATE rules SET target='https://www.reddit.com/'")
        service.db.conn.commit()
        rows = rule_rows(service.snapshot(), "2026-12-22")
        assert rows, "no row came back"
        row = rows[0]
        assert row.is_website is True
        assert row.domain == "www.reddit.com"
        assert row.title == "www.reddit.com"
    finally:
        service.stop()


def test_the_icon_key_and_the_favicon_path_use_the_domain(qapp):
    from app.ui.qt.main_window import MainWindow
    from app.ui.viewmodel import RuleRow

    row = RuleRow(rule_id=1, name="Reddit", type_label="Website",
                  target="https://www.reddit.com/", mode="", action="",
                  schedule="", enabled=True, state=None, state_text="",
                  state_role="", used_text="", limit_text="", remaining_text="",
                  session_text="", progress=0.0, is_website=True,
                  domain="www.reddit.com")
    assert MainWindow._icon_key(row) == "web:www.reddit.com"


def test_the_migration_rewrites_only_website_targets_holding_a_url(db):
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    website = Rule(name="Reddit", type=RuleType.WEBSITE,
                   target="https://www.reddit.com/", domain="https://www.reddit.com/",
                   daily_limit_seconds=900, warning_seconds=(300,),
                   action=Action.WARN_ONLY, mode=Mode.NORMAL)
    app_rule = Rule(name="Discord", type=RuleType.APPLICATION, target="discord.exe",
                    executable="discord.exe", daily_limit_seconds=600,
                    warning_seconds=(300,), action=Action.CLOSE, mode=Mode.NORMAL)
    db.add_rule(website)
    db.add_rule(app_rule)
    # Store the URL the way an older build did: target raw, domain normalized.
    with db._lock:
        db.conn.execute("UPDATE rules SET target='https://www.reddit.com/' WHERE name='Reddit'")
        db.conn.commit()

    db._migrate_website_targets()
    rows = {r["name"]: r["target"] for r in
            db.conn.execute("SELECT name,target FROM rules").fetchall()}
    assert rows["Reddit"] == "www.reddit.com"
    assert rows["Discord"] == "discord.exe"      # application rules untouched


def test_the_migration_leaves_a_clean_profile_alone(db):
    from app.core.rules.models import Rule
    from app.core.types import Action, Mode, RuleType

    rule = Rule(name="Reddit", type=RuleType.WEBSITE, target="www.reddit.com",
                domain="www.reddit.com", daily_limit_seconds=900,
                warning_seconds=(300,), action=Action.WARN_ONLY, mode=Mode.NORMAL)
    db.add_rule(rule)
    db._migrate_website_targets()
    target = db.conn.execute("SELECT target FROM rules WHERE name='Reddit'").fetchone()[0]
    assert target == "www.reddit.com"
