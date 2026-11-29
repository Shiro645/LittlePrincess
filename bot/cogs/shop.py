"""Shop panel and gifts between players: /boutique, /donner."""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from .. import timeutil
from ..services.collection import GameError
from ..services.players import credit_sync, debit_sync, ensure_sync, format_rewards
from ..ui import format as ui
from ..ui.format import num
from ._common import bot_of

log = logging.getLogger(__name__)

TYPE_REWARD = {"gems": "gems", "hero_ticket": "hero_tickets", "weapon_ticket": "weapon_tickets"}
TYPE_EMOJI = {"gems": "💎", "hero_ticket": "🎫", "weapon_ticket": "🎟️", "star_up": "🌟"}
PERIOD_FR = {"day": "aujourd'hui", "week": "cette semaine", "none": "au total"}
CURRENCY_CHOICES = [app_commands.Choice(name="💎 Gemmes", value="gems"), app_commands.Choice(name="🪙 Or", value="gold")]
MAX_QUANTITY = 50


def period_key(cfg, period: str) -> str:
    if period == "day":
        return "d:" + timeutil.day_key(cfg)
    if period == "week":
        return "w:" + timeutil.week_key(cfg)
    return "all"


def find_item(cfg, item_id: str) -> dict:
    for item in cfg.shop["items"]:
        if item["id"] == item_id:
            return item
    raise GameError("Article inconnu.")


def item_emoji(item: dict) -> str:
    return str(item.get("emoji") or TYPE_EMOJI.get(item["type"], "🛍️"))


def item_gives(item: dict) -> str:
    amount = int(item.get("amount", 1))
    kind = item["type"]
    if kind in TYPE_REWARD:
        return format_rewards({TYPE_REWARD[kind]: amount})
    if kind == "star_up":
        return "+1★ sur un héros de ton choix"
    return kind


async def bought_count(bot, user_id: int, item: dict) -> int:
    period = period_key(bot.cfg, str(item.get("limit_period", "none")))
    return await bot.db.fetchval("SELECT count FROM shop_purchases WHERE user_id = ? AND item_id = ? AND period = ?",
                                 (user_id, item["id"], period), 0)


def remaining(item: dict, bought: int) -> Optional[int]:
    limit = int(item.get("limit", 0) or 0)
    return max(0, limit - bought) if limit else None


def stock_text(item: dict, bought: int) -> str:
    left = remaining(item, bought)
    if left is None:
        return "illimité"
    return f"{left}/{item['limit']} {PERIOD_FR.get(str(item.get('limit_period', 'none')), '')}".strip()


async def buy(bot, user_id: int, item: dict, quantity: int, hero=None) -> tuple[str, list]:
    """Buy `quantity` times an item. Returns (what was received, unlocked achievements)."""
    cfg = bot.cfg
    kind = item["type"]
    if kind == "star_up" and hero is None:
        raise GameError("Choisis d'abord le héros à éveiller.")
    period = period_key(cfg, str(item.get("limit_period", "none")))
    limit = int(item.get("limit", 0) or 0)
    price = {k: int(v) * quantity for k, v in item["price"].items()}

    def _tx(conn):
        ensure_sync(conn, cfg, user_id)
        row = conn.execute("SELECT count FROM shop_purchases WHERE user_id = ? AND item_id = ? AND period = ?",
                           (user_id, item["id"], period)).fetchone()
        bought = row["count"] if row else 0
        if limit and bought + quantity > limit:
            raise GameError(f"Limite atteinte : encore {max(0, limit - bought)} achat(s) possible(s) pour cette période.")
        if not debit_sync(conn, user_id, price):
            raise GameError(f"Pas assez de ressources : il faut {format_rewards(price)}.")
        if kind in TYPE_REWARD:
            gained = {TYPE_REWARD[kind]: int(item.get("amount", 1)) * quantity}
            credit_sync(conn, user_id, gained)
            detail = format_rewards(gained)
        elif kind == "star_up":
            stars = 0
            for _ in range(quantity):
                stars = bot.collection.star_up_sync(conn, user_id, hero.key)
            detail = f"**{hero.name}** passe à {ui.stars(stars)}"
            bot.progress.set_max_sync(conn, user_id, "max_hero_stars", stars)
        else:
            raise GameError(f"Type d'article inconnu : {kind}")
        conn.execute("INSERT INTO shop_purchases (user_id, item_id, period, count) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(user_id, item_id, period) DO UPDATE SET count = count + excluded.count",
                     (user_id, item["id"], period, quantity))
        return detail, bot.progress.record_sync(conn, user_id, "shop_purchase", quantity)

    return await bot.db.transaction(_tx)


# ---------------------------------------------------------------------------
#  Shop panel (ephemeral): item list -> item card with quantity and "Acheter"
# ---------------------------------------------------------------------------

class ShopView(discord.ui.View):
    def __init__(self, bot, user_id: int, item_id: Optional[str] = None, quantity: int = 1,
                 hero_key: Optional[str] = None):
        super().__init__(timeout=600)
        self.bot, self.user_id = bot, user_id
        self.item_id, self.quantity, self.hero_key = item_id, quantity, hero_key

    @property
    def item(self) -> Optional[dict]:
        try:
            return find_item(self.bot.cfg, self.item_id) if self.item_id else None
        except GameError:
            return None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Cette boutique n'est pas la tienne : tape `/boutique`.",
                                                    ephemeral=True)
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        if isinstance(error, GameError):
            await self.render(interaction, f"❌ {error}")
            return
        log.error("Shop panel error", exc_info=error)
        message = "💥 Erreur inattendue (voir les logs du bot)."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    # -- screens ------------------------------------------------------------------

    async def build(self, note: Optional[str] = None) -> discord.Embed:
        """Embed and components of the current screen (list or item card)."""
        self.clear_items()
        bot, cfg = self.bot, self.bot.cfg
        player = await bot.players.get(self.user_id)
        wallet = (f"💎 **{num(player['gems'])}**　🪙 **{num(player['gold'])}**　"
                  f"🎫 **{player['hero_tickets']}**　🎟️ **{player['weapon_tickets']}**")
        items = list(cfg.shop["items"])
        counts = {i["id"]: await bought_count(bot, self.user_id, i) for i in items}
        self.add_item(ItemSelect(items, counts, self.item_id))
        item = self.item
        if item is None:
            blocks = [f"{item_emoji(i)} **{i['name']}**\n"
                      f"　Prix : {format_rewards(i['price'])}　·　Reste : {stock_text(i, counts[i['id']])}"
                      for i in items]
            e = ui.embed(cfg, "🛒 Boutique de la guilde", f"Ton porte-monnaie : {wallet}\n\n" + "\n\n".join(blocks))
            e.set_footer(text="Choisis un article dans le menu pour l'acheter.")
            if note:
                e.description = f"{note}\n\n{e.description}"
            return e

        left = remaining(item, counts[item["id"]])
        max_qty = min(MAX_QUANTITY, left if left is not None else MAX_QUANTITY)
        self.quantity = max(1, min(self.quantity, max(1, max_qty)))
        total = {k: int(v) * self.quantity for k, v in item["price"].items()}
        affordable = all(player[k] >= v for k, v in total.items())
        hero = None
        if item["type"] == "star_up":
            heroes = await self.upgradable_heroes()
            if self.hero_key not in {h.key for h, _ in heroes}:
                self.hero_key = None
            hero = bot.data.hero(self.hero_key) if self.hero_key else None
            if heroes:
                self.add_item(HeroSelect(heroes, self.hero_key))
        lines = [
            f"**Contenu** : {item_gives(item)}",
            f"**Prix** : {format_rewards(item['price'])} l'unité",
            f"**Reste** : {stock_text(item, counts[item['id']])}",
        ]
        if item["type"] == "star_up":
            lines.append(f"**Héros** : {ui.hero_line(hero) if hero else '❔ choisis-le dans le menu'}")
        lines += ["", f"**Quantité** : {self.quantity}　·　**Total** : {format_rewards(total)}",
                  "", f"Ton porte-monnaie : {wallet}"]
        if not affordable:
            lines.append("⚠️ Pas assez de ressources pour cette quantité.")
        e = ui.embed(cfg, f"{item_emoji(item)} {item['name']}", "\n".join(lines))
        if note:
            e.description = f"{note}\n\n{e.description}"
        sold_out = left == 0
        self.add_item(QuantityButton(-1, disabled=self.quantity <= 1 or sold_out))
        self.add_item(QuantityButton(+1, disabled=self.quantity >= max_qty or sold_out))
        self.add_item(BuyButton(total, disabled=sold_out or not affordable
                                or (item["type"] == "star_up" and hero is None)))
        self.add_item(BackButton())
        e.set_footer(text="Épuisé pour cette période." if sold_out else "Ajuste la quantité puis clique sur Acheter.")
        return e

    async def upgradable_heroes(self) -> list:
        star_max = int(self.bot.cfg.progression.star_max)
        rows = await self.bot.collection.heroes(self.user_id)
        heroes = [(self.bot.data.hero(r["hero_key"]), r["stars"]) for r in rows if r["stars"] < star_max]
        heroes = [(h, s) for h, s in heroes if h is not None]
        return sorted(heroes, key=lambda hs: (-hs[0].rarity, -hs[1], hs[0].name))[:25]

    async def render(self, interaction: discord.Interaction, note: Optional[str] = None) -> None:
        embed = await self.build(note)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)


class ItemSelect(discord.ui.Select):
    def __init__(self, items: list[dict], counts: dict, current: Optional[str]):
        options = [discord.SelectOption(
            label=item["name"][:100], value=item["id"], emoji=ui.partial_emoji(item_emoji(item)),
            description=f"{format_rewards(item['price'])} · reste {stock_text(item, counts[item['id']])}"[:100],
            default=item["id"] == current) for item in items[:25]]
        super().__init__(placeholder="Choisir un article…", options=options or [discord.SelectOption(label="—")],
                         disabled=not options, row=0)

    async def callback(self, interaction: discord.Interaction):
        view: ShopView = self.view
        if view.item_id != self.values[0]:
            view.item_id, view.quantity, view.hero_key = self.values[0], 1, None
        await view.render(interaction)


class HeroSelect(discord.ui.Select):
    def __init__(self, heroes: list, current: Optional[str]):
        super().__init__(placeholder="Choisir le héros à éveiller…", row=1, options=[
            discord.SelectOption(label=f"{hero.name} — {ui.stars_text(stars)}"[:100], value=hero.key,
                                 emoji=ui.partial_emoji(ui.ELEMENT_EMOJI.get(hero.element, "⚪")),
                                 default=hero.key == current)
            for hero, stars in heroes])

    async def callback(self, interaction: discord.Interaction):
        self.view.hero_key = self.values[0]
        await self.view.render(interaction)


class QuantityButton(discord.ui.Button):
    def __init__(self, step: int, disabled: bool):
        super().__init__(label="−1" if step < 0 else "+1", style=discord.ButtonStyle.secondary, disabled=disabled, row=2)
        self.step = step

    async def callback(self, interaction: discord.Interaction):
        self.view.quantity += self.step
        await self.view.render(interaction)


class BuyButton(discord.ui.Button):
    def __init__(self, total: dict, disabled: bool):
        super().__init__(label=f"Acheter ({format_rewards(total)})"[:80], emoji="🛒",
                         style=discord.ButtonStyle.success, disabled=disabled, row=2)

    async def callback(self, interaction: discord.Interaction):
        view: ShopView = self.view
        item = view.item
        if item is None:
            raise GameError("Cet article n'est plus en vente.")
        hero = view.bot.data.hero(view.hero_key) if view.hero_key else None
        quantity = view.quantity
        detail, unlocked = await buy(view.bot, view.user_id, item, quantity, hero)
        view.quantity = 1
        await view.render(interaction, f"✅ Acheté : **{item['name']}** ×{quantity} → {detail}")
        await view.bot.notify_achievements(interaction.user, unlocked, interaction.channel)


class BackButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Tous les articles", emoji="⬅️", style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction: discord.Interaction):
        view: ShopView = self.view
        view.item_id, view.quantity, view.hero_key = None, 1, None
        await view.render(interaction)


class Shop(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="boutique", description="Ouvrir la boutique de la guilde")
    async def boutique(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        view = ShopView(bot, interaction.user.id)
        embed = await view.build()
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="donner", description="Donner des gemmes ou de l'or à un membre")
    @app_commands.describe(membre="Le bénéficiaire", monnaie="Gemmes ou or", montant="Montant")
    @app_commands.choices(monnaie=CURRENCY_CHOICES)
    async def donner(self, interaction: discord.Interaction, membre: discord.Member, monnaie: app_commands.Choice[str],
                     montant: app_commands.Range[int, 1, 10_000_000]) -> None:
        bot = bot_of(interaction)
        cfg = bot.cfg
        if not cfg.gifts.enabled:
            raise GameError("Les dons sont désactivés.")
        sender = interaction.user
        if membre.bot or membre.id == sender.id:
            raise GameError("Choisis un autre membre.")
        currency = monnaie.value
        cap = int(cfg.gifts.daily_cap.get(currency, 0))
        day = timeutil.day_key(cfg)

        def _tx(conn):
            player = ensure_sync(conn, cfg, sender.id)
            ensure_sync(conn, cfg, membre.id)
            if player["level"] < int(cfg.gifts.min_level):
                raise GameError(f"Il faut être niveau {cfg.gifts.min_level} pour faire des dons.")
            given = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM gifts WHERE sender = ? AND currency = ? AND day = ?",
                                 (sender.id, currency, day)).fetchone()[0]
            if given + montant > cap:
                raise GameError(f"Plafond de dons atteint : tu peux encore donner {num(max(0, cap - given))} "
                                f"{monnaie.name} aujourd'hui.")
            if not debit_sync(conn, sender.id, {currency: montant}):
                raise GameError("Tu n'as pas assez de ressources.")
            credit_sync(conn, membre.id, {currency: montant})
            conn.execute("INSERT INTO gifts (sender, receiver, currency, amount, day) VALUES (?, ?, ?, ?, ?)",
                         (sender.id, membre.id, currency, montant, day))
            return bot.progress.record_sync(conn, sender.id, "gift")

        unlocked = await bot.db.transaction(_tx)
        await interaction.response.send_message(
            f"🎁 {sender.mention} offre {format_rewards({currency: montant})} à {membre.mention} !",
            allowed_mentions=discord.AllowedMentions(users=[membre]))
        await bot.notify_achievements(sender, unlocked, interaction.channel)


async def setup(bot) -> None:
    await bot.add_cog(Shop(bot))
