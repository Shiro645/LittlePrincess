"""Logs channel: errors and what the bot does, posted on Discord.

Everything still goes to the console. On Discord, the logs channel (/config → Salons → « Salon logs ») gets:
- every error, and the warnings of the bot itself, with their cause in French (sent by JournalHandler);
- the actions: roles given or removed, recruitment tickets, /config changes, staff commands (bot.log_event).
Without a logs channel, the staff channel (« Alertes du staff ») is used.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from collections import deque
from typing import Optional

import discord

log = logging.getLogger(__name__)

MAX_LEN = 2000            # Discord message limit
MAX_MESSAGES = 5          # per flush: beyond that, the rest is only in the console
DELAY = 2.0               # seconds to gather the lines of a burst into a few messages

# Discord permission names as shown in the French Discord app
PERMISSIONS = {
    "view_channel": "Voir le salon",
    "send_messages": "Envoyer des messages",
    "embed_links": "Intégrer des liens",
    "read_message_history": "Voir les anciens messages",
    "create_private_threads": "Créer des fils privés",
    "send_messages_in_threads": "Envoyer des messages dans les fils",
    "manage_threads": "Gérer les fils",
    "manage_roles": "Gérer les rôles",
    "manage_channels": "Gérer les salons",
    "manage_messages": "Gérer les messages",
}


def describe_error(exc: BaseException) -> str:
    """The cause of an error, in French, in one line."""
    if isinstance(exc, discord.Forbidden):
        if exc.code == 50013:
            return "il manque une permission au bot (Discord : Missing Permissions)"
        if exc.code == 50001:
            return "le bot n'a pas accès à ce salon (Discord : Missing Access)"
        return f"Discord refuse l'action ({exc.status} : {exc.text or 'Forbidden'})"
    if isinstance(exc, discord.NotFound):
        return f"introuvable sur Discord, peut-être supprimé ({exc.text or 'Not Found'})"
    if isinstance(exc, discord.HTTPException):
        return f"Discord a renvoyé une erreur ({exc.status} : {exc.text or exc})"
    text = str(exc).strip()
    return f"{type(exc).__name__} : {text}"[:300] if text else type(exc).__name__


def missing_permissions(channel, member, names: tuple[str, ...]) -> list[str]:
    """French names of the permissions member lacks in channel."""
    if channel is None or member is None:
        return []
    perms = channel.permissions_for(member)
    return [PERMISSIONS[name] for name in names if not getattr(perms, name, False)]


def format_record(record: logging.LogRecord) -> str:
    head = "💥 **Erreur**" if record.levelno >= logging.ERROR else "⚠️ **Avertissement**"
    text = f"{head} · `{record.name}`\n{record.getMessage()[:500]}"
    if record.exc_info and record.exc_info[1] is not None:
        text += f"\n**Cause :** {describe_error(record.exc_info[1])}"
        trace = "".join(traceback.format_exception(*record.exc_info)).replace("```", "'''")
        text += f"\n```py\n{trace[-1100:].strip()}\n```"
    return text[:MAX_LEN]


def pack(lines: list[str], limit: int = MAX_LEN) -> list[str]:
    """Join lines into as few messages as possible."""
    messages: list[str] = []
    for line in lines:
        line = line[:limit]
        if messages and len(messages[-1]) + 1 + len(line) <= limit:
            messages[-1] += "\n" + line
        else:
            messages.append(line)
    return messages


class JournalHandler(logging.Handler):
    """Sends errors (any library) and the bot's own warnings to the logs channel."""

    def __init__(self, journal: "Journal"):
        super().__init__(level=logging.WARNING)
        self.journal = journal

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == log.name:          # never send the journal's own problems (no loop)
            return False
        if record.levelno >= logging.ERROR:
            return True
        return record.name == "bot" or record.name.startswith("bot.")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.journal.add(format_record(record))
        except Exception:
            self.handleError(record)


class Journal:
    """Lines waiting to be posted in the logs channel, sent in small batches."""

    def __init__(self, bot):
        self.bot = bot
        self.lines: deque[str] = deque(maxlen=200)
        self.handler = JournalHandler(self)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wake: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        """Start sending (in the bot's event loop) and catch the log records."""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())
        logging.getLogger().addHandler(self.handler)

    def stop(self) -> None:
        logging.getLogger().removeHandler(self.handler)
        if self._task is not None:
            self._task.cancel()
        self._loop = None

    def add(self, line: str) -> None:
        """Queue a line; callable from any thread (log records can come from worker threads)."""
        loop = self._loop
        if loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._push(line)
        else:
            try:
                loop.call_soon_threadsafe(self._push, line)
            except RuntimeError:             # loop closed
                pass

    def _push(self, line: str) -> None:
        self.lines.append(line)
        self.wake()

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            await asyncio.sleep(DELAY)
            self._wake.clear()
            try:
                await self.flush()
            except Exception:
                log.exception("Cannot post in the logs channel")

    async def flush(self) -> None:
        if not self.lines or not self.bot.is_ready():
            return                           # kept until the bot is connected (on_ready wakes us up)
        channel = self.bot.log_channel()
        lines = list(self.lines)
        self.lines.clear()
        if channel is None:
            return                           # no logs channel: console only
        messages = pack(lines)
        extra = len(messages) - MAX_MESSAGES
        if extra > 0:
            messages = messages[:MAX_MESSAGES] + [f"… et {extra} autre(s) message(s) : voir la console du bot."]
        for text in messages:
            try:
                await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                log.warning("Cannot post in the logs channel %s: %s", getattr(channel, "id", "?"), exc)
                return
