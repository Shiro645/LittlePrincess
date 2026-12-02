"""Boss rules that do not depend on Discord: the roster, the boss as a fighter, the solo catch-up fight."""

from __future__ import annotations

import random

from .combat import Battle, BattleResult, BossAttack, Fighter, FighterSpec, boss_turn, make_fighter


def boss_def(cfg, boss_id: str) -> dict:
    """A boss of the roster (the first one if it was removed from the config)."""
    for boss in cfg.boss.roster:
        if boss["id"] == boss_id:
            return boss
    return cfg.boss.roster[0]


def boss_attacks(boss: dict) -> list[BossAttack]:
    return [BossAttack(a["name"], a.get("type", "single"), float(a.get("hp_pct", 20)), int(a.get("weight", 1)),
                       a.get("state")) for a in boss.get("attacks", [])]


def boss_fighter(boss: dict, hp: int, hp_max: int) -> Fighter:
    spec = FighterSpec(name=boss["name"], element=boss.get("element"), role="tank", atk=0,
                       hp=max(1, hp_max), defense=int(boss.get("defense", 500)))
    return Fighter(spec=spec, side=1, max_hp=max(1, hp_max), hp=hp, is_boss=True)


def fight_solo(cfg, specs, boss: dict, hp: int, hp_max: int,
               rng: random.Random | None = None) -> tuple[list[Fighter], Fighter, BattleResult]:
    """The solo catch-up fight: the player's team against the boss for `boss.solo_turns` rounds at most."""
    fighter = boss_fighter(boss, hp if hp > 0 else hp_max or 1, hp_max or 1)
    team = [make_fighter(s, 0, float(cfg.combat.hp_multiplier.boss)) for s in specs]
    battle = Battle(cfg, team + [fighter], rng or random.Random(), leader_skill_only=True)
    attacks = boss_attacks(boss)
    turns = int(cfg.boss.solo_turns)
    for _ in range(turns):
        if not fighter.alive or not any(f.alive for f in team):
            break
        battle.start_round()
        for f in team:
            if fighter.alive:
                battle.act(f)
        boss_turn(battle, fighter, attacks)
        battle.end_round()
    return team, fighter, battle.result(turns)
