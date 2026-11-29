"""Custom icons (elements, roles, rarity stars) uploaded as application emojis.

The PNG files in bot/assets/emojis come from the Guardian Tales TOP website (gtales.top).
At startup the bot uploads the missing ones to its Discord application (no server emoji
slot is used) and the shared labels in bot.ui.format switch from Unicode emojis to them.
If the upload fails, the Unicode emojis stay in place.
"""

from __future__ import annotations

import logging
from pathlib import Path

import discord

from .ui import format as ui

log = logging.getLogger(__name__)

EMOJI_DIR = Path(__file__).resolve().parent / "assets" / "emojis"
PREFIX = "lp_"


async def sync_emojis(client: discord.Client) -> int:
    """Upload missing icons and apply them. Returns the number of icons in use."""
    files = sorted(EMOJI_DIR.glob(f"{PREFIX}*.png"))
    if not files:
        return 0
    try:
        existing = {emoji.name: emoji for emoji in await client.fetch_application_emojis()}
    except discord.HTTPException as exc:
        log.warning("Cannot list application emojis (%s): keeping Unicode icons", exc)
        return 0
    tokens: dict[str, str] = {}
    for path in files:
        name = path.stem
        emoji = existing.get(name)
        if emoji is None:
            try:
                emoji = await client.create_application_emoji(name=name, image=path.read_bytes())
                log.info("Uploaded application emoji %s", name)
            except discord.HTTPException as exc:
                log.warning("Cannot upload emoji %s: %s", name, exc)
                continue
        tokens[name[len(PREFIX):]] = str(emoji)
    ui.apply_icons(tokens)
    return len(tokens)
