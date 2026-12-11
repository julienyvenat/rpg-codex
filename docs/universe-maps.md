# Univers par chat : cartes et univers en texte seul (lots 6 et 8)

CDC « Créer un univers par chat », lot 6 (UC-19 à UC-21, UC-25) et lot 8 (UC-22 à UC-24).

## Migration 13

Tables `codex_map` (une carte par ligne, image dans la base, révision, provenance) et `codex_map_place` (lieu placé
sur une carte, en fractions `x`, `y` de l'image). Colonne `rules_system` (nullable) de `codex_universe`. Les contraintes
`resource_kind` de `codex_pending_change` et `codex_write_journal` (migration 12) admettent `map`. Aucune donnée
existante n'est modifiée. Lancer `rpg-codex migrate` avant de démarrer la nouvelle version : sur une base en version 12,
la lecture des univers échoue tant que la colonne manque.

## Cartes (lot 6)

Trois sources, une carte par écriture, dans une transaction :

- **générée** (`generate_map`) : le codex appelle les routes déléguées `/api/v1/universe-maps/*` de rpg-media avec
  son jeton de service `media:generate media:read` (audience `rpg-media`), pour le membre qu'il vient d'autoriser.
  L'image est rapatriée dans le codex. Sur `map_generation_pending` (génération plus longue que ~25 s), rappeler à
  l'identique : rpg-media retrouve le même job, rien n'est relancé ;
- **importée** (`import_map`) : PNG, JPEG ou WebP en base64 ;
- **scène Foundry VTT** (`import_foundry_scene`, seul outil externe en v1, UC-25) : JSON « Export Data » de la scène
  (v10 à v13) et son image de fond. La marge `padding` de Foundry est retirée ; une note de carte dont le texte est le
  nom d'un lieu (FR ou EN, sans accents ni casse) ou son slug place ce lieu, les autres restent dans
  `origin.unplaced_notes`. Les proportions de l'image doivent être celles de la scène.

Image : décodée puis réencodée (format conservé, métadonnées retirées), 16 Mio, 8192 px de côté et 40 Mpx au plus ;
sinon `map_image_invalid`.

Lieux placés : `x`, `y` dans [0, 1], origine en haut à gauche. `place_locations` place, déplace ou retire (`remove`)
d'un bloc ; les autres lieux ne bougent pas. Supprimer un lieu retire ses placements. Une carte au plus est la carte du
monde (`world: true`) affichée par la table.

Droits : écriture par le créateur et ses co-créateurs (mêmes contrôles que les éléments), `expected_revision` à chaque
modification. Lecture complète pour qui lit tout l'univers ; un joueur ne voit qu'une carte `visibility: players` et,
dessus, les seuls lieux qui lui sont révélés dans sa campagne, tels que la version de la campagne les montre (visibilité
et révélations de la version).

Avant / après et annulation ([univers par chat](universe-chat.md), lot 5) : une carte est un élément comme les autres.
L'IA qui modifie, déplace des lieux ou supprime une carte corrigée à la main (dernière écriture manuelle, par exemple un
lieu glissé dans le Studio) reçoit `pending_change` : rien n'est écrit tant que le créateur n'a pas confirmé. Chaque
écriture de carte d'une conversation est journalisée : l'annuler supprime la carte créée, rétablit nom, visibilité,
carte du monde et lieux d'avant, ou recrée la carte supprimée avec son image (un lieu supprimé depuis ne revient pas).

Archives : les cartes ne sont pas encore exportées dans l'archive d'un univers (v1) ; exporter puis importer un univers
ne les reprend pas.

Studio : vue « Cartes » (import PNG, Foundry ou Universal VTT, génération, lieux déplaçables à la souris ou au clavier).

Murs, portes, fenêtres et lumières de chaque carte (import, dessin, droits) : voir [murs](walls.md).

## Univers en texte seul (lot 8)

- `list_rule_editions` rend les éditions de rpg-rules ; `text_only: true` marque l'édition `text-only`.
- Un système absent de la plateforme (ex. Starfinder) : créer l'univers avec `edition_id: "text-only"` et nommer le
  système dans `rules_system`. La table signale alors « règles absentes » et renvoie chaque action au MJ.
- Rattachement tardif (UC-24) : `attach_rules_system(edition_id, expected_revision)` sur un univers en texte seul
  seulement (`conflict` sinon) ; l'édition doit exister dans rpg-rules et ne pas être `text-only`. La réponse liste
  `to_link` : PNJ et objets sans `stat_block` ni `rules_ref`, à relier ensuite aux règles. Le nom déclaré est rendu
  dans `previous_rules_system`. L'écriture est celle de `update_universe` : journalisée (annulable) et en attente du
  créateur si l'univers a été corrigé à la main.
- Campagnes : le hub fixe l'édition d'une campagne à sa création. Après un rattachement, les **nouvelles** campagnes
  utilisent le système ; une campagne déjà créée en texte seul le reste (la table continue de renvoyer au MJ).

## Interfaces

REST : voir [rest.md](rest.md#univers-par-chat--cartes-et-texte-seul-lots-6-et-8). MCP (outils d'écriture du
créateur) : `list_rule_editions`, `attach_rules_system`, `list_maps`, `get_map`, `generate_map`, `import_map`,
`import_foundry_scene`, `place_locations`, `update_map`, `delete_map`. Le profil « créateur d'univers » de la
passerelle rpg-gm-agents doit les exposer.

Déploiement : le compte de service `codex` du hub doit recevoir `rpg-media: media:generate, media:read` en plus de ses
droits actuels pour que la génération de cartes fonctionne (`CODEX_MEDIA_ORIGIN` et `CODEX_HUB_SECRET_FILE` requis).
