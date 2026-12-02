"""Interaction helpers and reusable views: replies, staff check, error handling, pagination."""

from __future__ import annotations

from typing import Optional

import discord

from ..config import ConfigError
from ..services.collection import GameError


def is_staff(cfg, member: discord.abc.User) -> bool:
    """Discord administrators and members with a staff role (/config → Rôles)."""
    if not isinstance(member, discord.Member):
        return False
    if member.guild_permissions.administrator:
        return True
    staff_roles = {int(r) for r in (cfg.roles.staff or []) if r}
    return any(role.id in staff_roles for role in member.roles)


async def reply(interaction: discord.Interaction, content: Optional[str] = None, *, ephemeral: bool = False,
                **kwargs) -> None:
    """Reply to an interaction whether or not it was already acknowledged."""
    if interaction.response.is_done():
        await interaction.followup.send(content, ephemeral=ephemeral, **kwargs)
    else:
        await interaction.response.send_message(content, ephemeral=ephemeral, **kwargs)


async def show_error(interaction: discord.Interaction, error: BaseException) -> None:
    """A GameError / ConfigError is shown to the user ("❌ …"); anything else goes to the logs."""
    if not isinstance(error, (GameError, ConfigError)):
        await interaction.client.report_unexpected(interaction, error)
        return
    try:
        await reply(interaction, f"❌ {error}"[:2000], ephemeral=True)
    except discord.HTTPException:
        pass


class BaseView(discord.ui.View):
    """A view whose errors are shown to the user (expected ones) or sent to the logs (the others).

    Set `owners` (user ids) to keep it for those users: the others get `not_yours`.
    """

    owners: tuple[int, ...] = ()
    not_yours = "Ce menu ne t'appartient pas."

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.owners or interaction.user.id in self.owners:
            return True
        await interaction.response.send_message(self.not_yours, ephemeral=True)
        return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await show_error(interaction, error)


class BaseModal(discord.ui.Modal):
    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await show_error(interaction, error)


class Paginator(BaseView):
    def __init__(self, pages: list[discord.Embed], author_id: Optional[int] = None, timeout: float = 180):
        super().__init__(timeout=timeout)
        self.pages = pages
        self.index = 0
        self.owners = (author_id,) if author_id else ()
        self.message: Optional[discord.Message] = None
        self._sync()

    def _sync(self) -> None:
        self.previous.disabled = self.index == 0
        self.next.disabled = self.index >= len(self.pages) - 1
        self.counter.label = f"{self.index + 1}/{len(self.pages)}"

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index = max(0, self.index - 1)
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def counter(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:  # pragma: no cover
        await interaction.response.defer()

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index = min(len(self.pages) - 1, self.index + 1)
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


async def send_pages(interaction: discord.Interaction, pages: list[discord.Embed], ephemeral: bool = False) -> None:
    """Send one or more pages (with buttons if there are several)."""
    if len(pages) == 1:
        await reply(interaction, embed=pages[0], ephemeral=ephemeral)
        return
    view = Paginator(pages, interaction.user.id)
    if interaction.response.is_done():
        view.message = await interaction.followup.send(embed=pages[0], view=view, ephemeral=ephemeral, wait=True)
    else:
        await interaction.response.send_message(embed=pages[0], view=view, ephemeral=ephemeral)
        view.message = await interaction.original_response()
