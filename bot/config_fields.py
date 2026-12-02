"""Settings staff can change from Discord with /config (modelled on Blocky's config editor).

Every editable value of config.json has a Field: a readable French label, an explanation,
how it is typed and its limits. Values stored as a list of rewards (one per day, per rank…)
are split into one field per entry. Technical keys and secrets (HIDDEN) are never shown
in Discord; they are edited in config.json or in the environment variables.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import ConfigError, get_path, has_path, set_path, split_path

# Never shown in /config (edit config.json or the environment variables instead).
HIDDEN = (
    "guild_id",
    "gamedata.api_base_url",
    "gamedata.request_delay_seconds",
    "wordle.salt",
    "update.repository",
    "update.branch",
    "update.watchtower_url",
)

# Only Discord administrators can change these (a staff member must not grant staff rights).
ADMIN_ONLY = ("roles.staff",)

SECTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "server": ("Serveur", ("general", "channels", "roles", "gamedata", "update")),
    "economy": ("Économie", ("start", "gacha", "gacha_rates", "duplicates", "shop", "gifts", "daily", "missions")),
    "progress": ("Progression", ("leveling", "titles", "achievements", "heroes", "weapons", "weapon_names")),
    "combat": ("Combat", ("combat", "elements", "colosseum", "dummy")),
    "games": ("Jeux & événements", ("boss", "boss_rewards", "boss_roster", "wordle")),
    "alliance": ("Alliance", ("recruitment", "recruitment_messages")),
}

CATEGORIES = {
    "general": "Général",
    "channels": "Salons",
    "roles": "Rôles",
    "gamedata": "Données des héros",
    "update": "Mises à jour",
    "start": "Départ des joueurs",
    "gacha": "Invocations",
    "gacha_rates": "Taux d'invocation",
    "duplicates": "Doublons",
    "shop": "Boutique",
    "gifts": "Dons",
    "daily": "Daily",
    "missions": "Missions",
    "leveling": "XP & niveaux",
    "titles": "Titres",
    "achievements": "Succès",
    "heroes": "Niveaux & étoiles",
    "weapons": "Armes",
    "weapon_names": "Noms des armes",
    "combat": "Règles de combat",
    "elements": "Éléments",
    "colosseum": "Colisée",
    "dummy": "Dummy",
    "boss": "Boss : horaires & raid",
    "boss_rewards": "Boss : récompenses",
    "boss_roster": "Boss : liste",
    "wordle": "Wordle",
    "recruitment": "Recrutement : salons & rôles",
    "recruitment_messages": "Recrutement : messages",
}

SECTION_OF = {category: section for section, (_, categories) in SECTIONS.items() for category in categories}

DAYS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
WEEKDAY_CHOICES = tuple((day, i) for i, day in enumerate(DAYS))
ELEMENTS = ("basic", "fire", "water", "earth", "light", "dark")
ELEMENT_FR = {"basic": "Basique", "fire": "Feu", "water": "Eau", "earth": "Terre", "light": "Lumière", "dark": "Ténèbres"}
WEAPON_TYPES = ("sword_1h", "sword_2h", "rifle", "bow", "basket", "staff", "gauntlet", "claw")
WEAPON_FR = {"sword_1h": "Épée à une main", "sword_2h": "Épée à deux mains", "rifle": "Fusil", "bow": "Arc",
             "basket": "Panier", "staff": "Bâton", "gauntlet": "Gantelet", "claw": "Griffe"}
ROLE_FR = {"warrior": "Guerrier", "tank": "Tank", "ranged": "Distance", "support": "Soutien"}

# Kinds typed in a text box. The others use pickers, buttons or editors.
TYPED = ("int", "float", "percent", "text", "longtext", "timezone", "color")


@dataclass(frozen=True)
class Field:
    key: str            # dotted path in config.json ("gacha.pity_hero", "daily.rewards.0.gems")
    category: str
    label: str          # 45 characters at most (Discord modal titles)
    kind: str           # channel | channels | role | roles | int | float | percent | text | longtext | timezone | color
                        # | bool | choice | list | map | table
    min: Optional[float] = 0
    max: Optional[float] = None
    help: str = ""
    choices: tuple[tuple[str, Any], ...] = ()   # choice: (label, value)
    item: str = ""      # list: "text" or "element"; table: what a line is; channel: "forum" or "category"
    max_items: int = 25

    @property
    def typed(self) -> bool:
        return self.kind in TYPED


def _f(key: str, category: str, label: str, kind: str = "int", help: str = "", min: Optional[float] = 0,
       max: Optional[float] = None, **extra: Any) -> Field:
    return Field(key, category, label, kind, min, max, help, **extra)


def _reward(key: str, category: str, label: str, help: str = "") -> list[Field]:
    """A {gems, gold} reward split into two fields."""
    return [_f(f"{key}.gems", category, f"{label} : gemmes", help=help),
            _f(f"{key}.gold", category, f"{label} : or", help=help)]


def _rewards_list(key: str, category: str, label: str, count: int, help: str = "") -> list[Field]:
    fields: list[Field] = []
    for i in range(count):
        fields += _reward(f"{key}.{i}", category, label.format(n=i + 1), help)
    return fields


def _channel(key: str, label: str, help: str) -> Field:
    return _f(f"channels.{key}", "channels", label, "channel", help, min=None)


FIELDS: list[Field] = [
    # -- Server ---------------------------------------------------------------
    _f("general.bot_name", "general", "Nom du bot", "text", "Nom affiché dans les messages du bot.", min=None),
    _f("general.timezone", "general", "Fuseau horaire", "timezone",
       "Fuseau de la guilde, utilisé pour le daily, le boss et le wordle (ex. Europe/Paris).", min=None),
    _f("general.embed_color", "general", "Couleur des messages", "color",
       "Couleur des encadrés du bot, en hexadécimal (ex. #F5A9D0).", min=None),

    _channel("announcements", "Annonces des nouveautés", "Le bot y annonce les nouveautés après chaque mise à jour."),
    _channel("admin", "Alertes du staff", "Nouvelle version disponible et problèmes de configuration. Reçoit aussi "
             "les logs tant que le salon « Logs » n'est pas choisi."),
    _channel("logs", "Logs", "Erreurs du bot avec leur cause, rôles donnés ou retirés, tickets de recrutement, "
             "changements de /config et actions du staff. Vide = dans « Alertes du staff »."),
    _channel("level_up", "Montées de niveau", "« X passe niveau Y ». Vide = dans le salon où le membre a parlé."),
    _channel("achievements", "Succès débloqués", "Annonce des succès. Vide = dans le salon de l'action."),
    _channel("boss", "Boss du samedi", "Salon où le boss apparaît et où se joue le raid."),
    _channel("wordle", "Victoires du wordle", "Annonce de ceux qui trouvent le héros du jour. Vide = dans le salon de la commande."),
    _f("channels.allowed", "channels", "Commandes", "channels",
       "Salons où les commandes du bot marchent. Vide = partout. Le staff peut tout utiliser partout.", min=None),
    _f("channels.xp_excluded", "channels", "Salons sans XP", "channels",
       "Les messages écrits dans ces salons ne rapportent pas d'XP.", min=None),

    _f("roles.staff", "roles", "Rôles staff", "roles",
       "Accès à /config, /bot et /admin, en plus des administrateurs. Seuls les administrateurs peuvent changer ce réglage.",
       min=None),
    _f("roles.boss_ping", "roles", "Rôle mentionné pour le boss", "role",
       "Mentionné quand le boss apparaît. Active « Autoriser tout le monde à @mentionner ce rôle » sur ce rôle.",
       min=None),

    _f("gamedata.variant", "gamedata", "Version des stats des héros", "choice",
       "Stats de base ou version Mythe des héros (API gtales.top).", min=None,
       choices=(("Base", "Base"), ("Mythe", "Myth"))),
    _f("gamedata.sync_interval_days", "gamedata", "Resynchro de l'API tous les … jours",
       help="Le bot retélécharge les héros quand son cache est plus vieux que ça.", min=1, max=365),
    _f("gamedata.exclude_heroes", "gamedata", "Héros exclus du jeu", "list",
       "Clés de héros (une par ligne) retirées des invocations et du wordle.", min=None, item="text", max_items=200),
    _f("gamedata.include_only", "gamedata", "Héros autorisés (si rempli)", "list",
       "Si la liste n'est pas vide, seuls ces héros (clés, une par ligne) sont dans le jeu.", min=None, item="text",
       max_items=500),
    *[_f(f"gamedata.default_weapon_by_role.{role}", "gamedata", f"Arme par défaut : {fr}", "choice",
         "Type d'arme utilisé quand l'API n'en donne pas pour un héros de ce rôle.", min=None,
         choices=tuple((WEAPON_FR[w], w) for w in WEAPON_TYPES)) for role, fr in ROLE_FR.items()],

    _f("update.check_interval_hours", "update", "Vérifier les mises à jour toutes les … h",
       help="Le staff est prévenu quand une nouvelle version existe. 0 = jamais.", max=720),

    # -- Economy --------------------------------------------------------------
    _f("economy.start_gems", "start", "Gemmes d'un nouveau joueur", max=10_000_000),
    _f("economy.start_gold", "start", "Or d'un nouveau joueur", max=1_000_000_000),

    _f("gacha.cost_single", "gacha", "Prix d'une invocation (gemmes)", min=1, max=1_000_000),
    _f("gacha.cost_ten", "gacha", "Prix de 10 invocations (gemmes)", min=1, max=10_000_000),
    _f("gacha.pity_hero", "gacha", "Pitié héros : 3★ garanti après", help="Nombre d'invocations sans 3★ avant qu'un 3★ soit garanti. 0 = pas de pitié.", max=10_000),
    _f("gacha.pity_weapon", "gacha", "Pitié armes : 5★ garanti après", help="Nombre d'invocations sans 5★ avant qu'un 5★ soit garanti. 0 = pas de pitié.", max=10_000),
    _f("gacha.ten_pull_min_hero_rarity", "gacha", "x10 héros : rareté minimale garantie", min=1, max=3),
    _f("gacha.ten_pull_min_weapon_rarity", "gacha", "x10 armes : rareté minimale garantie", min=1, max=5),
    _f("gacha.featured_share", "gacha", "Part des 3★ qui sont le héros vedette", "percent",
       "Sur la bannière vedette, part des 3★ (et des 5★ d'arme) qui sont le héros ou l'arme vedette.", max=1),
    _f("gacha.featured_change_hour", "gacha", "Changement de vedette : heure", help="Le héros vedette (et son arme exclusive) change chaque jour à cette heure.", max=23),
    _f("gacha.featured_rotation", "gacha", "Rotation des héros vedettes", "list",
       "Clés de héros 3★, une par ligne : un héros par jour, dans l'ordre. Vide = tous les 3★ à tour de rôle.",
       min=None, item="text", max_items=200),

    *[_f(f"gacha.hero_rates.{r}", "gacha_rates", f"Héros {'★' * r} : taux (%)", "float",
         "En pour cent. La somme des taux héros doit faire 100.", max=100) for r in (3, 2, 1)],
    *[_f(f"gacha.weapon_rates.{r}", "gacha_rates", f"Armes {'★' * r} : taux (%)", "float",
         "En pour cent. La somme des taux armes doit faire 100. Les 5★ sont les armes exclusives.", max=100)
      for r in (5, 4, 3, 2, 1)],

    *[f for r in (1, 2, 3) for f in _reward(f"gacha.duplicate_conversion.hero.{r}", "duplicates",
                                            f"Héros {'★' * r} en trop", "Ce que rapporte un doublon d'un héros déjà 5★.")],
    *[f for r in (1, 2, 3, 4, 5) for f in _reward(f"gacha.duplicate_conversion.weapon.{r}", "duplicates",
                                                  f"Arme {'★' * r} en trop", "Ce que rapporte un doublon d'une arme déjà 5★.")],

    _f("shop.items", "shop", "Articles de la boutique", "table",
       "Chaque ligne : id, name, type (gems, hero_ticket, weapon_ticket, star_up), amount, price {gems/gold}, "
       "limit, limit_period (day, week, none).", min=None, item="shop item", max_items=25),

    _f("gifts.enabled", "gifts", "Dons activés", "bool", min=None),
    _f("gifts.min_level", "gifts", "Niveau minimum pour donner", max=1000),
    _f("gifts.daily_cap.gems", "gifts", "Dons par jour : gemmes max", max=10_000_000),
    _f("gifts.daily_cap.gold", "gifts", "Dons par jour : or max", max=1_000_000_000),

    _f("daily.reset_hour", "daily", "Heure du reset quotidien", help="Le daily, les missions et le wordle changent à cette heure.", max=23),
    *_rewards_list("daily.rewards", "daily", "Jour {n}", 7, "Récompense selon le jour de la série (cycle de 7 jours)."),
    _f("daily.streak_cycle_bonus_pct", "daily", "Bonus par cycle de 7 jours (%)", help="+X % sur les récompenses à chaque semaine complète de série.", max=1000),
    _f("daily.streak_cycle_bonus_max_pct", "daily", "Bonus de série maximum (%)", max=10_000),

    _f("missions.daily_count", "missions", "Missions quotidiennes par jour", min=0, max=8),
    _f("missions.weekly_count", "missions", "Missions hebdomadaires par semaine", min=0, max=6),
    _f("missions.daily_pool", "missions", "Missions quotidiennes possibles", "table",
       "Chaque ligne : id, type, target, name, reward {gems/gold}. Types : messages, reactions, daily_claim, summon, "
       "hero_level_up, wordle_play, wordle_win, duel, duel_win, dummy, boss_participation, shop_purchase, gift.",
       min=None, item="mission"),
    _f("missions.weekly_pool", "missions", "Missions hebdomadaires possibles", "table",
       "Même format que les missions quotidiennes.", min=None, item="mission"),

    # -- Progress ---------------------------------------------------------------
    _f("leveling.message_xp_min", "leveling", "XP par message : minimum", max=10_000),
    _f("leveling.message_xp_max", "leveling", "XP par message : maximum", max=10_000),
    _f("leveling.message_cooldown_seconds", "leveling", "Délai entre deux messages qui comptent (s)", max=3600),
    _f("leveling.message_gold", "leveling", "Or par message qui rapporte de l'XP", max=100_000),
    _f("leveling.reaction_xp", "leveling", "XP par réaction", max=10_000),
    _f("leveling.reaction_cooldown_seconds", "leveling", "Délai entre deux réactions qui comptent (s)", max=3600),
    _f("leveling.reaction_daily_cap", "leveling", "XP max par jour via les réactions", max=100_000),
    _f("leveling.xp_curve.a", "leveling", "Courbe d'XP : a (× niveau²)", "float",
       "XP pour passer du niveau L à L+1 = a×L² + b×L + c.", max=10_000),
    _f("leveling.xp_curve.b", "leveling", "Courbe d'XP : b (× niveau)", "float", "XP = a×L² + b×L + c.", max=100_000),
    _f("leveling.xp_curve.c", "leveling", "Courbe d'XP : c (fixe)", "float", "XP = a×L² + b×L + c.", max=1_000_000),
    *_reward("leveling.reward_per_level", "leveling", "Chaque niveau"),
    _f("leveling.milestone_every", "leveling", "Bonus de palier tous les … niveaux", help="0 = pas de bonus de palier.", max=1000),
    *_reward("leveling.milestone_reward", "leveling", "Bonus de palier"),
    _f("leveling.minigame_xp.wordle_win", "leveling", "XP : victoire au wordle", max=100_000),
    _f("leveling.minigame_xp.duel", "leveling", "XP : duel au colisée", max=100_000),
    _f("leveling.minigame_xp.boss_participation", "leveling", "XP : participation au boss", max=100_000),
    _f("leveling.minigame_xp.dummy", "leveling", "XP : test sur le dummy", max=100_000),

    _f("leveling.titles_by_level", "titles", "Titres par niveau", "map",
       "Titre débloqué en atteignant un niveau, affichable sur /profil.", min=None, item="title"),

    _f("achievements", "achievements", "Liste des succès", "table",
       "Chaque ligne : id, name, description, stat, target, reward {gems/gold}, title (facultatif). Stats : summons, "
       "heroes_owned, three_star_pulled, max_hero_stars, max_hero_level, wordle_wins, duel_wins, boss_participations, "
       "boss_kills, best_dummy, level, best_streak, gifts_sent.", min=None, item="achievement", max_items=100),

    _f("progression.star_max", "heroes", "Étoiles maximum", min=1, max=5),
    *[_f(f"progression.max_level_by_stars.{s}", "heroes", f"Niveau max à {s}★", min=1, max=1000) for s in range(1, 6)],
    *[_f(f"progression.hero_copies_per_star.{s}", "heroes", f"Copies pour passer {s}★",
         help=f"Copies du héros (obtenues en invoquant) pour passer de {s - 1}★ à {s}★.", min=1, max=100)
      for s in range(2, 6)],
    _f("progression.level_reference", "heroes", "Niveau des stats de l'API", help="Les stats de l'API correspondent à ce niveau (et 5★).", min=1, max=1000),
    _f("progression.level_factor_min", "heroes", "Stats au niveau 1", "percent", "Part des stats de l'API qu'a un héros niveau 1.", max=1),
    *[_f(f"progression.star_factor.{s}", "heroes", f"Stats à {s}★", "percent", "Part des stats de l'API selon les étoiles.", max=1)
      for s in range(1, 6)],
    _f("progression.hero_level_cost.base", "heroes", "Coût niveau héros : base (or)", "float", "Or pour passer de L à L+1 = base + mult × L^exposant.", max=1_000_000),
    _f("progression.hero_level_cost.mult", "heroes", "Coût niveau héros : multiplicateur", "float", max=1_000_000),
    _f("progression.hero_level_cost.exponent", "heroes", "Coût niveau héros : exposant", "float", min=0.1, max=5),
    _f("progression.weapon_level_cost.base", "weapons", "Coût niveau arme : base (or)", "float", "Or pour passer de L à L+1 = base + mult × L^exposant.", max=1_000_000),
    _f("progression.weapon_level_cost.mult", "weapons", "Coût niveau arme : multiplicateur", "float", max=1_000_000),
    _f("progression.weapon_level_cost.exponent", "weapons", "Coût niveau arme : exposant", "float", min=0.1, max=5),
    *[_f(f"weapons.generic_atk.{r}", "weapons", f"ATK des armes génériques {'★' * r}", help="ATK au niveau max, 5★.", min=1, max=100_000)
      for r in range(1, 5)],
    _f("weapons.exclusive_bonus.atk_pct", "weapons", "Arme exclusive : bonus ATK (%)", max=1000),
    _f("weapons.exclusive_bonus.crit_chance", "weapons", "Arme exclusive : chance de critique (+pts)", "float", max=100),
    *[_f(f"weapons.type_names.{w}", "weapon_names", f"Nom du type : {WEAPON_FR[w]}", "text", min=None) for w in WEAPON_TYPES],
    *[_f(f"weapons.generic_names.{w}", "weapon_names", f"Armes génériques : {WEAPON_FR[w]}", "list",
         "Noms des armes de ce type, de 1★ à 4★ (une par ligne, 4 lignes).", min=None, item="text", max_items=4)
      for w in WEAPON_TYPES],

    # -- Combat -----------------------------------------------------------------
    _f("combat.team_size", "combat", "Héros par équipe", help="Le 1er héros de l'équipe est le leader.", min=1, max=4),
    _f("combat.def_constant", "combat", "Constante de défense", help="Réduction des dégâts = DEF / (DEF + constante).", min=1, max=1_000_000),
    _f("combat.base_crit_chance", "combat", "Chance de critique de base (%)", "float", max=100),
    _f("combat.base_crit_multiplier", "combat", "Multiplicateur des critiques", "float", min=1, max=10),
    _f("combat.damage_variance", "combat", "Variation aléatoire des dégâts", "percent", "±X % de dégâts au hasard.", max=1),
    _f("combat.normal_attack_multiplier", "combat", "Attaque normale : multiplicateur", "float", min=0.1, max=10),
    _f("combat.default_skill_multiplier", "combat", "Compétence (si l'API n'en dit rien)", "float", min=0.1, max=50),
    _f("combat.seconds_per_turn", "combat", "Durée d'un tour (secondes de jeu)", "float",
       "Chaque tour fait avancer les recharges de N secondes : un héros à 6 s de recharge relance deux fois plus "
       "souvent qu'un héros à 12 s, comme en jeu. Seul le leader de chaque équipe lance sa compétence d'arme.",
       min=0.5, max=60),
    _f("combat.initial_skill_cooldown", "combat", "Recharge au début du combat", "choice",
       "Aléatoire : évite que tout le monde lance sa compétence au 1er tour.", min=None,
       choices=(("Aléatoire", "random"), ("Prête tout de suite", 0), ("1 tour", 1), ("2 tours", 2), ("3 tours", 3))),
    _f("combat.default_chain_multiplier", "combat", "Chaîne (si l'API n'en dit rien)", "float", min=0.1, max=50),
    _f("combat.chain_combo_bonus", "combat", "Bonus par maillon de chaîne", "percent", max=5),
    _f("combat.cc_skip_chance", "combat", "À terre / Projeté : perd son tour", "percent", max=1),
    _f("combat.tank_taunt_chance", "combat", "Les tanks attirent les coups", "percent", max=1),
    _f("combat.support_heal_threshold", "combat", "Soutiens : soignent sous … PV", "percent", max=1),
    _f("combat.heal_multiplier", "combat", "Soin = stat Soin ×", "float", max=100),
    _f("combat.leader_party_buff_multiplier", "combat", "Buff d'équipe du leader ×", "float", min=1, max=10),
    _f("combat.focus_attack_multiplier", "combat", "Boss : action Attaque ×", "float", min=1, max=10),
    _f("combat.guard_reduction", "combat", "Boss : action Garde, dégâts réduits", "percent", max=1),
    _f("combat.hp_multiplier.duel", "combat", "PV en duel ×", "float", min=0.05, max=10),
    _f("combat.hp_multiplier.boss", "combat", "PV des héros contre le boss ×", "float", min=0.05, max=10),
    _f("combat.hp_multiplier.dummy", "combat", "PV sur le dummy ×", "float", min=0.05, max=10),
    _f("combat.max_rounds_duel", "combat", "Tours maximum d'un duel", min=1, max=200),

    _f("combat.element_advantage", "elements", "Avantage élémentaire ×", "float", min=1, max=10),
    _f("combat.element_disadvantage", "elements", "Désavantage élémentaire ×", "float", min=0.05, max=1),
    *[_f(f"combat.element_chart.{e}", "elements", f"{ELEMENT_FR[e]} est fort contre", "list",
         "Éléments contre lesquels celui-ci a l'avantage, un par ligne (basic, fire, water, earth, light, dark).",
         min=None, item="element", max_items=6) for e in ELEMENTS],

    _f("colosseum.min_bet", "colosseum", "Mise minimum (gemmes)", max=10_000_000),
    _f("colosseum.max_bet", "colosseum", "Mise maximum (gemmes)", max=10_000_000),
    _f("colosseum.accept_timeout", "colosseum", "Temps pour accepter un défi (s)", min=10, max=900),
    _f("colosseum.max_duels_per_day", "colosseum", "Duels par jour et par joueur", min=1, max=1000),

    _f("dummy.turns", "dummy", "Tours d'un test", min=1, max=100),
    _f("dummy.defense", "dummy", "DEF du mannequin", max=1_000_000),
    _f("dummy.leaderboard_size", "dummy", "Taille du classement", min=1, max=50),

    # -- Games & events -----------------------------------------------------------
    _f("boss.enabled", "boss", "Boss automatique activé", "bool", min=None),
    _f("boss.weekday", "boss", "Jour d'apparition", "choice", min=None, choices=WEEKDAY_CHOICES),
    _f("boss.hour", "boss", "Heure d'apparition", max=23),
    _f("boss.minute", "boss", "Minute d'apparition", max=59),
    _f("boss.join_seconds", "boss", "Inscription avant le 1er tour (s)", min=0, max=3600),
    _f("boss.turn_seconds", "boss", "Durée d'un tour (s)", min=10, max=900),
    _f("boss.max_turns", "boss", "Tours maximum du raid", min=1, max=100),
    _f("boss.afk_action", "boss", "Action d'un joueur qui ne choisit rien", "choice", min=None,
       choices=(("Automatique", "auto"), ("Attaque", "attack"), ("Compétence", "skill"), ("Garde", "guard"))),
    _f("boss.use_thread", "boss", "Jouer le raid dans un fil", "bool", min=None),
    _f("boss.hp_mode", "boss", "Calcul des PV du boss", "choice",
       "Adaptatif : chaque participant ajoute des PV selon sa puissance. Fixe : PV par participant.", min=None,
       choices=(("Adaptatif", "adaptive"), ("Fixe", "fixed"))),
    _f("boss.difficulty", "boss", "Difficulté (mode adaptatif)", "float",
       "PV ajoutés = dégâts estimés du participant × difficulté. 1 = il faut jouer parfaitement.", min=0.1, max=5),
    _f("boss.hp_per_participant", "boss", "PV par participant (mode fixe)", min=1, max=1_000_000_000),
    _f("boss.solo_end_weekday", "boss", "Fin du rattrapage : jour", "choice", min=None, choices=WEEKDAY_CHOICES),
    _f("boss.solo_end_hour", "boss", "Fin du rattrapage : heure", max=23),
    _f("boss.solo_end_minute", "boss", "Fin du rattrapage : minute", max=59),
    _f("boss.solo_turns", "boss", "Tours d'un combat solo", min=1, max=100),

    *_reward("boss.rewards.participation", "boss_rewards", "Participation"),
    *_rewards_list("boss.rewards.rank_bonus", "boss_rewards", "Bonus {n}e aux dégâts", 3),
    *_reward("boss.rewards.kill_bonus", "boss_rewards", "Boss vaincu (pour tous)"),

    _f("boss.roster", "boss_roster", "Liste des boss", "table",
       "Un boss par semaine, dans l'ordre. Chaque ligne : id, name, element, defense, description, image, attacks "
       "[{name, type single/aoe, hp_pct, weight, state downed/airborne/injured}].", min=None, item="boss", max_items=25),

    _f("wordle.max_attempts", "wordle", "Essais par jour", min=1, max=20),
    _f("wordle.hint_after", "wordle", "Indice après … essais ratés", min=0, max=20),
    *_rewards_list("wordle.rewards", "wordle", "Trouvé en {n} essai(s)", 8),

    # -- Alliance -------------------------------------------------------------------
    _f("recruitment.enabled", "recruitment", "Recrutement activé", "bool",
       "Non = le bouton « Demander à rejoindre » ne répond plus.", min=None),
    _f("recruitment.channels.request", "recruitment", "Demandes", "channel",
       "Le bouton « Demander à rejoindre », qui ouvre le formulaire, y est posté (`/recrutement installer`).",
       min=None),
    _f("recruitment.channels.tickets", "recruitment", "Salon des tickets", "channel",
       "Chaque demande y ouvre un fil privé pour le staff. Le bot doit pouvoir y créer des fils privés.", min=None),
    _f("recruitment.channels.forum", "recruitment", "Guildes", "channel",
       "Le forum des guildes : un post par guilde. Titre = nom exact de la guilde en jeu, texte = présentation, "
       "tags = style ; chaque guilde a 30 places. Le bot crée le rôle de la guilde "
       "(ou reprend le rôle du même nom) et le donne à l'auteur du post. Les posts épinglés ne sont pas des guildes. "
       "Réserve la création de posts au staff et aux chefs. Il faut activer *Message Content Intent* dans le "
       "Developer Portal pour que le bot lise le texte.", min=None, item="forum"),
    _f("recruitment.channels.guilds_category", "recruitment", "Catégorie des salons de guilde", "channel",
       "Le bot y crée un salon texte par guilde (ou reprend celui du même nom), visible par la guilde, les admins du "
       "recrutement et le staff ; les chefs et officiers y gèrent les messages. Vide = pas de salon de guilde.",
       min=None, item="category"),
    _f("recruitment.roles.pending", "recruitment", "Rôle « En attente »", "role",
       "Donné quand le joueur envoie le formulaire, retiré à la validation ou au refus.", min=None),
    _f("recruitment.roles.recruit", "recruitment", "Rôle « Recrue »", "role",
       "Retiré quand le joueur est validé dans une guilde.", min=None),
    _f("recruitment.roles.member", "recruitment", "Rôle « Membre »", "role",
       "Donné quand le joueur est validé dans une guilde.", min=None),
    _f("recruitment.roles.admins", "recruitment", "Admins du recrutement", "roles",
       "Mentionnés dans chaque ticket ; peuvent orienter, mettre en liste d'attente, refuser et valider.", min=None),
    _f("recruitment.roles.leaders", "recruitment", "Rôles de chef de guilde", "roles",
       "Un chef est ajouté au ticket quand le joueur est orienté vers SA guilde (il doit avoir le rôle de la "
       "guilde) et peut alors le valider.", min=None),
    _f("recruitment.roles.officers", "recruitment", "Rôles d'officier", "roles",
       "Comme les chefs : ajoutés au ticket quand le joueur est orienté vers leur guilde, ils peuvent le valider.",
       min=None),
    _f("recruitment.waitlist_reminder_days", "recruitment", "Relance de la liste d'attente (jours)",
       help="Tous les X jours, le bot rappelle aux admins, dans le ticket, qu'un joueur attend toujours. 0 = jamais.",
       max=90),

    _f("recruitment.messages.request_panel", "recruitment_messages", "Texte du message de demande", "longtext",
       "Affiché au-dessus du bouton « Demander à rejoindre ».", min=None),
    _f("recruitment.messages.oriented", "recruitment_messages", "MP : orientation", "longtext",
       "Envoyé quand un admin oriente le joueur. {guild} = nom exact de la guilde.", min=None),
    _f("recruitment.messages.waitlist", "recruitment_messages", "MP : liste d'attente", "longtext", min=None),
    _f("recruitment.messages.refused", "recruitment_messages", "MP : refus", "longtext", min=None),
    _f("recruitment.messages.accepted", "recruitment_messages", "MP : bienvenue dans la guilde", "longtext",
       "Envoyé à la validation. {guild} = nom de la guilde.", min=None),
    _f("recruitment.messages.transfer_accepted", "recruitment_messages", "MP : transfert validé", "longtext",
       "Envoyé quand un transfert est validé. {guild} = nom de la guilde d'arrivée.", min=None),
    _f("recruitment.messages.transfer_refused", "recruitment_messages", "MP : transfert refusé", "longtext", min=None),

]

FIELDS_BY_KEY = {f.key: f for f in FIELDS}


def fields_in(category: str) -> list[Field]:
    return [f for f in FIELDS if f.category == category]


# ---------------------------------------------------------------------------
#  Values
# ---------------------------------------------------------------------------

def current_value(cfg: dict, field: Field) -> Any:
    return get_path(cfg, field.key) if has_path(cfg, field.key) else default_value(field)


def default_value(field: Field) -> Any:
    from .config import load_defaults

    defaults = load_defaults()
    return get_path(defaults, field.key) if has_path(defaults, field.key) else None


def is_modified(cfg: dict, field: Field) -> bool:
    if field.kind in ("channel", "channels", "role", "roles"):
        return False
    return current_value(cfg, field) != default_value(field)


def percent(value: float) -> str:
    return f"{value * 100:g} %"


def display(field: Field, value: Any) -> str:
    """A value for the embeds (channels and roles as mentions)."""
    if field.kind == "channel":
        return f"<#{value}>" if value else "*non défini*"
    if field.kind == "channels":
        return " ".join(f"<#{c}>" for c in value) or "*aucun*"
    if field.kind == "role":
        return f"<@&{value}>" if value else "*aucun*"
    if field.kind == "roles":
        return " ".join(f"<@&{r}>" for r in value) or "*aucun*"
    if field.kind == "bool":
        return "✅ Oui" if value else "❌ Non"
    if field.kind == "percent":
        return percent(float(value))
    if field.kind == "choice":
        for label, choice in field.choices:
            if choice == value:
                return label
        return f"`{value}`"
    if field.kind == "list":
        return ", ".join(str(v) for v in value) or "*vide*"
    if field.kind == "map":
        return f"{len(value)} entrée(s)"
    if field.kind == "table":
        return f"{len(value)} ligne(s)"
    if field.kind == "longtext":
        return (value[:300] + "…" if len(value) > 300 else value) if value else "*vide*"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:,}".replace(",", " ")
    return f"`{value}`" if value not in ("", None) else "*vide*"


def limits(field: Field) -> str:
    if field.kind == "percent" and field.max is not None:
        return f"{percent(field.min or 0)} à {percent(field.max)}"
    if field.kind in ("int", "float") and field.min is not None:
        top = f"{field.max:,g}".replace(",", " ") if field.max is not None else "∞"
        return f"{field.min:,g} à {top}".replace(",", " ") + (" (nombre entier)" if field.kind == "int" else "")
    if field.kind == "list" and field.item == "element":
        return ", ".join(ELEMENTS)
    return ""


def as_text(field: Field, value: Any) -> str:
    """The value pre-filled in a text box."""
    if field.kind == "percent":
        return f"{float(value) * 100:g}"
    if field.kind == "list":
        return "\n".join(str(v) for v in value)
    return "" if value is None else str(value)


def _number(text: str, whole: bool) -> float:
    cleaned = text.strip().replace(" ", "").replace(" ", "").replace(",", ".").rstrip("%")
    try:
        number = float(cleaned)
    except ValueError:
        raise ConfigError("Ce n'est pas un nombre.") from None
    if whole and not number.is_integer():
        raise ConfigError("Il faut un nombre entier.")
    return number


def parse(field: Field, text: str) -> Any:
    """Turn what was typed into a value, checking the limits."""
    text = (text or "").strip()
    if field.kind in ("int", "float", "percent"):
        number = _number(text, field.kind == "int")
        if field.kind == "percent":
            number /= 100
        low, high = field.min, field.max
        if low is not None and number < low or high is not None and number > high:
            raise ConfigError(f"Valeur autorisée : {limits(field)}.")
        return int(number) if field.kind == "int" else number
    if field.kind == "timezone":
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError("Fuseau horaire inconnu (ex. Europe/Paris).") from None
        return text
    if field.kind == "color":
        if not re.fullmatch(r"#?[0-9a-fA-F]{6}", text):
            raise ConfigError("Couleur attendue au format #RRGGBB (ex. #F5A9D0).")
        return "#" + text.lstrip("#").upper()
    if field.kind == "text":
        if not text:
            raise ConfigError("Le texte ne peut pas être vide.")
        return text[:200]
    if field.kind == "longtext":
        if not text:
            raise ConfigError("Le texte ne peut pas être vide.")
        if len(text) > 1500:
            raise ConfigError("1 500 caractères maximum.")
        return text
    if field.kind == "list":
        items = [line.strip() for line in text.splitlines() if line.strip()]
        if len(items) > field.max_items:
            raise ConfigError(f"{field.max_items} lignes maximum.")
        if field.item == "element":
            wrong = [i for i in items if i not in ELEMENTS]
            if wrong:
                raise ConfigError(f"Éléments inconnus : {', '.join(wrong)}. Possibles : {', '.join(ELEMENTS)}.")
        if field.key.startswith("weapons.generic_names.") and len(items) != 4:
            raise ConfigError("Il faut exactement 4 noms (de 1★ à 4★).")
        return items
    raise ConfigError("Ce réglage ne se tape pas au clavier.")


def parse_line(text: str) -> dict:
    """A table line typed as JSON."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON invalide (ligne {exc.lineno}, colonne {exc.colno}) : {exc.msg}") from None
    if not isinstance(value, dict):
        raise ConfigError("Une ligne doit être un objet JSON { … }.")
    return value


def line_label(field: Field, index: int, line: Any) -> str:
    if isinstance(line, dict):
        name = line.get("name") or line.get("id")
        if name:
            return f"{index + 1}. {name}"
    return f"{index + 1}."


def set_field(cfg: dict, field: Field, value: Any) -> dict:
    """Set a field; None puts the default value back."""
    if field.key in HIDDEN:
        raise ConfigError("Ce réglage ne peut pas être modifié depuis Discord.")
    if value is None:
        value = default_value(field)
    set_path(cfg, field.key, value)
    return cfg


def covered_paths() -> set[str]:
    """Every config.json path handled by the editor (fields and hidden keys)."""
    return {f.key for f in FIELDS} | set(HIDDEN)


def is_covered(path: str) -> bool:
    parts = split_path(path)
    covered = covered_paths()
    return any(".".join(parts[:i]) in covered for i in range(1, len(parts) + 1))
