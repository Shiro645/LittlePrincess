"""Shared view helpers: owner-only menus and how errors are shown."""

import importlib.util
import unittest
from unittest.mock import AsyncMock, MagicMock

HAS_DISCORD = importlib.util.find_spec("discord") is not None


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class ViewsTest(unittest.IsolatedAsyncioTestCase):
    def interaction(self, user_id):
        interaction = MagicMock()
        interaction.user.id = user_id
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        interaction.client.report_unexpected = AsyncMock()
        return interaction

    async def test_owner_only(self):
        from bot.ui.views import BaseView

        class Mine(BaseView):
            not_yours = "Pas à toi."

        view = Mine()
        self.assertTrue(await view.interaction_check(self.interaction(1)))         # no owners: everyone
        view.owners = (1, 2)
        self.assertTrue(await view.interaction_check(self.interaction(2)))
        other = self.interaction(3)
        self.assertFalse(await view.interaction_check(other))
        other.response.send_message.assert_awaited_with("Pas à toi.", ephemeral=True)

    async def test_show_error(self):
        from bot.config import ConfigError
        from bot.services.collection import GameError
        from bot.ui.views import show_error
        for error in (GameError("Pas assez de gemmes."), ConfigError("Pas assez de gemmes.")):
            interaction = self.interaction(1)
            await show_error(interaction, error)
            interaction.response.send_message.assert_awaited_with("❌ Pas assez de gemmes.", ephemeral=True)
            interaction.client.report_unexpected.assert_not_awaited()
        interaction = self.interaction(1)
        boom = KeyError("x")
        await show_error(interaction, boom)
        interaction.client.report_unexpected.assert_awaited_with(interaction, boom)     # logs + generic message


if __name__ == "__main__":
    unittest.main()
