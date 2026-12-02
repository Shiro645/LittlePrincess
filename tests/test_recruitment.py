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
        from bot.cogs.recruitment import can_manage, can_validate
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
        from bot.cogs.recruitment import ticket_embed, ticket_view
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
        from bot.cogs.recruitment import SendSelect, TicketButton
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
        from bot.cogs.recruitment import RequestModal, RequestView, WelcomeView, open_form
        from bot.services.collection import GameError
        player = self.member(50, [12])
        server = MagicMock()
        server.get_role.side_effect = lambda rid: self.roles.get(rid)
        tickets = MagicMock(spec=self.discord.TextChannel)
        self.bot.cfg.recruitment.channels["tickets"] = 300
        self.bot.get_channel = lambda cid: tickets if cid == 300 else None

        # The welcome button (and the old "Demander à rejoindre" panel) open the form at once, no role yet
        for view in (WelcomeView(), RequestView()):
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

    async def test_refuse_removes_pending(self):
        from bot.cogs.recruitment import TicketButton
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


if __name__ == "__main__":
    unittest.main()
