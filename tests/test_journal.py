"""Logs channel: error causes, record formatting, batching, fallback and the staff's error message."""

import asyncio
import importlib.util
import logging
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from tests.helpers import make_config, make_data

HAS_DISCORD = importlib.util.find_spec("discord") is not None


def forbidden(code, text):
    import discord
    return discord.Forbidden(MagicMock(status=403, reason="Forbidden"), {"code": code, "message": text})


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class FormatTest(unittest.TestCase):
    def test_describe_error(self):
        from bot.journal import describe_error
        self.assertIn("permission", describe_error(forbidden(50013, "Missing Permissions")))
        self.assertIn("accès", describe_error(forbidden(50001, "Missing Access")))
        self.assertEqual(describe_error(KeyError("name")), "KeyError : 'name'")
        self.assertEqual(describe_error(RuntimeError()), "RuntimeError")

    def test_format_record(self):
        from bot.journal import format_record
        try:
            raise forbidden(50013, "Missing Permissions")
        except Exception:
            record = logging.LogRecord("bot.client", logging.ERROR, __file__, 1, "Error in %s", ("/x",), sys.exc_info())
        text = format_record(record)
        self.assertTrue(text.startswith("💥 **Erreur** · `bot.client`\nError in /x"))
        self.assertIn("**Cause :** il manque une permission au bot", text)
        self.assertIn("```py\nTraceback", text)
        warning = logging.LogRecord("bot.x", logging.WARNING, __file__, 1, "y" * 3000, (), None)
        self.assertLessEqual(len(format_record(warning)), 2000)

    def test_pack(self):
        from bot.journal import pack
        self.assertEqual(pack(["a", "b"]), ["a\nb"])
        self.assertEqual(pack(["a" * 1500, "b" * 600]), ["a" * 1500, "b" * 600])
        self.assertEqual(pack(["c" * 2500]), ["c" * 2000])

    def test_handler_filter(self):
        from bot.journal import JournalHandler
        handler = JournalHandler(MagicMock())

        def record(name, level):
            return logging.LogRecord(name, level, __file__, 1, "m", (), None)
        self.assertTrue(handler.filter(record("bot.cogs.boss", logging.WARNING)))     # the bot's warnings
        self.assertTrue(handler.filter(record("bot", logging.WARNING)))
        self.assertTrue(handler.filter(record("discord.ui.view", logging.ERROR)))     # any error
        self.assertFalse(handler.filter(record("discord.gateway", logging.WARNING)))  # library warnings: console only
        self.assertFalse(handler.filter(record("bot.journal", logging.ERROR)))        # no loop on its own problems


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class JournalTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord

        from bot.client import LittlePrincess
        from bot.db import Database
        from bot.services.context import AppContext

        self.discord = discord
        tmp = Path(tempfile.mkdtemp())
        self.cfg = make_config()
        self.db = Database(tmp / "j.db")
        await self.db.connect()
        self.bot = LittlePrincess(AppContext(self.cfg, self.db, make_data(self.cfg, tmp)), guild_id=None)
        self.bot.is_ready = lambda: True
        self.channels = {}
        self.bot.get_channel = lambda cid: self.channels.get(cid)

    async def asyncTearDown(self):
        self.bot.journal.stop()
        await self.db.close()

    def text_channel(self, channel_id):
        channel = MagicMock(spec=self.discord.TextChannel)
        channel.id, channel.mention = channel_id, f"<#{channel_id}>"
        channel.send = AsyncMock()
        self.channels[channel_id] = channel
        return channel

    def sent(self, channel):
        return [call.args[0] if call.args else call.kwargs.get("content") for call in channel.send.await_args_list]

    async def test_logs_channel_then_staff_channel(self):
        admin = self.text_channel(10)
        self.cfg.channels["admin"] = 10
        self.assertIs(self.bot.log_channel(), admin)                # no logs channel yet: staff channel
        logs = self.text_channel(20)
        self.cfg.channels["logs"] = 20
        self.assertIs(self.bot.log_channel(), logs)
        await self.bot.log_event("🎭 <@1> a reçu le rôle <@&2>")
        self.assertEqual(self.sent(logs), ["🎭 <@1> a reçu le rôle <@&2>"])
        self.assertEqual(logs.send.await_args.kwargs["allowed_mentions"].to_dict()["parse"], [])   # nobody pinged
        admin.send.assert_not_awaited()

    async def test_errors_are_posted_in_batches(self):
        logs = self.text_channel(20)
        self.cfg.channels["logs"] = 20
        journal = self.bot.journal
        journal.start()
        logger = logging.getLogger("bot.test")
        logger.warning("first")
        logger.error("second")
        logging.getLogger("discord.gateway").warning("library warning")     # console only
        await asyncio.to_thread(logger.error, "from a thread")              # worker threads too
        await asyncio.sleep(0)
        await journal.flush()
        self.assertEqual(len(self.sent(logs)), 1)
        text = self.sent(logs)[0]
        for part in ("⚠️ **Avertissement** · `bot.test`\nfirst", "💥 **Erreur** · `bot.test`\nsecond", "from a thread"):
            self.assertIn(part, text)
        self.assertNotIn("library warning", text)

        # A burst: 5 messages at most, then a pointer to the console
        for i in range(20):                      # about 530 characters each: 7 messages
            logger.error("%d %s", i, "x" * 1500)
        await journal.flush()
        self.assertEqual(len(self.sent(logs)), 1 + 6)
        self.assertIn("voir la console", self.sent(logs)[-1])

    async def test_kept_until_ready(self):
        logs = self.text_channel(20)
        self.cfg.channels["logs"] = 20
        journal = self.bot.journal
        journal.start()
        self.bot.is_ready = lambda: False
        logging.getLogger("bot").warning("restarting without Message Content Intent")
        await journal.flush()
        logs.send.assert_not_awaited()
        self.bot.is_ready = lambda: True
        await journal.flush()
        self.assertIn("Message Content Intent", self.sent(logs)[0])

    def interaction(self, user):
        interaction = MagicMock()
        interaction.client, interaction.user = self.bot, user
        interaction.command.qualified_name = "recrutement installer"
        interaction.channel.name = "demande-de-guilde"
        interaction.response.is_done.return_value = True
        interaction.followup.send = AsyncMock()
        return interaction

    async def test_unexpected_error_message(self):
        member = MagicMock(spec=self.discord.Member)
        member.roles = []
        member.guild_permissions = SimpleNamespace(administrator=True)
        error = forbidden(50013, "Missing Permissions")

        # Staff, no logs channel: the cause, and where to find the details
        staff = self.interaction(member)
        with self.assertLogs("bot.client", logging.ERROR) as logs:
            await self.bot.report_unexpected(staff, error)
        self.assertIn("/recrutement installer", logs.output[0])
        self.assertIn("#demande-de-guilde", logs.output[0])
        text = staff.followup.send.await_args.args[0]
        self.assertIn("il manque une permission au bot", text)
        self.assertIn("Salon logs", text)

        # A player: no technical detail
        self.text_channel(20)
        self.cfg.channels["logs"] = 20
        player = MagicMock(spec=self.discord.Member)
        player.roles, player.guild_permissions = [], SimpleNamespace(administrator=False)
        interaction = self.interaction(player)
        with self.assertLogs("bot.client", logging.ERROR):
            await self.bot.report_unexpected(interaction, error)
        self.assertEqual(interaction.followup.send.await_args.args[0],
                         "💥 Une erreur inattendue est survenue. Le staff a été prévenu.")

        # Staff with a logs channel: pointed to it
        with self.assertLogs("bot.client", logging.ERROR):
            await self.bot.report_unexpected(staff, error)
        self.assertIn("Détail dans <#20>", staff.followup.send.await_args.args[0])

    async def test_add_after_stop_is_ignored(self):
        journal = self.bot.journal
        journal.start()
        journal.stop()
        thread = threading.Thread(target=journal.add, args=("late",))
        thread.start()
        thread.join()
        journal.add("late")
        self.assertEqual(list(journal.lines), [])


if __name__ == "__main__":
    unittest.main()
