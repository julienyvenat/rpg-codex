# Murs, portes, fenêtres et lumières des cartes (lots 0 à 2)

CDC « Murs, portes, vision et éclairage » (v1.0), lot 0 (modèle, import, MV-1 et MV-4), lot 1 (outil de dessin du
Studio, MV-3) et lot 2 (détection par l'IA, MV-2). Le codex enregistre les murs et les lumières avec chaque carte ([cartes](universe-maps.md)) ; la table
(lot 3) calculera ce que voit chaque personnage. Code : `rpg_codex/domain/maps.py`, vue « Cartes » du Studio. Tests :
`tests/test_walls.py`, `tests/test_walls_detection.py`, `tests/test_walls_browser.py`.

## Migration 15

Colonnes `walls` et `lights` (JSON, listes vides pour les cartes existantes) de `codex_map` ; source `uvtt` admise.
Lancer `rpg-codex migrate` avant de démarrer la nouvelle version : sans elle, les cartes répondent
`schema_not_initialized`.

## Données

Coordonnées en fractions de la largeur et de la hauteur de l'image (0 à 1, origine en haut à gauche), comme les lieux
placés. Un identifiant (`^[a-z0-9][a-z0-9-]{0,39}$`) est unique dans sa liste : la table désignera une porte par son id.

**Mur** `{id, kind, c, door, secret, dc, discovered}`

| Champ | Sens |
|---|---|
| `kind` | `wall` bloque la vue et le passage ; `window` bloque le passage seulement (MV-4) ; `door` |
| `c` | `[x0, y0, x1, y1]`, deux extrémités distinctes |
| `door` | porte seulement : `open` (ne bloque rien), `closed` (défaut) ou `locked` (bloquent vue et passage) |
| `secret`, `dc`, `discovered` | porte ou mur secret, difficulté (1 à 40) du crochetage ou de la découverte, découverte |

**Lumière** `{id, x, y, bright, dim, color, on}` : rayon de lumière vive et rayon extérieur de pénombre en **pieds**
(`dim` ≥ `bright`, `dim` > 0, 1 000 au plus), couleur `#rrggbb` facultative, allumée ou éteinte. Les lumières portées par
un jeton et l'ambiance de la carte appartiennent à la table (lot 4).

**Terrain difficile** `{id, c}` (CDC « Mesure des distances », lot 4, MD-15) : zone de boue, d'éboulis… ; `c` est son
contour fermé `[x0, y0, x1, y1, x2, y2, …]`, 3 à 100 points, d'une surface non nulle. Le coût n'est pas dans la carte : il
suit les règles de l'univers (le double dans le SRD, règle maison `parameter/distances-difficult-terrain-multiplier`, voir
[règles maison](house-rules.md)). La table ramène chaque zone aux cases dont le centre est dedans et compte ce coût
dans ses trajets et déplacements ; les mesures du moteur de règles (`measure_path`, `difficult_cells`) viennent avec la
règle et le déplacement restant de la table.

**Zone d'altitude** `{id, c, height}` (CDC « Hauteur et altitude », lot 2, HA-5) : falaise, estrade, balcon, toit… ; `c` est
son contour fermé, comme celui du terrain difficile (3 à 100 points, surface non nulle), et `height` l'altitude de son sol
en mètres (`0 < height ≤ 1000`, sans zone l'altitude est 0). Une case vaut 1,5 m : le Studio affiche aussi la hauteur en
cases. Le codex ne fait que stocker ; la règle (qui voit, qui atteint quoi) est dans le moteur de règles et la table
consomme ces champs au lot 3.

**Hauteur des murs** (HA-7) : un mur porte une `height` facultative en mètres (`0 < height ≤ 1000`) ; sans elle, il a la
hauteur par défaut de la carte, `wall_height` (en mètres, 3 m par défaut, cartes existantes comprises). Un muret ou une
palissade se dessine donc avec `height: 1`.

Au plus 5 000 murs, 500 lumières, 500 zones de terrain difficile et 500 zones d'altitude par carte. Migration **19**
(`rpg-codex migrate`) : colonne `difficult_terrain` de `codex_map`, vide pour les cartes existantes. Migration **20** :
colonnes `elevation_zones` (vide) et `wall_height` (3) ; sans elles, les cartes répondent `schema_not_initialized`.

## Qui voit quoi

Le créateur, ses co-créateurs, le MJ autorisé et les comptes de service délégués (table, MJ IA) lisent `walls`,
`lights`, `difficult_terrain`, `elevation_zones` et `wall_height` complets, ainsi que la `height` de chaque mur. **Un joueur ne les reçoit jamais** (REST, MCP, liste ou carte seule) : ni mur, ni porte, ni lumière,
ni secret, ni difficulté. La table lui enverra seulement ce que voit son personnage (MV-27, MV-28). Le rapport d'import
est dans `origin`, également réservé au créateur et au MJ.

## Écrire

`PUT /universes/{slug}/maps/{map_slug}/walls` ou l'outil MCP `set_map_walls` :
`{expected_revision, walls?, lights?, difficult_terrain?, elevation_zones?, wall_height?}`. Chaque liste fournie remplace l'ancienne ; un champ omis ne
change pas. Mêmes
droits que les autres écritures de carte. Erreurs : `validation_error` avec un chemin exploitable (`walls.2.c`,
`walls.1.id` en double, `walls.0.door` sur un mur, `lights.0.dim` inférieur à `bright`, `difficult_terrain.0.c` sans
surface, `elevation_zones.0.height` nulle ou supérieure à 1 000, `walls.3.height` négative), `conflict` sur une révision
obsolète. Comme pour les lieux : une écriture de l'IA sur des murs dessinés à la main attend le créateur (avant /
après), et chaque écriture d'une conversation s'annule.

## Importer (MV-1)

Import tolérant : ce qui n'est pas pris en charge est écarté et rapporté dans `origin.import_report`
`{walls, doors, windows, lights, ignored: [{element, index, reason}], ignored_total}` (200 lignes détaillées au plus).

**Scène Foundry VTT** (`import_foundry_scene`, v9 à v13) : la marge `padding` est retirée comme pour les notes.

| Foundry | Codex |
|---|---|
| `door` 1 / 2 | porte / porte secrète ; `ds` 0, 1, 2 : fermée, ouverte, verrouillée |
| `move` > 0, `sight` normal | mur |
| `move` > 0, `sight` 0 | fenêtre |
| `move` 0 | écarté : `sight_only` (bloque seulement la vue) ou `no_block` |
| `sight` 10 (limité) | écarté : `terrain` (murs de terrain hors v1) |
| `sight` 30 / 40 | écarté : `proximity` |
| `dir` ≠ 0 | écarté : `one_way` (murs à sens unique hors v1) |
| lumière | rayons en unités de la scène ramenés en pieds (une case = 5 ft) ; `hidden` = éteinte ; lumière négative (ténèbres) écartée : `darkness` |

**Universal VTT** (`POST …/maps/uvtt`, outil `import_universal_vtt` ; `.dd2vtt` de Dungeondraft, `.df2vtt`, `.uvtt` de
Dungeon Alchemist) : l'image vient du fichier (`image`), ou de `image_base64` qui l'emporte ; ses proportions doivent
être celles de `resolution.map_size`. `line_of_sight` et `objects_line_of_sight` (lignes brisées, en cases depuis
`map_origin`) donnent des murs ; `portals` des portes (`closed`) ; `lights` des lumières : pénombre sur toute la portée
(`range` en cases × 5 ft), lumière vive sur la moitié, couleur ARGB ramenée à `#rrggbb`. Le format ne distingue pas les
fenêtres : les dessiner ensuite. `origin.grid` garde `pixels_per_grid` et la taille en cases.

Raisons communes : `unreadable`, `outside` (hors de l'image, 1 % de tolérance), `degenerate` (longueur nulle),
`no_radius`, `limit` (au-delà de 5 000 murs ou 500 lumières). Un fichier mal formé (taille de la carte, listes) est
refusé avec `map_image_invalid` et le chemin fautif.

## Outil de dessin du Studio (lot 1, MV-3)

Vue « Cartes », section « Murs, portes et lumières » d'une carte. Outils : Sélection, Mur, Porte, Fenêtre, Lumière,
Terrain difficile, Zone d'altitude.

- Tracer : glisser sur la carte. Une extrémité à moins de 12 pixels écran d'une extrémité d'un mur voisin s'y accroche.
- Lumière : un clic la pose (20 ft de lumière vive, 40 ft de pénombre, à ajuster).
- Terrain difficile (lot 4 de la mesure des distances) : glisser trace un rectangle ; un clic sans glisser ne crée rien.
  Une zone se déplace et se supprime comme les autres éléments ; un contour d'une autre forme passe par l'API ou le MCP.
- Zone d'altitude (lot 2 de la hauteur et de l'altitude) : se trace comme le terrain difficile (rectangle glissé) ; sa
  hauteur se règle en mètres dans les propriétés, avec l'équivalent en cases (1 case = 1,5 m), 1,5 m au départ.
- Hauteur des murs : dans les propriétés d'un mur, « Hauteur du mur » (vide : hauteur par défaut) ; « Hauteur par défaut
  des murs » (3 m au départ) se règle pour la carte entière, au-dessus des outils. Une palissade se règle à 1 m.
- Sélection : cliquer un élément (ou son bouton dans la liste) ; le glisser le déplace ; glisser une extrémité la
  déplace et l'accroche. Au clavier, sur le bouton d'un élément : flèches pour déplacer d'un pour cent, Suppr pour
  supprimer.
- Propriétés de l'élément choisi : type, état de la porte, secret, difficulté (MJ seul), rayons, couleur, allumée.
- « Enregistrer les murs » écrit tout d'un bloc (`PUT …/walls`) ; quitter avec des changements non enregistrés demande
  confirmation.

## Détection par l'IA (lot 2, MV-2)

« Détecter les murs » (Studio) ou `POST /universes/{slug}/maps/{map_slug}/walls/detect` : le codex envoie l'image de la
carte à rpg-media (`POST /api/v1/universe-maps/walls`, jeton de service `media:generate` déjà requis par la génération
de cartes), pour le membre qui demande. rpg-media la fait lire par le PC de calcul local (M-LSD sur la GTX 1080, coût
nul, à la demande seulement ; méthode et limites dans `rpg-media/docs/local-gpu.md`). Réponse :
`{map_id, walls, detected: {walls, doors}, provider, model}`, murs au format ci-dessus (portes `closed`).

**Rien n'est enregistré** : ni la carte, ni sa révision ne changent. Le Studio ajoute la proposition au dessin en
surbrillance (rose, mention « proposé »), le créateur la corrige avec les outils de dessin ou l'écarte (« Écarter la
proposition »), puis valide avec « Enregistrer les murs » (`PUT …/walls`, ci-dessus). Une nouvelle détection remplace
la proposition non enregistrée ; les murs déjà dessinés restent, et une proposition posée sur l'un d'eux (extrémités à 1 %
près) est écartée. Le bouton est inactif pendant la détection ; au-delà de 5 000 murs, le reste n'est pas affiché.

Droits : ceux de l'écriture des murs (créateur, co-créateur), jeton utilisateur seulement (un service ou un MJ sans
droit d'édition reçoit `forbidden`, un joueur aussi). Repli : PC de calcul absent, éteint ou à mettre à jour
`wall_detection_unavailable` (503), occupé par une voix, une image ou une autre détection `wall_detection_busy` (503), rpg-media non
configuré ou réponse invalide `service_unavailable` ; le dessin en cours est conservé. Délai d'attente du codex :
180 s. Pas d'outil MCP en v1 (le CDC demande le bouton du Studio).

## Scène 3D (4e source)

Une carte reçue en paquet du kit Blender (CDC « Décors et cartes de combat en 3D », DC-7) a `source: "scene3d"` : ses
murs, portes, fenêtres, lumières, zones d'altitude, terrain difficile et hauteurs sont ceux de la scène, exacts, sans
détection ni dessin. Même modèle, mêmes droits ; un nouveau paquet les remplace tous. Voir [cartes 3D](maps-3d.md).

Une carte importée de Foundry VTT ou d'un fichier Universal VTT affiche son rapport d'import (éléments repris, éléments
ignorés et leurs raisons).
