"""Alliance recruitment: guild presentations, request form, private ticket, orientation and validation.

Flow:
1. #demande-de-guilde: a panel shows the guilds read from the guild forum (one post per guild: title, body, tags),
   with "<" / ">" to browse them (each player browses a private copy) and "Demander à rejoindre", which opens the
   form (in-game name, level, power, availability, wanted guild picked in a menu).            -> panel.py, form.py
2. Sending the form gives the Pending role and opens a private thread in #tickets-de-demande with the player's
   card, mentioning the admins.                                                                       -> form.py
3. In the ticket: "Envoyer vers : [guilde]" (DM with the exact guild name; the leaders and officers of that guild
   are added to the thread), "Liste d'attente" (DM; the staff is reminded every N days), "Refuser" (DM, Pending
   role removed, ticket closed).                                                                   -> tickets.py
4. "Valider" (admins, or a leader/officer of that guild): Pending and Recruit removed, Member + guild role
   given, welcome DM, ticket closed.                                                               -> tickets.py

Every button keeps working after a restart: the request button uses a fixed custom id, the "<" / ">" buttons
and the ticket controls are DynamicItems that carry the guild index or the ticket id. The public panel is redrawn
when a forum post is created, edited, retagged or deleted (cog.py). Shared helpers are in common.py.
"""

from .cog import Recruitment, setup

__all__ = ["Recruitment", "setup"]
