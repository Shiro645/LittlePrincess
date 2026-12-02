"""Ticket card and controls: orient, wait-list, refuse, validate (they keep working after a restart)."""

from __future__ import annotations

import json
import logging
from typing import Optional, Sequence

import discord

from ...services.collection import GameError
from ...services.guild_forum import GuildCard
from ...ui.views import BaseView, show_error
from .._common import bot_of
from .common import (OPEN_STATUSES, add_to_thread, alliance_guilds, can_validate, change_roles, check_manager,
                     close_thread, fetch_thread, fetch_user, fill, guild_by_role, guild_chiefs,
                     live_ticket, members_count, rcfg, role_ids, role_of, send_dm)

log = logging.getLogger(__name__)


STATUS_COLOR = {"open": 0x5865F2, "oriented": 0xFEE75C, "waiting": 0xEB9F45, "accepted": 0x57F287, "refused": 0xED4245}

ANSWERS = (("ign", "Pseudo en jeu"), ("level", "Niveau de gardien"), ("raid", "Dégâts RAID (~ par attaque)"),
           ("style", "Style de guilde"), ("wanted", "Guilde souhaitée"))
OLD_ANSWERS = (("power", "Puissance"), ("availability", "Disponibilités"))     # tickets sent before v1.12.0
SHORT_ANSWERS = ("ign", "level", "raid", "style", "power")


def status_text(bot, ticket) -> str:
    if ticket["kind"] == "transfer":
        from .transfer import transfer_status      # (transfer.py imports this module)
        return transfer_status(bot, ticket)
    who = f" par <@{ticket['handled_by']}>" if ticket["handled_by"] else ""
    guild = guild_by_role(bot, ticket["guild_role"])
    name = f"**{guild.name}**" if guild else "?"
    return {
        "open": "🆕 Nouvelle demande, en attente d'un admin",
        "oriented": f"➡️ Orienté vers {name}{who} : en attente de validation",
        "waiting": f"⏳ Liste d'attente{who}",
        "accepted": f"✅ Validé dans {name}{who}",
        "refused": f"❌ Refusé{who}",
    }.get(ticket["status"], ticket["status"])


def ticket_embed(bot, ticket, member: Optional[discord.Member]) -> discord.Embed:
    if ticket["kind"] == "transfer":
        from .transfer import transfer_embed
        return transfer_embed(bot, ticket, member)
    answers = json.loads(ticket["answers"])
    e = discord.Embed(title=f"📨 Demande de {answers.get('ign') or '?'}",
                      color=discord.Color(STATUS_COLOR.get(ticket["status"], 0x5865F2)))
    if member:
        e.set_author(name=f"{member.display_name} (@{member.name})", icon_url=member.display_avatar.url)
        e.set_thumbnail(url=member.display_avatar.url)
    e.description = f"Joueur : <@{ticket['user_id']}>"
    shown = ANSWERS + tuple(item for item in OLD_ANSWERS if item[0] in answers)
    for key, label in shown:
        value = (answers.get(key) or "").strip() or "—"
        e.add_field(name=label, value=value[:1024], inline=key in SHORT_ANSWERS)
    if member:
        roles = [r.mention for r in reversed(member.roles) if not r.is_default()]
        e.add_field(name="Rôles", value=" ".join(roles)[:1024] or "*aucun*", inline=False)
        if member.joined_at:
            e.add_field(name="Sur le serveur depuis", value=discord.utils.format_dt(member.joined_at, "R"))
    e.add_field(name="Statut", value=status_text(bot, ticket), inline=False)
    e.set_footer(text=f"Ticket n°{ticket['id']}")
    return e


def ticket_view(bot, ticket, server: Optional[discord.Guild]) -> Optional[discord.ui.View]:
    if ticket["kind"] == "transfer":
        from .transfer import transfer_view
        return transfer_view(bot, ticket)
    if ticket["status"] not in OPEN_STATUSES:
        return None
    view = BaseView(timeout=None)
    guilds = alliance_guilds(bot)
    if guilds:
        view.add_item(SendSelect(ticket["id"], guilds, server, ticket["guild_role"]))
    view.add_item(TicketButton("wait", ticket["id"]))
    view.add_item(TicketButton("refuse", ticket["id"]))
    view.add_item(TicketButton("accept", ticket["id"], disabled=not ticket["guild_role"]))
    return view


async def refresh_ticket(bot, ticket_id: int, interaction: discord.Interaction, note: Optional[str] = None,
                         ping: Sequence[discord.abc.Snowflake] = ()) -> None:
    """Redraw the ticket card (and its controls) after an action, then post the note (pinging only `ping`)."""
    ticket = await bot.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (ticket_id,))
    server = interaction.guild
    member = server.get_member(ticket["user_id"]) if server else None
    embed = ticket_embed(bot, ticket, member)
    view = ticket_view(bot, ticket, server)
    if interaction.response.is_done():
        await interaction.edit_original_response(embed=embed, view=view)
    else:
        await interaction.response.edit_message(embed=embed, view=view)
    if note:
        mentions = discord.AllowedMentions(users=list(ping), roles=False, everyone=False)
        await interaction.followup.send(note, allowed_mentions=mentions if ping else discord.AllowedMentions.none())


async def log_decision(bot, ticket_id: int, interaction: discord.Interaction, action: str, dm_sent: bool) -> None:
    """"🎫 Ticket n°3 (#fil) : @admin valide @joueur dans **Kanterbury**"."""
    where = f" ({interaction.channel.mention})" if isinstance(interaction.channel, discord.Thread) else ""
    dm = "" if dm_sent else " ⚠️ MP impossible (messages privés fermés)."
    await bot.log_event(f"🎫 Ticket n°{ticket_id}{where} : {interaction.user.mention} {action}.{dm}")


class SendSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"lp:rec:send:(?P<tid>\d+)"):
    def __init__(self, ticket_id: int, guilds: Optional[list[GuildCard]] = None, server: Optional[discord.Guild] = None,
                 current: Optional[int] = None):
        options = []
        for g in (guilds or [])[:25]:
            count = f"{members_count(server, g)}/{g.capacity} membres" if server else ""
            options.append(discord.SelectOption(label=f"Envoyer vers : {g.name}"[:100], value=str(g.role),
                                                description=count or None, emoji="🏰",
                                                default=g.role == int(current or 0)))
        super().__init__(discord.ui.Select(placeholder="Envoyer vers : choisir une guilde…", row=0,
                                           custom_id=f"lp:rec:send:{ticket_id}",
                                           options=options or [discord.SelectOption(label="—", value="0")]))
        self.ticket_id = ticket_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Select, match):
        return cls(int(match["tid"]))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_manager(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self.run(interaction)
        except Exception as exc:     # dynamic items only log their errors: show them to the user
            await show_error(interaction, exc)

    async def run(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        role_id = int(self.item.values[0])
        guild = guild_by_role(bot, role_id)
        if guild is None:
            raise GameError("Cette guilde n'existe plus (son post a été supprimé du forum).")
        ticket = await live_ticket(bot, self.ticket_id)
        await bot.db.execute("UPDATE recruit_tickets SET status = 'oriented', guild_role = ?, handled_by = ? WHERE id = ?",
                             (role_id, interaction.user.id, self.ticket_id))
        user = await fetch_user(bot, ticket["user_id"])
        sent = user is not None and await send_dm(user, fill(rcfg(bot).messages.oriented, guild=guild.name))
        note = (f"➡️ {interaction.user.mention} oriente le joueur vers **{guild.name}**. "
                + ("MP envoyé." if sent else "⚠️ MP impossible (messages privés fermés) : préviens-le autrement."))
        chiefs = guild_chiefs(bot, interaction.guild, role_id) if interaction.guild else []
        await add_to_thread(interaction.channel, chiefs)
        if chiefs:
            note += (f"\n👑 Chefs et officiers de **{guild.name}** ajoutés au ticket : "
                     + " ".join(c.mention for c in chiefs) + ". Quand il vous a rejoints en jeu, validez avec ✅ Valider.")
        else:
            note += f"\n⚠️ Aucun chef ni officier de **{guild.name}** trouvé : seul un admin pourra valider."
        await refresh_ticket(bot, self.ticket_id, interaction, note, ping=chiefs)
        await log_decision(bot, self.ticket_id, interaction,
                           f"oriente <@{ticket['user_id']}> vers **{guild.name}**", sent)


class TicketButton(discord.ui.DynamicItem[discord.ui.Button], template=r"lp:rec:(?P<action>wait|refuse|accept):(?P<tid>\d+)"):
    LOOK = {"wait": ("Liste d'attente", "⏳", discord.ButtonStyle.secondary),
            "refuse": ("Refuser", "✖️", discord.ButtonStyle.danger),
            "accept": ("Valider", "✅", discord.ButtonStyle.success)}

    def __init__(self, action: str, ticket_id: int, disabled: bool = False):
        label, emoji, style = self.LOOK[action]
        super().__init__(discord.ui.Button(label=label, emoji=emoji, style=style, row=1, disabled=disabled,
                                           custom_id=f"lp:rec:{action}:{ticket_id}"))
        self.action, self.ticket_id = action, ticket_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["action"], int(match["tid"]))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.action == "accept":
            return True      # checked in accept(): leaders and officers of the guild may validate too
        return await check_manager(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await getattr(self, self.action)(interaction)
        except Exception as exc:     # dynamic items only log their errors: show them to the user
            await show_error(interaction, exc)

    async def wait(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        ticket = await live_ticket(bot, self.ticket_id)
        await bot.db.execute("UPDATE recruit_tickets SET status = 'waiting', handled_by = ?, "
                             "waiting_since = datetime('now'), reminded_at = NULL WHERE id = ?",
                             (interaction.user.id, self.ticket_id))
        user = await fetch_user(bot, ticket["user_id"])
        sent = user is not None and await send_dm(user, rcfg(bot).messages.waitlist)
        await refresh_ticket(bot, self.ticket_id, interaction,
                             f"⏳ {interaction.user.mention} met le joueur en liste d'attente. "
                             + ("MP envoyé." if sent else "⚠️ MP impossible (messages privés fermés)."))
        await log_decision(bot, self.ticket_id, interaction,
                           f"met <@{ticket['user_id']}> en liste d'attente", sent)

    async def refuse(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        cfg = rcfg(bot)
        ticket = await live_ticket(bot, self.ticket_id)
        await bot.db.execute("UPDATE recruit_tickets SET status = 'refused', handled_by = ?, closed_at = datetime('now') "
                             "WHERE id = ?", (interaction.user.id, self.ticket_id))
        member = interaction.guild.get_member(ticket["user_id"]) if interaction.guild else None
        problems = []
        if member:
            error = await change_roles(bot, member, [], [role_of(interaction.guild, cfg.roles.pending)],
                                       "Recrutement : refusé")
            if error:
                problems.append(error)
        user = member or await fetch_user(bot, ticket["user_id"])
        sent = user is not None and await send_dm(user, cfg.messages.refused)
        if not sent:
            problems.append("MP impossible (messages privés fermés)")
        note = f"✖️ {interaction.user.mention} refuse la demande. Ticket fermé."
        if problems:
            note += "\n⚠️ " + " · ".join(problems)
        await refresh_ticket(bot, self.ticket_id, interaction, note)
        await log_decision(bot, self.ticket_id, interaction,
                           f"refuse <@{ticket['user_id']}>", sent)
        await close_thread(interaction.channel)

    async def accept(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        cfg = rcfg(bot)
        ticket = await live_ticket(bot, self.ticket_id)
        guild = guild_by_role(bot, ticket["guild_role"])
        if guild is None:
            raise GameError("Oriente d'abord le joueur vers une guilde (menu « Envoyer vers »).")
        if not can_validate(bot, interaction.user, guild.role):
            raise GameError(f"Seuls les admins du recrutement, ou un chef / officier de **{guild.name}**, "
                            "peuvent valider ce joueur.")
        server = interaction.guild
        member = server.get_member(ticket["user_id"]) if server else None
        if member is None:
            raise GameError("Ce joueur n'est plus sur le serveur.")
        error = await change_roles(
            bot, member, [role_of(server, cfg.roles.member), role_of(server, guild.role)],
            [role_of(server, cfg.roles.pending), role_of(server, cfg.roles.recruit)],
            f"Recrutement : validé dans {guild.name}")
        if error:
            raise GameError(error[0].upper() + error[1:] + ".")
        await bot.db.execute("UPDATE recruit_tickets SET status = 'accepted', handled_by = ?, closed_at = datetime('now') "
                             "WHERE id = ?", (interaction.user.id, self.ticket_id))
        sent = await send_dm(member, fill(cfg.messages.accepted, guild=guild.name))
        note = (f"✅ {interaction.user.mention} valide {member.mention} dans **{guild.name}** : rôles mis à jour"
                + (", MP de bienvenue envoyé." if sent else ". ⚠️ MP impossible (messages privés fermés).")
                + " Ticket fermé.")
        await refresh_ticket(bot, self.ticket_id, interaction, note)
        await log_decision(bot, self.ticket_id, interaction,
                           f"valide {member.mention} dans **{guild.name}**", sent)
        await close_thread(interaction.channel)


async def remind_waitlist(bot) -> int:
    """Remind the admins, in the ticket, of players on the waitlist for N days or more (then every N days)."""
    days = int(rcfg(bot).get("waitlist_reminder_days") or 0)
    if days <= 0:
        return 0
    rows = await bot.db.fetchall(
        "SELECT *, CAST(julianday('now') - julianday(COALESCE(waiting_since, created_at)) AS INTEGER) AS waited "
        "FROM recruit_tickets WHERE status = 'waiting' "
        "AND julianday('now') - julianday(COALESCE(reminded_at, waiting_since, created_at)) >= ?", (days,))
    server = bot.guild
    admins = [r for r in (role_of(server, rid) for rid in role_ids(rcfg(bot).roles.admins)) if r] if server else []
    for row in rows:
        await bot.db.execute("UPDATE recruit_tickets SET reminded_at = datetime('now') WHERE id = ?", (row["id"],))
        thread = await fetch_thread(bot, row["thread_id"])
        text = (f"⏰ <@{row['user_id']}> est en liste d'attente depuis **{row['waited']} jour(s)**. "
                + " ".join(r.mention for r in admins)
                + " Une place s'est libérée ? Oriente-le avec « Envoyer vers », ou refuse la demande.")
        posted = False
        if thread is not None:
            try:
                if thread.archived:
                    await thread.edit(archived=False)
                await thread.send(text, allowed_mentions=discord.AllowedMentions(roles=admins, users=False))
                posted = True
            except discord.HTTPException as exc:
                log.warning("Cannot remind the staff in ticket thread %s: %s", thread.id, exc)
        where = f" ({thread.mention})" if thread is not None else ""
        await bot.log_event(f"⏰ Ticket n°{row['id']}{where} : <@{row['user_id']}> attend depuis {row['waited']} jour(s), "
                            + ("admins relancés dans le ticket." if posted else "⚠️ relance impossible (fil introuvable)."))
    return len(rows)
