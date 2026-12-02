"""Alliance guilds presented in a forum: one post per guild.

The forum is the list of guilds. The post title is the guild name (its exact in-game name), the post text its
presentation, the post tags its style (tryhard, académique, chill…), and "Places : 30" / "30 places" in the text
its number of places (else 30). The bot links each guild post to a Discord role, created if needed
(cogs/recruitment/cog.py). Pinned posts (forum rules…) are not guilds; when two posts have the same title, the
oldest one counts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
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
    author_id: int = 0
    pinned: bool = False

    @property
    def name(self) -> str:
        """The guild name: the title without extra spaces (Discord role names are 100 characters at most)."""
        return " ".join(self.title.split())[:100]

    @property
    def capacity(self) -> int:
        return parse_places(self.body) or DEFAULT_CAPACITY


@dataclass(frozen=True)
class GuildCard:
    name: str                   # exact in-game name (the post title)
    role: int                   # Discord role of the guild
    capacity: int = DEFAULT_CAPACITY
    description: str = ""
    tags: tuple[str, ...] = ()
    post_id: Optional[int] = None


def norm(name: str) -> str:
    return " ".join(str(name).split()).casefold()


def channel_name(name: str) -> str:
    """The name Discord gives a text channel: "Les Invaders" -> "les-invaders"."""
    return "-".join(name.lower().split())[:100]


def parse_places(text: str) -> Optional[int]:
    for pattern in PLACES:
        match = pattern.search(text or "")
        if match and int(match.group(1)) > 0:
            return int(match.group(1))
    return None


def select_posts(posts: list[ForumPost]) -> tuple[list[ForumPost], list[ForumPost]]:
    """The posts that are guilds, and the duplicates (same title as an older post). Pinned posts are skipped."""
    guilds: list[ForumPost] = []
    duplicates: list[ForumPost] = []
    seen: set[str] = set()
    for post in sorted(posts, key=lambda p: p.id):           # oldest first
        if post.pinned or not post.name:
            continue
        if norm(post.name) in seen:
            duplicates.append(post)
        else:
            seen.add(norm(post.name))
            guilds.append(post)
    return guilds, duplicates


def make_cards(links: list[GuildCard], posts: Optional[list[ForumPost]]) -> list[GuildCard]:
    """The guilds to present: the saved post → role links, with the text and tags of the posts when read."""
    by_id = {post.id: post for post in posts or []}
    cards = []
    for link in links:
        post = by_id.get(link.post_id)
        if post is None:
            cards.append(link)                               # forum not read yet: name and places saved last time
        else:
            cards.append(GuildCard(post.name, link.role, post.capacity, post.body.strip(), post.tags, post.id))
    return sorted(cards, key=lambda c: norm(c.name))
