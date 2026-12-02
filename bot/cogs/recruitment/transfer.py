"""Transfers: a member of an alliance guild asks to move to another one.

The member clicks the same "Demander à rejoindre" button: as they already have a guild role, the form asks for the
target guild and a reason. It opens a private ticket with the recruitment admins and the leaders and officers of
both guilds. A leader or officer of each guild must agree (or one recruitment admin, who settles it alone); then the
bot swaps the guild roles and sends the "transfert validé" DM. The staff can also move a member directly with
/recrutement transferer (cog.py).
"""

from __future__ import annotations

import json
import logging
from typing import Optional

import discord

from ...services.collection import GameError
from ...services.guild_forum import GuildCard
from ...ui.views import BaseModal, BaseView, show_error
from .._common import bot_of
from .common import (add_to_thread, alliance_guilds, can_manage, can_validate, change_roles, close_thread, fetch_user,
                     fill, guild_by_role, guild_chiefs, live_ticket, open_ticket, rcfg, role_ids, role_of, send_dm)
from .tickets import STATUS_COLOR, log_decision, refresh_ticket

log = logging.getLogger(__name__)


def current_guild(bot, member: discord.abc.User) -> Optional[GuildCard]:
    """The alliance guild of a member (the first guild role they have)."""
    mine = {r.id for r in getattr(member, "roles", [])}
    return next((g for g in alliance_guilds(bot) if g.role in mine), None)


def guild_name(bot, role_id: Optional[int]) -> str:
    guild = guild_by_role(bot, role_id)
    return guild.name if guild else "une guilde supprimée"


def transfer_status(bot, ticket) -> str:
    who = f" par <@{ticket['handled_by']}>" if ticket["handled_by"] else ""
    if ticket["status"] == "accepted":
        return f"✅ Transfert validé{who}"
    if ticket["status"] == "refused":
        return f"❌ Refusé{who}"

    def agreement(by: Optional[int], name: str, side: str) -> str:
        return f"✅ {side} ({name}) : accord de <@{by}>" if by else f"⏳ {side} ({name}) : en attente d'un chef ou officier"

    return "\n".join((agreement(ticket["from_ok_by"], guild_name(bot, ticket["from_role"]), "Départ"),
                      agreement(ticket["to_ok_by"], guild_name(bot, ticket["guild_role"]), "Arrivée")))


def transfer_embed(bot, ticket, member: Optional[discord.Member]) -> discord.Embed:
    answers = json.loads(ticket["answers"])
    who = member.display_name if member else f"<@{ticket['user_id']}>"
    e = discord.Embed(title=f"🔁 Transfert de {who}"[:256],
                      color=discord.Color(STATUS_COLOR.get(ticket["status"], 0x5865F2)))
    if member:
        e.set_author(name=f"{member.display_name} (@{member.name})", icon_url=member.display_avatar.url)
        e.set_thumbnail(url=member.display_avatar.url)
    e.description = f"Joueur : <@{ticket['user_id']}>"
    e.add_field(name="De", value=f"**{guild_name(bot, ticket['from_role'])}**")
    e.add_field(name="Vers", value=f"**{guild_name(bot, ticket['guild_role'])}**")
    e.add_field(name="Raison", value=(answers.get("reason") or "—")[:1024], inline=False)
    if member:
        roles = [r.mention for r in reversed(member.roles) if not r.is_default()]
        e.add_field(name="Rôles", value=" ".join(roles)[:1024] or "*aucun*", inline=False)
    e.add_field(name="Statut", value=transfer_status(bot, ticket), inline=False)
    e.set_footer(text=f"Ticket n°{ticket['id']} · un chef ou officier de chaque guilde doit donner son accord "
                      "(ou un admin du recrutement)")
    return e


def transfer_view(bot, ticket) -> Optional[discord.ui.View]:
    if ticket["status"] != "open":
        return None
    view = BaseView(timeout=None)
    view.add_item(TransferButton("from", ticket["id"], guild_name(bot, ticket["from_role"]),
                                 disabled=bool(ticket["from_ok_by"])))
    view.add_item(TransferButton("to", ticket["id"], guild_name(bot, ticket["guild_role"]),
                                 disabled=bool(ticket["to_ok_by"])))
    view.add_item(TransferButton("refuse", ticket["id"]))
    return view


class TransferModal(BaseModal, title="Demande de transfert"):
    def __init__(self, current: GuildCard, targets: list[GuildCard]):
        super().__init__(timeout=900)
        self.current = current
        self.target = discord.ui.Select(placeholder="Choisir la guilde…", options=[
            discord.SelectOption(label=g.name[:100], value=str(g.role), emoji="🏰") for g in targets[:25]])
        self.add_item(discord.ui.Label(text="Guilde visée", description=f"Tu es actuellement dans {current.name}."[:100],
                                       component=self.target))
        self.reason = discord.ui.TextInput(label="Pourquoi changer de guilde ?", style=discord.TextStyle.paragraph,
                                           max_length=500)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        member, server, cfg = interaction.user, interaction.guild, rcfg(bot)
        await interaction.response.defer(ephemeral=True, thinking=True)
        if await open_ticket(bot, member.id):
            raise GameError("Tu as déjà une demande en cours.")
        target = guild_by_role(bot, int(self.target.values[0])) if self.target.values else None
        if target is None:
            raise GameError("Cette guilde n'existe plus.")
        channel = bot.get_channel(int(cfg.channels.tickets or 0))
        if not isinstance(channel, discord.TextChannel):
            raise GameError("Le salon des tickets n'est pas configuré.")
        answers = {"reason": self.reason.value.strip()}
        ticket_id = await bot.db.insert(
            "INSERT INTO recruit_tickets (user_id, answers, kind, from_role, guild_role) VALUES (?, ?, 'transfer', ?, ?)",
            (member.id, json.dumps(answers, ensure_ascii=False), self.current.role, target.role))
        try:
            thread = await channel.create_thread(name=f"🔁 {member.display_name} · {self.current.name} → {target.name}"[:100],
                                                 type=discord.ChannelType.private_thread, invitable=False,
                                                 auto_archive_duration=10080)
        except discord.HTTPException as exc:
            await bot.db.execute("DELETE FROM recruit_tickets WHERE id = ?", (ticket_id,))
            log.warning("Cannot create a transfer ticket: %s", exc)
            raise GameError("Impossible de créer le ticket (le bot doit pouvoir créer des fils privés dans le salon "
                            "des tickets). Préviens un admin.") from exc
        admins = [r for r in (role_of(server, rid) for rid in role_ids(cfg.roles.admins)) if r]
        chiefs = guild_chiefs(bot, server, self.current.role) + guild_chiefs(bot, server, target.role)
        ticket = await bot.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (ticket_id,))
        mentions = " ".join([r.mention for r in admins] + [c.mention for c in chiefs])
        message = await thread.send(
            content=f"{mentions} Demande de transfert de {member.mention} : **{self.current.name}** → "
                    f"**{target.name}**.".strip(),
            embed=transfer_embed(bot, ticket, member if isinstance(member, discord.Member) else None),
            view=transfer_view(bot, ticket),
            allowed_mentions=discord.AllowedMentions(roles=admins, users=chiefs))
        await add_to_thread(thread, list({m for r in admins for m in r.members} | set(chiefs)))
        await bot.db.execute("UPDATE recruit_tickets SET thread_id = ?, message_id = ? WHERE id = ?",
                             (thread.id, message.id, ticket_id))
        await bot.log_event(f"🔁 {member.mention} demande un transfert **{self.current.name}** → **{target.name}** : "
                            f"ticket n°{ticket_id}, {thread.mention}.")
        await interaction.followup.send("✅ Demande de transfert envoyée ! Les chefs des deux guildes vont l'étudier : "
                                        "tu recevras la réponse en **message privé**.", ephemeral=True)


class TransferButton(discord.ui.DynamicItem[discord.ui.Button], template=r"lp:rec:tr:(?P<action>from|to|refuse):(?P<tid>\d+)"):
    """Agree for the guild left ("from"), for the guild joined ("to"), or refuse."""

    def __init__(self, action: str, ticket_id: int, name: str = "", disabled: bool = False):
        label, emoji, style = {"from": (f"Accord départ : {name}", "📤", discord.ButtonStyle.primary),
                               "to": (f"Accord arrivée : {name}", "📥", discord.ButtonStyle.success),
                               "refuse": ("Refuser", "✖️", discord.ButtonStyle.danger)}[action]
        super().__init__(discord.ui.Button(label=label[:80], emoji=emoji, style=style, disabled=disabled,
                                           custom_id=f"lp:rec:tr:{action}:{ticket_id}"))
        self.action, self.ticket_id = action, ticket_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["action"], int(match["tid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            if self.action == "refuse":
                await self.refuse(interaction)
            else:
                await self.agree(interaction)
        except Exception as exc:     # dynamic items only log their errors: show them to the user
            await show_error(interaction, exc)

    async def agree(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        ticket = await live_ticket(bot, self.ticket_id)
        user = interaction.user
        if can_manage(bot, user):         # a recruitment admin settles it alone
            await bot.db.execute("UPDATE recruit_tickets SET from_ok_by = COALESCE(from_ok_by, ?), "
                                 "to_ok_by = COALESCE(to_ok_by, ?) WHERE id = ?", (user.id, user.id, self.ticket_id))
        else:
            role = ticket["from_role"] if self.action == "from" else ticket["guild_role"]
            name = guild_name(bot, role)
            if role is None or not can_validate(bot, user, role):
                raise GameError(f"Seuls un chef ou un officier de **{name}**, ou un admin du recrutement, peuvent "
                                "donner cet accord.")
            column = "from_ok_by" if self.action == "from" else "to_ok_by"
            await bot.db.execute(f"UPDATE recruit_tickets SET {column} = ? WHERE id = ?", (user.id, self.ticket_id))
        ticket = await bot.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (self.ticket_id,))
        if ticket["from_ok_by"] and ticket["to_ok_by"]:
            await self.complete(interaction, ticket)
            return
        side = "départ" if self.action == "from" else "arrivée"
        missing = "d'arrivée" if self.action == "from" else "de départ"
        await refresh_ticket(bot, self.ticket_id, interaction,
                             f"✅ {user.mention} donne l'accord de {side}. En attente de l'accord de la guilde {missing}.")
        await log_decision(bot, self.ticket_id, interaction, f"donne l'accord de {side} pour le transfert de "
                                                             f"<@{ticket['user_id']}>", True)

    async def complete(self, interaction: discord.Interaction, ticket) -> None:
        bot = bot_of(interaction)
        server, cfg = interaction.guild, rcfg(bot)
        member = server.get_member(ticket["user_id"]) if server else None
        if member is None:
            raise GameError("Ce joueur n'est plus sur le serveur.")
        old, new = guild_name(bot, ticket["from_role"]), guild_name(bot, ticket["guild_role"])
        if guild_by_role(bot, ticket["guild_role"]) is None:
            raise GameError("La guilde visée n'existe plus (son post a été supprimé du forum).")
        error = await change_roles(bot, member, [role_of(server, ticket["guild_role"])],
                                   [role_of(server, ticket["from_role"])], f"Transfert : {old} → {new}")
        if error:
            raise GameError(error[0].upper() + error[1:] + ".")
        await bot.db.execute("UPDATE recruit_tickets SET status = 'accepted', handled_by = ?, closed_at = datetime('now') "
                             "WHERE id = ?", (interaction.user.id, self.ticket_id))
        sent = await send_dm(member, fill(cfg.messages.transfer_accepted, guild=new))
        await refresh_ticket(bot, self.ticket_id, interaction,
                             f"✅ Transfert validé : {member.mention} passe de **{old}** à **{new}**, rôles mis à jour"
                             + (", MP envoyé." if sent else ". ⚠️ MP impossible (messages privés fermés).")
                             + " Ticket fermé.")
        await log_decision(bot, self.ticket_id, interaction, f"valide le transfert de {member.mention} : **{old}** → "
                                                             f"**{new}**", sent)
        await close_thread(interaction.channel)

    async def refuse(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        ticket = await live_ticket(bot, self.ticket_id)
        user = interaction.user
        if not (can_manage(bot, user) or any(role and can_validate(bot, user, role)
                                             for role in (ticket["from_role"], ticket["guild_role"]))):
            raise GameError("Seuls les chefs et officiers des deux guildes, ou un admin du recrutement, peuvent refuser.")
        await bot.db.execute("UPDATE recruit_tickets SET status = 'refused', handled_by = ?, closed_at = datetime('now') "
                             "WHERE id = ?", (user.id, self.ticket_id))
        player = await fetch_user(bot, ticket["user_id"])
        sent = player is not None and await send_dm(player, rcfg(bot).messages.transfer_refused)
        await refresh_ticket(bot, self.ticket_id, interaction,
                             f"✖️ {user.mention} refuse le transfert. Ticket fermé."
                             + ("" if sent else "\n⚠️ MP impossible (messages privés fermés)."))
        await log_decision(bot, self.ticket_id, interaction, f"refuse le transfert de <@{ticket['user_id']}>", sent)
        await close_thread(interaction.channel)


async def transfer_now(bot, staff: discord.abc.User, member: discord.Member, target: GuildCard) -> str:
    """/recrutement transferer: move a member at once. Returns the confirmation text."""
    server = member.guild
    current = current_guild(bot, member)
    if current is None:
        raise GameError(f"{member.mention} n'est dans aucune guilde de l'alliance : passe par un ticket de recrutement.")
    if current.role == target.role:
        raise GameError(f"{member.mention} est déjà dans **{target.name}**.")
    error = await change_roles(bot, member, [role_of(server, target.role)], [role_of(server, current.role)],
                               f"Transfert : {current.name} → {target.name} (par {staff})")
    if error:
        raise GameError(error[0].upper() + error[1:] + ".")
    sent = await send_dm(member, fill(rcfg(bot).messages.transfer_accepted, guild=target.name))
    # A transfer request still open for this member is settled
    await bot.db.execute("UPDATE recruit_tickets SET status = 'accepted', handled_by = ?, closed_at = datetime('now') "
                         "WHERE user_id = ? AND kind = 'transfer' AND status = 'open'", (staff.id, member.id))
    await bot.log_event(f"🛠️ {staff.mention} transfère {member.mention} : **{current.name}** → **{target.name}**."
                        + ("" if sent else " ⚠️ MP impossible (messages privés fermés)."))
    return (f"✅ {member.mention} passe de **{current.name}** à **{target.name}**"
            + (", MP envoyé." if sent else ". ⚠️ MP impossible (messages privés fermés)."))
