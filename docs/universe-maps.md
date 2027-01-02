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
monde (`world: true`) affichée par la table. Niveaux, zones et connaissance du groupe : voir
[carte du monde et voyages](#carte-du-monde-et-voyages-lot-0).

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
ne les reprend pas (images jusqu'à 16 Mio chacune pour une archive bornée à 20 Mio : à traiter à part).

Studio : vue « Cartes » (import PNG, Foundry ou Universal VTT, génération, lieux déplaçables à la souris ou au clavier).

Murs, portes, fenêtres et lumières de chaque carte (import, dessin, droits) : voir [murs](walls.md). Cartes construites en
3D chez le créateur et reçues en paquet (voie 3D, version, auteur) : voir [cartes 3D](maps-3d.md).

## Carte du monde et voyages (lot 0)

CDC « Carte du monde et voyages », lot 0 (MO-1 à MO-3, MO-5, MO-12, MO-13 côté données). Migration 23 : colonnes `level`
et `areas` de `codex_map` (la carte du monde existante devient `world`, les autres `place`, zones vides), `known` de
`codex_map_place` (faux), table `codex_place_knowledge`. Lancer `rpg-codex migrate` avant de démarrer la nouvelle version.

**Niveau** (`level`) : `world` (mappemonde vue de dessus, la carte du monde de la table : `world: true` et `level:
"world"` vont ensemble), `region` (carte de région en vue oblique peinte) ou `place` (plan de lieu, battlemap). À la
création, absent = `world` pour la carte du monde, `place` sinon. Rendre une autre carte « monde » fait de l'ancienne une
carte de région, sauf si ses zones ouvrent déjà des cartes (`conflict` `world_map_linked` : retirer les liens d'abord).

**Zones** (`areas`, `set_map_areas` / `PUT …/areas`, remplacées d'un bloc, 200 au plus) :
`{id, c, name?, location_id?, map_id?, known}`. `c` est un contour fermé `[x0, y0, x1, y1, …]` (3 points au moins) en
fractions de l'image ; `location_id` est le lieu de l'univers que la zone représente (région, royaume) ; `map_id` est la
carte plus détaillée qu'ouvre un clic sur la zone (zone cliquable) ; `known: true` en fait une terre connue de tous dès
le départ (MO-1). Règles : une zone n'ouvre qu'une carte de niveau plus détaillé (monde → région → lieu,
`validation_error` `level_order`) ; une carte est ouverte par une seule zone de l'univers (`conflict` `already_linked`),
qui est sa **carte parente** (`parent: {map_id, area_id}` dans la vue, pour le fil d'Ariane) ; une carte ouverte par une
zone ne se supprime pas (`conflict` `map_linked`) ; changer un niveau ne casse jamais cet ordre. Supprimer un lieu retire
son `location_id` des zones. L'annulation d'une écriture de l'IA rétablit les zones, sans les liens devenus impossibles.

**Lieux connus au départ** : `place_locations` accepte `known: true` par lieu placé (absent : inchangé, faux pour un
nouveau lieu).

**Connaissance du groupe** (par campagne, sous l'univers de base de la carte) : `set_place_knowledge` /
`PUT /universes/{slug}/place-knowledge/{location_slug}?campaign_ref=` avec `state` `heard` (entendu), `visited` (visité)
ou `none` (oublie l'état). MJ de la campagne seul (scope `codex:reveal`, même avec un droit de MJ sans édition ; un compte
de service doit avoir l'opération `reveal` dans sa délégation, une délégation de lecture seule est refusée) ; un lieu
de visibilité « gm » est refusé (`validation_error`), comme pour une révélation. Détacher la campagne de l'univers ou
supprimer le lieu efface ces états.

**État d'un lieu placé pour le groupe** (`state`, du plus fort au plus faible) :

| État | Quand | Ce que reçoit un joueur |
|---|---|---|
| `visited` | noté visité par le MJ | nom et position exacte |
| `known` | connu au départ (`known`) ou présence révélée dans la campagne | position exacte ; nom (celui de la révélation s'il est révélé) |

Le nom d'un lieu connu au départ, entendu ou visité est celui du lieu, sauf si son champ `name` est réservé au MJ
(`field_visibility`) : il est alors absent, comme pour une révélation.
| `heard` | noté entendu par le MJ | nom et emplacement approximatif : centre de sa case de 1/10 de l'image, `approximate: true` (MO-13) |
| `secret` | sinon, et toujours pour un lieu de visibilité « gm » | rien : ni nom, ni id, ni position (MO-12) |

**État d'une zone** : `known` si `known` au départ, sinon l'état de son `location_id` (`secret` sans lieu). Un joueur ne
reçoit pas une zone `secret` ; une zone `heard` vient avec son nom et un emplacement approximatif (`x`, `y` : centre de la
case de 1/10 qui contient le centre de la zone, `approximate: true`), sans contour ni `map_id` ; une zone `known` ou
`visited` vient avec `map_id` si la carte ouverte est `visibility: players`.

**Projection joueur d'une carte** : une carte `visibility: players` sans carte parente, ou dont la zone qui l'ouvre est
`known` ou `visited` sur une carte que le joueur voit ; sinon `not_found` (carte et image). Champs : `level`, `parent`,
`places` (`location_id`, `x`, `y`, `name`, `state`, `approximate`), `areas` (`id`, `c`, `name`, `state`, `map_id`) ; jamais
`origin`, murs, lumières ni zones secrètes. Le MJ et le créateur voient tout ; avec `campaign_ref`, chaque lieu et zone
porte son `state` pour la campagne (les zones gardent leur nom `{en, fr}` pour l'édition). Le MJ (ou la table, pour la
télé) obtient la vue exacte des joueurs avec `projection=players` (REST) ou `view: "player"` (MCP).

**Image** : un joueur reçoit, pour une carte qui a des zones, l'image **voilée côté serveur** hors des zones `known` et
`visited` (réduction à 1/128 puis voile clair à 75 % : le détail des terres inconnues et entendues n'est jamais envoyé ;
MO-2), côté le plus long borné à 2048 px ; une carte du monde ou de région sans zone est servie entière. L'image d'une carte de combat (niveau `place`, le niveau par défaut d'une carte importée), en 2D comme en 3D, n'est jamais servie à un joueur ni en `projection=players` (`not_found`, même avec des zones connues) : elle montre le non-exploré et la pièce derrière une porte secrète ; seule la table, qui tient le brouillard, la lui montre (YVE-563, YVE-564). La carte du monde de la table affiche alors ses lieux et zones sur un fond neutre. `?size=512|1024|2048` réduit le côté le plus long pour le téléphone (taille
gardée si l'image est plus petite) ; l'`ETag` suit l'image servie. Les images calculées sont gardées en mémoire (64 Mio
au plus), deux calculs à la fois au plus.

**Génération** (MO-5) : `generate_map` demande à rpg-media le préréglage du niveau (`style/world-map`,
`style/region-map`, `style/place-map`). Le style propre à l'univers (direction artistique par univers, P13) n'est pas
encore pris en compte. **Import** : Inkarnate, Wonderdraft ou un dessin du créateur s'importent en PNG, JPEG ou WebP
(`import_map`) ; le Studio dessine ensuite les zones et les liens.

**Studio** (vue « Cartes ») : niveau de la carte, lieux connus de tous au départ, zones (rectangle glissé sur la carte,
nom, lieu représenté, carte ouverte d'un clic, terre connue), lien vers la carte parente.

Univers sans carte : la liste des cartes est vide ; la table montre alors la liste des lieux connus (lot 1).

## Univers en texte seul (lot 8)

- `list_rule_editions` rend les éditions de rpg-rules ; `text_only: true` marque l'édition `text-only`.
- Un système absent de la plateforme (ex. Starfinder) : créer l'univers avec `edition_id: "text-only"` et nommer le
  système dans `rules_system`. La table signale alors « règles absentes » et renvoie chaque action au MJ.
- Rattachement tardif (UC-24) : `attach_rules_system(edition_id, expected_revision)` sur un univers en texte seul
  seulement (`conflict` sinon) ; l'édition doit exister dans rpg-rules et ne pas être `text-only`. La réponse liste
  `to_link` : PNJ et objets sans `stat_block` ni `rules_ref`, à relier ensuite aux règles. Le nom déclaré est rendu
  dans `previous_rules_system`. L'écriture est celle de `update_universe` : journalisée (annulable) et en attente du
  créateur si l'univers a été corrigé à la main.
- Rattachement dès l'arrivée du module (CDC « Systèmes de règles multiples », SR-9) : au démarrage puis toutes les
  `CODEX_RULES_ATTACH_SECONDS` secondes (300 par défaut, 0 le coupe, 30 au moins), le codex lit les éditions et les
  systèmes de rpg-rules et note la date où il voit chaque édition pour la première fois (`codex_rules_edition` ; celles
  du premier passage comptent comme « déjà là »). Un univers de base en texte seul attend depuis sa création ou depuis
  son retour au texte seul (`codex_text_only_wait`). Il est rattaché à une édition **apparue depuis** quand son
  `rules_system` désigne **une seule** d'entre elles : même nom ou même identifiant que l'édition ou que son système, à
  l'identique en lettres et chiffres (casse, accents, espaces et ponctuation ignorés ; 4 lettres ou chiffres au moins).
  Une édition déjà présente quand le créateur a choisi le texte seul ne le rattache jamais ; revenir au texte seul après
  un rattachement vaut refus. Plusieurs éditions possibles ou aucune : rien ne change, le créateur choisit avec
  `attach_rules_system`. C'est une écriture du service (ni provenance, ni journal d'annulation) ; une version de
  campagne n'est jamais touchée ; un univers modifié pendant la vérification est repris au passage suivant. Les PNJ et
  objets restent à relier aux règles. Pour qu'un univers « Starfinder » soit rattaché, le module doit porter ce nom
  (nom du système dans rpg-rules).
- Systèmes compatibles (SR-6) : `editions` liste les éditions avec lesquelles l'univers se joue, `edition_id` compris
  (celle des références de règles de ses fiches), 8 au plus, sans doublon ; les autres doivent être des éditions de
  rpg-rules (`unknown_edition` sinon). Par défaut `[edition_id]`. Un univers en
  texte seul n'en a pas d'autre (`["text-only"]`). Changer `edition_id` le remplace dans la liste (rattachement
  compris). Le Studio les propose en cases à cocher (« Se joue aussi avec »), l'IA par `create_universe` /
  `update_universe`.
- Campagnes : le hub fixe l'édition d'une campagne à sa création, choisie parmi les `editions` de l'univers (SR-7) ; elle
  ne change plus ensuite et aucun personnage n'est converti (SR-8). Après un rattachement, les **nouvelles** campagnes
  utilisent le système ; une campagne déjà créée en texte seul le reste (la table continue de renvoyer au MJ), mais si
  elle n'a pas sa propre version de l'univers elle lit la base, donc ses fiches reliées aux nouvelles règles.

## Interfaces

REST : voir [rest.md](rest.md#univers-par-chat--cartes-et-texte-seul-lots-6-et-8). MCP (outils d'écriture du
créateur) : `list_rule_editions`, `attach_rules_system`, `list_maps`, `get_map`, `generate_map`, `import_map`,
`import_foundry_scene`, `place_locations`, `update_map`, `delete_map`, `set_map_areas` ; outil du MJ :
`set_place_knowledge`. Le profil « créateur d'univers » de la
passerelle rpg-gm-agents doit les exposer.

Déploiement : le compte de service `codex` du hub doit recevoir `rpg-media: media:generate, media:read` en plus de ses
droits actuels pour que la génération de cartes fonctionne (`CODEX_MEDIA_ORIGIN` et `CODEX_HUB_SECRET_FILE` requis).
