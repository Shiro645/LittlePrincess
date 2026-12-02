"""Summons: /invoquer and /bannieres."""

from __future__ import annotations

import random
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

from .. import timeutil
from ..config import int_keys
from ..game import gacha
from ..game.gacha import HERO
from ..services.collection import GameError, add_pull_sync, copies_needed
from ..services.players import debit_sync, ensure_sync, format_rewards
from ..ui import format as ui
from ..ui.format import num
from ._common import bot_of

BANNER_CHOICES = [
    app_commands.Choice(name="Vedette (héros du jour)", value="featured"),
    app_commands.Choice(name="Standard (héros)", value="standard"),
    app_commands.Choice(name="Armes (arme exclusive du héros du jour)", value="weapon"),
]


def pull_line(data, outcome, is_hero: bool) -> str:
    """'<element><role> **Eunha** <stars> — copie 1/3 vers ★★★★ (vedette)'"""
    pull = outcome.pull
    if is_hero:
        hero = data.hero(pull.key)
        name = f"{ui.ELEMENT_EMOJI.get(hero.element, '')}{ui.ROLE_EMOJI.get(hero.role, '')} **{hero.name}** {ui.hero_stars(hero, pull.rarity)}"
    else:
        weapon = data.weapon(pull.key)
        name = f"**{weapon.name}**{' ✦' if weapon.is_exclusive else ''} {ui.stars(pull.rarity)}"
    if outcome.status == "new":
        status = "nouveau"
    elif outcome.status == "copy":
        status = f"copie {outcome.copies}/{outcome.needed} vers {ui.stars_text(outcome.stars + 1)}"
    elif outcome.status == "star_up":
        status = f"passe {ui.stars_text(outcome.stars)}"
    else:
        status = f"converti en {format_rewards(outcome.converted)}"
    tags = [tag for tag, on in (("vedette", pull.featured), ("garanti", pull.pity)) if on]
    return f"{name} — {status}" + (f" ({', '.join(tags)})" if tags else "")


COUNT_CHOICES = [app_commands.Choice(name="x1", value=1), app_commands.Choice(name="x10", value=10)]


class Gacha(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="invoquer", description="Invoquer des héros ou des armes")
    @app_commands.describe(banniere="La bannière", nombre="Nombre d'invocations",
                           ticket="Utiliser des tickets d'invocation au lieu des gemmes")
    @app_commands.choices(banniere=BANNER_CHOICES, nombre=COUNT_CHOICES)
    async def invoquer(self, interaction: discord.Interaction, banniere: app_commands.Choice[str],
                       nombre: app_commands.Choice[int], ticket: bool = False) -> None:
        bot = bot_of(interaction)
        cfg, data = bot.cfg, bot.data
        banner = gacha.banners(cfg, data, timeutil.now(cfg))[banniere.value]
        count = nombre.value
        is_hero = banner.kind == HERO
        if ticket:
            cost = {"hero_tickets" if is_hero else "weapon_tickets": count}
        else:
            cost = {"gems": int(cfg.gacha.cost_ten if count >= 10 else cfg.gacha.cost_single * count)}
        pity_col = "pity_hero" if is_hero else "pity_weapon"
        user_id = interaction.user.id
        rng = random.Random()

        def _tx(conn):
            player = ensure_sync(conn, cfg, user_id)
            if not debit_sync(conn, user_id, cost):
                raise GameError(f"Il te manque des ressources : coût {format_rewards(cost)}.")
            pulls, pity = gacha.roll(cfg, data, banner, count, player[pity_col], rng)
            conn.execute(f"UPDATE players SET {pity_col} = ? WHERE user_id = ?", (pity, user_id))
            outcomes = []
            for pull in pulls:
                base = data.hero(pull.key).rarity if is_hero else data.weapon(pull.key).rarity
                outcomes.append(add_pull_sync(conn, cfg, user_id, pull, base))
            unlocked = bot.progress.record_sync(conn, user_id, "summon", count)
            three = sum(1 for p in pulls if is_hero and p.rarity == 3)
            if three:
                unlocked += bot.progress.record_sync(conn, user_id, "three_star", three)
            heroes_owned = conn.execute("SELECT COUNT(*) FROM heroes WHERE user_id = ?", (user_id,)).fetchone()[0]
            max_stars = conn.execute("SELECT MAX(stars) FROM heroes WHERE user_id = ?", (user_id,)).fetchone()[0] or 0
            unlocked += bot.progress.set_max_sync(conn, user_id, "heroes_owned", heroes_owned)
            unlocked += bot.progress.set_max_sync(conn, user_id, "max_hero_stars", max_stars)
            return outcomes, pity, unlocked

        outcomes, pity, unlocked = await bot.db.transaction(_tx)

        top = max(int_keys(cfg.gacha.hero_rates if is_hero else cfg.gacha.weapon_rates))
        best = max(outcomes, key=lambda o: o.pull.rarity)
        lines = [pull_line(data, o, is_hero) for o in sorted(outcomes, key=lambda o: -o.pull.rarity)]
        jackpot = best.pull.rarity >= top
        title = ("Invocation légendaire !" if jackpot else "Invocation") + f" · {banner.name}"
        legend = "\n\n-# ✦ arme exclusive · garanti = obtenu par la pitié" if not is_hero else \
            "\n\n-# garanti = obtenu par la pitié"
        e = ui.embed(cfg, title, "\n".join(lines) + legend, colour=ui.RARITY_COLORS.get(best.pull.rarity))
        image = data.hero(best.pull.key).image_url if is_hero else data.weapon(best.pull.key).image_url
        if image:
            e.set_thumbnail(url=image)
        limit = int(cfg.gacha.pity_hero if is_hero else cfg.gacha.pity_weapon)
        e.set_footer(text=f"Payé : {format_rewards(cost)}  •  Pitié : {pity}/{limit}")
        await interaction.response.send_message(embed=e)
        await bot.notify_achievements(interaction.user, unlocked, interaction.channel)

    @app_commands.command(name="bannieres", description="Bannières du jour, taux et pitié")
    async def bannieres(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        cfg, data = bot.cfg, bot.data
        now = timeutil.now(cfg)
        banners = gacha.banners(cfg, data, now)
        player = await bot.players.get(interaction.user.id)
        change = gacha.rotation_start(now, int(cfg.gacha.featured_change_hour)) + timedelta(days=1)
        share = int(float(cfg.gacha.featured_share) * 100)

        e = ui.embed(cfg, "Bannières du jour", f"Prochaine vedette {timeutil.discord_ts(change)}")
        featured = data.hero(banners["featured"].featured_hero) if banners["featured"].featured_hero else None
        if featured:
            e.add_field(name=f"Héros vedette : {featured.name}", inline=False,
                        value=f"{ui.hero_stars(featured)}　{ui.element(featured.element)}　{ui.role(featured.role)}\n"
                              f"{share} % des 3★ obtenus sur cette bannière sont {featured.name}.")
            if featured.image_url:
                e.set_thumbnail(url=featured.image_url)
        weapon = data.weapon(banners["weapon"].featured_weapon) if banners["weapon"].featured_weapon else None
        if weapon:
            e.add_field(name=f"Arme vedette : {weapon.name}", inline=False,
                        value=f"{ui.stars(weapon.rarity)}　Arme exclusive de **{featured.name if featured else '?'}**\n"
                              f"{share} % des armes 5★ obtenues sont celle-ci.")

        def rates(table: dict, icons) -> str:
            return "　".join(f"{icons(r)} **{str(p).replace('.', ',')} %**"
                            for r, p in sorted(int_keys(table).items(), reverse=True))

        e.add_field(name="Taux héros", value=rates(cfg.gacha.hero_rates, ui.rarity), inline=False)
        e.add_field(name="Taux armes", value=rates(cfg.gacha.weapon_rates, ui.stars) + "\n-# 5★ = armes exclusives",
                    inline=False)
        e.add_field(name="Coût", value=f"x1 : {num(cfg.gacha.cost_single)} gemmes\nx10 : {num(cfg.gacha.cost_ten)} gemmes\n"
                                       f"-# ou des tickets avec l'option `ticket`")
        e.add_field(name="Ta pitié", value=f"Héros : **{player['pity_hero']}**/{cfg.gacha.pity_hero}\n"
                                           f"Armes : **{player['pity_weapon']}**/{cfg.gacha.pity_weapon}\n"
                                           f"-# 3★ / 5★ garanti au bout")
        steps = " · ".join(f"{s - 1}→{s}★ : {copies_needed(cfg, s)}" for s in range(2, int(cfg.progression.star_max) + 1))
        e.set_footer(text=f"Copies d'un héros pour gagner une étoile : {steps}. Arme en double : +1★. "
                          "Au-delà de 5★, converti en gemmes et or.")
        await interaction.response.send_message(embed=e, ephemeral=True)


async def setup(bot) -> None:
    await bot.add_cog(Gacha(bot))
