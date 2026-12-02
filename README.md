# LittlePrincess

A Discord bot for a **Guardian Tales** guild: summons, hero and weapon collection, activity-based progression,
a hero wordle, colosseum duels, a Saturday raid boss, a training dummy, a shop and achievements.

The bot talks to players in **French**; the code and this documentation are in English.

> Hero data: **[Guardian Tales TOP](https://gtales.top)** (thanks to them!).
> Fan project, not affiliated with Kakao Games / Kong Studios.

---

## Contents

1. [Features](#features)
2. [Create the bot on the Discord Developer Portal](#1-create-the-bot-on-the-discord-developer-portal)
3. [Get a gtales.top API token](#2-get-a-gtalestop-api-token)
4. [Publish the Docker image](#3-publish-the-docker-image-github)
5. [Install the bot on a NAS](#4-install-the-bot-on-a-nas)
6. [Configure the game](#5-configure-the-game-configuration-panel)
7. [Update the bot](#6-update-the-bot-bot-update)
8. [Commands](#commands)
9. [Game rules](#game-rules)
10. [Backups, troubleshooting, development](#backups)

---

## Features

| | |
|---|---|
| **Gacha** | Standard banner, featured hero of the day, weapon banner featuring that hero's exclusive weapon. Official GT rates; a 3★ (or 5★ weapon) is guaranteed after 80 summons. |
| **Collection** | Hero copies evolve the hero automatically: 1 copy for 1→2★, 2 for 2→3★, 3 for 3→4★, 5 for 4→5★ (`/config` → Niveaux & étoiles). A weapon copy gives +1★. Beyond 5★, copies are converted into a few gems and gold. Stars keep the colour of the hero's base rarity (red 1★, blue 2★, gold 3★, pink collab). Levels are bought with gold, the level cap depends on stars. Generic weapons per type + 5★ exclusive weapons. |
| **Team** | 4 heroes; the first one is the leader (their party buff is boosted). |
| **Daily** | `/daily` with a 7-day streak, 3 daily and 3 weekly missions. |
| **Progression** | XP per message (anti-spam), per reaction and from mini-games. Gems and gold on level-up, automatic roles, titles, announcements. |
| **Wordle** | Loldle style: one hero of the day for everyone, a square per attribute, a summary of what you learned, private answers. |
| **Colosseum** | Live duel against a member, automatically simulated fight, gem bets. |
| **Boss** | Every Saturday at 18:00: live turn-based raid (buttons), then a solo catch-up until Sunday night. HP adapts to the guild's strength. |
| **Dummy** | Test the damage of your team or of one hero, per-skill breakdown, leaderboard. |
| **Configuration** | Every game value lives in one `config.json`, edited from a guided `/config` panel (sections, categories, settings with limits and defaults). |
| **Alliance** | Recruitment: welcome button, request form, private tickets, orientation to a guild, validation with automatic roles. |
| **Misc** | Shop, capped gifts, achievements, titles, dedicated channels, `/bot update` with a changelog announcement. |

---

## 1. Create the bot on the Discord Developer Portal

1. Go to <https://discord.com/developers/applications> → **New Application** → name it (e.g. *LittlePrincess*).
2. **Installation** tab: set **Install Link** to **None** (otherwise step 3 refuses to untick *Public Bot*).
3. **Bot** tab:
   - **Reset Token** → copy the token: it is the bot's password and goes into `DISCORD_TOKEN`. Never share it.
   - Untick **Public Bot** (nobody else can add it).
   - **Privileged Gateway Intents**: enable **Server Members Intent** and **Message Content Intent**, then **Save Changes**. Leave *Presence* disabled. *Message Content* lets the bot read the guild forum posts (recruitment); without it the bot still starts, but shows the guilds without their description.
4. Invite the bot with this link (replace `APPLICATION_ID` with the ID shown in **General Information**):

   ```
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&permissions=395405544448&integration_type=0&scope=bot+applications.commands
   ```

   It grants: View Channels, Send Messages, Embed Links, Attach Files, Read Message History, Create Public Threads,
   Send Messages in Threads, Create Private Threads, Manage Threads and Manage Roles (alliance recruitment).
   The bot's role must be **above** the roles it gives (Pending, Recruit, Member, guild roles):
   **Server Settings → Roles**, drag it up.
5. For the boss ping, enable *Allow anyone to @mention this role* on the chosen role (or use
   `permissions=395405675520` to also grant *Mention Everyone*).
6. Copy the **server ID** (Discord settings → Advanced → **Developer Mode**, then right-click the server →
   *Copy Server ID*) into `GUILD_ID`. With it, commands show up instantly.

## 2. Get a gtales.top API token

The [Guardian Tales TOP API](https://gtales.top/api) requires a (free) token for Discord bots: join their Discord
(link on the API page) and open a ticket. Then set `GTALES_API_TOKEN`.

- **Without a token**, the bot runs with about twenty seed heroes with **approximate** stats.
- **Once the token is set** (and the bot restarted), it downloads every hero, caches them
  (`data/heroes_cache.json`, refreshed weekly) and **automatically converts** seed heroes players already own
  into the real ones (matched by name). `/bot sync` forces a resync.
- The site asks to credit the source: it is shown on hero cards, `/aide` and `/bot version`.
- The element, role and rarity icons (`bot/assets/emojis`) also come from gtales.top. On startup the bot
  uploads them as **application emojis** (Developer Portal → your app → Emojis): no server emoji slot is used.
  If the upload fails, the bot falls back to standard emojis.

## 3. Publish the Docker image (GitHub)

**GitHub Actions** (`.github/workflows/docker.yml`) runs the tests on every push and builds the image on every
push to `main`, for amd64 and arm64, published as `ghcr.io/shiro645/littleprincess:latest`.

1. Merge the pull request into `main`: the workflow tests and builds the image (≈ 2–5 min, **Actions** tab).
2. **Once**: make the package public so the NAS can pull it without credentials.
   GitHub → your profile → **Packages** → `littleprincess` → **Package settings** → *Change visibility* → **Public**.

## 4. Install the bot on a NAS

The stack has two containers: **littleprincess** (the bot) and **littleprincess-watchtower** (pulls new images
when `/bot update` is used). The bot stores its files next to the compose file: `config/` (config.json) and
`data/` (SQLite database + hero cache).

### Environment variables

| Variable | Value |
|---|---|
| `DISCORD_TOKEN` | Bot token (step 1.3) |
| `GUILD_ID` | Server ID (step 1.6). Optional if `guild_id` is set in `config.json` |
| `GTALES_API_TOKEN` | gtales.top token (optional at first) |
| `WATCHTOWER_TOKEN` | Any long random string. It must be identical to `WATCHTOWER_HTTP_API_TOKEN` of the Watchtower container |

### Option A — NAS web interface (UGREEN UGOS Pro, Synology, QNAP…)

1. Install the **Docker** app (UGOS Pro: App Center; Synology: Container Manager).
2. Create a folder for the bot, e.g. `docker/littleprincess`.
3. **Docker → Project → Create**: name `littleprincess`, storage path = that folder, and paste `docker-compose.yml`.
   Web editors make dot-files awkward, so instead of `env_file: .env` you can put the variables directly under
   `environment:` of the `bot` service (and the same token under `WATCHTOWER_HTTP_API_TOKEN`).
4. Deploy, then open **Container → littleprincess → Logs**: you should see `Logged in as …`.

### Option B — Command line (SSH)

```bash
mkdir -p /volume1/docker/littleprincess && cd /volume1/docker/littleprincess
curl -O https://raw.githubusercontent.com/Shiro645/LittlePrincess/main/docker-compose.yml
curl -o .env https://raw.githubusercontent.com/Shiro645/LittlePrincess/main/.env.example
nano .env                      # fill in the values
docker compose up -d           # pull and start
docker compose logs -f bot     # follow the logs (Ctrl+C to quit)
```

| Action | Command |
|---|---|
| Stop | `docker compose down` |
| Apply a `.env` change | `docker compose up -d` |
| Apply a manual `config.json` edit | **Relire le fichier** on the `/config` home screen (or `/bot recharger`) |
| Update manually | `docker compose pull && docker compose up -d` |

### Building the image yourself

Clone the repository, replace `image: …` with `build: .` in `docker-compose.yml` and run
`docker compose up -d --build`. `/bot update` does not work in that mode: update with `git pull` + the same command.

## 5. Configure the game (`/config`)

Every game value lives in **one file**, `config/config.json`: rates, costs, pity, XP, rewards, missions, boss,
shop, achievements, channels, roles… It is created on first start and edited **from Discord** with `/config`
(staff only), a guided panel modelled on the Blocky bot's:

1. `/config` opens an **ephemeral** message (only the caller sees it): **section → category → setting**.
   Categories show how many settings they hold and how many were changed; a changed setting is marked « modifié ».
2. A setting's card shows what it does, **Maintenant / Par défaut / Autorisé** (min–max), and the control that fits:
   - toggle for yes/no settings, a menu for choices (days, modes, weapon types…);
   - Discord channel and role pickers (no IDs to copy);
   - a form for numbers, texts and lists, checked against the limits;
   - editors for tables (shop items, missions, achievements, bosses: edit / delete / add a line as JSON) and
     for titles per level;
   - **Par défaut** puts the default value back.
3. The home screen can **reload** `config.json` after a manual edit. `/config_importer`
   uploads a whole file.

Every change is **validated** (limits, rates summing to 100 %, valid timezone, complete bosses, unique ids…), then
**applied immediately** without a restart. The previous file is copied to `data/backups/` (the 20 newest are kept)
and the change is logged in the logs channel (`channels.logs`, see below) with before / after / who. If the file is broken
by hand, the bot starts with default values and warns the staff. New options added by an update are merged in
automatically; an old `config.yaml` (v1.0.0) is converted once.

The settings catalog (French labels, explanations, kinds and limits) is `bot/config_fields.py`; a test checks that
every value of `config.json` has a field or is hidden on purpose.

**Logs channel** (`/config` → Salons → « Logs », `channels.logs`): the bot posts there every error with its
cause in French and the end of the traceback, its own warnings, the roles it gives or removes, recruitment requests
and decisions, `/config` changes and staff commands (mentions are shown without pinging anyone). Without it, all of
this goes to the staff channel (`channels.admin`). The console keeps everything. When a command fails, a staff
member sees the cause right away in the reply; players only see that the staff was warned.

**Not editable from Discord**:

| Setting | Where |
|---|---|
| `DISCORD_TOKEN`, `GTALES_API_TOKEN`, `WATCHTOWER_TOKEN` | environment variables |
| `guild_id` | `config.json` (the `GUILD_ID` environment variable wins if set) |
| API address, update repository/branch, Watchtower address, wordle salt | `config.json` |
| Staff roles (`roles.staff`) | in `/config`, but only Discord administrators can change them |

## 6. Update the bot (`/bot update`)

1. Changes are merged into `main`; GitHub builds the new image.
2. The bot checks for a new version daily and **warns the staff** in `channels.admin`.
3. A staff member runs **`/bot update`**: Watchtower pulls the new image and restarts the bot.
4. On restart, the bot **announces the changes** (the matching `CHANGELOG.md` section) in `channels.announcements`.

To release a version: bump `__version__` in `bot/__init__.py` and add a section at the top of `CHANGELOG.md`.
Changelog entries are written in French because they are posted to players.

> Watchtower needs the NAS Docker socket (`/var/run/docker.sock`). It only updates the bot container (label
> `watchtower.enable`) and only when `/bot update` asks for it with `WATCHTOWER_TOKEN`. The original Watchtower
> project is no longer maintained, so the stack uses the [`nickfedor/watchtower`](https://github.com/nicholas-fedor/watchtower) fork.

---

## Commands

Slash commands are in French (they are what players type).

| Command | Description |
|---|---|
| `/aide` | Command list |
| `/profil [membre]` | Level, currencies, collection, team |
| `/classement <catégorie>` | Level, collection, duels, dummy, boss |
| `/invoquer <bannière> <x1/x10> [ticket]` | Summon |
| `/bannieres` | Current banners, rates, pity |
| `/heros liste·info·ameliorer` | Heroes |
| `/arme liste·info·equiper·retirer·ameliorer` | Weapons |
| `/team voir·definir` | Team (first hero = leader) |
| `/daily` · `/missions` | Daily reward, missions |
| `/wordle deviner·grille·classement` | Hero of the day |
| `/colisee defier·stats` | Duels with bets |
| `/boss info·solo·classement` | Saturday boss |
| `/dummy tester·classement` | Training dummy |
| `/boutique` · `/donner` | Shop panel (pick an item, quantity, buy) and gifts |
| `/succes` · `/titre` | Achievements and titles |
| `/config` · `/config_importer` | **Staff**: configuration panel, import a config.json |
| `/bot version·verifier·update·sync·commandes·recharger` | **Staff**: bot management |
| `/admin donner·retirer` | **Staff**: give / take gems, gold, hero and weapon tickets |
| `/admin heros·heros-retirer·arme·arme-retirer·xp` | **Staff**: give / remove a hero or weapon (stars, level), give account XP |
| `/admin reset·boss-lancer·boss-terminer·annonce` | **Staff**: wipe a player, boss control, re-post the changelog |
| `/recrutement installer·tickets·transferer` | **Staff**: post the alliance recruitment button, list open requests, move a member to another guild |

## Alliance recruitment

1. `/config` → **Alliance**: pick the channels (« Demandes », tickets, « Guildes » forum, guild category) and the roles
   (Pending, Recruit, Member, recruitment admins, guild leaders and officers).
2. **Guild forum = the list of guilds**: one post per guild. The post title is the exact in-game guild name, the
   post text its presentation, the post tags its style (tryhard, académique, chill…). Every guild has 30 places.
   For each new post the bot takes the role of the same
   name if there is one (or the role of a guild of the former `/config` list), else **creates the role**, and gives
   it to the **author of the post**. Renaming the post renames the role. Deleting the post removes the guild from
   the panel but keeps the role and the channel; the notice in the logs channel has a button to delete both (staff
   and recruitment admins, after a confirmation). Pinned posts (forum rules…) are not guilds; with two posts of the same title, the
   oldest counts. A role with moderation permissions is never used. Only the staff and the guild leaders should be
   allowed to create posts in this forum. Needs **Manage Roles** and, for the post texts, **Message Content
   Intent** (step 1.3). Every change is noted in the logs channel.
   **Guild channels**: with a « Catégorie des salons de guilde » set, each guild also gets a text channel there —
   the channel of the same name (in lowercase, e.g. `les-invaders`) if it exists (its permissions are left as they
   are), else a new private one: hidden
   from the server, open to the guild role, the recruitment admins and the staff roles; leaders and officers can
   manage (and pin) its messages, but only see the channel of their own guild. The channel follows the post's
   renames and is kept when the post is deleted; a channel deleted by hand is created again. Needs **Manage
   Channels** and **Manage Roles** in the category (the bot can only grant what it has: give it Manage Messages
   for the leaders' rights). Choosing the category in `/config` creates the channels right away.
3. `/recrutement installer` posts the panel in the requests channel (once): the request text, the first guild
   (title, text, tags, members / places), **<** / **>** and **Demander à rejoindre**. It lists the duplicate posts,
   the roles it could not create and the bot permissions that are missing (requests and tickets channels, forum,
   roles above the bot's role). Then the panel is redrawn by itself a few seconds after a post is created, edited,
   retagged or deleted.
   **<** / **>** open a copy only the player sees, so players browse without changing the panel for others.
4. A player clicks **Demander à rejoindre** and fills the form (in-game name, guardian level, raid damage per
   attack, guild style — tryhard, académique or chill — and wanted guild picked in a menu, or « Aucune préférence »). Sending it gives *Pending*. The bot does not give *Recruit*: give it on arrival (Discord
   onboarding, another bot) if you use it; the bot removes it at validation.
5. A private thread opens in the tickets channel with the player's card and roles, mentioning the admins:
   - **Envoyer vers : [guilde]** — DM with the exact guild name (the menu shows members / places per guild). The
     leaders and officers of that guild (guild role + a leader or officer role) are added to the ticket and pinged,
     so they can validate;
   - **Liste d'attente** — DM explaining the wait. Every N days (`/config` → Alliance → « Relance de la liste
     d'attente », 7 by default, 0 = never), the bot reminds the admins in the ticket that the player is still waiting;
   - **Refuser** — DM, *Pending* removed, ticket closed;
   - **Valider** (admins, or a leader/officer who has that guild's role) — *Pending* and *Recruit* removed,
     *Member* + guild role given, welcome DM, ticket closed (archived and locked; without **Manage Threads** in the
     tickets channel the bot can only archive it, and a warning goes to the logs channel).
6. **Transfers**: a member who already has a guild role clicks the same **Demander à rejoindre** button and gets
   a transfer form (target guild + reason). It opens a private ticket with the recruitment admins and the leaders
   and officers of both guilds (pinged). **Accord départ** (a leader/officer of the guild left) and **Accord
   arrivée** (one of the guild joined) are both needed — or a single click from a recruitment admin. Then the bot
   swaps the guild roles and sends the « transfert validé » DM. **Refuser** (chiefs of either guild, admins) sends
   the « transfert refusé » DM. The staff can also move a member at once: `/recrutement transferer membre guilde`.
7. DM texts are editable in `/config` → Recrutement : messages (`{guild}` = guild name). Buttons keep working
   after a restart.

## Game rules

- **Stats**: API stats are for a level 100, 5★ hero. A level L hero with S stars has
  `stat × level_factor(L) × star_factor(S)` (from 12 % at level 1 / 1★ up to 100 %).
- **Combat**: each round, every hero attacks; only the team **leader** uses a weapon skill, like in the game. A round
  is `seconds_per_turn` seconds of game time (4 s), so the skill comes back as often as the hero's real cooldown
  allows (10 s → every 2.5 rounds on average, 6 s → every 1.5). Skills apply states
  (*Downed*, *Airborne*, *Injured*) that trigger allies' **chain skills** (+10 % per chain link). Element
  advantage ×1.3 (Fire > Earth > Water > Fire, Light ⇄ Dark). Tanks draw aggro, supports heal, party buffs apply
  (the leader's ×1.5).
- **Boss**: each participant adds HP to the boss based on their team's strength (`adaptive` mode); the boss deals
  damage as a % of heroes' HP. Actions per turn: Attack, Skill (the leader's), Guard (−50 % damage). Rewards:
  participation + damage rank bonus + kill bonus, handed out on Sunday night.

## Backups

All game state is in `data/` (`littleprincess.db`). Back up that folder (ideally with the bot stopped, or with the
NAS backup task). `config/` holds the configuration.

## Troubleshooting

| Problem | Fix |
|---|---|
| « Une erreur inattendue est survenue » | Pick the « Logs » channel in `/config` → Salons: the error and its cause are posted there. The console has it too. |
| `PrivilegedIntentsRequired` in the logs | Enable **Server Members Intent** and click **Save Changes** (step 1.3). |
| "restarting without Message Content Intent" in the logs | Enable **Message Content Intent** (step 1.3) and restart the bot, so it can read the guild forum posts. |
| `invalid literal for int()` | `GUILD_ID` was not replaced with the server ID. |
| Slash commands don't show up | Check `GUILD_ID`; re-invite the bot with the `applications.commands` scope. |
| An old bot's commands show up | Same Discord application: the bot removes them on startup (or `/bot commandes`), then Ctrl+R in Discord. Another bot still on the server: kick it. |
| `/bot update`: "Watchtower injoignable" | The `littleprincess-watchtower` container must be running and share a Docker network with the bot. CasaOS adds `network_mode: bridge` to both services on import: remove those lines (the default compose network has DNS, `bridge` does not), then `docker compose up -d`. |
| `/bot update`: HTTP 401 | `WATCHTOWER_TOKEN` differs between the bot and Watchtower. |
| `denied` when pulling the image | The GHCR package is not public (step 3.2). |
| "données provisoires" on heroes | Set `GTALES_API_TOKEN` and restart. |

## Development

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v     # tests (Discord tests need discord.py)
python -m bot                               # run the bot (with the environment variables exported)
```

Layout:

| Path | Content |
|---|---|
| `bot/game/` | Pure game rules: combat engine, boss, gacha, stats, wordle, simulations |
| `bot/services/` | Database-backed services: players, collection, progress, leveling, guild forum matching |
| `bot/cogs/` | Discord commands (`recruitment/` is a package: panel, form, tickets, cog, common helpers) |
| `bot/ui/` | Embeds, base views (error handling, owner-only menus), paginators, battle display, configuration panel |
| `bot/journal.py` | Logs channel: errors with their cause, posted in batches |
| `bot/config.py` | config.json loading, merging, paths, validation |
| `bot/config_fields.py` | /config settings catalog (labels, kinds, limits) |
| `config/config.json` | Default configuration |
| `bot/data/` | Seed heroes and setting descriptions |
| `bot/assets/emojis/` | Game icons uploaded as application emojis |
| `tests/` | Unit tests + Discord smoke tests |

Conventions: code, comments, logs and docs in English; everything players and staff see on Discord in French.
