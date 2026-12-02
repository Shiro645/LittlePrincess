"""/config: guided menus to change config.json from Discord (staff only).

Modelled on Blocky's config editor. One ephemeral message is rebuilt for every
screen: home (sections) -> section (categories) -> category (settings) -> setting
card ("Maintenant / Par défaut / Autorisé") with the control that fits its kind.
Every change goes through `apply()`: mutate a copy, validate, save (previous file
copied to data/backups), reload, and log it in the staff channel.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import logging
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional

import discord

from .. import config_fields as cf
from ..config import ConfigError, dumps, plain
from . import format as ui

log = logging.getLogger(__name__)

PAGE_SIZE = 25
TEXT_CHANNELS = [discord.ChannelType.text, discord.ChannelType.news]
FORUM_CHANNELS = [discord.ChannelType.forum]


@dataclass(frozen=True)
class Screen:
    section: Optional[str] = None
    category: Optional[str] = None
    field: Optional[str] = None
    page: int = 0


class ConfigEditor:
    """Saving and embeds, shared by every screen."""

    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    @property
    def cfg(self) -> dict:
        return plain(self.bot.cfg)

    # -- saving -----------------------------------------------------------------

    async def apply(self, user: discord.abc.User, label: str, before: str, after: str,
                    mutate: Callable[[dict], Any]) -> str:
        """Change config.json, apply it right away and log it. Returns the confirmation text."""
        async with self.lock:
            data = self.cfg
            mutate(data)
            self.bot.save_config(data)
        embed = discord.Embed(title="⚙️ Config modifiée", color=ui.color(self.bot.cfg))
        embed.add_field(name="Réglage", value=label[:1024], inline=False)
        embed.add_field(name="Avant", value=before[:1024] or "—", inline=True)
        embed.add_field(name="Après", value=after[:1024] or "—", inline=True)
        embed.add_field(name="Par", value=f"{user.mention} (`{user}`)", inline=False)
        await self.bot.safe_send(self.bot.channel("admin"), embed=embed,
                                 allowed_mentions=discord.AllowedMentions.none())
        log.info("%s changed %s: %s -> %s", user, label, before, after)
        return f"✅ **{label}** : {before} → {after}"

    async def save(self, user: discord.abc.User, field: cf.Field, value: Any) -> str:
        """Set a field (None = back to the default value)."""
        old = cf.current_value(self.cfg, field)
        new = cf.default_value(field) if value is None else value
        after = cf.display(field, new) + (" *(par défaut)*" if value is None else "")
        return await self.apply(user, field.label, cf.display(field, old), after,
                                lambda data: cf.set_field(data, field, value))

    # -- embeds -----------------------------------------------------------------

    def home_embed(self) -> discord.Embed:
        e = discord.Embed(
            title="⚙️ Configuration du bot",
            description=("Choisis une section, puis une catégorie, puis un réglage : tu verras à quoi il sert, sa "
                         "valeur et sa valeur par défaut.\nLes changements s'appliquent tout de suite, l'ancien "
                         "config.json est sauvegardé et chaque modification est notée dans le salon staff."),
            color=ui.color(self.bot.cfg))
        for label, categories in cf.SECTIONS.values():
            e.add_field(name=label, value=" · ".join(cf.CATEGORIES[c] for c in categories)[:1024], inline=False)
        return e

    def section_embed(self, section: str) -> discord.Embed:
        label, categories = cf.SECTIONS[section]
        cfg = self.cfg
        lines = []
        for c in categories:
            fields = cf.fields_in(c)
            changed = sum(cf.is_modified(cfg, f) for f in fields)
            count = f"{len(fields)} réglage{'s' if len(fields) > 1 else ''}" if fields else "son propre menu"
            lines.append(f"**{cf.CATEGORIES[c]}** — {count}" + (f" · ✏️ {changed} modifié(s)" if changed else ""))
        e = discord.Embed(title=label, description="\n".join(lines), color=ui.color(self.bot.cfg))
        e.set_footer(text="Choisis une catégorie dans le menu.")
        return e

    def category_embed(self, category: str, page: int = 0) -> discord.Embed:
        cfg = self.cfg
        e = discord.Embed(title=f"⚙️ {cf.CATEGORIES[category]}", color=ui.color(self.bot.cfg))
        if category == "recruitment_guilds":
            guilds = cf.guild_list(cfg)
            e.description = "\n".join(f"🏰 **{g['name']}** · <@&{g['role']}> · {g.get('capacity', 30)} places"
                                       for g in guilds) or "Aucune guilde pour l'instant."
            e.add_field(name="Ajouter ou modifier", inline=False, value=(
                "Choisis le rôle Discord de la guilde dans le menu, puis tape son **nom exact en jeu** (il est envoyé "
                "aux joueurs orientés) et son nombre de places. Le bot compte les membres grâce à ce rôle.\n"
                "Le rôle du bot doit être au-dessus des rôles qu'il donne (Paramètres du serveur → Rôles)."))
            return e
        fields = cf.fields_in(category)
        pages = max(1, -(-len(fields) // PAGE_SIZE))
        lines = []
        for f in fields[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
            mark = "✏️ " if cf.is_modified(cfg, f) else ""
            lines.append(f"{mark}**{f.label}** : {cf.display(f, cf.current_value(cfg, f))}")
        e.description = "\n".join(lines)[:4096]
        footer = "Choisis un réglage ci-dessous. ✏️ = différent de la valeur par défaut."
        e.set_footer(text=footer + (f" · Page {page + 1}/{pages}" if pages > 1 else ""))
        return e

    def field_embed(self, field: cf.Field, note: Optional[str] = None) -> discord.Embed:
        cfg = self.cfg
        value = cf.current_value(cfg, field)
        description = "\n\n".join(t for t in (note, field.help) if t)
        e = discord.Embed(title=f"⚙️ {field.label}", description=description[:4096] or None, color=ui.color(self.bot.cfg))
        e.add_field(name="Maintenant", value=self.value_text(field, value)[:1024], inline=True)
        if field.kind not in ("channel", "channels", "role", "roles"):
            e.add_field(name="Par défaut", value=self.value_text(field, cf.default_value(field))[:1024], inline=True)
        allowed = cf.limits(field)
        if allowed:
            e.add_field(name="Autorisé", value=allowed, inline=True)
        if field.key in cf.ADMIN_ONLY:
            e.add_field(name="🔒", value="Réservé aux administrateurs du serveur.", inline=False)
        e.set_footer(text=cf.CATEGORIES[field.category])
        return e

    @staticmethod
    def value_text(field: cf.Field, value: Any) -> str:
        """Lists, maps and tables line by line in the setting's card."""
        if field.kind == "list":
            return "\n".join(f"{i + 1}. {v}" for i, v in enumerate(value)) or "*vide*"
        if field.kind == "map":
            rows = sorted(value.items(), key=lambda kv: int(kv[0]))
            return "\n".join(f"Niveau {k} → {v}" for k, v in rows) or "*vide*"
        if field.kind == "table":
            return "\n".join(cf.line_label(field, i, line) for i, line in enumerate(value)) or "*vide*"
        return cf.display(field, value)

    def embed_for(self, screen: Screen, note: Optional[str] = None) -> discord.Embed:
        if screen.field:
            return self.field_embed(cf.FIELDS_BY_KEY[screen.field], note)
        if screen.category:
            e = self.category_embed(screen.category, screen.page)
            if note:
                e.description = f"{note}\n\n{e.description or ''}"[:4096]
            return e
        if screen.section:
            return self.section_embed(screen.section)
        return self.home_embed()


# ---------------------------------------------------------------------------
#  The view (rebuilt for every screen)
# ---------------------------------------------------------------------------

class ConfigView(discord.ui.View):
    def __init__(self, editor: ConfigEditor, user_id: int, screen: Screen):
        super().__init__(timeout=600)
        self.editor, self.user_id, self.screen = editor, user_id, screen
        section = screen.section or (cf.SECTION_OF.get(screen.category) if screen.category else None)
        self.add_item(CategorySelect(section, screen.category) if section else SectionSelect())
        field = cf.FIELDS_BY_KEY.get(screen.field) if screen.field else None
        if field is not None:
            self.field_controls(field)
        elif screen.category == "recruitment_guilds":
            self.add_item(GuildRolePicker())
            guilds = cf.guild_list(editor.cfg)
            if guilds:
                self.add_item(RemoveGuildSelect(guilds))
        elif screen.category:
            fields = cf.fields_in(screen.category)
            self.add_item(FieldSelect(fields[screen.page * PAGE_SIZE:(screen.page + 1) * PAGE_SIZE]))
            if len(fields) > PAGE_SIZE:
                self.add_item(PageButton(-1, disabled=screen.page == 0))
                self.add_item(PageButton(+1, disabled=(screen.page + 1) * PAGE_SIZE >= len(fields)))
        if screen.section or screen.category or screen.field:
            self.add_item(BackButton())
        else:
            self.add_item(ExportButton())
            self.add_item(ReloadButton())

    def field_controls(self, field: cf.Field) -> None:
        cfg = self.editor.cfg
        value = cf.current_value(cfg, field)
        if field.kind in ("channel", "channels"):
            self.add_item(ChannelPicker(field))
            self.add_item(ClearButton(disabled=not value))
        elif field.kind in ("role", "roles"):
            self.add_item(RolePicker(field))
            self.add_item(ClearButton(disabled=not value))
        elif field.typed or field.kind == "list":
            self.add_item(ChangeButton())
        elif field.kind == "bool":
            self.add_item(ToggleButton(bool(value)))
        elif field.kind == "choice":
            self.add_item(ChoiceSelect(field, value))
        elif field.kind == "map":
            if value:
                rows = sorted(value.items(), key=lambda kv: int(kv[0]))
                self.add_item(MapRemoveSelect([(f"Retirer : niveau {k} → {v}", k) for k, v in rows]))
            self.add_item(MapAddButton(disabled=len(value) >= field.max_items))
        elif field.kind == "table":
            if value:
                labels = [cf.line_label(field, i, line) for i, line in enumerate(value)]
                self.add_item(LineEditSelect([(f"Modifier : {t}", str(i)) for i, t in enumerate(labels)]))
                if len(value) > 1:
                    self.add_item(LineDeleteSelect([(f"Supprimer : {t}", str(i)) for i, t in enumerate(labels)]))
            self.add_item(LineAddButton(disabled=len(value) >= field.max_items))
        if field.kind not in ("channel", "channels", "role", "roles"):
            self.add_item(ResetButton(disabled=not cf.is_modified(cfg, field)))

    @property
    def field(self) -> cf.Field:
        return cf.FIELDS_BY_KEY[self.screen.field]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Ce menu n'est pas le tien : tape `/config`.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await report(interaction, error)

    async def show(self, interaction: discord.Interaction, screen: Screen, note: Optional[str] = None) -> None:
        """Replace the message with another screen."""
        view = ConfigView(self.editor, self.user_id, screen)
        self.stop()
        await interaction.response.edit_message(embed=self.editor.embed_for(screen, note), view=view,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def save(self, interaction: discord.Interaction, value: Any) -> None:
        field = self.field
        if field.key in cf.ADMIN_ONLY and not is_admin(interaction.user):
            raise ConfigError("Seuls les administrateurs du serveur peuvent changer ce réglage.")
        note = await self.editor.save(interaction.user, field, value)
        await self.show(interaction, self.screen, note)

    async def save_whole(self, interaction: discord.Interaction, label: str, before: str, after: str,
                         mutate: Callable[[dict], Any]) -> None:
        note = await self.editor.apply(interaction.user, label, before, after, mutate)
        await self.show(interaction, self.screen, note)


def is_admin(user: discord.abc.User) -> bool:
    return isinstance(user, discord.Member) and user.guild_permissions.administrator


async def report(interaction: discord.Interaction, error: Exception) -> None:
    message = f"❌ {error}" if isinstance(error, ConfigError) else "💥 Erreur inattendue (voir les logs du bot)."
    if not isinstance(error, ConfigError):
        log.error("Config panel error", exc_info=error)
    if interaction.response.is_done():
        await interaction.followup.send(message[:2000], ephemeral=True)
    else:
        await interaction.response.send_message(message[:2000], ephemeral=True)


def open_panel(editor: ConfigEditor, user_id: int) -> tuple[discord.Embed, ConfigView]:
    screen = Screen()
    return editor.embed_for(screen), ConfigView(editor, user_id, screen)


# ---------------------------------------------------------------------------
#  Navigation
# ---------------------------------------------------------------------------

class SectionSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(placeholder="Choisir une section…", row=0, options=[
            discord.SelectOption(label=label[:100], value=key,
                                 description=" · ".join(cf.CATEGORIES[c].split(" ", 1)[1] for c in cats)[:100])
            for key, (label, cats) in cf.SECTIONS.items()])

    async def callback(self, interaction: discord.Interaction):
        await self.view.show(interaction, Screen(section=self.values[0]))


class CategorySelect(discord.ui.Select):
    def __init__(self, section: str, current: Optional[str]):
        label, categories = cf.SECTIONS[section]
        super().__init__(placeholder=f"{label} : choisir une catégorie…", row=0, options=[
            discord.SelectOption(label=cf.CATEGORIES[c][:100], value=c, default=c == current) for c in categories])

    async def callback(self, interaction: discord.Interaction):
        category = self.values[0]
        await self.view.show(interaction, Screen(section=cf.SECTION_OF[category], category=category))


class FieldSelect(discord.ui.Select):
    def __init__(self, fields: list[cf.Field]):
        super().__init__(placeholder="Choisir un réglage…", row=1, options=[
            discord.SelectOption(label=f.label[:100], value=f.key[:100], description=(f.help or None) and f.help[:100])
            for f in fields])

    async def callback(self, interaction: discord.Interaction):
        await self.view.show(interaction, replace(self.view.screen, field=self.values[0]))


class PageButton(discord.ui.Button):
    def __init__(self, step: int, disabled: bool):
        super().__init__(emoji="◀️" if step < 0 else "▶️", style=discord.ButtonStyle.secondary, disabled=disabled, row=2)
        self.step = step

    async def callback(self, interaction: discord.Interaction):
        await self.view.show(interaction, replace(self.view.screen, page=self.view.screen.page + self.step))


class BackButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Retour", emoji="⬅️", style=discord.ButtonStyle.secondary, row=4)

    async def callback(self, interaction: discord.Interaction):
        s = self.view.screen
        if s.field:
            target = replace(s, field=None)
        elif s.category:
            target = Screen(section=s.section or cf.SECTION_OF[s.category])
        else:
            target = Screen()
        await self.view.show(interaction, target)


class ExportButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Exporter config.json", emoji="📄", style=discord.ButtonStyle.secondary, row=4)

    async def callback(self, interaction: discord.Interaction):
        content = dumps(self.view.editor.cfg) + "\n"
        await interaction.response.send_message(
            "📄 Configuration actuelle. Tu peux la modifier puis la renvoyer avec `/config_importer`.",
            file=discord.File(io.BytesIO(content.encode("utf-8")), filename="config.json"), ephemeral=True)


class ReloadButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Relire le fichier", emoji="🔄", style=discord.ButtonStyle.secondary, row=4)

    async def callback(self, interaction: discord.Interaction):
        self.view.editor.bot.reload_config()
        await self.view.show(interaction, Screen(), "✅ config.json relu et appliqué.")


# ---------------------------------------------------------------------------
#  Controls
# ---------------------------------------------------------------------------

class ChannelPicker(discord.ui.ChannelSelect):
    def __init__(self, field: cf.Field):
        multi = field.kind == "channels"
        forum = field.item == "forum"
        super().__init__(channel_types=FORUM_CHANNELS if forum else TEXT_CHANNELS, min_values=1,
                         max_values=25 if multi else 1, row=1,
                         placeholder="Choisir les salons (remplace la liste)…" if multi else
                         "Choisir le forum…" if forum else "Choisir le salon…")

    async def callback(self, interaction: discord.Interaction):
        ids = [c.id for c in self.values]
        await self.view.save(interaction, ids if self.view.field.kind == "channels" else ids[0])


class RolePicker(discord.ui.RoleSelect):
    def __init__(self, field: cf.Field):
        multi = field.kind == "roles"
        super().__init__(min_values=1, max_values=25 if multi else 1, row=1,
                         placeholder="Choisir les rôles (remplace la liste)…" if multi else "Choisir le rôle…")

    async def callback(self, interaction: discord.Interaction):
        ids = [r.id for r in self.values if not r.is_default()]
        if not ids:
            raise ConfigError("@everyone ne peut pas être choisi.")
        await self.view.save(interaction, ids if self.view.field.kind == "roles" else ids[0])


class ClearButton(discord.ui.Button):
    def __init__(self, disabled: bool):
        super().__init__(label="Effacer", emoji="🚫", style=discord.ButtonStyle.danger, disabled=disabled, row=2)

    async def callback(self, interaction: discord.Interaction):
        await self.view.save(interaction, [] if self.view.field.kind in ("channels", "roles") else 0)


class ToggleButton(discord.ui.Button):
    def __init__(self, on: bool):
        super().__init__(label="Désactiver" if on else "Activer", emoji="🔘",
                         style=discord.ButtonStyle.danger if on else discord.ButtonStyle.success, row=2)
        self.on = on

    async def callback(self, interaction: discord.Interaction):
        await self.view.save(interaction, not self.on)


class ChoiceSelect(discord.ui.Select):
    def __init__(self, field: cf.Field, current: Any):
        super().__init__(placeholder="Choisir une valeur…", row=1, options=[
            discord.SelectOption(label=label[:100], value=str(i), default=value == current)
            for i, (label, value) in enumerate(field.choices)])

    async def callback(self, interaction: discord.Interaction):
        await self.view.save(interaction, self.view.field.choices[int(self.values[0])][1])


class ResetButton(discord.ui.Button):
    def __init__(self, disabled: bool):
        super().__init__(label="Par défaut", emoji="↩️", style=discord.ButtonStyle.secondary, disabled=disabled, row=3)

    async def callback(self, interaction: discord.Interaction):
        await self.view.save(interaction, None)


class ChangeButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Modifier", emoji="✏️", style=discord.ButtonStyle.primary, row=2)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ValueModal(self.view))


class ValueModal(discord.ui.Modal):
    def __init__(self, view: ConfigView):
        field = view.field
        super().__init__(title=field.label[:45], timeout=600)
        self.panel = view
        value = cf.current_value(view.editor.cfg, field)
        many = field.kind in ("list", "longtext")
        self.box = discord.ui.TextInput(
            label=("Une valeur par ligne" if field.kind == "list" else "Texte" if field.kind == "longtext" else
                   f"Valeur ({cf.limits(field)})" if cf.limits(field) else "Valeur")[:45],
            default=cf.as_text(field, value)[:4000], required=False, max_length=4000,
            style=discord.TextStyle.paragraph if many else discord.TextStyle.short,
            placeholder=(field.help or None) and field.help[:100])
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        await self.panel.save(interaction, cf.parse(self.panel.field, self.box.value))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await report(interaction, error)


# -- maps (titles per level) ---------------------------------------------------

class MapRemoveSelect(discord.ui.Select):
    def __init__(self, entries: list[tuple[str, str]]):
        super().__init__(placeholder="Retirer une entrée…", row=1, options=[
            discord.SelectOption(label=label[:100], value=key) for label, key in entries[:25]])

    async def callback(self, interaction: discord.Interaction):
        view, key = self.view, self.values[0]
        field = view.field
        old = cf.current_value(view.editor.cfg, field)

        def mutate(data: dict) -> None:
            value = dict(cf.current_value(data, field))
            value.pop(key, None)
            cf.set_field(data, field, value)

        await view.save_whole(interaction, field.label, f"Niveau {key} → {old.get(key)}", "*retiré*", mutate)


class MapAddButton(discord.ui.Button):
    def __init__(self, disabled: bool):
        super().__init__(label="Ajouter / remplacer", emoji="➕", style=discord.ButtonStyle.success,
                         disabled=disabled, row=2)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(MapModal(self.view))


class MapModal(discord.ui.Modal, title="Titre par niveau"):
    level = discord.ui.TextInput(label="Niveau", placeholder="Ex. 15", max_length=4)
    text = discord.ui.TextInput(label="Titre", placeholder="Ex. Vétéran", max_length=60)

    def __init__(self, view: ConfigView):
        super().__init__(timeout=600)
        self.panel = view

    async def on_submit(self, interaction: discord.Interaction):
        if not self.level.value.strip().isdigit() or int(self.level.value) < 1:
            raise ConfigError("Le niveau doit être un nombre entier positif.")
        level, title = str(int(self.level.value)), self.text.value.strip()
        if not title:
            raise ConfigError("Le titre ne peut pas être vide.")
        field = self.panel.field

        def mutate(data: dict) -> None:
            value = dict(cf.current_value(data, field))
            value[level] = title
            cf.set_field(data, field, dict(sorted(value.items(), key=lambda kv: int(kv[0]))))

        await self.panel.save_whole(interaction, field.label, "—", f"Niveau {level} → {title}", mutate)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await report(interaction, error)


# -- tables (shop items, missions, achievements, bosses) --------------------------

class LineEditSelect(discord.ui.Select):
    def __init__(self, entries: list[tuple[str, str]]):
        super().__init__(placeholder="Modifier une ligne…", row=1, options=[
            discord.SelectOption(label=label[:100], value=key) for label, key in entries[:25]])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LineModal(self.view, int(self.values[0])))


class LineDeleteSelect(discord.ui.Select):
    def __init__(self, entries: list[tuple[str, str]]):
        super().__init__(placeholder="Supprimer une ligne…", row=2, options=[
            discord.SelectOption(label=label[:100], value=key) for label, key in entries[:25]])

    async def callback(self, interaction: discord.Interaction):
        view, index = self.view, int(self.values[0])
        field = view.field
        rows = cf.current_value(view.editor.cfg, field)
        label = cf.line_label(field, index, rows[index])

        def mutate(data: dict) -> None:
            value = list(cf.current_value(data, field))
            value.pop(index)
            cf.set_field(data, field, value)

        await view.save_whole(interaction, field.label, label, "*supprimée*", mutate)


class LineAddButton(discord.ui.Button):
    def __init__(self, disabled: bool):
        super().__init__(label="Ajouter une ligne", emoji="➕", style=discord.ButtonStyle.success,
                         disabled=disabled, row=3)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LineModal(self.view, None))


class LineModal(discord.ui.Modal):
    """A table line edited as JSON (a new line starts from a copy of the first one)."""

    def __init__(self, view: ConfigView, index: Optional[int]):
        super().__init__(title=("Nouvelle ligne" if index is None else f"Ligne {index + 1}")[:45], timeout=600)
        self.panel, self.index = view, index
        rows = cf.current_value(view.editor.cfg, view.field)
        if index is None:
            template = copy.deepcopy(rows[0]) if rows else {}
            if isinstance(template, dict) and "id" in template:
                template["id"] = f"{template['id']}_2"
        else:
            template = rows[index]
        self.box = discord.ui.TextInput(label="Ligne (JSON)", style=discord.TextStyle.paragraph,
                                        default=json.dumps(template, ensure_ascii=False, indent=1)[:4000],
                                        max_length=4000)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        line = cf.parse_line(self.box.value)
        field, index = self.panel.field, self.index

        def mutate(data: dict) -> None:
            value = list(cf.current_value(data, field))
            if index is None:
                value.append(line)
            else:
                value[index] = line
            cf.set_field(data, field, value)

        rows = cf.current_value(self.panel.editor.cfg, field)
        before = "—" if index is None else cf.line_label(field, index, rows[index])
        after = cf.line_label(field, len(rows) if index is None else index, line)
        await self.panel.save_whole(interaction, field.label, before, after, mutate)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await report(interaction, error)


# -- alliance guilds ---------------------------------------------------------------

class GuildRolePicker(discord.ui.RoleSelect):
    def __init__(self):
        super().__init__(placeholder="Rôle de la guilde à ajouter ou modifier…", min_values=1, max_values=1, row=1)

    async def callback(self, interaction: discord.Interaction):
        role = self.values[0]
        me = interaction.guild.me if interaction.guild else None
        if role.is_default() or role.managed:
            raise ConfigError("Ce rôle ne peut pas être donné par le bot.")
        if me and role >= me.top_role:
            raise ConfigError(f"{role.mention} est au-dessus du rôle du bot : déplace le rôle du bot plus haut "
                              "dans Paramètres du serveur → Rôles.")
        existing = next((g for g in cf.guild_list(self.view.editor.cfg) if g.get("role") == role.id), None)
        await interaction.response.send_modal(GuildModal(self.view, role, existing))


class GuildModal(discord.ui.Modal, title="Guilde de l'alliance"):
    def __init__(self, view: ConfigView, role: discord.Role, existing: Optional[dict]):
        super().__init__(timeout=600)
        self.panel, self.role = view, role
        self.name = discord.ui.TextInput(label="Nom exact de la guilde en jeu", max_length=50,
                                         default=(existing or {}).get("name") or role.name)
        self.capacity = discord.ui.TextInput(label="Nombre de places", max_length=4,
                                             default=str((existing or {}).get("capacity", 30)))
        self.add_item(self.name)
        self.add_item(self.capacity)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.capacity.value.strip().isdigit():
            raise ConfigError("Le nombre de places doit être un nombre entier.")
        name, capacity, role_id = self.name.value.strip(), int(self.capacity.value), self.role.id
        if not name:
            raise ConfigError("Le nom ne peut pas être vide.")
        await self.panel.save_whole(interaction, "Guildes de l'alliance", "—",
                                   f"{name} → <@&{role_id}> ({capacity} places)",
                                   lambda data: cf.set_guild(data, role_id, name, capacity))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await report(interaction, error)


class RemoveGuildSelect(discord.ui.Select):
    def __init__(self, guilds: list[dict]):
        super().__init__(placeholder="Retirer une guilde…", row=2, options=[
            discord.SelectOption(label=f"Retirer : {g['name']}"[:100], value=str(g["role"])) for g in guilds[:25]])

    async def callback(self, interaction: discord.Interaction):
        role_id = int(self.values[0])
        guild = next((g for g in cf.guild_list(self.view.editor.cfg) if g.get("role") == role_id), {})
        await self.view.save_whole(interaction, "Guildes de l'alliance", f"{guild.get('name', '?')} → <@&{role_id}>",
                                   "*retirée*", lambda data: cf.remove_guild(data, role_id))
