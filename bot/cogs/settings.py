"""Configuration from Discord (staff only), modelled on Blocky's /config.

`/config` opens the guided configuration panel (bot/ui/config_panel.py) as an
ephemeral message. `/config_importer` replaces the whole config.json with an
uploaded file; the panel's home screen can export it.
"""

from __future__ import annotations

import json
import logging

import discord
from discord import app_commands
from discord.ext import commands

from ..config import ConfigError, deep_merge, load_defaults
from ..ui.config_panel import ConfigEditor, open_panel
from ._common import staff_only

log = logging.getLogger(__name__)


class Settings(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.editor = ConfigEditor(bot)

    @app_commands.command(name="config", description="STAFF : régler le bot (salons, rôles, prix, gameplay…)")
    @app_commands.guild_only()
    @staff_only()
    async def config(self, interaction: discord.Interaction) -> None:
        embed, view = open_panel(self.editor, interaction.user.id)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="config_importer", description="STAFF : remplacer la configuration par un fichier config.json")
    @app_commands.describe(fichier="Un fichier config.json (par exemple exporté depuis /config)")
    @app_commands.guild_only()
    @staff_only()
    async def config_importer(self, interaction: discord.Interaction, fichier: discord.Attachment) -> None:
        if fichier.size > 1_000_000:
            raise ConfigError("Fichier trop gros (1 Mo maximum).")
        try:
            imported = json.loads((await fichier.read()).decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise ConfigError("Le fichier doit être un texte UTF-8.") from None
        except json.JSONDecodeError as exc:
            raise ConfigError(f"JSON invalide (ligne {exc.lineno}, colonne {exc.colno}) : {exc.msg}") from None
        if not isinstance(imported, dict):
            raise ConfigError("Le fichier doit contenir un objet JSON { … }.")
        merged = deep_merge(load_defaults(), imported)

        def mutate(data: dict) -> None:
            data.clear()
            data.update(merged)

        note = await self.editor.apply(interaction.user, "Fichier complet", "config.json actuel",
                                       f"`{fichier.filename}`", mutate)
        await interaction.response.send_message(note, ephemeral=True)


async def setup(bot) -> None:
    await bot.add_cog(Settings(bot))
