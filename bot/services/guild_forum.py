"""Alliance guilds presented in a forum: one post per guild.

The post title is the guild name (it must match a guild of /config → 🏰 Alliance, which gives the Discord
role), the post body is the description and the post tags give the style (tryhard, académique, chill…).
The number of places is read from the body ("Places : 30" or "30 places"), else taken from /config.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

DEFAULT_CAPACITY = 30
PLACES = (re.compile(r"\bplaces?\s*[:=]\s*(\d{1,3})\b", re.IGNORECASE),
          re.compile(r"\b(\d{1,3})\s*places?\b", re.IGNORECASE))


@dataclass(frozen=True)
class ForumPost:
    id: int
    title: str
    body: str = ""
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class GuildCard:
    name: str                   # exact in-game name, from /config
    role: int                   # Discord role of the guild, from /config
    capacity: int
    title: str = ""             # post title (shown on the card)
    description: str = ""
    tags: tuple[str, ...] = ()
    post_id: Optional[int] = None


@dataclass
class ForumScan:
    cards: list[GuildCard] = field(default_factory=list)
    orphans: list[str] = field(default_factory=list)    # post titles with no guild in /config
    missing: list[str] = field(default_factory=list)    # /config guilds with no post


def norm(name: str) -> str:
    return " ".join(str(name).split()).casefold()


def parse_places(text: str) -> Optional[int]:
    for pattern in PLACES:
        match = pattern.search(text or "")
        if match and int(match.group(1)) > 0:
            return int(match.group(1))
    return None


def capacity_of(guild: dict) -> int:
    try:
        return int(guild.get("capacity") or DEFAULT_CAPACITY)
    except (TypeError, ValueError):
        return DEFAULT_CAPACITY


def build_cards(guilds: list[dict], posts: Optional[list[ForumPost]]) -> ForumScan:
    """Match the forum posts with the /config guilds.

    posts is None when no forum is used: every /config guild gets a card, without description.
    Otherwise only the guilds that have a post are shown.
    """
    if posts is None:
        cards = [GuildCard(g["name"], int(g["role"]), capacity_of(g), title=g["name"]) for g in guilds]
        return ForumScan(sorted(cards, key=lambda c: norm(c.name)))
    by_name = {norm(g["name"]): g for g in guilds}
    scan = ForumScan()
    shown: set[int] = set()
    for post in sorted(posts, key=lambda p: p.id):        # oldest post first if a guild has two
        guild = by_name.get(norm(post.title))
        if guild is None:
            scan.orphans.append(post.title)
            continue
        if int(guild["role"]) in shown:
            continue
        shown.add(int(guild["role"]))
        scan.cards.append(GuildCard(guild["name"], int(guild["role"]), parse_places(post.body) or capacity_of(guild),
                                    title=post.title.strip(), description=post.body.strip(), tags=post.tags,
                                    post_id=post.id))
    scan.cards.sort(key=lambda c: norm(c.name))
    scan.missing = [g["name"] for g in guilds if int(g["role"]) not in shown]
    return scan
