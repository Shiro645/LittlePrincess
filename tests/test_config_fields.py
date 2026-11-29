"""The /config field catalog: coverage of config.json, labels, parsing and editing."""

import unittest

from tests.helpers import DEFAULT_CONFIG
from bot import config_fields as cf
from bot.config import ConfigError, iter_paths, load_defaults, validate


class ConfigFieldsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_defaults(DEFAULT_CONFIG)

    def test_every_setting_is_covered(self):
        """Each value of config.json has a field, or is hidden on purpose."""
        leaves = [p for p, v in iter_paths(self.cfg)
                  if not isinstance(v, (dict, list)) or (isinstance(v, list) and (not v or not isinstance(v[0], dict)))]
        self.assertEqual([p for p in leaves if not cf.is_covered(p)], [])

    def test_fields_match_config(self):
        for field in cf.FIELDS:
            self.assertIn(field.category, cf.CATEGORIES, field.key)
            self.assertLessEqual(len(field.label), 45, field.key)
            self.assertNotIn(field.key, cf.HIDDEN)
            value = cf.current_value(self.cfg, field)
            self.assertEqual(value, cf.default_value(field))
            self.assertFalse(cf.is_modified(self.cfg, field), field.key)
            if field.kind == "choice":
                self.assertIn(value, [c for _, c in field.choices], field.key)
        self.assertEqual(len({f.key for f in cf.FIELDS}), len(cf.FIELDS), "duplicate field keys")
        for section, (_, categories) in cf.SECTIONS.items():
            self.assertLessEqual(len(categories), 25, section)
        self.assertEqual(set(cf.SECTION_OF), set(cf.CATEGORIES))

    def test_parse(self):
        f = cf.FIELDS_BY_KEY
        self.assertEqual(cf.parse(f["gacha.pity_hero"], "60"), 60)
        self.assertEqual(cf.parse(f["gacha.pity_hero"], "1 000"), 1000)
        self.assertAlmostEqual(cf.parse(f["gacha.featured_share"], "40 %"), 0.4)
        self.assertEqual(cf.parse(f["general.embed_color"], "ff00aa"), "#FF00AA")
        self.assertEqual(cf.parse(f["general.timezone"], "Europe/Brussels"), "Europe/Brussels")
        self.assertEqual(cf.parse(f["combat.element_chart.fire"], "earth\n\nwater"), ["earth", "water"])
        for key, text in (("gacha.pity_hero", "abc"), ("gacha.pity_hero", "2.5"), ("combat.team_size", "9"),
                          ("gacha.featured_share", "150"), ("general.timezone", "Mars/Olympus"),
                          ("general.embed_color", "rose"), ("combat.element_chart.fire", "lava"),
                          ("weapons.generic_names.bow", "a\nb")):
            with self.assertRaises(ConfigError, msg=key):
                cf.parse(f[key], text)
        self.assertEqual(cf.as_text(f["gacha.featured_share"], 0.5), "50")

    def test_set_field_and_validation(self):
        field = cf.FIELDS_BY_KEY["daily.rewards.6.gems"]
        cf.set_field(self.cfg, field, 900)
        self.assertEqual(self.cfg["daily"]["rewards"][6]["gems"], 900)
        self.assertTrue(cf.is_modified(self.cfg, field))
        cf.set_field(self.cfg, field, None)
        self.assertFalse(cf.is_modified(self.cfg, field))
        rate = cf.FIELDS_BY_KEY["gacha.hero_rates.3"]
        cf.set_field(self.cfg, rate, 10.0)
        self.assertTrue(any("hero_rates" in e for e in validate(self.cfg)))

    def test_level_roles(self):
        cf.set_level_role(self.cfg, 25, 111)
        cf.set_level_role(self.cfg, 10, 222)
        cf.set_level_role(self.cfg, 5, 111)          # a role keeps a single level
        self.assertEqual(cf.level_roles(self.cfg), {5: 111, 10: 222})
        cf.set_level_role(self.cfg, 10, None)
        self.assertEqual(cf.level_roles(self.cfg), {5: 111})
        self.assertEqual(list(self.cfg["leveling"]["level_roles"]), ["5"])

    def test_display(self):
        f = cf.FIELDS_BY_KEY
        self.assertEqual(cf.display(f["channels.boss"], 0), "*non défini*")
        self.assertEqual(cf.display(f["channels.boss"], 5), "<#5>")
        self.assertEqual(cf.display(f["boss.weekday"], 5), "Samedi")
        self.assertEqual(cf.display(f["gifts.enabled"], True), "✅ Oui")
        self.assertEqual(cf.display(f["gacha.cost_ten"], 2700), "2 700")


if __name__ == "__main__":
    unittest.main()
