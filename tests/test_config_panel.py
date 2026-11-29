"""Config panel: every screen of the default config renders within Discord's limits.

Requires discord.py (installed in CI through requirements.txt).
"""

import importlib.util
import unittest
from types import SimpleNamespace

from tests.helpers import make_config
from bot import config_fields as cf

HAS_DISCORD = importlib.util.find_spec("discord") is not None


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class ConfigPanelTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from bot.ui.config_panel import ConfigEditor

        self.bot = SimpleNamespace(cfg=make_config(), version="test")
        self.editor = ConfigEditor(self.bot)

    def check(self, embed, view):
        self.assertLessEqual(len(embed), 6000)
        self.assertLessEqual(len(embed.description or ""), 4096)
        rows = view.to_components()
        self.assertLessEqual(len(rows), 5)
        for row in rows:
            self.assertLessEqual(len(row["components"]), 5)
            for item in row["components"]:
                self.assertLessEqual(len(item.get("options", [])), 25)
                for option in item.get("options", []):
                    self.assertLessEqual(len(option["label"]), 100)
                    self.assertLessEqual(len(option.get("description") or ""), 100)
                if item.get("type") in (3, 5, 6, 7, 8):   # selects take a whole row
                    self.assertEqual(len(row["components"]), 1)
        self.assertIsNotNone(view.timeout)

    async def test_every_screen_renders(self):
        from bot.ui.config_panel import ConfigView, Screen

        screens = [Screen()]
        for section, (_, categories) in cf.SECTIONS.items():
            screens.append(Screen(section=section))
            for category in categories:
                screens.append(Screen(section=section, category=category))
                for field in cf.fields_in(category):
                    screens.append(Screen(section=section, category=category, field=field.key))
        for screen in screens:
            view = ConfigView(self.editor, 1, screen)
            self.check(self.editor.embed_for(screen, note="✅ ok"), view)
        self.assertGreater(len(screens), 250)

    async def test_modals(self):
        from bot.ui.config_panel import ConfigView, LineModal, Screen, ValueModal

        for key in ("gacha.pity_hero", "general.timezone", "weapons.generic_names.bow", "gacha.featured_share"):
            field = cf.FIELDS_BY_KEY[key]
            view = ConfigView(self.editor, 1, Screen(category=field.category, field=key))
            modal = ValueModal(view)
            self.assertLessEqual(len(modal.title), 45)
            self.assertLessEqual(len(modal.box.label), 45)
        view = ConfigView(self.editor, 1, Screen(category="shop", field="shop.items"))
        self.assertIn('"id"', LineModal(view, 0).box.default)
        self.assertIn("_2", LineModal(view, None).box.default)


if __name__ == "__main__":
    unittest.main()
