"""The Recruitment cog: guild forum reading, panel refresh and the /recrutement commands."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ...journal import missing_permissions
from ...services.collection import GameError
from ...services.guild_forum import ForumPost, ForumScan, build_cards, norm
from ...ui import format as ui
from .._common import bot_of, staff_only
from .common import OPEN_STATUSES, alliance_guilds, rcfg, role_of
from .panel import PANEL_KEY, CardNav, RequestView, WelcomeView, panel_content
from .tickets import SendSelect, TicketButton, remind_waitlist, status_text

log = logging.getLogger(__name__)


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
        self.waitlist_loop.cancel()
        if self._pending is not None:
            self._pending.cancel()

    @tasks.loop(hours=1)
    async def waitlist_loop(self) -> None:
        try:
            await remind_waitlist(self.bot)
        except Exception:
            log.exception("Waitlist reminder failed")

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
        if not self.waitlist_loop.is_running():
            self.waitlist_loop.start()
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
