"""Build `assets/categories.json` from two published classifications.

Nothing here is invented: the domains come from v2fly's domain lists (MIT) and
the application rules come from ActivityWatch's default categories (MPL-2.0).
Both are fetched, flattened, and written into one file that records where each
part came from and under what licence, so the shipped data can always be traced
back and refreshed.

    python scripts/build_categories.py            # writes assets/categories.json

The output is committed: the app must build and run offline, and a Windows
build machine has no business reaching GitHub during packaging.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "categories.json"

V2FLY = "https://raw.githubusercontent.com/v2fly/domain-list-community/master/data/"
V2FLY_LICENCE = "MIT"
AW_CLASSES = "https://raw.githubusercontent.com/ActivityWatch/aw-webui/master/src/util/classes.ts"
AW_LICENCE = "MPL-2.0"

#: Which v2fly lists belong to which of our categories. One category may be
#: built from several lists; a domain that appears in two is decided by the
#: order here (the first list that names it wins), and that order is the order
#: of the dict below.
DOMAIN_LISTS = {
    "games": ["category-games"],
    "social": [
        "category-social-media-!cn",
        "category-social-media-cn",
        "category-communication",
    ],
    # The service lists are the same MIT source: v2fly keeps `youtube` and
    # friends as their own files rather than folding them into the category
    # lists, and the category lists do not reach them.
    "media": ["category-media", "youtube", "netflix", "twitch", "tiktok"],
    "programs": ["category-dev", "github", "stackoverflow"],
}

#: ActivityWatch category paths -> ours. A path not named here is skipped: the
#: point is his three categories, not their whole tree.
APP_CATEGORIES = {
    "Work": "programs",
    "Media/Games": "games",
    "Media/Video": "media",
    "Media/Music": "media",
    "Media/Social Media": "social",
    "Comms/IM": "social",
    "Comms/Email": "social",
}


def fetch(url: str, cache: Path) -> str:
    cache.mkdir(parents=True, exist_ok=True)
    local = cache / url.rsplit("/", 1)[-1]
    if local.is_file():
        return local.read_text(encoding="utf-8")
    with urllib.request.urlopen(url, timeout=30) as response:
        text = response.read().decode("utf-8")
    local.write_text(text, encoding="utf-8")
    return text


def walk_v2fly(name: str, cache: Path, seen: set[str], out: list[tuple[str, str]]) -> None:
    """Flatten one v2fly list, following its `include:` chains."""
    if name in seen:
        return
    seen.add(name)
    try:
        text = fetch(V2FLY + name, cache)
    except Exception as exc:  # noqa: BLE001 - one dead list must not stop the build
        print(f"  skipped {name}: {exc}")
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("include:"):
            target = line.split(":", 1)[1].strip().split(" ")[0]
            walk_v2fly(target, cache, seen, out)
            continue
        if line.startswith(("regexp:", "keyword:")):
            continue
        if line.startswith("full:"):
            name = line.split(":", 1)[1].strip().split(" ")[0].split("@")[0]
            if name:
                out.append(("full", name.lower()))
            continue
        if line.startswith("domain:"):
            line = line.split(":", 1)[1].strip()
        line = line.split(" ")[0].split("@")[0]
        if line and "." in line:
            out.append(("suffix", line.lower()))


def domains(cache: Path) -> dict:
    built: dict[str, dict[str, list[str]]] = {}
    claimed: dict[str, str] = {}
    for category, lists in DOMAIN_LISTS.items():
        pairs: list[tuple[str, str]] = []
        seen: set[str] = set()
        for name in lists:
            walk_v2fly(name, cache, seen, pairs)
        full, suffix = set(), set()
        for kind, domain in pairs:
            if domain in claimed:
                continue
            claimed[domain] = category
            (full if kind == "full" else suffix).add(domain)
        built[category] = {"full": sorted(full), "suffix": sorted(suffix)}
    return built


def app_rules(cache: Path) -> list[dict]:
    """ActivityWatch's `defaultCategories`, as rules we can run."""
    source = fetch(AW_CLASSES, cache)
    start = source.index("export const defaultCategories")
    block = source[start:source.index("\n];", start)]
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
    block = re.sub(r"//[^\n]*", "", block)
    rules: list[dict] = []
    for chunk in re.split(r"\n\s*\{\s*\n?\s*name:", block)[1:]:
        names = re.findall(r"'([^']*)'", (re.search(r"\[([^\]]*)\]", chunk) or [""])[1]
                           if re.search(r"\[([^\]]*)\]", chunk) else "")
        path = "/".join(names)
        category = APP_CATEGORIES.get(path)
        if category is None and path.startswith("Work"):
            # Every subcategory of their Work tree is a program for us:
            # programming, image, video, audio and 3D are all tools he works in.
            category = "programs"
        kind = re.search(r"type:\s*'(\w+)'", chunk)
        regex = re.search(r"regex:\s*\n?\s*'((?:[^'\\]|\\.)*)'", chunk)
        ignore = re.search(r"ignore_case:\s*true", chunk)
        if not category or not kind or kind.group(1) != "regex" or not regex:
            continue
        rules.append({
            "category": category,
            "source": path,
            "regex": regex.group(1).replace("\\\\", "\\"),
            "ignore_case": bool(ignore),
        })
    return rules


def main() -> int:
    cache = ROOT / "build" / "categories-cache"
    payload = {
        "version": 1,
        "sources": [
            {
                "name": "v2fly domain-list-community",
                "url": "https://github.com/v2fly/domain-list-community",
                "licence": V2FLY_LICENCE,
                "what": "domains, by category",
            },
            {
                "name": "ActivityWatch aw-webui defaultCategories",
                "url": "https://github.com/ActivityWatch/aw-webui",
                "licence": AW_LICENCE,
                "what": "application and window-title rules, by category",
            },
        ],
        "domains": domains(cache),
        "apps": app_rules(cache),
    }
    OUT.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    total = sum(len(v["full"]) + len(v["suffix"]) for v in payload["domains"].values())
    print(f"wrote {OUT} - {total} domains, {len(payload['apps'])} app rules")
    return 0


if __name__ == "__main__":
    sys.exit(main())
