# Studio Codex

Depuis RPG Hub, ouvrir Univers : la connexion et le retour au Studio sont automatiques. Le Studio privé est servi sur /studio ; le navigateur ne reçoit
aucun JWT. Les cookies opaques et les contrôles Origin/CSRF restent ceux du SSO.
Tous les formulaires passent par la REST et AccessService.

## Nouvel univers

Une seule entrée, « Nouvel univers », propose quatre points de départ :

- **Partir d'un exemple** : la Côte des lanternes, avec un scénario jouable ;
- **Importer des notes** : un ZIP de notes Markdown ou un coffre Obsidian, triées
  par dossier ou par front matter (voir [REST](rest.md#nouvel-univers-lot-4)) ;
- **Générer avec l'IA** : l'univers est créé, puis l'architecte de gm-agents
  (outil MCP `generate_content` ou `POST /api/v1/generate/universe`) produit un
  brouillon que le MJ publie ; les fiches arrivent marquées « Généré par IA ».
  Sans clé, `LLM_PROVIDER=fake` renvoie un brouillon d'exemple ;
- **Partir de zéro** : un nom et un système de règles.

Dans chaque formulaire, les règles se choisissent dans la liste des éditions et
l'identifiant est créé automatiquement depuis le nom (« Options avancées ·
identifiant » permet de le fixer).

Les quatre mènent à **Vérification** : fiches triées par type (lieux, PNJ,
factions, lore, scénarios, autres), chacune gardée, modifiée ou retirée. Tout
est « MJ seul » par défaut ; un bouton repasse tout en « MJ seul ». Un lieu peut
y être désigné lieu de départ. **Prêt à jouer** affiche le minimum jouable (nom,
système de règles, lieu de départ, un scénario) avec une barre de progression.
« Lancer une partie » reste inactif tant qu'il manque un élément, puis ouvre la
création de campagne du hub avec l'univers et l'édition préremplis. Le hub ouvre
directement ce parcours avec `/studio?nouvel-univers`. Le choix « gardée » n'est
conservé qu'en mémoire, comme le reste de l'état du Studio.

## Édition

Choisir un univers, une campagne et la langue de lecture. Les formulaires d'édition
présentent séparément English et Français, obtenus par une vue bilingue réservée
aux lecteurs de la vue complète. Une langue absente ou un texte inchangé, y compris
ses retours à la ligne d'origine, n'est pas remplacé par une traduction de repli.
Les joueurs voient les projections de leur campagne et ne reçoivent pas les
formulaires ni les données de la vue complète.

Les listes et l'arbre des lieux/scénarios donnent accès à toutes les catégories :
lieux, PNJ, factions, objets, lore, scénarios, actes, scènes, rencontres et indices.
Les références internes se choisissent par nom dans des sélecteurs. Les listes
structurées (objectifs, conditions, conclusions, actions, créatures, issues, cibles)
ont des boutons Ajouter/Retirer. Les positions et effectifs sont numériques et
bornés. Le bouton Monter réordonne les enfants en une transaction avec leurs
révisions ; les scènes peuvent rester sans rencontre et les issues être terminales
ou pointer vers une scène, y compris une boucle.

Les statistiques PNJ restent une référence rules avec surcharges typées : PV,
actions EN/FR et résistances. Une recherche de référence interroge le fournisseur
serveur configuré, à hauteur de 50 suggestions ; le client ne configure aucune
origine. L'affichage explicite des statistiques montre les valeurs et attributions,
sans JSON brut. Les objets peuvent provenir de rules ou être des créations maison.
Une indisponibilité de rules n'empêche pas d'ouvrir la fiche narrative et de modifier
sa prose lorsque la recette statistique est inchangée.

Pour révéler une information, rendre d'abord la ressource et les champs concernés
éligibles aux joueurs. Les parents des champs imbriqués doivent aussi être éligibles.
Choisir ensuite la campagne et la portée Présence, Un champ ou Tous champs éligibles.
Le retrait s'effectue dans Révélations. « Prévisualiser joueur » ouvre une page
séparée chargée uniquement avec la projection calculée côté serveur ; cette page
ne charge pas les données MJ pour les masquer ensuite.

Recherche : nom/récit, type, tags et langue de lecture, modes textuel ou sémantique.
L'état « Indexation en attente » annonce les jobs non encore traités ; le worker
reste explicite. Archives : exporter le ZIP Markdown, analyser un ZIP sans écrire,
puis appliquer le rapport avec les révisions annoncées. Changements de politiques
et extensions sont listés. Le consentement externe est ignoré par défaut et sa
restauration explicite est réservée au propriétaire.

Une erreur 409/503 conserve le formulaire et son texte. En cas d'expiration de
session, ouvrir la connexion dans un autre onglet puis revenir au brouillon ; le
retour au premier onglet recharge le contexte CSRF. Aucune sauvegarde de brouillon
ni de token n'est écrite dans localStorage/sessionStorage. Une navigation volontaire
avec brouillon modifié propose de l'abandonner.

HTML et Markdown sont affichés comme texte. Les wikilinks, images et scripts saisis
n'exécutent rien et ne déclenchent aucune requête externe. Assets locaux inclus dans
le package, CSP sans script/style inline, mise en page à 390 px. Les tests couvrent
la session SSO réelle propriétaire/joueur, la projection et les révélations,
les formulaires, règles/archives, conflits, indisponibilité et expiration.

Importer un univers extérieur : le bouton **Importer un univers** prépare des fichiers, pages web, API JSON et ressources MCP, avec aperçu modifiable puis création privée. Voir [le guide](external-import.md) pour les formats, la correspondance JSON et les limites.

## Préparation

L'onglet **Préparation** suit la préparation automatique des scènes (CDC Préparation du scénario, lot 3) : état de
chaque scène (à faire, en cours, prête, à revoir), puis, par scène, écoute des voix et de l'ambiance, aperçu de
l'image, licence des sons de banque, correction des textes, remplacement d'un fichier et regénération. Une correction
n'est jamais écrasée par l'IA. Détails et routes : [préparation](preparation.md#studio--avancement-écoute-et-corrections-lot-3).

## Univers par chat

- **Tableau de bord** : le bilan de l'univers (durée estimée, complexité, niveau conseillé), ses manques, les règles de
  calcul et la liste de tâches (portraits, voix, images de lieux, scènes). « Lancer la liste de tâches » remet en file
  ce qui manque. C'est le même calcul que dans le chat de l'IA.
- **À confirmer** : chaque modification de l'IA sur un élément corrigé à la main, avec l'avant et l'après. Choisir
  « Garder ma version » ou « Confirmer la nouvelle version ». En dessous, « Annuler le dernier appel » ou « Tout annuler »
  défait les écritures d'une conversation de l'IA.
- **Assistant IA** : discuter avec sa propre IA (clé OpenRouter ou OpenAI du membre, jamais celle de la plateforme),
  qui suit le guide de création et écrit directement dans l'univers. Créateur et co-créateurs seulement. « Annuler les
  écritures de cette conversation » les défait toutes.

Voir [univers par chat](universe-chat.md).

## Co-création

- Un **contributeur** utilise les mêmes formulaires ; « Enregistrer » envoie une proposition, que le créateur ou un
  co-créateur accepte dans **À confirmer** (« Création proposée », « proposé par … »).
- **Historique** : chaque modification de l'univers de base, son auteur, l'avant et l'après ; « Revenir à avant »
  (créateur, co-créateurs).
- **En direct** : qui est dans l'univers et quelle fiche il a ouverte ; quand un autre enregistre la fiche que l'on
  modifie, « Voir sa version » ou « Reprendre sa version » avant d'enregistrer.

Voir [co-création](cocreation.md).
