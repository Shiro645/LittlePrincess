"""The request form: sending it gives Pending and opens a private ticket thread."""

from __future__ import annotations

import json
import logging
from typing import Optional

import discord

from ...ui.views import BaseModal
from .._common import bot_of
from .common import add_to_thread, change_roles, open_ticket, rcfg, role_ids, role_of
from .tickets import ticket_embed, ticket_view

log = logging.getLogger(__name__)


NO_PREFERENCE = ("__none__", "Aucune préférence")
STYLES = (("Tryhard", "🔥"), ("Académique", "📚"), ("Chill", "😌"))


class RequestModal(BaseModal, title="Demande pour rejoindre une guilde"):
    def __init__(self, guild_names: list[str]):
        super().__init__(timeout=900)
        self.ign = discord.ui.TextInput(label="Pseudo en jeu", max_length=32)
        self.level = discord.ui.TextInput(label="Niveau de gardien", max_length=10, placeholder="Ex. 78")
        self.raid = discord.ui.TextInput(label="Dégâts RAID (~ par attaque)", max_length=20, placeholder="Ex. 120 M")
        for item in (self.ign, self.level, self.raid):
            self.add_item(item)
        self.style = discord.ui.Select(placeholder="Tryhard, académique ou chill…", min_values=1, max_values=1,
                                       required=True,
                                       options=[discord.SelectOption(label=name, value=name, emoji=emoji)
                                                for name, emoji in STYLES])
        self.add_item(discord.ui.Label(text="Style de guilde", component=self.style))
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
        answers = {"ign": self.ign.value.strip(), "level": self.level.value.strip(), "raid": self.raid.value.strip(),
                   "style": self.style.values[0] if self.style.values else "", "wanted": self.wanted_guild()}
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
        await add_to_thread(thread, list({m for r in admins for m in r.members}))
        await bot.db.execute("UPDATE recruit_tickets SET thread_id = ?, message_id = ? WHERE id = ?",
                             (thread.id, message.id, ticket_id))
        wanted = f" (souhaite : {answers['wanted']})" if answers["wanted"] else ""
        await bot.log_event(f"📨 {member.mention} a envoyé une demande de recrutement{wanted} : ticket n°{ticket_id}, "
                            f"{thread.mention}.")
        await interaction.followup.send("✅ Demande envoyée ! Un admin va l'étudier et te répondra en **message "
                                        "privé** : garde tes MP ouverts pour ce serveur.", ephemeral=True)
