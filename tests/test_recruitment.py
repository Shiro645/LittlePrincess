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
        rec["guilds"] = [{"name": "Kanterbury", "role": 100, "capacity": 30},
                         {"name": "Invaders", "role": 200, "capacity": 30}]
        self.db = Database(tmp / "rec.db")
        await self.db.connect()
        self.bot = LittlePrincess(AppContext(cfg, self.db, make_data(cfg, tmp)), guild_id=None)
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
        answers = {"ign": "Shiro", "level": "80", "power": "450k", "availability": "le soir", "wanted": "Kanterbury"}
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
        ok.channel.edit.assert_awaited_with(archived=True, locked=True)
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

        # Already a member of a guild: no form either
        interaction = self.interaction(self.member(51, [13, 100]), server)
        interaction.response.send_modal = AsyncMock()
        with self.assertRaises(GameError):
            await open_form(interaction)

    def cog_with_posts(self, posts):
        from bot.cogs.recruitment.cog import Recruitment
        cog = Recruitment(self.bot)
        self.bot.cfg.recruitment.channels["forum"] = 900
        cog.posts, cog.posts_forum = posts, 900
        self.bot.get_cog = lambda name: cog if name == "Recruitment" else None
        return cog

    def server(self):
        server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        return server

    async def test_panel_and_private_browsing(self):
        from bot.cogs.recruitment.panel import panel_content, panel_view, show_card
        from bot.services.guild_forum import ForumPost, GuildCard
        self.cog_with_posts([ForumPost(1, "Kanterbury", "Guilde chill\nPlaces : 28", ("😌 chill",)),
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
        self.assertEqual(kwargs["embed"].description, "Guilde chill\nPlaces : 28")
        fields = {f.name: f.value for f in kwargs["embed"].fields}
        self.assertEqual((fields["Style"], fields["Places"]), ("😌 chill", "0/28 membres"))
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

    async def test_places_from_the_forum_in_the_ticket_menu(self):
        from bot.cogs.recruitment.tickets import ticket_view
        from bot.services.guild_forum import ForumPost
        self.cog_with_posts([ForumPost(1, "Kanterbury", "Places : 28")])
        ticket = await self.db.fetchone("SELECT * FROM recruit_tickets WHERE id = ?", (await self.new_ticket(),))
        options = ticket_view(self.bot, ticket, self.server()).children[0].item.options
        # Kanterbury: 28 places in its post; Invaders has no post: 30 from /config
        self.assertEqual([o.description for o in options], ["0/28 membres", "0/30 membres"])

    def test_form_guild_menu(self):
        from bot.cogs.recruitment.form import RequestModal
        modal = RequestModal(["Invaders", "Kanterbury"])
        components = modal.to_dict()["components"]
        self.assertEqual(len(components), 5)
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

    async def test_read_forum(self):
        from bot.cogs.recruitment.cog import Recruitment
        cog = Recruitment(self.bot)
        self.bot.cfg.recruitment.channels["forum"] = 900

        def post(post_id, name, body, tags):
            thread = MagicMock(spec=self.discord.Thread)
            thread.id, thread.name, thread.starter_message = post_id, name, None
            thread.applied_tags = [SimpleNamespace(name=n, emoji=e) for n, e in tags]
            thread.fetch_message = AsyncMock(return_value=SimpleNamespace(content=body))
            return thread

        active = post(1, "Kanterbury", "Guilde chill\nPlaces : 28", [("chill", "😌")])
        archived = post(2, "Invaders", "Guilde tryhard", [("tryhard", None)])
        rules = post(3, "Règles", "À lire", [])
        forum = MagicMock(spec=self.discord.ForumChannel)
        forum.threads = [active, rules]

        async def archived_threads(limit=None):
            yield archived

        forum.archived_threads = archived_threads
        self.bot.get_channel = lambda cid: forum if cid == 900 else None
        await cog.read_forum()
        scan = cog.scan()
        self.assertEqual([(c.name, c.capacity, c.tags) for c in scan.cards],
                         [("Invaders", 30, ("tryhard",)), ("Kanterbury", 28, ("😌 chill",))])
        self.assertEqual(scan.orphans, ["Règles"])
        rules.fetch_message.assert_not_awaited()          # the text of posts not shown is not fetched

        # Forum missing: back to the /config guilds, without description
        self.bot.get_channel = lambda cid: None
        await cog.read_forum()
        self.assertTrue(cog.forum_problem)
        self.assertEqual([c.description for c in cog.scan().cards], ["", ""])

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


if __name__ == "__main__":
    unittest.main()
