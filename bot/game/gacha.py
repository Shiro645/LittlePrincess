"""Pure summoning logic (no database, no Discord)."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from ..config import int_keys
from ..gamedata import GameData

HERO = "hero"
WEAPON = "weapon"


@dataclass
class Banner:
    id: str                 # standard | featured | weapon
    kind: str               # hero | weapon
    name: str
    featured_hero: Optional[str] = None     # featured hero key
    featured_weapon: Optional[str] = None   # featured weapon key


@dataclass
class Pull:
    kind: str
    key: str
    rarity: int
    featured: bool = False
    pity: bool = False


def rotation_start(now: datetime, hour: int) -> datetime:
    """Start of the featured day containing `now` (the featured hero changes every day at `hour`)."""
    start = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    return start


def featured_pool(data: GameData) -> list[str]:
    """3★ heroes that can be featured: the ones with an exclusive weapon first (it is featured too)."""
    heroes = data.heroes_by_rarity(3)
    with_weapon = [h.key for h in heroes if h.exclusive_weapon and h.exclusive_weapon in data.weapons]
    return sorted(with_weapon or [h.key for h in heroes])


def featured_hero_key(cfg, data: GameData, now: datetime) -> Optional[str]:
    """Featured hero of the day: config rotation, otherwise a shuffled cycle (no repeat until all were featured)."""
    start = rotation_start(now, int(cfg.gacha.featured_change_hour))
    day_index = start.toordinal()
    rotation = [str(k) for k in cfg.gacha.get("featured_rotation", []) if str(k) in data.heroes]
    if rotation:
        return rotation[day_index % len(rotation)]
    pool = featured_pool(data)
    if not pool:
        return None
    cycle, position = divmod(day_index, len(pool))
    order = list(pool)
    random.Random(f"featured-{cycle}").shuffle(order)
    return order[position]


def banners(cfg, data: GameData, now: datetime) -> dict[str, Banner]:
    featured = featured_hero_key(cfg, data, now)
    hero = data.hero(featured) if featured else None
    featured_weapon = None
    if hero and hero.exclusive_weapon and hero.exclusive_weapon in data.weapons:
        featured_weapon = hero.exclusive_weapon
    weapon_name = data.weapon(featured_weapon).name if featured_weapon else None
    return {
        "standard": Banner("standard", HERO, "Bannière standard"),
        "featured": Banner("featured", HERO, f"Vedette : {hero.name if hero else '?'}", featured_hero=featured),
        "weapon": Banner("weapon", WEAPON, f"Arme vedette : {weapon_name}" if weapon_name else "Bannière d'armes",
                         featured_weapon=featured_weapon),
    }


def _roll_rarity(rng: random.Random, rates: dict[int, float]) -> int:
    total = sum(rates.values())
    roll = rng.uniform(0, total)
    acc = 0.0
    for rarity in sorted(rates, reverse=True):
        acc += rates[rarity]
        if roll < acc:
            return rarity
    return min(rates)


def roll(
    cfg,
    data: GameData,
    banner: Banner,
    count: int,
    pity_counter: int,
    rng: Optional[random.Random] = None,
) -> tuple[list[Pull], int]:
    """Perform `count` summons. Returns the pulls and the new pity counter."""
    rng = rng or random.Random()
    is_hero = banner.kind == HERO
    rates = int_keys(cfg.gacha.hero_rates if is_hero else cfg.gacha.weapon_rates)
    top = max(rates)
    pity_limit = int(cfg.gacha.pity_hero if is_hero else cfg.gacha.pity_weapon)
    min_ten = int(cfg.gacha.ten_pull_min_hero_rarity if is_hero else cfg.gacha.ten_pull_min_weapon_rarity)
    featured_share = float(cfg.gacha.featured_share)

    pulls: list[Pull] = []
    for i in range(count):
        rarity = _roll_rarity(rng, rates)
        pity = False
        if rarity < top and pity_limit > 0 and pity_counter + 1 >= pity_limit:
            rarity, pity = top, True
        # x10 guarantee: the last pull is raised to the minimum rarity
        if count >= 10 and i == count - 1 and min_ten and all(p.rarity < min_ten for p in pulls) and rarity < min_ten:
            rarity = min_ten
        pity_counter = 0 if rarity == top else pity_counter + 1
        pulls.append(_pick(data, banner, rarity, featured_share, rng, pity))
    return pulls, pity_counter


def _pick(data: GameData, banner: Banner, rarity: int, featured_share: float, rng: random.Random, pity: bool) -> Pull:
    if banner.kind == HERO:
        pool = data.heroes_by_rarity(rarity)
        while not pool and rarity > 1:
            rarity -= 1
            pool = data.heroes_by_rarity(rarity)
        if rarity == 3 and banner.featured_hero and rng.random() < featured_share:
            return Pull(HERO, banner.featured_hero, 3, featured=True, pity=pity)
        hero = rng.choice(pool)
        return Pull(HERO, hero.key, hero.rarity, featured=hero.key == banner.featured_hero, pity=pity)
    pool = data.weapons_by_rarity(rarity)
    while not pool and rarity > 1:
        rarity -= 1
        pool = data.weapons_by_rarity(rarity)
    if rarity == 5 and banner.featured_weapon and rng.random() < featured_share:
        return Pull(WEAPON, banner.featured_weapon, 5, featured=True, pity=pity)
    weapon = rng.choice(pool)
    return Pull(WEAPON, weapon.key, weapon.rarity, featured=weapon.key == banner.featured_weapon, pity=pity)
