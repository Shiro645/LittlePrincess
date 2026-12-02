"""Entry point: python -m bot"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

import discord

from . import __version__
from .client import LittlePrincess, setup_logging
from .config import DATA_DIR, ConfigError, as_section, load_config, load_defaults, validate
from .db import Database
from .gamedata import GameData
from .services.context import AppContext

log = logging.getLogger("bot")


async def main() -> int:
    setup_logging()
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        log.error("DISCORD_TOKEN is missing: set it in the .env file")
        return 1

    problems: list[str] = []
    try:
        cfg = load_config()
        problems = validate(cfg)
    except ConfigError as exc:
        problems = [str(exc)]
    if problems:
        log.error("Invalid config.json: %s", " | ".join(problems))
        log.error("Starting with default values. Fix config.json or use /config.")
        cfg = as_section(load_defaults())
    # The GUILD_ID environment variable wins over guild_id in config.json
    guild_id = int(os.getenv("GUILD_ID", "0") or 0) or int(cfg.get("guild_id", 0) or 0) or None
    data = GameData(cfg, DATA_DIR)
    data.load()
    log.info("LittlePrincess v%s — %d heroes loaded (%s)", __version__, len(data.heroes), data.source)

    async def run(message_content: bool) -> None:
        db = Database(DATA_DIR / "littleprincess.db")
        await db.connect()
        bot = LittlePrincess(AppContext(cfg, db, data), guild_id, message_content=message_content)
        bot.config_problems = problems
        async with bot:
            await bot.start(token)

    try:
        await run(message_content=True)
    except discord.PrivilegedIntentsRequired:
        # Message Content Intent is off in the Developer Portal: run without it rather than not at all
        log.warning("Discord refused the privileged intents: restarting without Message Content Intent. The text "
                    "of the guild forum posts cannot be read until it is enabled in the Discord Developer Portal "
                    "(Bot → Privileged Gateway Intents).")
        await run(message_content=False)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        pass
