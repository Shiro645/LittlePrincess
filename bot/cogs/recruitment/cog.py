"""The Recruitment cog: the guild forum (one post = one guild and its role), panel refresh, /recrutement commands.

Each guild post is linked to a Discord role and a text channel (table guild_posts). A new post gets the role of the
same name if one exists (or the role of a guild of the former /config list), else the bot creates it, and gives it
to the author of the post. With a guild category set, the guild also gets a text channel there (the one of the same
name, else a new private one: the guild, the recruitment admins and the staff see it; leaders and officers manage
its messages; its name is in lowercase). Renaming the post renames the role and the channel. When a post is deleted,
the guild is no longer offered; its role and channel are kept, with a button in the logs channel to delete them
(purge.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ...journal import describe_error, missing_permissions
from ...services.collection import GameError
from ...services.guild_forum import ForumPost, GuildCard, channel_name, make_cards, norm, select_posts
from ...ui import format as ui
from .._common import bot_of, staff_only
from .common import (OPEN_STATUSES, alliance_guilds, can_manage, change_roles, guild_by_role, rcfg, role_ids,
                     role_of)
from .panel import PANEL_KEY, CardNav, RequestView, WelcomeView, panel_content
from .purge import PurgeButton, purge_view
from .tickets import SendSelect, TicketButton, remind_waitlist, status_text
from .transfer import TransferButton, transfer_now

log = logging.getLogger(__name__)


async def guild_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=g.name[:100], value=str(g.role)) for g in alliance_guilds(bot_of(interaction))
            if norm(current) in norm(g.name)][:25]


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
    category = bot.get_channel(int(cfg.channels.get("guilds_category") or 0))
    lacking = missing_permissions(category, me, ("view_channel", "manage_channels", "manage_roles"))
    if lacking:
        notes.append(f"⚠️ Dans la catégorie {category.mention}, il manque au bot : {', '.join(lacking)} (sinon pas de "
                     "salon de guilde).")
    forum = bot.get_channel(int(cfg.channels.get("forum") or 0))
    lacking = missing_permissions(forum, me, ("view_channel", "read_message_history"))
    if lacking:
        notes.append(f"⚠️ Dans {forum.mention}, il manque au bot : {', '.join(lacking)} (sinon pas de description).")
    if me is not None:
        roles = [role_of(server, cfg.roles.get(key)) for key in ("pending", "recruit", "member")]
        roles += [role_of(server, g.role) for g in alliance_guilds(bot)]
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
        self.posts: Optional[list[ForumPost]] = None    # posts of the guild forum, None = not read yet
        self.guilds: list[GuildCard] = []                 # guilds to offer (saved links + text of the posts)
        self.duplicates: list[str] = []                   # titles of posts ignored (same title as an older post)
        self.problems: list[str] = []                     # guild posts left without a role
        self.forum_problem = ""
        self.complete = False                             # the last read saw every post (archived ones included)
        self._lock = asyncio.Lock()
        self._pending: Optional[asyncio.Task] = None

    async def cog_load(self) -> None:
        self.bot.add_view(RequestView())
        self.bot.add_view(WelcomeView())
        self.bot.add_dynamic_items(SendSelect, TicketButton, TransferButton, CardNav, PurgeButton)
        await self.load_guilds()          # the guilds saved last time, until the forum is read

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(SendSelect, TicketButton, TransferButton, CardNav, PurgeButton)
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

    def guild_cards(self) -> list[GuildCard]:
        if self.forum_id() and self.posts is None and (self._pending is None or self._pending.done()):
            self.schedule_refresh(0)                      # forum just configured (or not read yet): read it
        return self.guilds

    async def load_guilds(self) -> None:
        rows = await self.bot.db.fetchall("SELECT * FROM guild_posts")
        links = [GuildCard(r["name"], r["role_id"], post_id=r["post_id"]) for r in rows]
        self.guilds = make_cards(links, self.posts)

    async def read_forum(self) -> Optional[discord.ForumChannel]:
        """Read the posts of the guild forum. Returns the forum, or None if it cannot be read at all."""
        forum_id = self.forum_id()
        self.forum_problem = ""
        if not forum_id:
            return None
        forum = self.bot.get_channel(forum_id)
        if not isinstance(forum, discord.ForumChannel):
            self.forum_problem = "Le forum « Guildes » configuré est introuvable (ou ce n'est pas un forum)"
            return None
        threads = {thread.id: thread for thread in forum.threads}
        self.complete = True
        try:
            async for thread in forum.archived_threads(limit=None):
                threads.setdefault(thread.id, thread)
        except discord.HTTPException as exc:
            self.complete = False                         # some posts may be missing: do not forget any guild
            log.warning("Cannot read the archived posts of the guild forum: %s", exc)
        posts = []
        for thread in threads.values():
            pinned = thread.flags.pinned
            message = None if pinned else thread.starter_message
            if message is None and not pinned:
                try:
                    message = await thread.fetch_message(thread.id)
                except discord.HTTPException:
                    message = None
            tags = tuple(f"{tag.emoji} {tag.name}" if tag.emoji else tag.name for tag in thread.applied_tags)
            posts.append(ForumPost(thread.id, thread.name, message.content if message else "", tags,
                                   thread.owner_id or 0, pinned))
        self.posts = posts
        return forum

    async def sync_guilds(self, server: discord.Guild, complete: bool) -> None:
        """Link every guild post to a role (found or created), follow renames, forget the deleted posts."""
        db = self.bot.db
        guild_posts, duplicates = select_posts(self.posts or [])
        self.duplicates = [post.name for post in duplicates]
        self.problems = []
        links = {r["post_id"]: r for r in await db.fetchall("SELECT * FROM guild_posts")}
        taken = {r["role_id"] for r in links.values()}
        category = self.guilds_category(server)
        for post in guild_posts:
            link = links.get(post.id)
            role = role_of(server, link["role_id"]) if link else None
            old_name = link["name"] if link else post.name
            if role is not None:
                if old_name != post.name:
                    await self.rename_role(role, old_name, post.name)
                if link["name"] != post.name:
                    await db.execute("UPDATE guild_posts SET name = ? WHERE post_id = ?", (post.name, post.id))
            else:
                role, created = await self.role_for(server, post.name, taken)
                if role is None:
                    continue
                taken.add(role.id)
                await db.execute("INSERT INTO guild_posts (post_id, role_id, name) VALUES (?, ?, ?) "
                                 "ON CONFLICT(post_id) DO UPDATE SET role_id = excluded.role_id, name = excluded.name",
                                 (post.id, role.id, post.name))
                await self.bot.log_event(f"🏰 Nouvelle guilde **{post.name}** (<#{post.id}>) : rôle {role.mention} "
                                         + ("créé." if created else "existant repris."))
                await self.give_author(server, post, role)
            if category is not None:
                await self.sync_channel(server, category, post, role, link["channel_id"] if link else None, old_name)
        if complete:
            kept = {post.id for post in guild_posts}
            for post_id, link in links.items():
                if post_id not in kept:
                    await db.execute("DELETE FROM guild_posts WHERE post_id = ?", (post_id,))
                    await self.notify_deleted(server, link)
        await self.load_guilds()

    async def notify_deleted(self, server: discord.Guild, link) -> None:
        """In the logs: the guild is no longer offered, with a button to delete its role and channel."""
        role = role_of(server, link["role_id"])
        channel = server.get_channel(int(link["channel_id"])) if link["channel_id"] else None
        text = f"🗑️ Le post de la guilde **{link['name']}** n'existe plus : elle n'est plus proposée."
        if role is None and channel is None:
            await self.bot.log_event(text)
            return
        kept = " et ".join(([f"son rôle {role.mention}"] if role else []) + ([f"son salon {channel.mention}"] if channel else []))
        verb, them = ("sont gardés", "les") if role and channel else ("est gardé", "le")
        await self.bot.log_event(f"{text} {kept[0].upper()}{kept[1:]} {verb} : le bouton ci-dessous {them} supprime.",
                                 view=purge_view(role.id if role else 0, channel.id if channel else 0))

    async def role_for(self, server: discord.Guild, name: str, taken: set[int]) -> tuple[Optional[discord.Role], bool]:
        """The role of a new guild: the role of the same name, else a new role. Returns (role, created)."""
        legacy = {norm(g.get("name", "")): g.get("role") for g in rcfg(self.bot).get("guilds") or []
                  if isinstance(g, dict) and isinstance(g.get("role"), int)}   # the former /config list keeps its roles
        role = role_of(server, legacy.get(norm(name)))
        if role is None:
            role = discord.utils.find(lambda r: norm(r.name) == norm(name), server.roles)
        if role is not None and role.id not in taken:
            if role.is_default() or role.managed or role.permissions.administrator or role.permissions.manage_guild \
                    or role.permissions.manage_roles:
                self.problems.append(f"« {name} » : le rôle du même nom a des permissions de modération, le bot ne "
                                     "le donnera pas. Renomme le post ou le rôle.")
                return None, False
            return role, False
        try:
            role = await server.create_role(name=name, permissions=discord.Permissions.none(),
                                            reason=f"Guilde du forum : {name}")
        except discord.HTTPException as exc:
            self.problems.append(f"« {name} » : rôle impossible à créer ({describe_error(exc)}).")
            log.warning("Cannot create the role of guild %s: %s", name, exc)
            return None, False
        return role, True

    def guilds_category(self, server: discord.Guild) -> Optional[discord.CategoryChannel]:
        category_id = int(rcfg(self.bot).channels.get("guilds_category") or 0)
        if not category_id:
            return None
        category = server.get_channel(category_id)
        if not isinstance(category, discord.CategoryChannel):
            self.problems.append("La catégorie des salons de guilde est introuvable : choisis-la à nouveau dans "
                                 "`/config` → 🏰 Alliance.")
            return None
        return category

    def channel_overwrites(self, server: discord.Guild, role: discord.Role) -> dict:
        """Private channel: the guild, the recruitment admins and the staff see it; leaders and officers manage it."""
        cfg = rcfg(self.bot)
        member_perms = dict(view_channel=True, send_messages=True, read_message_history=True)
        overwrites = {server.default_role: discord.PermissionOverwrite(view_channel=False),
                      role: discord.PermissionOverwrite(**member_perms)}
        for role_id in role_ids(self.bot.cfg.roles.staff) | role_ids(cfg.roles.admins):
            staff = role_of(server, role_id)
            if staff is not None:
                overwrites[staff] = discord.PermissionOverwrite(**member_perms)
        me = server.me
        # The bot can only grant the permissions it has itself
        chief_perms = {name: True for name in ("manage_messages", "pin_messages")
                       if me is None or getattr(me.guild_permissions, name, False)}
        if chief_perms:
            for role_id in role_ids(cfg.roles.leaders) | role_ids(cfg.roles.officers):
                chief = role_of(server, role_id)
                if chief is not None:
                    overwrites.setdefault(chief, discord.PermissionOverwrite()).update(**chief_perms)
        if me is not None:
            overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True)
        return overwrites

    async def sync_channel(self, server: discord.Guild, category: discord.CategoryChannel, post: ForumPost,
                           role: discord.Role, channel_id: Optional[int], old_name: str) -> None:
        """The text channel of a guild, in lowercase: renamed with the post, else found by name or created in the
        category. A name the staff chose by hand is kept until the post is renamed."""
        name = channel_name(post.name)
        channel = server.get_channel(int(channel_id)) if channel_id else None
        if isinstance(channel, discord.TextChannel):
            if old_name != post.name:
                await self.rename_channel(channel, name, f"Post de guilde renommé : {old_name} → {post.name}")
            elif channel.name.lower() == name:
                await self.rename_channel(channel, name, "Salon de guilde en minuscules")
            return
        channel = next((c for c in category.text_channels if c.name.lower() == name), None)
        created = channel is None
        if created:
            try:
                channel = await server.create_text_channel(name, category=category,
                                                           overwrites=self.channel_overwrites(server, role),
                                                           reason=f"Salon de la guilde {post.name}")
            except discord.HTTPException as exc:
                self.problems.append(f"« {post.name} » : salon impossible à créer ({describe_error(exc)}).")
                log.warning("Cannot create the channel of guild %s: %s", post.name, exc)
                return
        else:
            await self.rename_channel(channel, name, "Salon de guilde en minuscules")
        await self.bot.db.execute("UPDATE guild_posts SET channel_id = ? WHERE post_id = ?", (channel.id, post.id))
        await self.bot.log_event(f"💬 Salon {channel.mention} " + ("créé" if created else "existant repris")
                                 + f" pour la guilde **{post.name}**.")

    @staticmethod
    async def rename_channel(channel: discord.TextChannel, name: str, reason: str) -> None:
        if channel.name == name:
            return
        try:
            await channel.edit(name=name, reason=reason)
        except discord.HTTPException as exc:
            log.warning("Cannot rename the channel %s to %s: %s", channel.id, name, exc)

    async def rename_role(self, role: discord.Role, old: str, new: str) -> None:
        if role.name == new:
            return
        try:
            await role.edit(name=new, reason=f"Post de guilde renommé : {old} → {new}")
        except discord.HTTPException as exc:
            log.warning("Cannot rename the role of guild %s: %s", old, exc)
            return
        await self.bot.log_event(f"✏️ Guilde renommée : **{old}** → **{new}** (rôle {role.mention}).")

    async def give_author(self, server: discord.Guild, post: ForumPost, role: discord.Role) -> None:
        """The author of a guild post gets its role."""
        if not post.author_id:
            return
        member = server.get_member(post.author_id)
        if member is None:
            try:
                member = await server.fetch_member(post.author_id)
            except discord.HTTPException:
                return
        if not member.bot:
            await change_roles(self.bot, member, [role], [], f"Guilde du forum : auteur du post « {post.name} »")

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

    async def sync(self) -> None:
        """Read the forum and update the guilds (call under self._lock)."""
        forum = await self.read_forum()
        if forum is not None:
            await self.sync_guilds(forum.guild, self.complete)

    async def refresh(self) -> None:
        async with self._lock:
            await self.sync()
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
    async def on_config_changed(self) -> None:
        if self.forum_id():
            self.schedule_refresh()           # e.g. the guild category was just chosen: create the channels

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
        missing = [label for key, label in (("request", "salon « Demandes »"), ("tickets", "salon des tickets"))
                   if not cfg.channels.get(key)]
        if not cfg.roles.pending:
            missing.append("rôle « En attente »")
        if missing:
            raise GameError("À régler d'abord dans `/config` → 🏰 Alliance : " + ", ".join(missing) + ".")
        channel = bot.get_channel(int(cfg.channels.request))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            raise GameError("Le salon « Demandes » configuré est introuvable.")
        me = channel.guild.me
        lacking = missing_permissions(channel, me, ("view_channel", "send_messages", "embed_links"))
        if lacking:
            raise GameError(f"Il manque au bot ces permissions dans {channel.mention} : " + ", ".join(lacking) + ".")
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._lock:
            await self.sync()
        message = await channel.send(**panel_content(bot, channel.guild))
        await bot.db.set_meta(PANEL_KEY, f"{channel.id}:{message.id}")
        await bot.log_event(f"🛠️ {interaction.user.mention} a posté le panneau de recrutement dans {channel.mention}.")
        notes = [f"✅ Panneau posté dans {channel.mention} ({len(self.guilds)} guilde(s)). Il se met à jour tout "
                 "seul à chaque post du forum."]
        notes += setup_warnings(bot, channel.guild)
        if not self.forum_id():
            notes.append("⚠️ Choisis le forum « Guildes » dans `/config` → 🏰 Alliance : chaque post y devient une "
                         "guilde, avec son rôle créé par le bot.")
        elif self.forum_problem:
            notes.append(f"⚠️ {self.forum_problem}.")
        else:
            if not self.guilds:
                notes.append("ℹ️ Aucun post dans le forum pour l'instant : chaque nouveau post y ajoutera une guilde.")
            if self.duplicates:
                notes.append("⚠️ Posts en double (même titre qu'un post plus ancien, ignorés) : "
                             + ", ".join(f"« {title} »" for title in self.duplicates))
            notes += [f"⚠️ {problem}" for problem in self.problems]
            if not int(cfg.channels.get("guilds_category") or 0):
                notes.append("ℹ️ Choisis la « Catégorie des salons de guilde » dans `/config` → 🏰 Alliance pour que le "
                             "bot crée un salon par guilde.")
            if not bot.intents.message_content:
                notes.append("⚠️ *Message Content Intent* est désactivé : le bot ne peut pas lire le texte des posts. "
                             "Active-le dans le Discord Developer Portal (Bot → Privileged Gateway Intents), puis "
                             "redémarre le bot.")
        await interaction.followup.send("\n".join(notes)[:2000], ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @recrutement.command(name="transferer", description="Transférer un membre vers une autre guilde de l'alliance")
    @app_commands.describe(membre="Le membre à transférer", guilde="La guilde d'arrivée")
    @app_commands.autocomplete(guilde=guild_autocomplete)
    async def transferer(self, interaction: discord.Interaction, membre: discord.Member, guilde: str) -> None:
        bot = bot_of(interaction)
        if not can_manage(bot, interaction.user):
            raise GameError("Réservé aux admins du recrutement et au staff.")
        target = guild_by_role(bot, int(guilde)) if guilde.isdigit() else \
            next((g for g in alliance_guilds(bot) if norm(g.name) == norm(guilde)), None)
        if target is None:
            raise GameError("Guilde inconnue : choisis-la dans la liste.")
        text = await transfer_now(bot, interaction.user, membre, target)
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @recrutement.command(name="tickets", description="Demandes de recrutement en cours")
    @staff_only()
    async def tickets(self, interaction: discord.Interaction) -> None:
        bot = bot_of(interaction)
        marks = ",".join("?" * len(OPEN_STATUSES))
        rows = await bot.db.fetchall(f"SELECT * FROM recruit_tickets WHERE status IN ({marks}) ORDER BY id",
                                     OPEN_STATUSES)
        lines = []
        for row in rows:
            ign = json.loads(row["answers"]).get("ign") or await bot.display_name(row["user_id"])
            thread = f"<#{row['thread_id']}>" if row["thread_id"] else "—"
            lines.append(f"**{ign}** (<@{row['user_id']}>) · {status_text(bot, row)}\n-# {thread}")
        await interaction.response.send_message(
            embed=ui.embed(bot.cfg, f"📨 Demandes en cours ({len(rows)})", "\n\n".join(lines)[:4000] or "Aucune."),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot) -> None:
    await bot.add_cog(Recruitment(bot))
