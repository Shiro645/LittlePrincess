"""Recruitment helpers shared by the panel, the form, the tickets and the cog."""

from __future__ import annotations

import logging
from typing import Optional

import discord

from ...services.collection import GameError
from ...services.guild_forum import GuildCard
from ...ui.views import is_staff
from .._common import bot_of

log = logging.getLogger(__name__)


OPEN_STATUSES = ("open", "oriented", "waiting")


def rcfg(bot):
    return bot.cfg.recruitment


def alliance_guilds(bot) -> list[GuildCard]:
    """The guilds of the alliance: one per post of the guild forum, each with its Discord role."""
    cog = bot.get_cog("Recruitment")
    return cog.guild_cards() if cog else []


def guild_by_role(bot, role_id: Optional[int]) -> Optional[GuildCard]:
    return next((g for g in alliance_guilds(bot) if g.role == int(role_id or 0)), None)


def role_of(server: discord.Guild, role_id) -> Optional[discord.Role]:
    return server.get_role(int(role_id)) if role_id else None


def role_ids(values) -> set[int]:
    return {int(v) for v in (values or []) if v}


def fill(text: str, **values: str) -> str:
    """Replace {guild}, {member}… without failing on other braces."""
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def members_count(server: discord.Guild, guild: GuildCard) -> int:
    role = role_of(server, guild.role)
    return len(role.members) if role else 0


def can_manage(bot, member: discord.abc.User) -> bool:
    """Orient, wait-list and refuse: recruitment admins and the bot staff."""
    if is_staff(bot.cfg, member):
        return True
    return isinstance(member, discord.Member) and bool(role_ids(rcfg(bot).roles.admins) & {r.id for r in member.roles})


def can_validate(bot, member: discord.abc.User, guild_role: Optional[int]) -> bool:
    """Validate: admins, or a leader/officer who belongs to the target guild."""
    if can_manage(bot, member):
        return True
    if not isinstance(member, discord.Member) or not guild_role:
        return False
    mine = {r.id for r in member.roles}
    chiefs = role_ids(rcfg(bot).roles.leaders) | role_ids(rcfg(bot).roles.officers)
    return bool(chiefs & mine) and int(guild_role) in mine


def guild_chiefs(bot, server: discord.Guild, guild_role: Optional[int]) -> list[discord.Member]:
    """Leaders and officers of a guild: members with the guild role and a leader or officer role."""
    role = role_of(server, guild_role)
    if role is None:
        return []
    chiefs = role_ids(rcfg(bot).roles.leaders) | role_ids(rcfg(bot).roles.officers)
    return [m for m in role.members if chiefs & {r.id for r in m.roles}]


async def add_to_thread(thread, members: list) -> None:
    """Add members to a private ticket thread (role mentions do not always add them)."""
    if not isinstance(thread, discord.Thread):
        return
    for member in members:
        try:
            await thread.add_user(member)
        except discord.HTTPException as exc:
            log.warning("Cannot add %s to the ticket thread %s: %s", member, thread.id, exc)


async def fetch_thread(bot, thread_id: Optional[int]) -> Optional[discord.Thread]:
    """A ticket thread, even archived (archived threads are not in the cache)."""
    if not thread_id:
        return None
    channel = bot.get_channel(int(thread_id))
    if channel is None:
        try:
            channel = await bot.fetch_channel(int(thread_id))
        except discord.HTTPException:
            return None
    return channel if isinstance(channel, discord.Thread) else None


async def check_manager(interaction: discord.Interaction) -> bool:
    if can_manage(bot_of(interaction), interaction.user):
        return True
    await interaction.response.send_message("⛔ Réservé aux admins du recrutement.", ephemeral=True)
    return False


async def send_dm(member: discord.abc.User, text: str) -> bool:
    try:
        await member.send(text)
        return True
    except discord.HTTPException:
        return False


async def fetch_user(bot, user_id: int) -> Optional[discord.User]:
    user = bot.get_user(user_id)
    if user:
        return user
    try:
        return await bot.fetch_user(user_id)
    except discord.HTTPException:
        return None


async def change_roles(bot, member: discord.Member, add: list, remove: list, reason: str) -> Optional[str]:
    """Add/remove roles and note it in the logs channel; returns an error text instead of raising."""
    add = [r for r in add if r and r not in member.roles]
    remove = [r for r in remove if r and r in member.roles]
    if not add and not remove:
        return None
    error = None
    try:
        if add:
            await member.add_roles(*add, reason=reason)
        if remove:
            await member.remove_roles(*remove, reason=reason)
    except discord.Forbidden:
        error = ("le bot ne peut pas changer ces rôles : il lui faut la permission *Gérer les rôles* et son rôle "
                 "doit être au-dessus des rôles à donner")
    except discord.HTTPException as exc:
        error = f"changement de rôles impossible ({exc})"
    await bot.log_event(roles_log(member, add, remove, reason, error))
    return error


def roles_log(member: discord.abc.User, add: list, remove: list, reason: str, error: Optional[str] = None) -> str:
    """"🎭 @pseudo a reçu le rôle @En attente (Recrutement : demande envoyée)"."""
    def names(roles):
        return ", ".join(r.mention for r in roles)
    if error:
        return f"⚠️ Rôles de {member.mention} non modifiés ({reason}) : {error}."
    changes = []
    if add:
        changes.append(f"reçu {'le rôle' if len(add) == 1 else 'les rôles'} {names(add)}")
    if remove:
        changes.append(f"perdu {'le rôle' if len(remove) == 1 else 'les rôles'} {names(remove)}")
    return f"🎭 {member.mention} a {' et '.join(changes)} ({reason})"


async def open_ticket(bot, user_id: int):
    marks = ",".join("?" * len(OPEN_STATUSES))
    return await bot.db.fetchone(f"SELECT * FROM recruit_tickets WHERE user_id = ? AND status IN ({marks}) "
                                 "ORDER BY id DESC LIMIT 1", (user_id, *OPEN_STATUSES))


async def live_ticket(bot, ticket_id: int):
    ticket = await bot.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (ticket_id,))
    if ticket is None:
        raise GameError("Ticket introuvable.")
    if ticket["status"] not in OPEN_STATUSES:
        raise GameError("Ce ticket est déjà fermé.")
    return ticket


async def close_thread(channel) -> None:
    """Close a ticket: archived and locked. Without « Gérer les fils », the bot can still archive the threads it
    opened (then a player who writes there reopens it)."""
    if not isinstance(channel, discord.Thread):
        return
    try:
        await channel.edit(archived=True, locked=True, reason="Ticket traité")
        return
    except discord.Forbidden:
        pass                                  # cannot lock: archive only
    except discord.HTTPException as exc:
        log.warning("Cannot close ticket %s: %s", channel.mention, exc)
        return
    try:
        await channel.edit(archived=True, reason="Ticket traité")
    except discord.HTTPException as exc:
        log.warning("Cannot close ticket %s: %s", channel.mention, exc)
        return
    log.warning("Ticket %s archived but not locked: give the bot « Gérer les fils » in #%s",
                channel.mention, getattr(channel.parent, "name", "?"))
