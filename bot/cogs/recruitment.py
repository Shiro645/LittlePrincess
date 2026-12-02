"""Alliance recruitment: guild presentations, request form, private ticket, orientation and validation.

Flow:
1. #demande-de-guilde: a panel shows the guilds read from the guild forum (one post per guild: title, body, tags),
   with "<" / ">" to browse them (each player browses a private copy) and "Demander à rejoindre", which opens the
   form (in-game name, level, power, availability, wanted guild picked in a menu).
2. Sending the form gives the Pending role and opens a private thread in #tickets-de-demande with the player's
   card, mentioning the admins.
3. In the ticket: "Envoyer vers : [guilde]" (DM with the exact guild name), "Liste d'attente" (DM), "Refuser"
   (DM, Pending role removed, ticket closed).
4. "Valider" (admins, or a leader/officer of that guild): Pending and Recruit removed, Member + guild role
   given, welcome DM, ticket closed.

Every button keeps working after a restart: the request button uses a fixed custom id, the "<" / ">" buttons
and the ticket controls are DynamicItems that carry the guild index or the ticket id. The public panel is redrawn
when a forum post is created, edited, retagged or deleted.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from ..journal import missing_permissions
from ..services.collection import GameError
from ..services.guild_forum import ForumPost, ForumScan, GuildCard, build_cards, capacity_of, norm
from ..ui import format as ui
from ._common import bot_of, staff_only

log = logging.getLogger(__name__)

REQUEST_ID = "lp:rec:request"
WELCOME_ID = "lp:rec:welcome"      # former first panel (#bienvenue), kept so old messages still work
POSITION_ID = "lp:rec:pos"
PANEL_KEY = "recruit_panel"        # meta: "channel_id:message_id" of the public panel
NO_PREFERENCE = ("__none__", "Aucune préférence")
OPEN_STATUSES = ("open", "oriented", "waiting")
STATUS_COLOR = {"open": 0x5865F2, "oriented": 0xFEE75C, "waiting": 0xEB9F45, "accepted": 0x57F287, "refused": 0xED4245}
ANSWERS = (("ign", "Pseudo en jeu"), ("level", "Niveau du compte"), ("power", "Puissance"),
           ("availability", "Disponibilités"), ("wanted", "Guilde souhaitée"))


# ---------------------------------------------------------------------------
#  Helpers
# ---------------------------------------------------------------------------

def rcfg(bot):
    return bot.cfg.recruitment


def alliance_guilds(bot) -> list[dict]:
    return [g for g in (rcfg(bot).get("guilds") or []) if isinstance(g, dict) and g.get("role")]


def guild_by_role(bot, role_id: Optional[int]) -> Optional[dict]:
    return next((g for g in alliance_guilds(bot) if int(g["role"]) == int(role_id or 0)), None)


def role_of(server: discord.Guild, role_id) -> Optional[discord.Role]:
    return server.get_role(int(role_id)) if role_id else None


def role_ids(values) -> set[int]:
    return {int(v) for v in (values or []) if v}


def fill(text: str, **values: str) -> str:
    """Replace {guild}, {member}… without failing on other braces."""
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def guild_scan(bot) -> ForumScan:
    """Guilds to present (forum posts matched with /config), or every /config guild without a forum."""
    cog = bot.get_cog("Recruitment")
    return cog.scan() if cog else build_cards(alliance_guilds(bot), None)


def guild_capacity(bot, guild: dict) -> int:
    """Places of a guild: read in its forum post, else from /config."""
    card = next((c for c in guild_scan(bot).cards if c.role == int(guild["role"])), None)
    return card.capacity if card else capacity_of(guild)


def members_count(server: discord.Guild, guild: dict) -> int:
    role = role_of(server, guild["role"])
    return len(role.members) if role else 0


def can_manage(bot, member: discord.abc.User) -> bool:
    """Orient, wait-list and refuse: recruitment admins and the bot staff."""
    from ..client import is_staff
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


async def send_dm(member: discord.abc.User, text: str) -> bool:
    try:
        await member.send(text)
        return True
    except discord.HTTPException:
        return False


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


def status_text(bot, ticket) -> str:
    who = f" par <@{ticket['handled_by']}>" if ticket["handled_by"] else ""
    guild = guild_by_role(bot, ticket["guild_role"])
    name = f"**{guild['name']}**" if guild else "?"
    return {
        "open": "🆕 Nouvelle demande, en attente d'un admin",
        "oriented": f"➡️ Orienté vers {name}{who} : en attente de validation",
        "waiting": f"⏳ Liste d'attente{who}",
        "accepted": f"✅ Validé dans {name}{who}",
        "refused": f"❌ Refusé{who}",
    }.get(ticket["status"], ticket["status"])


def ticket_embed(bot, ticket, member: Optional[discord.Member]) -> discord.Embed:
    answers = json.loads(ticket["answers"])
    e = discord.Embed(title=f"📨 Demande de {answers.get('ign') or '?'}",
                      color=discord.Color(STATUS_COLOR.get(ticket["status"], 0x5865F2)))
    if member:
        e.set_author(name=f"{member.display_name} (@{member.name})", icon_url=member.display_avatar.url)
        e.set_thumbnail(url=member.display_avatar.url)
    e.description = f"Joueur : <@{ticket['user_id']}>"
    for key, label in ANSWERS:
        value = (answers.get(key) or "").strip() or "—"
        e.add_field(name=label, value=value[:1024], inline=key in ("ign", "level", "power"))
    if member:
        roles = [r.mention for r in reversed(member.roles) if not r.is_default()]
        e.add_field(name="Rôles", value=" ".join(roles)[:1024] or "*aucun*", inline=False)
        if member.joined_at:
            e.add_field(name="Sur le serveur depuis", value=discord.utils.format_dt(member.joined_at, "R"))
    e.add_field(name="Statut", value=status_text(bot, ticket), inline=False)
    e.set_footer(text=f"Ticket n°{ticket['id']}")
    return e


def ticket_view(bot, ticket, server: Optional[discord.Guild]) -> Optional[discord.ui.View]:
    if ticket["status"] not in OPEN_STATUSES:
        return None
    view = GuardedView(timeout=None)
    guilds = [{**g, "capacity": guild_capacity(bot, g)} for g in alliance_guilds(bot)]
    if guilds:
        view.add_item(SendSelect(ticket["id"], guilds, server, ticket["guild_role"]))
    view.add_item(TicketButton("wait", ticket["id"]))
    view.add_item(TicketButton("refuse", ticket["id"]))
    view.add_item(TicketButton("accept", ticket["id"], disabled=not ticket["guild_role"]))
    return view


async def refresh_ticket(bot, ticket_id: int, interaction: discord.Interaction, note: Optional[str] = None) -> None:
    """Redraw the ticket card (and its controls) after an action."""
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
        await interaction.followup.send(note, allowed_mentions=discord.AllowedMentions.none())


async def report(interaction: discord.Interaction, error: Exception) -> None:
    """Show a GameError to the user; anything else goes to the logs."""
    if not isinstance(error, GameError):
        await interaction.client.report_unexpected(interaction, error)
        return
    try:
        if interaction.response.is_done():
            await interaction.followup.send(f"❌ {error}"[:2000], ephemeral=True)
        else:
            await interaction.response.send_message(f"❌ {error}"[:2000], ephemeral=True)
    except discord.HTTPException:
        pass


class GuardedView(discord.ui.View):
    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await report(interaction, error)


async def close_thread(channel) -> None:
    if isinstance(channel, discord.Thread):
        try:
            await channel.edit(archived=True, locked=True)
        except discord.HTTPException as exc:
            log.warning("Cannot close ticket thread %s: %s", channel.id, exc)


# ---------------------------------------------------------------------------
#  Public panel (#demande-de-guilde)
# ---------------------------------------------------------------------------

def card_embed(bot, card: GuildCard, index: int, total: int, server: Optional[discord.Guild]) -> discord.Embed:
    """A guild presentation: post title, post body, post tags and places."""
    e = ui.embed(bot.cfg, f"🏰 {card.title or card.name}"[:256], card.description[:4096])
    if card.tags:
        e.add_field(name="Style", value=" · ".join(card.tags)[:1024])
    role = role_of(server, card.role) if server else None
    e.add_field(name="Places", value=f"{len(role.members)}/{card.capacity} membres" if role else f"{card.capacity} places")
    if total > 1:
        e.set_footer(text=f"Guilde {index + 1}/{total}")
    return e


def panel_view(cards: list[GuildCard], index: int, timeout: Optional[float] = None) -> discord.ui.View:
    """"<" [n/total] ">" then "Demander à rejoindre"."""
    view = GuardedView(timeout=timeout)
    total = len(cards)
    if total > 1:
        view.add_item(CardNav("p", (index - 1) % total))
        view.add_item(discord.ui.Button(label=f"{index + 1}/{total}", disabled=True, row=0, custom_id=POSITION_ID))
        view.add_item(CardNav("n", (index + 1) % total))
    view.add_item(RequestButton(row=1))
    return view


def panel_content(bot, server: Optional[discord.Guild]) -> dict:
    """The public panel: the request text, then the first guild."""
    cards = guild_scan(bot).cards
    embeds = [ui.embed(bot.cfg, "📝 Demande pour rejoindre une guilde", rcfg(bot).messages.request_panel)]
    if cards:
        embeds.append(card_embed(bot, cards[0], 0, len(cards), server))
    return {"embeds": embeds, "view": panel_view(cards, 0)}


async def show_card(interaction: discord.Interaction, index: int) -> None:
    """From the public panel: open a private copy on that guild. From a private copy: move it."""
    bot = bot_of(interaction)
    cards = guild_scan(bot).cards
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
    if role_of(interaction.guild, cfg.roles.member) in member.roles:
        raise GameError("Tu fais déjà partie d'une guilde de l'alliance.")
    if await open_ticket(bot, member.id):
        raise GameError("Tu as déjà une demande en cours : un admin va te répondre en MP.")
    if not isinstance(bot.get_channel(int(cfg.channels.tickets or 0)), discord.TextChannel):
        raise GameError("Le recrutement n'est pas encore configuré (salon des tickets) : préviens un admin.")
    await interaction.response.send_modal(RequestModal([c.name for c in guild_scan(bot).cards]))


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
            await report(interaction, exc)


class RequestView(GuardedView):
    """Answers the request button on every message (public panel, private copies, panels posted before)."""

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(RequestButton())


class WelcomeView(GuardedView):
    """Former first panel (#bienvenue): no longer posted, still opens the form on messages posted before v1.5.1."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Je veux rejoindre une guilde", emoji="🏰", style=discord.ButtonStyle.success,
                       custom_id=WELCOME_ID)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await open_form(interaction)


class RequestModal(discord.ui.Modal, title="Demande pour rejoindre une guilde"):
    def __init__(self, guild_names: list[str]):
        super().__init__(timeout=900)
        self.ign = discord.ui.TextInput(label="Pseudo en jeu", max_length=32)
        self.level = discord.ui.TextInput(label="Niveau du compte", max_length=10, placeholder="Ex. 78")
        self.power = discord.ui.TextInput(label="Puissance", max_length=20, placeholder="Ex. 420 000")
        self.availability = discord.ui.TextInput(label="Disponibilités", style=discord.TextStyle.paragraph,
                                                 max_length=300, placeholder="Ex. tous les soirs après 20 h")
        for item in (self.ign, self.level, self.power, self.availability):
            self.add_item(item)
        self.wanted: Optional[discord.ui.Select] = None
        if guild_names:
            options = [discord.SelectOption(label=NO_PREFERENCE[1], value=NO_PREFERENCE[0], emoji="🤷")]
            options += [discord.SelectOption(label=name[:100], value=name[:100], emoji="🏰") for name in guild_names[:24]]
            self.wanted = discord.ui.Select(placeholder="Choisir une guilde (facultatif)…", options=options,
                                            required=False)
            self.add_item(discord.ui.Label(text="Guilde souhaitée", component=self.wanted))

    def wanted_guild(self) -> str:
        if self.wanted is None:
            return ""
        choice = self.wanted.values[0] if self.wanted.values else NO_PREFERENCE[0]
        return NO_PREFERENCE[1] if choice == NO_PREFERENCE[0] else choice

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await report(interaction, error)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        member = interaction.user
        server = interaction.guild
        cfg = rcfg(bot)
        await interaction.response.defer(ephemeral=True, thinking=True)
        if await open_ticket(bot, member.id):
            await interaction.followup.send("❌ Tu as déjà une demande en cours.", ephemeral=True)
            return
        channel = bot.get_channel(int(cfg.channels.tickets or 0))
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send("❌ Le salon des tickets n'est pas configuré.", ephemeral=True)
            return
        answers = {"ign": self.ign.value.strip(), "level": self.level.value.strip(), "power": self.power.value.strip(),
                   "availability": self.availability.value.strip(), "wanted": self.wanted_guild()}
        if isinstance(member, discord.Member):
            await change_roles(bot, member, [role_of(server, cfg.roles.pending)], [], "Recrutement : demande envoyée")
        ticket_id = await bot.db.insert("INSERT INTO recruit_tickets (user_id, answers) VALUES (?, ?)",
                                        (member.id, json.dumps(answers, ensure_ascii=False)))
        try:
            thread = await channel.create_thread(name=f"📨 {answers['ign']} · {member.display_name}"[:100],
                                                 type=discord.ChannelType.private_thread, invitable=False,
                                                 auto_archive_duration=10080)
        except discord.HTTPException as exc:
            await bot.db.execute("DELETE FROM recruit_tickets WHERE id = ?", (ticket_id,))
            log.warning("Cannot create a recruitment ticket: %s", exc)
            await interaction.followup.send("❌ Impossible de créer le ticket (le bot doit pouvoir créer des fils "
                                            "privés dans le salon des tickets). Préviens un admin.", ephemeral=True)
            return
        admins = [role_of(server, r) for r in role_ids(cfg.roles.admins)]
        admins = [r for r in admins if r]
        ticket = await bot.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (ticket_id,))
        mention = " ".join(r.mention for r in admins)
        message = await thread.send(
            content=f"{mention} Nouvelle demande de {member.mention} !".strip(),
            embed=ticket_embed(bot, ticket, member if isinstance(member, discord.Member) else None),
            view=ticket_view(bot, ticket, server),
            allowed_mentions=discord.AllowedMentions(roles=admins, users=False))
        # Role mentions do not always add people to a private thread: add the admins directly
        for user in {m for r in admins for m in r.members}:
            if len(thread.members) >= 50:
                break
            try:
                await thread.add_user(user)
            except discord.HTTPException:
                pass
        await bot.db.execute("UPDATE recruit_tickets SET thread_id = ?, message_id = ? WHERE id = ?",
                             (thread.id, message.id, ticket_id))
        wanted = f" (souhaite : {answers['wanted']})" if answers["wanted"] else ""
        await bot.log_event(f"📨 {member.mention} a envoyé une demande de recrutement{wanted} : ticket n°{ticket_id}, "
                            f"{thread.mention}.")
        await interaction.followup.send("✅ Demande envoyée ! Un admin va l'étudier et te répondra en **message "
                                        "privé** : garde tes MP ouverts pour ce serveur.", ephemeral=True)


# ---------------------------------------------------------------------------
#  Ticket controls (persistent across restarts)
# ---------------------------------------------------------------------------

class SendSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"lp:rec:send:(?P<tid>\d+)"):
    def __init__(self, ticket_id: int, guilds: Optional[list[dict]] = None, server: Optional[discord.Guild] = None,
                 current: Optional[int] = None):
        options = []
        for g in (guilds or [])[:25]:
            count = f"{members_count(server, g)}/{g.get('capacity', 30)} membres" if server else ""
            options.append(discord.SelectOption(label=f"Envoyer vers : {g['name']}"[:100], value=str(g["role"]),
                                                description=count or None, emoji="🏰",
                                                default=int(g["role"]) == int(current or 0)))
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
            await report(interaction, exc)

    async def run(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        role_id = int(self.item.values[0])
        guild = guild_by_role(bot, role_id)
        if guild is None:
            raise GameError("Cette guilde n'existe plus dans la config.")
        ticket = await live_ticket(bot, self.ticket_id)
        await bot.db.execute("UPDATE recruit_tickets SET status = 'oriented', guild_role = ?, handled_by = ? WHERE id = ?",
                             (role_id, interaction.user.id, self.ticket_id))
        user = await fetch_user(bot, ticket["user_id"])
        sent = user is not None and await send_dm(user, fill(rcfg(bot).messages.oriented, guild=guild["name"]))
        note = (f"➡️ {interaction.user.mention} oriente le joueur vers **{guild['name']}**. "
                + ("MP envoyé." if sent else "⚠️ MP impossible (messages privés fermés) : préviens-le autrement."))
        await refresh_ticket(bot, self.ticket_id, interaction, note)
        await log_decision(bot, self.ticket_id, interaction,
                           f"oriente <@{ticket['user_id']}> vers **{guild['name']}**", sent)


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
            await report(interaction, exc)

    async def wait(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        ticket = await live_ticket(bot, self.ticket_id)
        await bot.db.execute("UPDATE recruit_tickets SET status = 'waiting', handled_by = ? WHERE id = ?",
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
        if not can_validate(bot, interaction.user, guild["role"]):
            raise GameError(f"Seuls les admins du recrutement, ou un chef / officier de **{guild['name']}**, "
                            "peuvent valider ce joueur.")
        server = interaction.guild
        member = server.get_member(ticket["user_id"]) if server else None
        if member is None:
            raise GameError("Ce joueur n'est plus sur le serveur.")
        error = await change_roles(
            bot, member, [role_of(server, cfg.roles.member), role_of(server, guild["role"])],
            [role_of(server, cfg.roles.pending), role_of(server, cfg.roles.recruit)],
            f"Recrutement : validé dans {guild['name']}")
        if error:
            raise GameError(error[0].upper() + error[1:] + ".")
        await bot.db.execute("UPDATE recruit_tickets SET status = 'accepted', handled_by = ?, closed_at = datetime('now') "
                             "WHERE id = ?", (interaction.user.id, self.ticket_id))
        sent = await send_dm(member, fill(cfg.messages.accepted, guild=guild["name"]))
        note = (f"✅ {interaction.user.mention} valide {member.mention} dans **{guild['name']}** : rôles mis à jour"
                + (", MP de bienvenue envoyé." if sent else ". ⚠️ MP impossible (messages privés fermés).")
                + " Ticket fermé.")
        await refresh_ticket(bot, self.ticket_id, interaction, note)
        await log_decision(bot, self.ticket_id, interaction,
                           f"valide {member.mention} dans **{guild['name']}**", sent)
        await close_thread(interaction.channel)


def setup_warnings(bot, server: discord.Guild) -> list[str]:
    """What the bot cannot do yet for the recruitment (permissions), checked by /recrutement installer."""
    cfg = rcfg(bot)
    me = server.me
    notes = []
    tickets = bot.get_channel(int(cfg.channels.tickets or 0))
    lacking = missing_permissions(tickets, me, ("view_channel", "create_private_threads", "send_messages_in_threads",
                                                "manage_threads"))
    if lacking:
        notes.append(f"⚠️ Dans {tickets.mention}, il manque au bot : {', '.join(lacking)} (sinon pas de ticket, "
                     "ou tickets impossibles à fermer).")
    forum = bot.get_channel(int(cfg.channels.get("forum") or 0))
    lacking = missing_permissions(forum, me, ("view_channel", "read_message_history"))
    if lacking:
        notes.append(f"⚠️ Dans {forum.mention}, il manque au bot : {', '.join(lacking)} (sinon pas de description).")
    if me is not None:
        roles = [role_of(server, cfg.roles.get(key)) for key in ("pending", "recruit", "member")]
        roles += [role_of(server, g["role"]) for g in alliance_guilds(bot)]
        too_high = [r.mention for r in roles if r is not None and r >= me.top_role]
        if not me.guild_permissions.manage_roles:
            notes.append("⚠️ Le bot n'a pas la permission *Gérer les rôles* : il ne pourra donner aucun rôle.")
        elif too_high:
            notes.append("⚠️ Ces rôles sont au-dessus du rôle du bot, il ne pourra pas les donner : "
                         + ", ".join(too_high) + ". Monte le rôle du bot dans Paramètres du serveur → Rôles.")
    return notes


async def log_decision(bot, ticket_id: int, interaction: discord.Interaction, action: str, dm_sent: bool) -> None:
    """"🎫 Ticket n°3 (#fil) : @admin valide @joueur dans **Kanterbury**"."""
    where = f" ({interaction.channel.mention})" if isinstance(interaction.channel, discord.Thread) else ""
    dm = "" if dm_sent else " ⚠️ MP impossible (messages privés fermés)."
    await bot.log_event(f"🎫 Ticket n°{ticket_id}{where} : {interaction.user.mention} {action}.{dm}")


async def check_manager(interaction: discord.Interaction) -> bool:
    if can_manage(bot_of(interaction), interaction.user):
        return True
    await interaction.response.send_message("⛔ Réservé aux admins du recrutement.", ephemeral=True)
    return False


async def live_ticket(bot, ticket_id: int):
    ticket = await bot.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (ticket_id,))
    if ticket is None:
        raise GameError("Ticket introuvable.")
    if ticket["status"] not in OPEN_STATUSES:
        raise GameError("Ce ticket est déjà fermé.")
    return ticket


async def fetch_user(bot, user_id: int) -> Optional[discord.User]:
    user = bot.get_user(user_id)
    if user:
        return user
    try:
        return await bot.fetch_user(user_id)
    except discord.HTTPException:
        return None


# ---------------------------------------------------------------------------
#  Cog
# ---------------------------------------------------------------------------

class Recruitment(commands.Cog):
    recrutement = app_commands.Group(name="recrutement", description="Recrutement de l'alliance (staff)")

    def __init__(self, bot):
        self.bot = bot
        self.posts: Optional[list[ForumPost]] = None    # posts of the guild forum, None = not read
        self.posts_forum = 0                              # forum they were read from
        self.forum_problem = ""
        self._lock = asyncio.Lock()
        self._pending: Optional[asyncio.Task] = None

    async def cog_load(self) -> None:
        self.bot.add_view(RequestView())
        self.bot.add_view(WelcomeView())
        self.bot.add_dynamic_items(SendSelect, TicketButton, CardNav)

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(SendSelect, TicketButton, CardNav)
        if self._pending is not None:
            self._pending.cancel()

    # -- guild forum ----------------------------------------------------------

    def forum_id(self) -> int:
        return int(rcfg(self.bot).channels.get("forum") or 0)

    def scan(self) -> ForumScan:
        guilds = alliance_guilds(self.bot)
        forum_id = self.forum_id()
        if forum_id and self.posts_forum != forum_id:
            if self._pending is None or self._pending.done():
                self.schedule_refresh(0)                  # forum just configured: read it
            return build_cards(guilds, None)
        return build_cards(guilds, self.posts if forum_id else None)

    async def read_forum(self) -> None:
        forum_id = self.forum_id()
        if not forum_id:
            self.posts, self.posts_forum, self.forum_problem = None, 0, ""
            return
        forum = self.bot.get_channel(forum_id)
        if not isinstance(forum, discord.ForumChannel):
            self.posts, self.posts_forum = None, forum_id
            self.forum_problem = "Le forum des guildes configuré est introuvable (ou ce n'est pas un forum)"
            return
        names = {norm(g["name"]) for g in alliance_guilds(self.bot)}
        threads = {thread.id: thread for thread in forum.threads}
        try:
            async for thread in forum.archived_threads(limit=None):
                threads.setdefault(thread.id, thread)
        except discord.HTTPException as exc:
            log.warning("Cannot read the archived posts of the guild forum: %s", exc)
        posts = []
        for thread in threads.values():
            body = ""
            if norm(thread.name) in names:            # only fetch the text of posts that will be shown
                message = thread.starter_message
                if message is None:
                    try:
                        message = await thread.fetch_message(thread.id)
                    except discord.HTTPException:
                        message = None
                body = message.content if message else ""
            tags = tuple(f"{tag.emoji} {tag.name}" if tag.emoji else tag.name for tag in thread.applied_tags)
            posts.append(ForumPost(thread.id, thread.name, body, tags))
        self.posts, self.posts_forum, self.forum_problem = posts, forum_id, ""

    async def update_panel(self) -> None:
        """Redraw the public panel posted by /recrutement installer."""
        raw = await self.bot.db.get_meta(PANEL_KEY) or ""
        if ":" not in raw:
            return
        channel_id, message_id = (int(part) for part in raw.split(":", 1))
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        try:
            await channel.get_partial_message(message_id).edit(**panel_content(self.bot, channel.guild))
        except discord.NotFound:
            await self.bot.db.set_meta(PANEL_KEY, "")
        except discord.HTTPException as exc:
            log.warning("Cannot update the recruitment panel: %s", exc)

    async def refresh(self) -> None:
        async with self._lock:
            await self.read_forum()
            await self.update_panel()

    def schedule_refresh(self, delay: float = 3.0) -> None:
        """Refresh soon; several forum events in a row give a single refresh."""
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()
        self._pending = asyncio.create_task(self._refresh_later(delay))

    async def _refresh_later(self, delay: float) -> None:
        await asyncio.sleep(delay)
        try:
            await self.refresh()
        except Exception:
            log.exception("Cannot refresh the recruitment guilds")

    def in_forum(self, parent_id) -> bool:
        return bool(parent_id) and int(parent_id) == self.forum_id()

    @commands.Cog.listener()
    async def on_first_ready(self) -> None:
        if self.forum_id():
            self.schedule_refresh(0)

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        if self.in_forum(thread.parent_id):
            self.schedule_refresh()

    @commands.Cog.listener()
    async def on_raw_thread_update(self, payload: discord.RawThreadUpdateEvent) -> None:
        if self.in_forum(payload.parent_id):
            self.schedule_refresh()

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) -> None:
        if self.in_forum(payload.parent_id):
            self.schedule_refresh()

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        # The first message of a forum post has the id of the post
        if payload.message_id == payload.channel_id and any(p.id == payload.channel_id for p in self.posts or ()):
            self.schedule_refresh()

    # -- commands ---------------------------------------------------------------

    @recrutement.command(name="installer", description="Poster les guildes et le bouton « Demander à rejoindre »")
    @staff_only()
    async def installer(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        cfg = rcfg(bot)
        missing = [label for key, label in (("request", "salon des demandes"), ("tickets", "salon des tickets"))
                   if not cfg.channels.get(key)]
        if not cfg.roles.pending:
            missing.append("rôle « En attente »")
        if missing:
            raise GameError("À régler d'abord dans `/config` → 🏰 Alliance : " + ", ".join(missing) + ".")
        channel = bot.get_channel(int(cfg.channels.request))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            raise GameError("Le salon des demandes configuré est introuvable.")
        me = channel.guild.me
        lacking = missing_permissions(channel, me, ("view_channel", "send_messages", "embed_links"))
        if lacking:
            raise GameError(f"Il manque au bot ces permissions dans {channel.mention} : " + ", ".join(lacking) + ".")
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._lock:
            await self.read_forum()
        scan = self.scan()
        message = await channel.send(**panel_content(bot, channel.guild))
        await bot.db.set_meta(PANEL_KEY, f"{channel.id}:{message.id}")
        await bot.log_event(f"🛠️ {interaction.user.mention} a posté le panneau de recrutement dans {channel.mention}.")
        notes = [f"✅ Panneau posté dans {channel.mention} ({len(scan.cards)} guilde(s))."]
        notes += setup_warnings(bot, channel.guild)
        if not self.forum_id():
            notes.append("ℹ️ Pas de « Forum des guildes » dans `/config` → 🏰 Alliance : les guildes de `/config` "
                         "sont affichées sans description.")
        elif self.forum_problem:
            notes.append(f"⚠️ {self.forum_problem} : les guildes de `/config` sont affichées sans description.")
        else:
            if scan.orphans:
                notes.append("⚠️ Posts sans guilde du même nom dans `/config` (non affichés) : "
                             + ", ".join(f"« {title} »" for title in scan.orphans))
            if scan.missing:
                notes.append("⚠️ Guildes de `/config` sans post dans le forum (non affichées) : "
                             + ", ".join(f"« {name} »" for name in scan.missing))
            if not bot.intents.message_content:
                notes.append("⚠️ *Message Content Intent* est désactivé : le bot ne peut pas lire le texte des posts. "
                             "Active-le dans le Discord Developer Portal (Bot → Privileged Gateway Intents), puis "
                             "redémarre le bot.")
        await interaction.followup.send("\n".join(notes)[:2000], ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @recrutement.command(name="tickets", description="Demandes de recrutement en cours")
    @staff_only()
    async def tickets(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        marks = ",".join("?" * len(OPEN_STATUSES))
        rows = await bot.db.fetchall(f"SELECT * FROM recruit_tickets WHERE status IN ({marks}) ORDER BY id",
                                     OPEN_STATUSES)
        lines = []
        for row in rows:
            ign = json.loads(row["answers"]).get("ign") or "?"
            thread = f"<#{row['thread_id']}>" if row["thread_id"] else "—"
            lines.append(f"**{ign}** (<@{row['user_id']}>) · {status_text(bot, row)}\n-# {thread}")
        await interaction.response.send_message(
            embed=ui.embed(bot.cfg, f"📨 Demandes en cours ({len(rows)})", "\n\n".join(lines)[:4000] or "Aucune."),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot) -> None:
    await bot.add_cog(Recruitment(bot))
