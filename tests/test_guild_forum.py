"""Guild forum: posts matched with the /config guilds, places read from the post."""

import unittest

from bot.services.guild_forum import ForumPost, build_cards, parse_places

GUILDS = [{"name": "Kanterbury", "role": 100, "capacity": 30}, {"name": "Invaders", "role": 200, "capacity": 25}]


class GuildForumTest(unittest.TestCase):
    def test_parse_places(self):
        self.assertEqual(parse_places("Guilde chill.\nPlaces : 28"), 28)
        self.assertEqual(parse_places("On recrute, 30 places au total"), 30)
        self.assertEqual(parse_places("place: 12"), 12)
        self.assertIsNone(parse_places("Guilde tryhard, raids tous les soirs"))
        self.assertIsNone(parse_places(""))

    def test_without_forum_every_config_guild(self):
        scan = build_cards(GUILDS, None)
        self.assertEqual([c.name for c in scan.cards], ["Invaders", "Kanterbury"])
        self.assertEqual(scan.cards[0].capacity, 25)
        self.assertEqual((scan.orphans, scan.missing), ([], []))

    def test_posts_matched_by_title(self):
        posts = [ForumPost(3, "  kanterbury ", "Guilde chill.\nPlaces : 28", ("😌 chill",)),
                 ForumPost(4, "Règles du forum", "Lis-moi"),
                 ForumPost(5, "Kanterbury", "Doublon plus récent")]
        scan = build_cards(GUILDS, posts)
        self.assertEqual(len(scan.cards), 1)
        card = scan.cards[0]
        self.assertEqual((card.name, card.role, card.capacity, card.title, card.post_id), ("Kanterbury", 100, 28, "kanterbury", 3))
        self.assertEqual((card.description, card.tags), ("Guilde chill.\nPlaces : 28", ("😌 chill",)))
        self.assertEqual(scan.orphans, ["Règles du forum"])
        self.assertEqual(scan.missing, ["Invaders"])

    def test_places_default_to_config(self):
        scan = build_cards(GUILDS, [ForumPost(1, "Invaders", "Pas de nombre ici")])
        self.assertEqual(scan.cards[0].capacity, 25)


if __name__ == "__main__":
    unittest.main()
