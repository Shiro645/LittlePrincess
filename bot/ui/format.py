"""Shared labels, emojis and embeds."""

from __future__ import annotations

from typing import Optional

import discord

from ..gamedata import Hero, WeaponDef
from ..services.players import fmt_num

# Unicode fallbacks. bot.emojis.sync_emojis() replaces them in place with the game icons
# (application emojis) at startup. Custom emojis only render in message content, embed
# descriptions and field values: use the *_text helpers for titles, field names, labels.
ELEMENT_EMOJI = {"basic": "⚪", "fire": "🔥", "water": "💧", "earth": "🌿", "light": "☀️", "dark": "🌑"}
ELEMENT_FR = {"basic": "Basique", "fire": "Feu", "water": "Eau", "earth": "Terre", "light": "Lumière", "dark": "Ténèbres"}
ROLE_EMOJI = {"warrior": "⚔️", "tank": "🛡️", "ranged": "🏹", "support": "💚"}
STAR_EMOJI = {1: "⭐", 2: "⭐", 3: "⭐", "collab": "⭐"}     # rarity colours: 1 red, 2 blue, 3 yellow, collab pink
ROLE_FR = {"warrior": "Guerrier", "tank": "Tank", "ranged": "Distance", "support": "Soutien"}
STATE_FR = {"downed": "À terre", "airborne": "Projeté", "injured": "Blessé", None: "—"}
RARITY_COLORS = {1: 0x9E9E9E, 2: 0x42A5F5, 3: 0xFFC107, 4: 0xAB47BC, 5: 0xFF7043}
COLLAB_COLOR = 0xFF72E0

ATTRIBUTION = "Données : Guardian Tales TOP • gtales.top"


def color(cfg) -> discord.Color:
    try:
        return discord.Color(int(str(cfg.general.embed_color).lstrip("#"), 16))
    except ValueError:
        return discord.Color.blurple()


def embed(cfg, title: str = "", description: str = "", colour: Optional[int] = None) -> discord.Embed:
    return discord.Embed(title=title or None, description=description or None,
                         color=discord.Color(colour) if colour is not None else color(cfg))


def apply_icons(tokens: dict[str, str]) -> None:
    """Use the uploaded game icons (keys: element, role, star1..star3 or star_collab)."""
    for key in ELEMENT_EMOJI:
        if key in tokens:
            ELEMENT_EMOJI[key] = tokens[key]
    for key in ROLE_EMOJI:
        if key in tokens:
            ROLE_EMOJI[key] = tokens[key]
    for rarity in STAR_EMOJI:
        name = f"star{rarity}" if isinstance(rarity, int) else f"star_{rarity}"
        if name in tokens:
            STAR_EMOJI[rarity] = tokens[name]


def partial_emoji(token: str):
    """Emoji usable on a button or a select option (custom or Unicode)."""
    return discord.PartialEmoji.from_str(token) if token.startswith("<") else token


def stars_text(n: int) -> str:
    """Plain stars, for titles, field names, labels and code blocks."""
    return "★" * max(0, int(n))


def stars(n: int) -> str:
    """Gold star icons (weapons)."""
    return STAR_EMOJI[3] * max(0, int(n))


def rarity(n: int) -> str:
    """n stars in the colour of rarity n (1★ red, 2★ blue, 3★ gold)."""
    return STAR_EMOJI.get(max(1, min(3, int(n))), STAR_EMOJI[3]) * max(0, int(n))


def hero_stars(hero: Hero, n: Optional[int] = None) -> str:
    """The stars of a hero (n = its current stars, else its base rarity), always in the colour of its base rarity:
    a 1★ hero evolved to 5★ keeps red stars; collab heroes have pink ones."""
    count = hero.rarity if n is None else n
    icon = STAR_EMOJI["collab"] if hero.collab else STAR_EMOJI.get(max(1, min(3, hero.rarity)), STAR_EMOJI[3])
    return icon * max(0, int(count))


def hero_colour(hero: Hero) -> int:
    return COLLAB_COLOR if hero.collab else RARITY_COLORS.get(hero.rarity, RARITY_COLORS[3])


def element(key: str) -> str:
    return f"{ELEMENT_EMOJI.get(key, '')} {ELEMENT_FR.get(key, key)}"


def role(key: str) -> str:
    return f"{ROLE_EMOJI.get(key, '')} {ROLE_FR.get(key, key)}"


def hero_line(hero: Hero, star_count: Optional[int] = None, level: Optional[int] = None) -> str:
    """'<element><role> **Name** · ★★★ · niv. 40'"""
    parts = [f"{ELEMENT_EMOJI.get(hero.element, '')}{ROLE_EMOJI.get(hero.role, '')} **{hero.name}**"]
    if star_count is not None:
        parts.append(hero_stars(hero, star_count))
    if level is not None:
        parts.append(f"niv. {level}")
    return " · ".join(parts)


def weapon_line(cfg, weapon: WeaponDef, star_count: Optional[int] = None, level: Optional[int] = None) -> str:
    kind = cfg.weapons.type_names.get(weapon.weapon_type, weapon.weapon_type)
    excl = " ✦" if weapon.is_exclusive else ""
    parts = [f"**{weapon.name}**{excl}", kind]
    if star_count is not None:
        parts.append(stars(star_count))
    if level is not None:
        parts.append(f"niv. {level}")
    return " · ".join(parts)


def progress_bar(current: float, maximum: float, width: int = 12) -> str:
    ratio = 0 if maximum <= 0 else max(0.0, min(1.0, current / maximum))
    filled = round(ratio * width)
    return "▰" * filled + "▱" * (width - filled)


def num(n: int) -> str:
    return fmt_num(n)


def rank(index: int) -> str:
    """Leaderboard position: `1.`, `2.`…"""
    return f"`{index + 1}.`"


def paginate(lines: list[str], per_page: int = 15, limit: int = 3900) -> list[str]:
    """Pages of at most `per_page` lines and `limit` characters (custom emojis make lines long)."""
    pages: list[str] = []
    for i in range(0, len(lines), per_page):
        pages.extend(chunk_lines(lines[i:i + per_page], limit))
    return pages or [""]


def chunk_lines(lines: list[str], limit: int = 3900) -> list[str]:
    """Split lines into chunks shorter than `limit` characters."""
    pages, current = [], ""
    for line in lines:
        if len(current) + len(line) + 1 > limit and current:
            pages.append(current)
            current = ""
        current += line + "\n"
    if current:
        pages.append(current)
    return pages or [""]
