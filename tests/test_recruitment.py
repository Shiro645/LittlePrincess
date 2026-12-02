"""Alliance recruitment: permissions, ticket card and the validation flow (with a fake Discord server)."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from tests.helpers import make_config, make_data

HAS_DISCORD = importlib.util.find_spec("discord") is not None


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class RecruitmentTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord

        from bot.client import LittlePrincess
        from bot.db import Database
        from bot.services.context import AppContext

        self.discord = discord
        tmp = Path(tempfile.mkdtemp())
        cfg = make_config()
        rec = cfg.recruitment
        rec.roles["pending"], rec.roles["recruit"], rec.roles["member"] = 11, 12, 13
        rec.roles["admins"], rec.roles["leaders"], rec.roles["officers"] = [20], [21], [22]
        self.db = Database(tmp / "rec.db")
        await self.db.connect()
        self.bot = LittlePrincess(AppContext(cfg, self.db, make_data(cfg, tmp)), guild_id=None)
        # Two guilds (forum posts 1 and 2), as saved by the forum sync
        from bot.cogs.recruitment.cog import Recruitment
        from bot.services.guild_forum import GuildCard
        self.cog = Recruitment(self.bot)
        self.cog.guilds = [GuildCard("Invaders", 200, 30, post_id=2), GuildCard("Kanterbury", 100, 30, post_id=1)]
        self.bot.get_cog = lambda name: self.cog if name == "Recruitment" else None
        self.roles = {i: self.role(i) for i in (11, 12, 13, 20, 21, 22, 100, 200)}

    async def asyncTearDown(self):
        await self.db.close()

    def role(self, role_id):
        role = MagicMock(spec=self.discord.Role)
        role.id, role.members, role.mention = role_id, [], f"<@&{role_id}>"
        role.is_default.return_value = False
        return role

    def member(self, user_id, role_ids, admin=False):
        member = MagicMock(spec=self.discord.Member)
        member.id, member.mention, member.display_name, member.name = user_id, f"<@{user_id}>", f"user{user_id}", "u"
        member.roles = [self.roles[r] for r in role_ids]
        member.guild_permissions = SimpleNamespace(administrator=admin)
        member.joined_at = None
        member.display_avatar = SimpleNamespace(url="https://example.com/a.png")
        member.bot = False
        member.add_roles = AsyncMock(side_effect=lambda *roles, reason=None: member.roles.extend(roles))
        member.remove_roles = AsyncMock(side_effect=lambda *roles, reason=None: [member.roles.remove(r) for r in roles])
        member.send = AsyncMock()
        return member

    def test_who_can_validate(self):
        from bot.cogs.recruitment.common import can_manage, can_validate
        admin = self.member(1, [20])
        leader_k = self.member(2, [21, 100])
        officer_i = self.member(3, [22, 200])
        random_member = self.member(4, [100])
        self.assertTrue(can_manage(self.bot, admin))
        self.assertFalse(can_manage(self.bot, leader_k))
        self.assertTrue(can_validate(self.bot, admin, 200))
        self.assertTrue(can_validate(self.bot, leader_k, 100))
        self.assertFalse(can_validate(self.bot, leader_k, 200))     # leader of another guild
        self.assertTrue(can_validate(self.bot, officer_i, 200))
        self.assertFalse(can_validate(self.bot, random_member, 100))
        self.assertTrue(can_manage(self.bot, self.member(5, [], admin=True)))

    async def new_ticket(self, user_id=50):
        answers = {"ign": "Shiro", "level": "80", "raid": "120 M", "style": "Chill", "wanted": "Kanterbury"}
        return await self.db.insert("INSERT INTO recruit_tickets (user_id, answers) VALUES (?, ?)",
                                    (user_id, json.dumps(answers)))

    async def test_ticket_card_and_controls(self):
        from bot.cogs.recruitment.tickets import ticket_embed, ticket_view
        tid = await self.new_ticket()
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (tid,))
        player = self.member(50, [12])
        e = ticket_embed(self.bot, ticket, player).to_dict()
        self.assertIn("Shiro", e["title"])
        self.assertIn("<@&12>", " ".join(f["value"] for f in e["fields"]))      # role tags shown
        answers = {f["name"]: f["value"] for f in e["fields"]}
        self.assertEqual([answers[k] for k in ("Niveau de gardien", "Dégâts RAID (~ par attaque)", "Style de guilde")],
                         ["80", "120 M", "Chill"])
        self.assertNotIn("Puissance", answers)
        # A ticket sent before the new form keeps its old answers
        old = dict(ticket)
        old["answers"] = json.dumps({"ign": "Vieux", "level": "70", "power": "450k", "availability": "le soir"})
        names = [f["name"] for f in ticket_embed(self.bot, old, None).to_dict()["fields"]]
        self.assertIn("Puissance", names)
        self.assertIn("Disponibilités", names)
        view = ticket_view(self.bot, ticket, None)
        ids = [item.item.custom_id for item in view.children]
        self.assertEqual(ids, [f"lp:rec:send:{tid}", f"lp:rec:wait:{tid}", f"lp:rec:refuse:{tid}", f"lp:rec:accept:{tid}"])
        self.assertTrue(view.children[3].item.disabled)       # "Valider" needs a guild first
        await self.db.execute("UPDATE recruit_tickets SET status = 'accepted' WHERE id = ?", (tid,))
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (tid,))
        self.assertIsNone(ticket_view(self.bot, ticket, None))  # closed: no more controls

    def interaction(self, user, server):
        interaction = MagicMock()
        interaction.client, interaction.user, interaction.guild = self.bot, user, server
        interaction.channel = MagicMock(spec=self.discord.Thread)
        interaction.channel.edit = AsyncMock()
        interaction.response.is_done.return_value = False
        interaction.response.edit_message = AsyncMock()
        interaction.response.send_message = AsyncMock()
        interaction.followup.send = AsyncMock()
        return interaction

    async def test_orient_then_validate(self):
        from bot.cogs.recruitment.tickets import SendSelect, TicketButton
        tid = await self.new_ticket()
        player = self.member(50, [11, 12])
        admin = self.member(1, [20])
        leader_other = self.member(2, [21, 200])
        server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        server.get_member.side_effect = lambda uid: {50: player}.get(uid)
        self.bot.get_user = lambda uid: player if uid == 50 else None

        # Orientation towards Kanterbury: DM with the exact guild name
        select = SendSelect(tid)
        select.item._values = ["100"]
        await select.callback(self.interaction(admin, server))
        row = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (tid,))
        self.assertEqual((row["status"], row["guild_role"]), ("oriented", 100))
        self.assertIn("Kanterbury", player.send.await_args.args[0])

        # A leader of another guild cannot validate
        denied = self.interaction(leader_other, server)
        await TicketButton("accept", tid).callback(denied)
        self.assertIn("chef", denied.response.send_message.await_args.args[0])
        self.assertEqual((await self.db.fetchone("SELECT status FROM recruit_tickets WHERE id = ?", (tid,)))["status"],
                         "oriented")

        # The admin validates: Pending and Recruit removed, Member + guild role given, ticket closed
        ok = self.interaction(admin, server)
        await TicketButton("accept", tid).callback(ok)
        self.assertEqual({r.id for r in player.roles}, {13, 100})
        self.assertEqual((await self.db.fetchone("SELECT status FROM recruit_tickets WHERE id = ?", (tid,)))["status"],
                         "accepted")
        ok.channel.edit.assert_awaited_with(archived=True, locked=True, reason="Ticket traité")
        self.assertIn("Kanterbury", player.send.await_args.args[0])

    async def test_welcome_button_opens_form_directly(self):
        from bot.cogs.recruitment.form import RequestModal
        from bot.cogs.recruitment.panel import RequestView, WelcomeView, open_form
        from bot.services.collection import GameError
        player = self.member(50, [12])
        server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        tickets = MagicMock(spec=self.discord.TextChannel)
        self.bot.cfg.recruitment.channels["tickets"] = 300
        self.bot.get_channel = lambda cid: tickets if cid == 300 else None

        # "Demander à rejoindre" (and the old welcome button) open the form at once, no role yet
        for view in (RequestView(), WelcomeView()):
            interaction = self.interaction(player, server)
            interaction.response.send_modal = AsyncMock()
            await view.children[0].callback(interaction)
            self.assertIsInstance(interaction.response.send_modal.await_args.args[0], RequestModal)
        player.add_roles.assert_not_awaited()

        # A request already open: no second form
        await self.new_ticket(50)
        interaction = self.interaction(player, server)
        interaction.response.send_modal = AsyncMock()
        with self.assertRaises(GameError):
            await open_form(interaction)
        interaction.response.send_modal.assert_not_awaited()

        # A member of the alliance without a guild role: no form
        interaction = self.interaction(self.member(51, [13]), server)
        interaction.response.send_modal = AsyncMock()
        with self.assertRaises(GameError):
            await open_form(interaction)

    def cog_with_posts(self, posts):
        from bot.services.guild_forum import GuildCard, make_cards
        roles = {"Kanterbury": 100, "Invaders": 200}
        self.bot.cfg.recruitment.channels["forum"] = 900
        self.cog.posts = posts
        self.cog.guilds = make_cards([GuildCard(p.name, roles[p.name], post_id=p.id) for p in posts], posts)
        return self.cog

    def server(self):
        server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        return server

    async def test_panel_and_private_browsing(self):
        from bot.cogs.recruitment.panel import panel_content, panel_view, show_card
        from bot.services.guild_forum import ForumPost, GuildCard
        self.cog_with_posts([ForumPost(1, "Kanterbury", "Guilde chill", ("😌 chill",)),
                             ForumPost(2, "Invaders", "Guilde tryhard", ("🔥 tryhard",))])
        server = self.server()

        # Public panel: request text, first guild (alphabetical), "<" n/total ">", request button
        content = panel_content(self.bot, server)
        self.assertEqual(len(content["embeds"]), 2)
        self.assertEqual(content["embeds"][1].title, "🏰 Invaders")
        ids = [getattr(child, "item", child).custom_id for child in content["view"].children]
        self.assertEqual(ids, ["lp:rec:card:p:1", "lp:rec:pos", "lp:rec:card:n:1", "lp:rec:request"])

        # ">" on the public panel: a private copy, the public message is not touched
        public = self.interaction(self.member(50, []), server)
        public.message = MagicMock()
        public.message.flags.ephemeral = False
        await show_card(public, 1)
        kwargs = public.response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(kwargs["embed"].title, "🏰 Kanterbury")
        self.assertEqual(kwargs["embed"].description, "Guilde chill")
        fields = {f.name: f.value for f in kwargs["embed"].fields}
        self.assertEqual((fields["Style"], fields["Places"]), ("😌 chill", "0/30 membres"))
        public.response.edit_message.assert_not_awaited()

        # ">" on the private copy: it moves in place, and wraps around
        private = self.interaction(self.member(50, []), server)
        private.message = MagicMock()
        private.message.flags.ephemeral = True
        await show_card(private, 2)
        self.assertEqual(private.response.edit_message.await_args.kwargs["embed"].title, "🏰 Invaders")

        # A single guild: no arrows
        single = panel_view([GuildCard("Kanterbury", 100, 30)], 0)
        self.assertEqual([child.custom_id for child in single.children], ["lp:rec:request"])

    async def test_places_in_the_ticket_menu(self):
        from bot.cogs.recruitment.tickets import ticket_view
        from bot.services.guild_forum import ForumPost
        self.cog_with_posts([ForumPost(1, "Kanterbury", "Places : 28"), ForumPost(2, "Invaders")])
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (await self.new_ticket(),))
        options = ticket_view(self.bot, ticket, self.server()).children[0].item.options
        # Every guild has 30 places, whatever the post says
        self.assertEqual([(o.label, o.description) for o in options],
                         [("Envoyer vers : Invaders", "0/30 membres"), ("Envoyer vers : Kanterbury", "0/30 membres")])

    def test_form_guild_menu(self):
        from bot.cogs.recruitment.form import RequestModal
        modal = RequestModal(["Invaders", "Kanterbury"])
        components = modal.to_dict()["components"]
        self.assertEqual(len(components), 5)
        labels = [c["components"][0]["label"] for c in components[:3]]
        self.assertEqual(labels, ["Pseudo en jeu", "Niveau de gardien", "Dégâts RAID (~ par attaque)"])
        style = components[3]
        self.assertEqual((style["type"], style["label"]), (18, "Style de guilde"))
        self.assertEqual([o["label"] for o in style["component"]["options"]], ["Tryhard", "Académique", "Chill"])
        self.assertTrue(style["component"]["required"])
        menu = components[4]
        self.assertEqual((menu["type"], menu["label"]), (18, "Guilde souhaitée"))
        self.assertEqual([o["label"] for o in menu["component"]["options"]],
                         ["Aucune préférence", "Invaders", "Kanterbury"])
        self.assertFalse(menu["component"]["required"])
        self.assertEqual(modal.wanted_guild(), "Aucune préférence")        # nothing picked
        modal.wanted._values = ["Kanterbury"]
        self.assertEqual(modal.wanted_guild(), "Kanterbury")
        modal.wanted._values = ["__none__"]
        self.assertEqual(modal.wanted_guild(), "Aucune préférence")
        no_guild = RequestModal([])
        self.assertEqual((len(no_guild.to_dict()["components"]), no_guild.wanted_guild()), (4, ""))

    def forum_role(self, role_id, name, admin=False):
        role = self.role(role_id)
        role.name, role.managed = name, False
        role.permissions = self.discord.Permissions(administrator=admin)
        role.edit = AsyncMock(side_effect=lambda name, reason=None: setattr(role, "name", name))
        self.roles[role_id] = role
        return role

    def forum(self, posts, archived=(), archived_fails=False):
        def thread(post_id, name, body="", tags=(), author=0, pinned=False):
            t = MagicMock(spec=self.discord.Thread)
            t.id, t.name, t.starter_message, t.owner_id = post_id, name, None, author
            t.flags = SimpleNamespace(pinned=pinned)
            t.applied_tags = [SimpleNamespace(name=n, emoji=e) for n, e in tags]
            t.fetch_message = AsyncMock(return_value=SimpleNamespace(content=body))
            return t

        forum = MagicMock(spec=self.discord.ForumChannel)
        forum.threads = [thread(*p) for p in posts]
        old = [thread(*p) for p in archived]

        async def archived_threads(limit=None):
            if archived_fails:
                raise self.discord.HTTPException(MagicMock(status=403, reason="Forbidden"), "Missing Access")
            for t in old:
                yield t

        forum.archived_threads = archived_threads
        forum.guild = self.forum_server
        return forum

    async def test_sync_guilds(self):
        logs = self.logs_channel()
        self.bot.cfg.recruitment.channels["forum"] = 900
        self.bot.cfg.recruitment["guilds"] = [{"name": "Les Anciens", "role": 400, "capacity": 30}]   # former list
        author = self.member(7, [])
        invaders = self.forum_role(200, "invaders")
        self.forum_role(400, "Anciens (vieux nom)")                 # name differs: found through the former list
        self.forum_role(500, "Staff", admin=True)
        created = self.forum_role(300, "Kanterbury")
        server = self.forum_server = MagicMock()
        self.created = {200, 400, 500}                               # roles that exist on the server
        server.get_role.side_effect = lambda rid: self.roles[rid] if rid in self.created else None
        type(server).roles = property(lambda _: [self.roles[r] for r in sorted(self.created)])

        async def create_role(name, permissions=None, reason=None):
            self.created.add(300)
            return created

        server.create_role = AsyncMock(side_effect=create_role)
        server.get_member.side_effect = lambda uid: author if uid == 7 else None
        server.fetch_member = AsyncMock(side_effect=self.discord.NotFound(MagicMock(status=404, reason="x"), "Unknown"))

        posts = [(1, "Kanterbury", "Guilde chill\nPlaces : 28", [("chill", "😌")], 7),     # places not read
                 (3, "Règles du forum", "À lire", [], 7, True),
                 (5, "kanterbury", "copie", [], 7),
                 (6, "Staff", "", [], 0),
                 (8, "Les Anciens", "", [], 9)]
        forum = self.forum(posts, archived=[(2, "Invaders", "Guilde tryhard", [("tryhard", None)], 0)])
        self.bot.get_channel = lambda cid: {900: forum, 800: logs}.get(cid)
        self.cog.guilds = []
        await self.cog.sync()

        # Kanterbury: role created and given to the author; Invaders: role of the same name; Les Anciens: role of
        # the former /config list; Staff: an admin role is never used; the pinned post and the duplicate are skipped
        self.assertEqual([(c.name, c.role, c.capacity, c.tags) for c in self.cog.guilds],
                         [("Invaders", 200, 30, ("tryhard",)), ("Kanterbury", 300, 30, ("😌 chill",)),
                          ("Les Anciens", 400, 30, ())])
        server.create_role.assert_awaited_once()
        self.assertEqual(server.create_role.await_args.kwargs["name"], "Kanterbury")
        self.assertIn(created, author.roles)
        self.assertEqual(self.cog.duplicates, ["kanterbury"])
        self.assertEqual(len(self.cog.problems), 1, self.cog.problems)
        self.assertIn("« Staff »", self.cog.problems[0])
        lines = [call.args[0] for call in logs.send.await_args_list]
        self.assertIn("🏰 Nouvelle guilde **Kanterbury** (<#1>) : rôle <@&300> créé.", lines)
        self.assertIn("🎭 <@7> a reçu le rôle <@&300> (Guilde du forum : auteur du post « Kanterbury »)", lines)
        self.assertIn("🏰 Nouvelle guilde **Invaders** (<#2>) : rôle <@&200> existant repris.", lines)

        # The saved links survive a restart: the guilds are known before the forum is read
        from bot.cogs.recruitment.cog import Recruitment
        fresh = Recruitment(self.bot)
        await fresh.load_guilds()
        self.assertEqual([(c.name, c.role) for c in fresh.guilds],
                         [("Invaders", 200), ("Kanterbury", 300), ("Les Anciens", 400)])

        # Renamed post: the role follows; nothing is created again
        forum.threads = [t for t in forum.threads if t.id != 5]     # (else the copy "kanterbury" becomes a guild)
        forum.threads[0].name = "Kanterbury II"
        await self.cog.sync()
        created.edit.assert_awaited_once()
        self.assertEqual(created.name, "Kanterbury II")
        self.assertEqual(server.create_role.await_count, 1)
        self.assertIn("✏️ Guilde renommée : **Kanterbury** → **Kanterbury II** (rôle <@&300>).",
                      [call.args[0] for call in logs.send.await_args_list])

        # Archived posts unreadable: Invaders may still exist, it is not forgotten
        forum.archived_threads = self.forum([], archived_fails=True).archived_threads
        await self.cog.sync()
        self.assertIn("Invaders", [c.name for c in self.cog.guilds])

        # Post deleted (complete read): the guild is no longer offered, its role is kept
        forum.archived_threads = self.forum([]).archived_threads
        await self.cog.sync()
        self.assertNotIn("Invaders", [c.name for c in self.cog.guilds])
        notice = logs.send.await_args_list[-1]
        self.assertEqual(notice.args[0], "🗑️ Le post de la guilde **Invaders** n'existe plus : elle n'est plus "
                                         "proposée. Son rôle <@&200> est gardé : le bouton ci-dessous le supprime.")
        button = notice.kwargs["view"].children[0]
        self.assertEqual((button.item.custom_id, button.item.label), ("lp:rec:purge:200:0", "Supprimer le rôle"))
        invaders.delete.assert_not_called()

    async def test_guild_channels(self):
        logs = self.logs_channel()
        rec = self.bot.cfg.recruitment
        rec.channels["forum"], rec.channels["guilds_category"] = 900, 950
        kanterbury, invaders = self.forum_role(300, "Kanterbury"), self.forum_role(200, "Invaders")
        everyone, bot_member = self.role(1), MagicMock()
        bot_member.guild_permissions = SimpleNamespace(manage_messages=True, pin_messages=False)

        def text_channel(channel_id, name):
            channel = MagicMock(spec=self.discord.TextChannel)
            channel.id, channel.name, channel.mention = channel_id, name, f"<#{channel_id}>"
            channel.edit = AsyncMock()
            channels[channel_id] = channel
            return channel

        channels = {}
        category = MagicMock(spec=self.discord.CategoryChannel)
        category.text_channels = [text_channel(610, "Invaders")]           # already there: reused, in lowercase
        channels[950] = category
        server = self.forum_server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        type(server).roles = property(lambda _: [kanterbury, invaders])
        server.get_channel.side_effect = lambda cid: channels.get(cid)
        server.default_role, server.me = everyone, bot_member
        server.create_text_channel = AsyncMock(side_effect=lambda name, **kw: text_channel(600, name.lower()))
        forum = self.forum([(1, "Kanterbury", "", [], 0), (2, "Invaders", "", [], 0)])
        self.bot.get_channel = lambda cid: {900: forum, 800: logs}.get(cid)
        await self.cog.sync()

        # Kanterbury: a private channel is created in the category
        server.create_text_channel.assert_awaited_once()
        call = server.create_text_channel.await_args
        self.assertEqual((call.args[0], call.kwargs["category"]), ("kanterbury", category))     # lowercase
        self.assertEqual(channels[610].edit.await_args.kwargs["name"], "invaders")
        rights = call.kwargs["overwrites"]
        self.assertFalse(rights[everyone].view_channel)                            # hidden from the server
        self.assertTrue(rights[kanterbury].view_channel and rights[kanterbury].send_messages)     # the guild
        self.assertTrue(rights[self.roles[20]].view_channel)                       # recruitment admins
        self.assertTrue(rights[self.roles[21]].manage_messages)                    # leaders and officers manage it
        self.assertTrue(rights[self.roles[22]].manage_messages)
        self.assertIsNone(rights[self.roles[21]].pin_messages)                     # the bot cannot grant it
        self.assertIsNone(rights[self.roles[21]].view_channel)                     # leaders see only their guild's
        self.assertTrue(rights[bot_member].manage_channels)
        lines = [c.args[0] for c in logs.send.await_args_list]
        self.assertIn("💬 Salon <#600> créé pour la guilde **Kanterbury**.", lines)
        self.assertIn("💬 Salon <#610> existant repris pour la guilde **Invaders**.", lines)
        saved = {r["name"]: r["channel_id"] for r in await self.db.fetchall("SELECT * FROM guild_posts")}
        self.assertEqual(saved, {"Kanterbury": 600, "Invaders": 610})

        # Renamed post: the channel follows; nothing new is created
        forum.threads[0].name = "Kanterbury II"
        await self.cog.sync()
        channels[600].edit.assert_awaited_once()
        self.assertEqual(channels[600].edit.await_args.kwargs["name"], "kanterbury-ii")

        # A name chosen by hand is kept (until the post is renamed); a bot name in capitals goes lowercase
        channels[600].name, channels[610].name = "🏰-kanterbury", "INVADERS"
        channels[600].edit.reset_mock()
        channels[610].edit.reset_mock()
        await self.cog.sync()
        channels[600].edit.assert_not_awaited()
        self.assertEqual(channels[610].edit.await_args.kwargs["name"], "invaders")
        self.assertEqual(server.create_text_channel.await_count, 1)

        # Changing /config (e.g. choosing the category) syncs again
        calls = []
        self.cog.schedule_refresh = lambda delay=3.0: calls.append(delay)
        await self.cog.on_config_changed()
        self.assertEqual(len(calls), 1)

    async def test_delete_role_and_channel_of_a_deleted_post(self):
        from bot.cogs.recruitment.purge import ConfirmPurge, PurgeButton
        logs = self.logs_channel()
        role = self.forum_role(300, "Kanterbury")
        role.members = [self.member(60, [])]
        role.delete = AsyncMock()
        channel = MagicMock(spec=self.discord.TextChannel)
        channel.id, channel.name = 600, "kanterbury"
        channel.delete = AsyncMock()
        server = self.server()
        server.get_channel.side_effect = lambda cid: channel if cid == 600 else None
        notice = MagicMock()
        notice.content = "🗑️ Le post de la guilde **Kanterbury** n'existe plus…"
        notice.edit = AsyncMock()

        # A player cannot use it
        player = self.interaction(self.member(50, []), server)
        player.message = notice
        await PurgeButton(300, 600).callback(player)
        self.assertIn("staff", player.response.send_message.await_args.args[0])

        # The staff is asked to confirm
        admin = self.interaction(self.member(1, [20]), server)
        admin.message = notice
        await PurgeButton(300, 600).callback(admin)
        ask = admin.response.send_message.await_args
        self.assertIn("le rôle **Kanterbury** et le salon **#kanterbury**", ask.args[0])
        self.assertIn("1 membre", ask.args[0])
        view = ask.kwargs["view"]
        self.assertIsInstance(view, ConfirmPurge)
        role.delete.assert_not_awaited()

        # Confirmed: both deleted, the notice loses its button, the logs say who did it
        confirm = self.interaction(self.member(1, [20]), server)
        await view.confirm.callback(confirm)
        channel.delete.assert_awaited_once()
        role.delete.assert_awaited_once()
        self.assertIn("✅ Supprimé", confirm.response.edit_message.await_args.kwargs["content"])
        self.assertIsNone(notice.edit.await_args.kwargs["view"])
        self.assertIn("Supprimé par <@1>", notice.edit.await_args.kwargs["content"])
        self.assertIn("<@1> a supprimé le salon **#kanterbury** et le rôle **Kanterbury**", logs.send.await_args.args[0])

        # A role that belongs to a guild again (new post of the same name) is never deleted
        await self.db.execute("INSERT INTO guild_posts (post_id, role_id, name) VALUES (9, 300, 'Kanterbury')")
        role.delete.reset_mock()
        again = self.interaction(self.member(1, [20]), server)
        again.message = notice
        await PurgeButton(300, 600).callback(again)
        self.assertIn("sert de nouveau à la guilde **Kanterbury**", again.response.send_message.await_args.args[0])
        role.delete.assert_not_awaited()

    async def test_ticket_closed_without_manage_threads(self):
        from bot.cogs.recruitment.common import close_thread
        thread = MagicMock(spec=self.discord.Thread)
        thread.mention, thread.parent = "<#70>", SimpleNamespace(name="tickets")
        forbidden = self.discord.Forbidden(MagicMock(status=403, reason="Forbidden"),
                                           {"code": 50013, "message": "Missing Permissions"})
        thread.edit = AsyncMock(side_effect=[forbidden, None])
        with self.assertLogs("bot.cogs.recruitment.common", "WARNING") as logged:
            await close_thread(thread)
        self.assertEqual([c.kwargs for c in thread.edit.await_args_list],
                         [{"archived": True, "locked": True, "reason": "Ticket traité"},
                          {"archived": True, "reason": "Ticket traité"}])           # archived anyway
        self.assertIn("Gérer les fils", logged.output[0])

    async def test_new_post_updates_the_panel(self):
        logs = self.logs_channel()
        self.bot.cfg.recruitment.channels["forum"] = 900
        role = self.forum_role(300, "Kanterbury")
        server = self.forum_server = MagicMock()
        server.get_role.side_effect = lambda rid: role if rid == 300 else None
        type(server).roles = property(lambda _: [])
        server.create_role = AsyncMock(return_value=role)
        server.get_member.return_value = None
        server.fetch_member = AsyncMock(side_effect=self.discord.NotFound(MagicMock(status=404, reason="x"), "Unknown"))
        forum = self.forum([])
        panel_message = MagicMock()
        panel_message.edit = AsyncMock()
        request = MagicMock(spec=self.discord.TextChannel)
        request.guild = self.server()
        request.get_partial_message.return_value = panel_message
        self.bot.get_channel = lambda cid: {900: forum, 800: logs, 700: request}.get(cid)
        await self.db.set_meta("recruit_panel", "700:42")              # panel posted once by /recrutement installer
        self.cog.guilds = []

        # A post appears in the forum: the panel shows the new guild by itself
        forum.threads = self.forum([(1, "Kanterbury", "Guilde chill", [], 0)]).threads
        thread = MagicMock(parent_id=900)
        self.cog.schedule_refresh = lambda delay=3.0: None              # run the refresh here instead of later
        await self.cog.on_thread_create(thread)
        await self.cog.refresh()
        embeds = panel_message.edit.await_args.kwargs["embeds"]
        self.assertEqual(embeds[1].title, "🏰 Kanterbury")
        self.assertEqual(embeds[1].description, "Guilde chill")

    async def test_public_panel_redrawn(self):
        from bot.services.guild_forum import ForumPost
        cog = self.cog_with_posts([ForumPost(1, "Kanterbury", "Guilde chill")])
        message = MagicMock()
        message.edit = AsyncMock()
        channel = MagicMock(spec=self.discord.TextChannel)
        channel.guild = self.server()
        channel.get_partial_message.return_value = message
        self.bot.get_channel = lambda cid: channel if cid == 700 else None
        await cog.update_panel()                                   # nothing posted yet: nothing to do
        message.edit.assert_not_awaited()
        await self.db.set_meta("recruit_panel", "700:42")
        await cog.update_panel()
        channel.get_partial_message.assert_called_with(42)
        self.assertEqual(message.edit.await_args.kwargs["embeds"][1].title, "🏰 Kanterbury")

    async def test_refuse_removes_pending(self):
        from bot.cogs.recruitment.tickets import TicketButton
        tid = await self.new_ticket()
        player = self.member(50, [11, 12])
        server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        server.get_member.side_effect = lambda uid: {50: player}.get(uid)
        interaction = self.interaction(self.member(1, [20]), server)
        await TicketButton("refuse", tid).callback(interaction)
        self.assertEqual({r.id for r in player.roles}, {12})
        self.assertEqual((await self.db.fetchone("SELECT status FROM recruit_tickets WHERE id = ?", (tid,)))["status"],
                         "refused")
        player.send.assert_awaited()


    def logs_channel(self):
        logs = MagicMock(spec=self.discord.TextChannel)
        logs.id, logs.mention = 800, "<#800>"
        logs.send = AsyncMock()
        self.bot.cfg.channels["logs"] = 800
        self.bot.get_channel = lambda cid: logs if cid == 800 else None
        return logs

    async def test_recruitment_logs(self):
        from bot.cogs.recruitment.common import roles_log
        from bot.cogs.recruitment.tickets import SendSelect, TicketButton
        logs = self.logs_channel()
        tid = await self.new_ticket()
        player, admin = self.member(50, [11, 12]), self.member(1, [20])
        server = self.server()
        server.get_member.side_effect = lambda uid: {50: player}.get(uid)
        self.bot.get_user = lambda uid: player if uid == 50 else None

        def staff_click():
            interaction = self.interaction(admin, server)
            interaction.channel.mention = "<#555>"
            return interaction

        select = SendSelect(tid)
        select.item._values = ["100"]
        await select.callback(staff_click())
        await TicketButton("accept", tid).callback(staff_click())
        self.assertEqual([call.args[0] for call in logs.send.await_args_list], [
            f"🎫 Ticket n°{tid} (<#555>) : <@1> oriente <@50> vers **Kanterbury**.",
            "🎭 <@50> a reçu les rôles <@&13>, <@&100> et perdu les rôles <@&11>, <@&12> "
            "(Recrutement : validé dans Kanterbury)",
            f"🎫 Ticket n°{tid} (<#555>) : <@1> valide <@50> dans **Kanterbury**.",
        ])
        self.assertEqual(roles_log(player, [self.roles[11]], [], "Recrutement : demande envoyée"),
                         "🎭 <@50> a reçu le rôle <@&11> (Recrutement : demande envoyée)")
        self.assertEqual(roles_log(player, [self.roles[11]], [], "R", "le bot ne peut pas"),
                         "⚠️ Rôles de <@50> non modifiés (R) : le bot ne peut pas.")

    async def test_installer_checks_permissions(self):
        from bot.cogs.recruitment.cog import Recruitment
        from bot.services.collection import GameError
        cog = Recruitment(self.bot)
        rec = self.bot.cfg.recruitment
        rec.channels["request"], rec.channels["tickets"] = 500, 300
        channel = MagicMock(spec=self.discord.TextChannel)
        channel.mention = "<#500>"
        channel.permissions_for.return_value = SimpleNamespace(view_channel=True, send_messages=False, embed_links=False)
        self.bot.get_channel = lambda cid: channel if cid == 500 else None
        interaction = self.interaction(self.member(1, [20], admin=True), self.server())
        with self.assertRaises(GameError) as raised:
            await Recruitment.installer.callback(cog, interaction)
        self.assertEqual(str(raised.exception),
                         "Il manque au bot ces permissions dans <#500> : Envoyer des messages, Intégrer des liens.")

    def test_setup_warnings(self):
        from bot.cogs.recruitment.cog import setup_warnings
        self.bot.cfg.recruitment.channels["tickets"] = 300
        tickets = MagicMock(spec=self.discord.TextChannel)
        tickets.mention = "<#300>"
        tickets.permissions_for.return_value = SimpleNamespace(
            view_channel=True, create_private_threads=True, send_messages_in_threads=True, manage_threads=False)
        self.bot.get_channel = lambda cid: tickets if cid == 300 else None
        for role_id, role in self.roles.items():
            role.__ge__.return_value = role_id == 100          # the Kanterbury role is above the bot's role
        server = self.server()
        server.me.guild_permissions = SimpleNamespace(manage_roles=True)
        self.assertEqual(setup_warnings(self.bot, server), [
            "⚠️ Dans <#300>, il manque au bot : Gérer les fils (sinon pas de ticket, ou tickets impossibles à fermer).",
            "⚠️ Ces rôles sont au-dessus du rôle du bot, il ne pourra pas les donner : <@&100>. "
            "Monte le rôle du bot dans Paramètres du serveur → Rôles.",
        ])
        server.me.guild_permissions = SimpleNamespace(manage_roles=False)
        self.assertIn("Gérer les rôles", setup_warnings(self.bot, server)[-1])


    async def test_orientation_adds_the_chiefs(self):
        from bot.cogs.recruitment.tickets import SendSelect
        tid = await self.new_ticket()
        player = self.member(50, [11, 12])
        leader_k, officer_k, leader_i = self.member(2, [21, 100]), self.member(3, [22, 100]), self.member(4, [21, 200])
        self.roles[100].members = [leader_k, officer_k, self.member(5, [100])]       # 5: a plain member
        self.roles[200].members = [leader_i]
        server = self.server()
        server.get_member.side_effect = lambda uid: {50: player}.get(uid)
        self.bot.get_user = lambda uid: player if uid == 50 else None
        interaction = self.interaction(self.member(1, [20]), server)
        interaction.channel.add_user = AsyncMock()
        select = SendSelect(tid)
        select.item._values = ["100"]
        await select.callback(interaction)
        self.assertEqual([call.args[0] for call in interaction.channel.add_user.await_args_list], [leader_k, officer_k])
        note = interaction.followup.send.await_args
        self.assertIn("👑 Chefs et officiers de **Kanterbury** ajoutés au ticket : <@2> <@3>", note.args[0])
        self.assertEqual([u.id for u in note.kwargs["allowed_mentions"].users], [2, 3])      # only they are pinged

        # No chief for Invaders' ticket: the staff is told only an admin can validate
        self.roles[200].members = []
        self.bot.get_user = lambda uid: player
        tid2 = await self.new_ticket(51)
        interaction = self.interaction(self.member(1, [20]), server)
        select = SendSelect(tid2)
        select.item._values = ["200"]
        await select.callback(interaction)
        self.assertIn("Aucun chef ni officier de **Invaders**", interaction.followup.send.await_args.args[0])

    async def test_waitlist_reminder(self):
        from bot.cogs.recruitment.tickets import remind_waitlist
        tid = await self.new_ticket()
        await self.db.execute("UPDATE recruit_tickets SET status = 'waiting', thread_id = 555, "
                              "waiting_since = datetime('now', '-8 days') WHERE id = ?", (tid,))
        thread = MagicMock(spec=self.discord.Thread)
        thread.id, thread.mention, thread.archived = 555, "<#555>", True
        thread.send, thread.edit = AsyncMock(), AsyncMock()
        logs = self.logs_channel()
        self.bot.get_channel = lambda cid: {555: thread, 800: logs}.get(cid)
        server = self.server()
        self.bot.get_guild = lambda gid: server
        self.bot.guild_id = 1

        self.bot.cfg.recruitment["waitlist_reminder_days"] = 0          # off
        self.assertEqual(await remind_waitlist(self.bot), 0)
        self.bot.cfg.recruitment["waitlist_reminder_days"] = 7
        self.assertEqual(await remind_waitlist(self.bot), 1)
        thread.edit.assert_awaited_with(archived=False)                 # archived after 7 days: reopened
        text = thread.send.await_args.args[0]
        self.assertTrue(text.startswith("⏰ <@50> est en liste d'attente depuis **8 jour(s)**. <@&20>"))
        self.assertIn("admins relancés", logs.send.await_args.args[0])

        self.assertEqual(await remind_waitlist(self.bot), 0)           # just reminded: not again before 7 days
        await self.db.execute("UPDATE recruit_tickets SET reminded_at = datetime('now', '-7 days') WHERE id = ?", (tid,))
        self.assertEqual(await remind_waitlist(self.bot), 1)           # 7 days later: again

        await self.db.execute("UPDATE recruit_tickets SET status = 'oriented', reminded_at = NULL WHERE id = ?", (tid,))
        self.assertEqual(await remind_waitlist(self.bot), 0)           # no longer waiting


    # -- transfers ---------------------------------------------------------------------------------

    def transfer_setup(self):
        logs = self.logs_channel()
        self.player = self.member(50, [13, 100])                                   # Member of Kanterbury
        self.chief_k, self.officer_i = self.member(2, [21, 100]), self.member(3, [22, 200])
        self.roles[100].members, self.roles[200].members = [self.player, self.chief_k], [self.officer_i]
        server = self.server()
        server.get_member.side_effect = lambda uid: {50: self.player}.get(uid)
        self.bot.get_user = lambda uid: self.player if uid == 50 else None
        thread = MagicMock(spec=self.discord.Thread)
        thread.id, thread.mention = 555, "<#555>"
        thread.send = AsyncMock(return_value=SimpleNamespace(id=556))
        thread.add_user = AsyncMock()
        tickets = MagicMock(spec=self.discord.TextChannel)
        tickets.create_thread = AsyncMock(return_value=thread)
        self.bot.cfg.recruitment.channels["tickets"] = 300
        self.bot.get_channel = lambda cid: {300: tickets, 800: logs}.get(cid)
        return server, thread, logs

    async def transfer_ticket(self, user_id=50):
        return await self.db.insert("INSERT INTO recruit_tickets (user_id, answers, kind, from_role, guild_role) "
                                    "VALUES (?, '{\"reason\": \"x\"}', 'transfer', 100, 200)", (user_id,))

    async def test_transfer_request_and_agreements(self):
        from bot.cogs.recruitment.panel import open_form
        from bot.cogs.recruitment.transfer import TransferButton, TransferModal
        server, thread, logs = self.transfer_setup()

        # The member clicks "Demander à rejoindre": the transfer form, without their own guild
        interaction = self.interaction(self.player, server)
        interaction.response.send_modal = AsyncMock()
        await open_form(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, TransferModal)
        self.assertEqual([o.label for o in modal.target.options], ["Invaders"])

        # Sent: a private ticket with the admins and the chiefs of both guilds
        modal.target._values = ["200"]
        modal.reason._value = "Je joue surtout le soir"
        interaction = self.interaction(self.player, server)
        interaction.response.defer = AsyncMock()
        await modal.on_submit(interaction)
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE user_id = 50")
        self.assertEqual((ticket["kind"], ticket["from_role"], ticket["guild_role"], ticket["status"]),
                         ("transfer", 100, 200, "open"))
        sent = thread.send.await_args
        self.assertIn("<@&20> <@2> <@3> Demande de transfert de <@50> : **Kanterbury** → **Invaders**.",
                      sent.kwargs["content"])
        self.assertEqual([u.id for u in sent.kwargs["allowed_mentions"].users], [2, 3])
        self.assertEqual({call.args[0].id for call in thread.add_user.await_args_list}, {2, 3})
        self.assertIn("demande un transfert **Kanterbury** → **Invaders**", logs.send.await_args.args[0])
        tid = ticket["id"]

        # The Invaders officer cannot agree for Kanterbury
        wrong = self.interaction(self.officer_i, server)
        await TransferButton("from", tid).callback(wrong)
        self.assertIn("**Kanterbury**", wrong.response.send_message.await_args.args[0])

        # Kanterbury agrees: still waiting for Invaders
        await TransferButton("from", tid).callback(self.interaction(self.chief_k, server))
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (tid,))
        self.assertEqual((ticket["from_ok_by"], ticket["to_ok_by"], ticket["status"]), (2, None, "open"))

        # Invaders agrees: roles swapped, DM, ticket closed
        done = self.interaction(self.officer_i, server)
        await TransferButton("to", tid).callback(done)
        self.assertEqual({r.id for r in self.player.roles}, {13, 200})
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (tid,))
        self.assertEqual(ticket["status"], "accepted")
        self.assertIn("**Invaders**", self.player.send.await_args.args[0])
        done.channel.edit.assert_awaited_with(archived=True, locked=True, reason="Ticket traité")

    async def test_transfer_admin_alone_and_refusal(self):
        from bot.cogs.recruitment.transfer import TransferButton
        server, _, _ = self.transfer_setup()
        tid = await self.transfer_ticket()
        await TransferButton("to", tid).callback(self.interaction(self.member(1, [20]), server))     # admin
        self.assertEqual({r.id for r in self.player.roles}, {13, 200})
        self.assertEqual((await self.db.fetchone("SELECT status FROM recruit_tickets WHERE id = ?", (tid,)))["status"],
                         "accepted")

        tid = await self.transfer_ticket()
        stranger = self.interaction(self.member(9, [13]), server)
        await TransferButton("refuse", tid).callback(stranger)
        self.assertIn("Seuls les chefs", stranger.response.send_message.await_args.args[0])
        await TransferButton("refuse", tid).callback(self.interaction(self.officer_i, server))
        self.assertEqual((await self.db.fetchone("SELECT status FROM recruit_tickets WHERE id = ?", (tid,)))["status"],
                         "refused")
        self.assertIn("transfert n'a pas été acceptée", self.player.send.await_args.args[0])

    async def test_staff_transfer_command(self):
        from bot.cogs.recruitment.cog import Recruitment
        from bot.services.collection import GameError
        server, _, logs = self.transfer_setup()
        self.player.guild = server
        tid = await self.transfer_ticket()                                       # a request still open

        with self.assertRaises(GameError):                                       # a plain member cannot
            await Recruitment.transferer.callback(self.cog, self.interaction(self.member(9, []), server),
                                                  self.player, "200")
        interaction = self.interaction(self.member(1, [20]), server)
        await Recruitment.transferer.callback(self.cog, interaction, self.player, "200")
        self.assertEqual({r.id for r in self.player.roles}, {13, 200})
        self.assertIn("passe de **Kanterbury** à **Invaders**", interaction.response.send_message.await_args.args[0])
        self.assertIn("🛠️ <@1> transfère <@50> : **Kanterbury** → **Invaders**.", logs.send.await_args.args[0])
        self.assertEqual((await self.db.fetchone("SELECT status FROM recruit_tickets WHERE id = ?", (tid,)))["status"],
                         "accepted")
        with self.assertRaises(GameError):                                       # already there
            await Recruitment.transferer.callback(self.cog, interaction, self.player, "200")


if __name__ == "__main__":
    unittest.main()
