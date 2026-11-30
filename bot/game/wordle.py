"""Loldle-style hero wordle: attribute comparison."""

from __future__ import annotations

import random
from dataclasses import dataclass

from ..gamedata import GameData, Hero

OK, NO, UP, DOWN = "ok", "no", "up", "down"

ATTRIBUTES = (
    ("element", "Élément"),
    ("role", "Rôle"),
    ("rarity", "Rareté"),
    ("weapon_type", "Arme"),
    ("chain_start", "Chaîne (début)"),
    ("chain_end", "Chaîne (fin)"),
)


@dataclass
class Clue:
    attribute: str
    label: str
    value: object
    status: str


def compare(guess: Hero, answer: Hero) -> list[Clue]:
    clues = []
    for attr, label in ATTRIBUTES:
        g, a = getattr(guess, attr), getattr(answer, attr)
        if g == a:
            status = OK
        elif attr == "rarity":
            status = UP if a > g else DOWN
        else:
            status = NO
        clues.append(Clue(attr, label, g, status))
    return clues


def pick_answer(data: GameData, day: str, salt: str) -> str:
    keys = sorted(data.heroes)
    if not keys:
        raise ValueError("No heroes loaded")
    return random.Random(f"{salt}-{day}").choice(keys)


@dataclass
class Knowledge:
    """What the guesses tell about one attribute of the answer."""

    attribute: str
    label: str
    found: object = None            # the right value, once guessed
    known: bool = False
    excluded: list = None           # wrong values already tried
    low: int = 0                    # rarity: answer >= low
    high: int = 99                  # rarity: answer <= high


def knowledge(guesses: list[Hero], answer: Hero) -> list[Knowledge]:
    """Sum up every clue so far, attribute by attribute."""
    result = []
    for attr, label in ATTRIBUTES:
        k = Knowledge(attr, label, excluded=[])
        for hero in guesses:
            clue = next(c for c in compare(hero, answer) if c.attribute == attr)
            if clue.status == OK:
                k.found, k.known = clue.value, True
            elif clue.status == UP:
                k.low = max(k.low, int(clue.value) + 1)
            elif clue.status == DOWN:
                k.high = min(k.high, int(clue.value) - 1)
            elif clue.value not in k.excluded:
                k.excluded.append(clue.value)
        if attr == "rarity" and not k.known and k.low and k.low == k.high:
            k.found, k.known = k.low, True
        result.append(k)
    return result
