"""What kind of thing he was in: a game, social media, media, or a program.

The lists are not ours. `assets/categories.json` is built from two published
classifications - v2fly's domain lists (MIT) for websites and ActivityWatch's
default categories (MPL-2.0) for application names and window titles - and
`assets/categories-LICENCES.md` records both. What is ours is the matching
order below, and his own corrections, which outrank everything.

Matching, strongest first:

1. **His own correction.** Once he says "this is a game", that is the answer
   for that name, forever, on every day in his history.
2. **A game he registered himself.** His game rules already say what his games
   are, so they are categorised on the first install rather than after a
   correction.
3. **The site.** A domain in one of the published lists decides it, longest
   suffix first, so `store.steampowered.com` is a game and not a program.
4. **The executable name**, then the product name Windows reports for it, then
   the window title. The file and the name disagreeing is normal (a renamed
   binary, a launcher): the most specific thing that matches wins, and the
   window title is last because a title is the least stable of the three.

Nothing is written into the activity rows: a row is classified when it is read,
so his whole history gets categories the moment this ships, and a correction
applies to the past as well as to the future.
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from app.resources import bundle_dir

log = logging.getLogger(__name__)

__all__ = ["CATEGORIES", "CATEGORY_KEYS", "classify", "category_key",
           "categories_of", "load_classification"]

#: The categories, in the order the screens show them.
CATEGORIES = ("games", "social", "media", "programs", "other")

#: The label key for each category, so the UI never spells them itself.
CATEGORY_KEYS = {
    "games": "cat.games",
    "social": "cat.social",
    "media": "cat.media",
    "programs": "cat.programs",
    "other": "cat.other",
}

_DATA = bundle_dir() / "assets" / "categories.json"


@lru_cache(maxsize=1)
def load_classification() -> dict:
    """The bundled lists, read once. A missing file is not a crash."""
    try:
        with open(_DATA, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        log.warning("No classification data at %s; everything is 'other'.", _DATA)
        return {"domains": {}, "apps": []}
    domains = payload.get("domains") or {}
    for category in list(domains):
        entry = domains[category]
        entry["_full"] = frozenset(entry.get("full") or ())
        entry["_suffix"] = sorted(entry.get("suffix") or (), key=len, reverse=True)
    apps = []
    for rule in payload.get("apps") or []:
        flags = re.IGNORECASE if rule.get("ignore_case") else 0
        try:
            apps.append((re.compile(rule["regex"], flags), rule["category"]))
        except re.error:
            log.debug("Skipping an unreadable category rule: %s", rule.get("regex"))
    return {"domains": domains, "apps": apps}


def category_key(kind: str, name: str) -> str:
    """The key a correction is stored under: the site, or the executable."""
    text = str(name or "").strip().lower()
    return f"site:{text}" if kind == "site" else f"app:{text}"


def _domain_category(domain: str, domains: dict) -> str:
    host = str(domain or "").strip().lower().rstrip(".")
    if not host:
        return ""
    for category, entry in domains.items():
        if host in entry["_full"]:
            return category
    # Longest suffix first: `store.steampowered.com` must not be decided by a
    # shorter rule that happens to match its tail.
    for category, entry in domains.items():
        for suffix in entry["_suffix"]:
            if host == suffix or host.endswith("." + suffix):
                return category
    return ""


def classify(
    name: str,
    kind: str = "app",
    *,
    title: str = "",
    domain: str = "",
    product: str = "",
    overrides: dict[str, str] | None = None,
    own_games: frozenset[str] | None = None,
) -> str:
    """One category for one activity row. Never raises, never guesses wildly."""
    data = load_classification()
    key = category_key(kind, domain or name)
    if overrides:
        chosen = overrides.get(key)
        if chosen in CATEGORIES:
            return chosen
    if kind != "site" and own_games:
        if str(name or "").strip().lower() in own_games:
            return "games"
    if kind == "site" or domain:
        found = _domain_category(domain or name, data["domains"])
        if found:
            return found
    for candidate in (name, product, title):
        text = str(candidate or "")
        if not text:
            continue
        for pattern, category in data["apps"]:
            if pattern.search(text):
                return category
    return "other" if (kind == "site" or domain) else "programs"


def categories_of(rows, *, overrides=None, own_games=None) -> dict[str, int]:
    """Seconds per category for a set of activity rows."""
    totals: dict[str, int] = {}
    for row in rows:
        category = classify(
            str(row.get("name") or ""),
            str(row.get("kind") or "app"),
            title=str(row.get("title") or ""),
            domain=str(row.get("domain") or ""),
            overrides=overrides,
            own_games=own_games,
        )
        totals[category] = totals.get(category, 0) + int(row.get("seconds") or 0)
    return totals
