"""Guild forum: which posts are guilds, places read in the text, cards built from the saved links."""

import unittest

from bot.services.guild_forum import ForumPost, GuildCard, channel_name, make_cards, parse_places, select_posts


class GuildForumTest(unittest.TestCase):
    def test_parse_places(self):
        self.assertEqual(parse_places("Guilde chill\nPlaces : 28"), 28)
        self.assertEqual(parse_places("On recrute, 12 places libres"), 12)
        self.assertEqual(parse_places("places=5"), 5)
        self.assertIsNone(parse_places("Pas de nombre ici"))
        self.assertIsNone(parse_places("Places : 0"))

    def test_channel_name(self):
        self.assertEqual(channel_name("Les  Invaders"), "les-invaders")
        self.assertEqual(channel_name("Kanterbury"), "kanterbury")

    def test_select_posts(self):
        posts = [ForumPost(3, "kanterbury ", "copie"), ForumPost(1, "Kanterbury", "Places : 28"),
                 ForumPost(2, "Règles du forum", pinned=True), ForumPost(4, "Invaders"), ForumPost(5, "   ")]
        guilds, duplicates = select_posts(posts)
        self.assertEqual([p.id for p in guilds], [1, 4])            # oldest first, pinned and blank skipped
        self.assertEqual([p.id for p in duplicates], [3])           # same title (case and spaces ignored)
        self.assertEqual((guilds[0].name, guilds[0].capacity, guilds[1].capacity), ("Kanterbury", 28, 30))
        self.assertEqual(ForumPost(9, "  Les   Invaders ").name, "Les Invaders")

    def test_make_cards(self):
        links = [GuildCard("Kanterbury", 100, 25, post_id=1), GuildCard("Invaders", 200, 30, post_id=2)]
        # Forum not read yet: the saved names and places
        self.assertEqual([(c.name, c.role, c.capacity) for c in make_cards(links, None)],
                         [("Invaders", 200, 30), ("Kanterbury", 100, 25)])
        # Read: text, tags and places of the posts
        posts = [ForumPost(1, "Kanterbury", " Guilde chill\nPlaces : 28 ", ("😌 chill",))]
        cards = make_cards(links, posts)
        self.assertEqual(cards[1], GuildCard("Kanterbury", 100, 28, "Guilde chill\nPlaces : 28", ("😌 chill",), 1))
        self.assertEqual(cards[0].description, "")                   # Invaders: post not in this read


if __name__ == "__main__":
    unittest.main()
