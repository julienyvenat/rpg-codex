# Murs, portes, fenêtres et lumières des cartes (lots 0 et 1)

CDC « Murs, portes, vision et éclairage » (v1.0), lot 0 (modèle, import, MV-1 et MV-4) et lot 1 (outil de dessin du
Studio, MV-3). Le codex enregistre les murs et les lumières avec chaque carte ([cartes](universe-maps.md)) ; la table
(lot 3) calculera ce que voit chaque personnage. Code : `rpg_codex/domain/maps.py`, vue « Cartes » du Studio. Tests :
`tests/test_walls.py`, `tests/test_walls_browser.py`.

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

Au plus 5 000 murs et 500 lumières par carte.

## Qui voit quoi

Le créateur, ses co-créateurs, le MJ autorisé et les comptes de service délégués (table, MJ IA) lisent `walls` et
`lights` complets. **Un joueur ne les reçoit jamais** (REST, MCP, liste ou carte seule) : ni mur, ni porte, ni lumière,
ni secret, ni difficulté. La table lui enverra seulement ce que voit son personnage (MV-27, MV-28). Le rapport d'import
est dans `origin`, également réservé au créateur et au MJ.

## Écrire

`PUT /universes/{slug}/maps/{map_slug}/walls` ou l'outil MCP `set_map_walls` :
`{expected_revision, walls?, lights?}`. Chaque liste fournie remplace l'ancienne ; un champ omis ne change pas. Mêmes
droits que les autres écritures de carte. Erreurs : `validation_error` avec un chemin exploitable (`walls.2.c`,
`walls.1.id` en double, `walls.0.door` sur un mur, `lights.0.dim` inférieur à `bright`), `conflict` sur une révision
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

Vue « Cartes », section « Murs, portes et lumières » d'une carte. Outils : Sélection, Mur, Porte, Fenêtre, Lumière.

- Tracer : glisser sur la carte. Une extrémité à moins de 12 pixels écran d'une extrémité d'un mur voisin s'y accroche.
- Lumière : un clic la pose (20 ft de lumière vive, 40 ft de pénombre, à ajuster).
- Sélection : cliquer un élément (ou son bouton dans la liste) ; le glisser le déplace ; glisser une extrémité la
  déplace et l'accroche. Au clavier, sur le bouton d'un élément : flèches pour déplacer d'un pour cent, Suppr pour
  supprimer.
- Propriétés de l'élément choisi : type, état de la porte, secret, difficulté (MJ seul), rayons, couleur, allumée.
- « Enregistrer les murs » écrit tout d'un bloc (`PUT …/walls`) ; quitter avec des changements non enregistrés demande
  confirmation.

Une carte importée de Foundry VTT ou d'un fichier Universal VTT affiche son rapport d'import (éléments repris, éléments
ignorés et leurs raisons).
