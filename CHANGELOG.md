# Changelog

<!-- Each section is posted on Discord (channels.announcements) after an update, so entries are
written in French for the players. To release: bump __version__ in bot/__init__.py and add a
section at the top of this file. -->

## [1.13.0] - Évolution par copies
- **Évolution des héros par paliers** : 1 copie pour passer de 1★ à 2★, 2 copies de 2★ à 3★, 3 copies de 3★ à 4★ et 5 copies de 4★ à 5★. Le héros évolue tout seul dès qu'il a assez de copies, et sa fiche (`/heros info`) montre où il en est. Les héros déjà évolués gardent leurs étoiles. Les armes ne changent pas : +1★ par doublon
- **Étoiles en couleur** : les étoiles d'un héros gardent la couleur de sa rareté d'origine (rouge 1★, bleu 2★, jaune 3★, rose pour les collabs), même après évolution
- **Moins d'emojis** : les messages du bot, `/config` et les annonces sont plus sobres. Les monnaies sont écrites en toutes lettres (gemmes, or, tickets)
- Staff : le bouton « Exporter config.json » de `/config` est retiré. Les paliers de copies se règlent dans `/config` → Progression → Niveaux & étoiles

## [1.12.0] - Formulaire revu
- **Nouveau formulaire de demande** : pseudo en jeu, niveau de gardien, dégâts en raid (~ par attaque), style de guilde recherché (tryhard, académique ou chill) et guilde souhaitée. Les disponibilités ne sont plus demandées
- ✅ Un ticket validé est fermé : sans « Gérer les fils », le bot l'archive quand même et le signale dans le salon logs
- Les salons de guilde sont en minuscules (`les-invaders`) ; ceux déjà créés avec des majuscules sont renommés
- Chaque guilde a 30 places : le texte du post n'est plus lu pour les compter
- Staff : quand le post d'une guilde est supprimé, le message dans le salon logs a un bouton pour supprimer son rôle et son salon (avec confirmation)
- Staff : dans `/config`, les réglages s'appellent maintenant « Demandes », « Guildes », « Commandes » et « Logs »

## [1.11.0] - Transferts entre guildes
- **Changer de guilde** : un membre déjà dans une guilde de l'alliance clique sur « Demander à rejoindre » et choisit la guilde visée, avec une raison
- Un ticket privé s'ouvre avec les chefs et officiers des deux guildes : il faut l'accord de la guilde de départ **et** de la guilde d'arrivée (ou d'un admin du recrutement), puis le bot change les rôles de guilde et prévient le joueur en MP
- Staff : `/recrutement transferer` déplace un membre directement ; les messages « transfert validé » et « transfert refusé » se règlent dans `/config` → Recrutement : messages

## [1.10.0] - Un salon par guilde
- **Chaque guilde a son salon** dans la catégorie choisie (`/config` → Alliance → « Catégorie des salons de guilde ») : le bot le crée tout seul, ou reprend le salon du même nom
- Le salon est privé : seuls les membres de la guilde, les admins du recrutement et le staff le voient ; les chefs et officiers y gèrent les messages
- Renommer le post renomme aussi le salon ; supprimer le post garde le salon
- Staff : le bot a besoin de « Gérer les salons » et « Gérer les rôles » dans la catégorie (et de « Gérer les messages » pour le donner aux chefs)

## [1.9.0] - Le forum fait les guildes
- **Chaque post du forum des guildes devient une guilde** : le bot crée son rôle (ou reprend le rôle du même nom) et le donne à l'auteur du post. Plus besoin d'ajouter les guildes à la main dans `/config`
- Renommer un post renomme le rôle de la guilde ; supprimer un post retire la guilde du panneau (le rôle est gardé)
- Le panneau de #demande-de-guilde se met à jour tout seul à chaque nouveau post, sans relancer `/recrutement installer`
- Staff : les guildes déjà configurées gardent leur rôle (repris grâce au nom). Mettez « Places : 30 » dans le texte de chaque post pour le nombre de places, et réservez la création de posts au staff et aux chefs

## [1.8.0] - Tickets plus complets
- Quand un admin oriente un joueur vers une guilde, les **chefs et officiers de cette guilde sont ajoutés au ticket** et mentionnés : ils peuvent valider directement
- **Relance de la liste d'attente** : tous les 7 jours, le bot rappelle aux admins, dans le ticket, qu'un joueur attend toujours (réglable dans `/config` → Alliance, 0 = jamais)
- Les erreurs des boutons et menus (boutique, boss, duels, missions, combats) affichent maintenant un message au lieu de « Échec de l'interaction », et arrivent dans le salon logs
- Les listes de héros et d'armes ne plantent plus si un héros ou une arme a disparu des données du jeu
- `/colisee stats` compte les égalités à part : elles étaient comptées comme des défaites
- Staff : `/admin reset`, `/admin boss-lancer` et `/admin boss-terminer` sont notés dans le salon logs

## [1.7.0] - Salon logs
- Staff : nouveau réglage **« Salon logs »** dans `/config` → Salons. Le bot y écrit ses erreurs avec leur cause, les rôles qu'il donne ou retire, les demandes de recrutement et les décisions (orienté, liste d'attente, refusé, validé), les changements de `/config` et les actions du staff
- Quand une commande plante, le staff voit tout de suite la cause dans la réponse ; les joueurs voient « Le staff a été prévenu »
- `/recrutement installer` vérifie les permissions du bot (salon des demandes, salon des tickets, forum, rôles) et dit ce qui manque

## [1.6.0] - Les guildes se présentent
- **Présentation des guildes** : dans #demande-de-guilde, chaque guilde a sa fiche avec son nom, sa présentation, son style (tryhard, académique, chill…) et ses places, tirés de son post dans le forum des guildes
- ◀️▶️ Boutons **<** et **>** pour passer d'une guilde à l'autre : chacun navigue dans sa propre copie, sans changer le message pour les autres
- Dans le formulaire, la guilde souhaitée se choisit dans un **menu déroulant** (ou « Aucune préférence »)
- Staff : nouveau réglage « Forum des guildes » dans `/config` → Alliance, puis relancer `/recrutement installer` ; le panneau se met à jour tout seul quand un post change

## [1.5.1] - Recrutement en une étape
- Le bouton « Demander à rejoindre » ouvre **directement le formulaire** : plus besoin de cliquer d'abord sur un bouton dans #bienvenue
- Le rôle « En attente » est donné à l'envoi du formulaire
- Staff : le bouton de #bienvenue ne sert plus, vous pouvez supprimer son message (il ouvre le formulaire en attendant)

## [1.5.0] - Recrutement de l'alliance
- **Recrutement** : bouton « Je veux rejoindre une guilde » dans le salon de bienvenue, puis formulaire de demande (pseudo en jeu, niveau, puissance, disponibilités, guilde souhaitée)
- Chaque demande ouvre un **ticket privé** pour les admins avec la fiche du joueur et ses rôles
- Dans le ticket : **Envoyer vers une guilde** (MP avec le nom exact), **Liste d'attente**, **Refuser**, puis **Valider** (admins, ou chef / officier de la guilde) qui donne automatiquement les bons rôles et envoie un MP de bienvenue
- Nouvelles commandes staff : `/admin heros` (étoiles et niveau), `/admin heros-retirer`, `/admin arme`, `/admin arme-retirer`, `/admin xp` ; chaque action est notée dans le salon staff
- Les héros collab (Milim…) et Ascent sont bien des **3★** (ils sortaient en 1★) ; ceux déjà obtenus sont remontés à 3★

## [1.4.0] - Plus lisible, plus fidèle au jeu
- **Vedette du jour** : le héros vedette change maintenant chaque jour, et la bannière d'armes met en vedette **son arme exclusive** (affichées dans `/bannieres`)
- **Icônes du jeu** : éléments, rôles et étoiles de rareté utilisent les vraies icônes de Guardian Tales
- **Wordle repensé** : détail de ton dernier essai, résumé de tout ce que tu sais sur le héros, historique en cases colorées, et `/wordle grille` pour revoir ta grille
- **Nouvelle boutique** : `/boutique` ouvre un panneau, tu choisis l'article dans un menu, la quantité avec −1/+1, puis Acheter (le héros à éveiller se choisit aussi dans un menu)
- Missions, daily, succès, invocations et équipes : affichage aéré et plus clair
- **Combat** : seul le leader de l'équipe lance sa compétence d'arme (boss, dummy et colisée), comme en jeu
- Les compétences d'arme reviennent selon le **vrai temps de recharge** du héros (un héros à 6 s relance deux fois plus souvent qu'un héros à 12 s)
- Les rôles de niveau sont retirés
- `/config` : plus de double bouton Retour dans un réglage

## [1.3.2] - Mises à jour plus fiables
- `/bot update` retrouve Watchtower même si le service a été renommé (par exemple par CasaOS)

## [1.3.1] - Correctif
- La vérification des mises à jour, `/bot update` et la synchronisation des héros fonctionnent à nouveau

## [1.3.0] - Nouveau /config
- **`/config` repensé** (sur le modèle de Blocky) : sections → catégories → réglages, avec pour chaque réglage son explication, sa valeur actuelle, sa valeur par défaut et les limites autorisées
- Les catégories indiquent combien de réglages ont été modifiés
- Chaque réglage a la bonne commande : interrupteur, menu de choix, sélecteur de salon ou de rôle, formulaire avec vérification des limites, éditeurs pour la boutique, les missions, les succès, les boss et les titres
- Écran dédié aux rôles de niveau
- Chaque modification est notée dans le salon staff (avant / après / par qui) et l'ancienne config est sauvegardée
- `/config_importer` remplace `/config importer` ; l'export se fait depuis l'accueil de `/config`

## [1.2.1] - Panneau de configuration privé
- `/config panneau` ouvre maintenant le panneau en message privé (visible seulement par toi) au lieu de le poster dans le salon
- Tout se passe dans le même message : le bouton Retour ramène à la liste des sections

## [1.2.0] - Panneau de configuration
- **Nouveau panneau de configuration** : `/config panneau` publie un message interactif pour régler tout le bot (menus, boutons, formulaires)
- Les salons et les rôles se choisissent directement dans les menus de Discord, plus besoin de copier des identifiants
- Les options oui/non s'activent en un clic, les listes (boutique, boss, succès…) peuvent être complétées depuis le panneau
- Les anciennes commandes `/config voir`, `modifier`, `salon`… sont remplacées par le panneau (`exporter` et `importer` restent)

## [1.1.1] - Correctif des commandes
- Les anciennes commandes `/` d'un précédent bot (même application Discord) sont supprimées au démarrage
- Nouvelle commande staff `/bot commandes` pour resynchroniser les commandes sans redémarrer

## [1.1.0] - Configuration depuis Discord
- Toutes les valeurs du jeu sont maintenant dans un seul fichier **`config.json`**
- Le staff peut tout régler **directement depuis Discord** avec `/config` : voir, modifier, réinitialiser, exporter et importer la configuration
- Raccourcis pour choisir les salons du bot, les rôles staff, le rôle du boss et les rôles de niveau
- ✅ Chaque modification est vérifiée et appliquée tout de suite, sans redémarrer le bot
- L'ancien `config.yaml` est converti automatiquement

## [1.0.0] - Lancement
- **Invocations** de héros et d'armes (`/invoquer`, `/bannieres`) : taux officiels, bannière vedette hebdomadaire, 3★ garanti (pitié)
- **Collection** : doublon = +1★, niveaux achetés avec de l'or, armes génériques et exclusives (`/heros`, `/arme`)
- **Équipes** de 4 héros avec leader et buffs d'équipe (`/team`)
- `/daily` avec série, **missions** quotidiennes et hebdomadaires (`/missions`)
- **XP d'activité** (messages, réactions, mini-jeux), récompenses de niveau, rôles et titres
- **Wordle des héros** façon Loldle (`/wordle deviner`)
- **Colisée** : duels avec mise de gemmes (`/colisee defier`)
- **Boss du samedi 18h** en direct au tour par tour + rattrapage solo (`/boss`)
- **Dummy** pour tester ses dégâts (`/dummy tester`)
- Boutique, dons, succès et titres
