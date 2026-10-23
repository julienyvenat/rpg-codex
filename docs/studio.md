# Studio Codex

Après connexion avec RPG Hub, choisir « Ouvrir le Studio » depuis la page de
connexion locale. Le Studio privé est servi sur /studio ; le navigateur ne reçoit
aucun JWT. Les cookies opaques et les contrôles Origin/CSRF restent ceux du SSO.
Tous les formulaires passent par la REST et AccessService.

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
avec brouillon modifié propose de l'abandonner. Générer reste désactivé tant que
le service gm-agents ne publie pas son contrat d'architecte d'univers.

HTML et Markdown sont affichés comme texte. Les wikilinks, images et scripts saisis
n'exécutent rien et ne déclenchent aucune requête externe. Assets locaux inclus dans
le package, CSP sans script/style inline, mise en page à 390 px. Les tests couvrent
la session SSO réelle propriétaire/joueur, la projection et les révélations,
les formulaires, règles/archives, conflits, indisponibilité et expiration.

Importer un univers extérieur : le bouton **Importer un univers** prépare des fichiers, pages web, API JSON et ressources MCP, avec aperçu modifiable puis création privée. Voir [le guide](external-import.md) pour les formats, la correspondance JSON et les limites.
