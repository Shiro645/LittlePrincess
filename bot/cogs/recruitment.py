"""Alliance recruitment: welcome button, request form, private ticket, orientation and validation.

Flow:
1. #bienvenue: "Je veux rejoindre une guilde" gives the Recruit role.
2. #demande-de-guilde: "Demander à rejoindre" opens a form (in-game name, level, power, availability, wanted guild).
3. The form opens a private thread in #tickets-de-demande with the player's card, mentioning the admins.
4. In the ticket: "Envoyer vers : [guilde]" (DM with the exact guild name), "Liste d'attente" (DM), "Refuser"
   (DM, Recruit role removed, ticket closed).
5. "Valider" (admins, or a leader/officer of that guild): Recruit removed, Member + guild role
   given, welcome DM, ticket closed.

Every button keeps working after a restart: the static panels use fixed custom ids and the ticket controls
are DynamicItems that carry the ticket id.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from ..services.collection import GameError
from ..ui import format as ui
from ._common import bot_of, staff_only

log = logging.getLogger(__name__)

WELCOME_ID = "lp:rec:welcome"
REQUEST_ID = "lp:rec:request"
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


def recruit_role(bot, server: discord.Guild) -> Optional[discord.Role]:
    """The Recrue role (an old config may still hold it under "pending")."""
    roles = rcfg(bot).roles
    return role_of(server, roles.get("recruit") or roles.get("pending"))


def role_ids(values) -> set[int]:
    return {int(v) for v in (values or []) if v}


def fill(text: str, **values: str) -> str:
    """Replace {guild}, {member}… without failing on other braces."""
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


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


async def change_roles(member: discord.Member, add: list, remove: list, reason: str) -> Optional[str]:
    """Add/remove roles; returns an error text instead of raising."""
    add = [r for r in add if r and r not in member.roles]
    remove = [r for r in remove if r and r in member.roles]
    try:
        if add:
            await member.add_roles(*add, reason=reason)
        if remove:
            await member.remove_roles(*remove, reason=reason)
    except discord.Forbidden:
        return ("le bot ne peut pas changer ces rôles : il lui faut la permission *Gérer les rôles* et son rôle "
                "doit être au-dessus des rôles à donner")
    except discord.HTTPException as exc:
        return f"changement de rôles impossible ({exc})"
    return None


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
    guilds = alliance_guilds(bot)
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
    """Show a GameError to the user; log anything else."""
    if isinstance(error, GameError):
        text = f"❌ {error}"
    else:
        log.error("Recruitment error", exc_info=error)
        text = "💥 Erreur inattendue (voir les logs du bot)."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text[:2000], ephemeral=True)
        else:
            await interaction.response.send_message(text[:2000], ephemeral=True)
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
#  Public panels (#bienvenue, #demande-de-guilde)
# ---------------------------------------------------------------------------

class WelcomeView(GuardedView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Je veux rejoindre une guilde", emoji="🏰", style=discord.ButtonStyle.success,
                       custom_id=WELCOME_ID)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        bot = bot_of(interaction)
        member = interaction.user
        cfg = rcfg(bot)
        if not cfg.enabled:
            raise GameError("Le recrutement est fermé pour le moment.")
        if not isinstance(member, discord.Member) or interaction.guild is None:
            return
        server = interaction.guild
        if role_of(server, cfg.roles.member) in member.roles:
            raise GameError("Tu fais déjà partie d'une guilde de l'alliance.")
        recruit = recruit_role(bot, server)
        if recruit is None:
            raise GameError("Le rôle « Recrue » n'est pas configuré : préviens un admin (`/config` → Alliance).")
        error = await change_roles(member, [recruit], [], "Recrutement : veut rejoindre une guilde")
        if error:
            log.warning("Recruitment: %s", error)
            raise GameError("Impossible de te donner le rôle pour le moment, préviens un admin.")
        request = f"<#{cfg.channels.request}>" if cfg.channels.request else "le salon des demandes"
        await interaction.response.send_message(
            f"✅ Tu as maintenant le rôle {recruit.mention}.\nRends-toi dans {request} et clique sur "
            "**Demander à rejoindre** pour remplir ta demande.", ephemeral=True)


class RequestView(GuardedView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Demander à rejoindre", emoji="📝", style=discord.ButtonStyle.primary,
                       custom_id=REQUEST_ID)
    async def request(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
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
        names = ", ".join(g["name"] for g in alliance_guilds(bot))
        await interaction.response.send_modal(RequestModal(names))


class RequestModal(discord.ui.Modal, title="Demande pour rejoindre une guilde"):
    def __init__(self, guild_names: str):
        super().__init__(timeout=900)
        self.ign = discord.ui.TextInput(label="Pseudo en jeu", max_length=32)
        self.level = discord.ui.TextInput(label="Niveau du compte", max_length=10, placeholder="Ex. 78")
        self.power = discord.ui.TextInput(label="Puissance", max_length=20, placeholder="Ex. 420 000")
        self.availability = discord.ui.TextInput(label="Disponibilités", style=discord.TextStyle.paragraph,
                                                 max_length=300, placeholder="Ex. tous les soirs après 20 h")
        self.wanted = discord.ui.TextInput(label="Guilde souhaitée", max_length=50, required=False,
                                           placeholder=(guild_names or "Peu importe")[:100])
        for item in (self.ign, self.level, self.power, self.availability, self.wanted):
            self.add_item(item)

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
                   "availability": self.availability.value.strip(), "wanted": self.wanted.value.strip()}
        if isinstance(member, discord.Member):
            await change_roles(member, [recruit_role(bot, server)], [], "Recrutement : demande envoyée")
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

    async def refuse(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        cfg = rcfg(bot)
        ticket = await live_ticket(bot, self.ticket_id)
        await bot.db.execute("UPDATE recruit_tickets SET status = 'refused', handled_by = ?, closed_at = datetime('now') "
                             "WHERE id = ?", (interaction.user.id, self.ticket_id))
        member = interaction.guild.get_member(ticket["user_id"]) if interaction.guild else None
        problems = []
        if member:
            error = await change_roles(member, [], [recruit_role(bot, interaction.guild)], "Recrutement : refusé")
            if error:
                problems.append(error)
        user = member or await fetch_user(bot, ticket["user_id"])
        if user is None or not await send_dm(user, cfg.messages.refused):
            problems.append("MP impossible (messages privés fermés)")
        note = f"✖️ {interaction.user.mention} refuse la demande. Ticket fermé."
        if problems:
            note += "\n⚠️ " + " · ".join(problems)
        await refresh_ticket(bot, self.ticket_id, interaction, note)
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
            member, [role_of(server, cfg.roles.member), role_of(server, guild["role"])],
            [recruit_role(bot, server)],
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
        await close_thread(interaction.channel)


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

    async def cog_load(self) -> None:
        self.bot.add_view(WelcomeView())
        self.bot.add_view(RequestView())
        self.bot.add_dynamic_items(SendSelect, TicketButton)

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(SendSelect, TicketButton)

    @recrutement.command(name="installer", description="Poster les boutons de bienvenue et de demande")
    @staff_only()
    async def installer(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        cfg = rcfg(bot)
        missing = [label for key, label in (("welcome", "salon de bienvenue"), ("request", "salon des demandes"),
                                            ("tickets", "salon des tickets")) if not cfg.channels.get(key)]
        if not (cfg.roles.get("recruit") or cfg.roles.get("pending")):
            missing.append("rôle « Recrue »")
        if missing:
            raise GameError("À régler d'abord dans `/config` → 🏰 Alliance : " + ", ".join(missing) + ".")
        welcome = bot.get_channel(int(cfg.channels.welcome))
        request = bot.get_channel(int(cfg.channels.request))
        e1 = ui.embed(bot.cfg, "🏰 Rejoindre une guilde de l'alliance", cfg.messages.welcome_panel)
        e2 = ui.embed(bot.cfg, "📝 Demande pour rejoindre une guilde", cfg.messages.request_panel)
        guilds = alliance_guilds(bot)
        if guilds:
            e2.add_field(name="Nos guildes", value="\n".join(f"🏰 **{g['name']}**" for g in guilds)[:1024])
        done = []
        for channel, embed, view in ((welcome, e1, WelcomeView()), (request, e2, RequestView())):
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                raise GameError("Un des salons configurés est introuvable.")
            await channel.send(embed=embed, view=view)
            done.append(channel.mention)
        await interaction.response.send_message(f"✅ Boutons postés dans {' et '.join(done)}.", ephemeral=True)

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
