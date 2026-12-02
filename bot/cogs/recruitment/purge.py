"""Deleted guild post: a button under the notice in the logs channel deletes the guild's role and channel.

The button asks for a confirmation first (deleting a role takes it from every member, a deleted channel loses its
messages). It refuses while the role or the channel belongs to a guild again (a new post of the same name).
"""

from __future__ import annotations

import logging
from typing import Optional

import discord

from ...journal import describe_error
from ...services.collection import GameError
from ...ui.views import BaseView, show_error
from .._common import bot_of
from .common import can_manage, role_of

log = logging.getLogger(__name__)


def purge_view(role_id: int, channel_id: Optional[int]) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PurgeButton(role_id, channel_id or 0))
    return view


def targets(server: discord.Guild, role_id: int, channel_id: int):
    """The role and the channel, if they still exist."""
    role = role_of(server, role_id)
    channel = server.get_channel(channel_id) if channel_id else None
    return role, channel


def describe(role: Optional[discord.Role], channel) -> str:
    parts = []
    if role is not None:
        parts.append(f"le rôle **{role.name}**")
    if channel is not None:
        parts.append(f"le salon **#{channel.name}**")
    return " et ".join(parts)


async def check_unused(bot, role_id: int, channel_id: int) -> None:
    row = await bot.db.fetchone("SELECT name FROM guild_posts WHERE role_id = ? OR channel_id = ?",
                                (role_id, channel_id or -1))
    if row:
        raise GameError(f"Ce rôle ou ce salon sert de nouveau à la guilde **{row['name']}** : rien n'est supprimé.")


async def close_notice(message: Optional[discord.Message], line: str) -> None:
    """Remove the button from the notice in the logs and say what happened."""
    if message is None:
        return
    try:
        await message.edit(content=f"{message.content}\n{line}"[:2000], view=None,
                           allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException as exc:
        log.warning("Cannot update the notice %s in the logs channel: %s", message.id, exc)


class PurgeButton(discord.ui.DynamicItem[discord.ui.Button], template=r"lp:rec:purge:(?P<role>\d+):(?P<channel>\d+)"):
    """Under "the post of guild X no longer exists": delete its role and channel (staff, after a confirmation)."""

    def __init__(self, role_id: int, channel_id: int = 0):
        label = {(True, True): "Supprimer le rôle et le salon", (True, False): "Supprimer le rôle",
                 (False, True): "Supprimer le salon"}.get((bool(role_id), bool(channel_id)), "Supprimer")
        super().__init__(discord.ui.Button(label=label, emoji="🗑️", style=discord.ButtonStyle.danger,
                                           custom_id=f"lp:rec:purge:{role_id}:{channel_id}"))
        self.role_id, self.channel_id = role_id, channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(int(match["role"]), int(match["channel"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self.ask(interaction)
        except Exception as exc:     # dynamic items only log their errors: show them to the user
            await show_error(interaction, exc)

    async def ask(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        if not can_manage(bot, interaction.user):
            raise GameError("Seuls le staff et les admins du recrutement peuvent supprimer le rôle et le salon "
                            "d'une guilde.")
        await check_unused(bot, self.role_id, self.channel_id)
        role, channel = targets(interaction.guild, self.role_id, self.channel_id)
        if role is None and channel is None:
            await interaction.response.send_message("Le rôle et le salon n'existent déjà plus.", ephemeral=True)
            await close_notice(interaction.message, "✅ Rôle et salon déjà supprimés.")
            return
        warning = []
        if role is not None:
            count = len(role.members)
            warning.append(f"le rôle sera retiré à ses {count} membre{'s' if count > 1 else ''}"
                           if count else "personne n'a ce rôle")
        if channel is not None:
            warning.append("les messages du salon seront perdus")
        view = ConfirmPurge(interaction.user.id, self.role_id, self.channel_id, interaction.message)
        await interaction.response.send_message(
            f"🗑️ Supprimer définitivement {describe(role, channel)} ? C'est irréversible : {', '.join(warning)}.",
            view=view, ephemeral=True)


class ConfirmPurge(BaseView):
    def __init__(self, user_id: int, role_id: int, channel_id: int, notice: Optional[discord.Message]):
        super().__init__(timeout=120)
        self.owners = (user_id,)
        self.role_id, self.channel_id, self.notice = role_id, channel_id, notice

    @discord.ui.button(label="Oui, supprimer", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        bot = bot_of(interaction)
        await check_unused(bot, self.role_id, self.channel_id)
        role, channel = targets(interaction.guild, self.role_id, self.channel_id)
        reason = f"Post de guilde supprimé : demandé par {interaction.user}"
        done, problems = [], []
        for thing, label in ((channel, f"le salon **#{getattr(channel, 'name', '')}**"),
                             (role, f"le rôle **{getattr(role, 'name', '')}**")):
            if thing is None:
                continue
            try:
                await thing.delete(reason=reason)
                done.append(label)
            except discord.HTTPException as exc:
                problems.append(f"{label} : {describe_error(exc)}")
        self.stop()
        text = (f"✅ Supprimé : {' et '.join(done)}." if done else "")
        if problems:
            text += "\n⚠️ Impossible de supprimer " + " · ".join(problems) + ". Le bouton reste dans les logs."
        await interaction.response.edit_message(content=text.strip(), view=None)
        if done:
            await bot.log_event(f"🗑️ {interaction.user.mention} a supprimé {' et '.join(done)} d'une guilde dont le "
                                "post n'existe plus.")
        if not problems:
            await close_notice(self.notice, f"✅ Supprimé par {interaction.user.mention}.")

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Rien n'a été supprimé.", view=None)
