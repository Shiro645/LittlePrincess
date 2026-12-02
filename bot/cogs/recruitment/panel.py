"""The public panel of #demande-de-guilde: guild presentations, "<" / ">" and "Demander à rejoindre"."""

from __future__ import annotations

from typing import Optional

import discord

from ...services.collection import GameError
from ...services.guild_forum import GuildCard
from ...ui import format as ui
from ...ui.views import BaseView, show_error
from .._common import bot_of
from .common import alliance_guilds, open_ticket, rcfg, role_of
from .form import RequestModal
from .transfer import TransferModal, current_guild


REQUEST_ID = "lp:rec:request"

WELCOME_ID = "lp:rec:welcome"      # former first panel (#bienvenue), kept so old messages still work

POSITION_ID = "lp:rec:pos"

PANEL_KEY = "recruit_panel"        # meta: "channel_id:message_id" of the public panel


def card_embed(bot, card: GuildCard, index: int, total: int, server: Optional[discord.Guild]) -> discord.Embed:
    """A guild presentation: post title, post body, post tags and places."""
    e = ui.embed(bot.cfg, f"🏰 {card.name}"[:256], card.description[:4096])
    if card.tags:
        e.add_field(name="Style", value=" · ".join(card.tags)[:1024])
    role = role_of(server, card.role) if server else None
    e.add_field(name="Places", value=f"{len(role.members)}/{card.capacity} membres" if role else f"{card.capacity} places")
    if total > 1:
        e.set_footer(text=f"Guilde {index + 1}/{total}")
    return e


def panel_view(cards: list[GuildCard], index: int, timeout: Optional[float] = None) -> discord.ui.View:
    """"<" [n/total] ">" then "Demander à rejoindre"."""
    view = BaseView(timeout=timeout)
    total = len(cards)
    if total > 1:
        view.add_item(CardNav("p", (index - 1) % total))
        view.add_item(discord.ui.Button(label=f"{index + 1}/{total}", disabled=True, row=0, custom_id=POSITION_ID))
        view.add_item(CardNav("n", (index + 1) % total))
    view.add_item(RequestButton(row=1))
    return view


def panel_content(bot, server: Optional[discord.Guild]) -> dict:
    """The public panel: the request text, then the first guild."""
    cards = alliance_guilds(bot)
    intro = ui.embed(bot.cfg, "📝 Demande pour rejoindre une guilde", rcfg(bot).messages.request_panel)
    intro.set_footer(text="Déjà dans une guilde de l'alliance ? Le même bouton sert à demander un transfert.")
    embeds = [intro]
    if cards:
        embeds.append(card_embed(bot, cards[0], 0, len(cards), server))
    return {"embeds": embeds, "view": panel_view(cards, 0)}


async def show_card(interaction: discord.Interaction, index: int) -> None:
    """From the public panel: open a private copy on that guild. From a private copy: move it."""
    bot = bot_of(interaction)
    cards = alliance_guilds(bot)
    if not cards:
        raise GameError("Aucune guilde à afficher pour le moment.")
    index %= len(cards)
    embed = card_embed(bot, cards[index], index, len(cards), interaction.guild)
    view = panel_view(cards, index, timeout=900)
    message = interaction.message
    if message is not None and message.flags.ephemeral:
        await interaction.response.edit_message(embed=embed, view=view)
    else:
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


async def open_form(interaction: discord.Interaction) -> None:
    """Open the request form, unless the player cannot apply right now."""
    bot = bot_of(interaction)
    cfg = rcfg(bot)
    member = interaction.user
    if not cfg.enabled:
        raise GameError("Le recrutement est fermé pour le moment.")
    if not isinstance(member, discord.Member) or interaction.guild is None:
        return
    if await open_ticket(bot, member.id):
        raise GameError("Tu as déjà une demande en cours : tu recevras la réponse en MP.")
    current = current_guild(bot, member)
    if current is None and role_of(interaction.guild, cfg.roles.member) in member.roles:
        raise GameError("Tu fais partie de l'alliance mais sans rôle de guilde : contacte un admin du recrutement.")
    if not isinstance(bot.get_channel(int(cfg.channels.tickets or 0)), discord.TextChannel):
        raise GameError("Le recrutement n'est pas encore configuré (salon des tickets) : préviens un admin.")
    if current is not None:                   # already in a guild: this is a transfer request
        targets = [g for g in alliance_guilds(bot) if g.role != current.role]
        if not targets:
            raise GameError("Il n'y a pas d'autre guilde dans l'alliance pour le moment.")
        await interaction.response.send_modal(TransferModal(current, targets))
        return
    await interaction.response.send_modal(RequestModal([c.name for c in alliance_guilds(bot)]))


class RequestButton(discord.ui.Button):
    def __init__(self, row: Optional[int] = None):
        super().__init__(label="Demander à rejoindre", emoji="📝", style=discord.ButtonStyle.primary,
                         custom_id=REQUEST_ID, row=row)

    async def callback(self, interaction: discord.Interaction) -> None:
        await open_form(interaction)


class CardNav(discord.ui.DynamicItem[discord.ui.Button], template=r"lp:rec:card:(?P<dir>[pn]):(?P<idx>\d+)"):
    """"<" or ">": the custom id carries the index of the guild to show."""

    def __init__(self, direction: str, index: int):
        super().__init__(discord.ui.Button(label="<" if direction == "p" else ">", style=discord.ButtonStyle.secondary,
                                           row=0, custom_id=f"lp:rec:card:{direction}:{index}"))
        self.direction, self.index = direction, index

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["dir"], int(match["idx"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await show_card(interaction, self.index)
        except Exception as exc:     # dynamic items only log their errors: show them to the user
            await show_error(interaction, exc)


class RequestView(BaseView):
    """Answers the request button on every message (public panel, private copies, panels posted before)."""

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(RequestButton())


class WelcomeView(BaseView):
    """Former first panel (#bienvenue): no longer posted, still opens the form on messages posted before v1.5.1."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Je veux rejoindre une guilde", emoji="🏰", style=discord.ButtonStyle.success,
                       custom_id=WELCOME_ID)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await open_form(interaction)
