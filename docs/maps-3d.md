# Cartes de combat en 3D : réception du paquet (lot 1)

CDC « Décors et cartes de combat en 3D » (v1.0), lot 1 : modèle de carte 3D, réception et vérification du paquet,
stockage de la scène, des ambiances et des calques (DC-1, DC-3 à DC-5, DC-7, DC-14, DC-18 à DC-20, DC-22). Le paquet est
écrit par le kit Blender de rpg-gm-agents, dans le Blender du créateur ; son format est le contrat
`rpg-platform/docs/paquet-carte-3d.md` (v1). La plateforme ne fait aucun calcul 3D et n'ouvre jamais la scène : elle
vérifie, stocke et sert des fichiers. Code : `rpg_codex/domain/maps3d.py`. Tests : `tests/test_maps3d.py` (paquet de
l'essai du lot 0 dans `tests/fixtures/carte3d-salle.zip`).

## Migration 34

Colonnes de `codex_map` : `way` (`2d` ou `3d`), `version` (1 au départ), `author` (membre qui a créé la carte ou envoyé
son dernier paquet), `scene3d` (description 3D, vide pour une carte 2D) ; source `scene3d` admise. Table
`codex_map_file` : fichiers des paquets par carte et par version (chemin, sha256, type, taille, visibilité `all` ou
`gm`, contenu), dans la base comme les images des cartes. Les cartes existantes restent en 2D, version 1, auteur
inconnu. Lancer `rpg-codex migrate` avant de démarrer la nouvelle version.

## Voie, version, auteur (DC-1)

Toute carte porte `way`, `version` et `author` (ce dernier pour le créateur et le MJ seulement). Une carte générée ou
importée est en 2D ; une carte reçue en paquet est en 3D. `version` augmente à chaque paquet accepté ; les fichiers de la
version précédente sont gardés (annulation, prise d'effet à la séance suivante au lot 3), les plus anciens supprimés.
Supprimer une carte garde ses fichiers en base (annulation de la suppression par l'IA) ; ils ne sont plus servis.

## Envoyer un paquet

`POST /universes/{slug}/maps/3d` ou l'outil MCP `import_map_3d` (profil créateur) :
`{package_base64, expected_revision?, visibility?, level?, places?}`. `package_base64` est l'archive zip du dossier écrit
par le kit (`carte.json` à la racine), 48 Mio au plus (corps de la requête borné en conséquence, `map_too_large` au-delà).
L'id et le nom de la carte viennent de `carte.json`.

- Carte absente : créée (visibilité `gm` par défaut, niveau `place` par défaut, lieux placés facultatifs ; au niveau
  `world`, elle devient la carte du monde comme une carte importée). 201.
- Carte présente, **2D de secours comprise** : remplacée avec `expected_revision` (sans elle : `conflict` `map_exists`) ;
  nom, image, murs, lumières, zones d'altitude, terrain difficile et description 3D suivent le paquet ; lieux placés,
  zones et visibilité restent. 200.
- Droits : ceux des autres écritures de carte (créateur, co-créateurs). Un contributeur ne peut pas envoyer de paquet
  (il propose élément par élément) ; un MJ sans droit d'édition, un joueur ou un service non plus.
- Une écriture de l'IA est journalisée : l'annuler supprime la carte créée, ou rétablit la version d'avant, image 2D
  comprise. Un paquet remplace la carte en entier : il ne passe pas par l'avant / après d'une carte corrigée à la main.

L'image de la carte (`GET …/image`) est la première ambiance du paquet : les lecteurs d'aujourd'hui (table, Studio,
télé) l'affichent sans changement.

### Adresse d'envoi à usage unique (YVE-557)

La passerelle Claude borne chaque requête à 256 Kio : l'IA ne transporte jamais le zip. Elle demande une adresse, et le
zip y est envoyé directement (curl).

- `POST /universes/{slug}/maps/3d/uploads` ou l'outil MCP `request_map_3d_upload` : `{expected_revision?, visibility?,
  level?, places?}`. Mêmes droits que l'envoi ci-dessus. Rend `upload_id`, `upload_url` (origine du Studio +
  `/api/v1/map-uploads/<secret>`), `method` `PUT`, `content_type`, `max_bytes`, `expires_at` (10 min). 30 envois gardés au
  plus par membre (en attente, en réception ou relisibles), 500 en tout, les plus vieux résultats et les adresses expirées cédant la place
  (`rate_limited`). Un envoi annoncé ou lu au-delà de 48 Mio : `map_too_large`.
- `PUT /api/v1/map-uploads/{secret}` : le zip brut, sans jeton ; mêmes vérifications et mêmes réponses que `POST …/maps/3d`,
  au nom du membre, dont les droits sont revérifiés. L'adresse est consommée dès le début de l'envoi : réutilisée,
  expirée ou inconnue, `not_found`. Réception bornée à 10 min (`bad_request` au-delà, ou si le client coupe).
- `GET /universes/{slug}/maps/3d/uploads/{upload_id}` ou l'outil MCP `get_map_3d_upload`, pour le seul membre qui a
  demandé l'adresse et tant qu'il garde ses droits : `state` `waiting`, `receiving`, `expired`, `done` (`map`) ou
  `refused` (`error` : code et `details`). Relisible une heure.
- Le secret n'est gardé que haché, n'apparaît dans aucun journal (route journalisée par son gabarit) et l'adresse ne porte
  aucun jeton du membre.

## Vérification avant stockage (§7, §11)

Tout est vérifié avant la moindre écriture ; un refus rend `map_package_invalid` (422) avec la liste des manques
(`details` : chemin, problème ; par MCP seulement, l'enveloppe REST reste scellée) et **ne change rien**.

| Problème | Quand |
|---|---|
| `not_a_zip`, `too_many_files` | archive illisible, plus de 4 000 fichiers |
| `path_unsafe` | chemin absolu, `..`, `\`, `:`, segment vide (désigné `archive.<rang>`, le nom n'est pas renvoyé) |
| `duplicate_file`, `encrypted`, `compression`, `unreadable`, `too_large` | entrée en double, chiffrée, compressée autrement qu'en « stored » ou « deflate », illisible ; scène de plus de 48 Mio, image de plus de 16 Mio, `carte.json` de plus de 4 Mio, refusés sur la taille annoncée avant la lecture, puis sur la lecture bornée (`map_too_large` au-delà de 96 Mio décompressés en tout, fichiers refusés compris) |
| `missing_file` | fichier annoncé dans `carte.json` absent de l'archive, ou `carte.json` absent de la racine |
| `unlisted_file` | fichier de l'archive absent de `carte.json` |
| `sha256_mismatch` | empreinte fausse |
| `wrong_type`, `image_size` | ambiance qui n'est pas un WebP de la taille de l'image, calque ou rendu de contrôle qui n'est pas un PNG, image qui ne se décode pas ou dépasse 8 192 px / 40 Mpx, calque plus grand que l'image de la carte, plus de 256 Mpx d'images dans le paquet (lus dans les en-têtes, avant tout décodage), scène qui n'est pas un fichier Blender (en-tête seulement) |
| `manifest_invalid`, `wrong_path`, `unknown_ambiance`, … | `carte.json` hors du format v1 (chemin du champ) ; murs, lumières et zones refusés comme pour `set_map_walls` |

Un paquet refusé pour une carte existante laisse la carte telle quelle (contenu, image, fichiers, révision) ; le refus
est noté dans son `origin.last_rejected` (`at`, `by`, `problems`), lu par le créateur et le MJ (bilan au lot 3).

## Vérifications à la réception, sans bloquer (DC-14)

Le codex refait ses propres contrôles (il ne se fie pas à ceux du kit, gardés à part dans `kit_controls`) ; les manques
vont dans `scene3d.report` `{checked_at, controls: [{code, element, detail}], total, kit_controls}` (500 lignes au plus) :

| Code | Contrôle |
|---|---|
| `echelle` | l'image ne fait pas `cells × cell_px`, ou `cell_m` ne vaut pas `distance_per_cell` (1 pied = 0,3 m) |
| `mur_ouvert` | extrémité de mur, porte ou fenêtre qui ne touche ni un autre segment ni le bord (tolérance 0,1 case) |
| `murs_non_verifies` | murs trop nombreux ou trop serrés : le contrôle précédent s'arrête après 2 millions de comparaisons |
| `ambiance_manquante` | ambiance `jour`, `crepuscule` ou `nuit` absente du paquet |
| `porte_non_alignee` | extrémité de porte hors d'un coin de case |
| `porte_sans_calque`, `calque_sans_porte`, `etat_manquant` | porte sans calque, calque de porte sans porte, porte sans état `closed` ou `open` |
| `etat_initial` | élément sans un et un seul état de départ |
| `calque_invalide`, `calque_incomplet`, `calque_taille` | emprise vide, ambiance sans fichier, PNG qui n'a pas la taille de son emprise |
| `secret_visible` | calque qui montrerait un secret à un joueur : élément `gm` marqué `all` (rendu `gm`), calque d'une porte secrète non marqué `secret` (rendu `secret`) |
| `secret_incoherent` | calque `secret` dont la porte n'est pas secrète (le calque reste secret) |
| `aucun_mur`, `droits_non_declares` | carte sans mur, droits non déclarés |

## Lecture et rôles (DC-3, DC-18 à DC-20)

La vue d'une carte 3D porte `scene3d` :

- créateur, co-créateurs, MJ autorisé, comptes de service délégués (table, MJ IA) : `grid`, `image`, `ambiances`
  (`name`, `url`, `sha256`, taille), `layers` (élément, type, id, état, départ, emprise, visibilité, secret, fichier par
  ambiance), `kit`, `scene` (`url`, `sha256`, taille), `control_render`, `rights`, `report` ;
- joueur (et `projection=players`) : `grid`, `image` et le nom et la taille des `ambiances` ; aucune adresse de fichier,
  aucun calque (leur emprise placerait les portes et éléments d'une pièce inexplorée), ni la scène, le rendu de contrôle,
  le rapport, les droits ou l'auteur. La table, qui tient le brouillard, lui sert l'image et les calques qu'il voit
  (`rpg-table/docs/maps-3d.md`, YVE-563).

`GET /universes/{slug}/maps/{map_slug}/files/{chemin}` sert un fichier de la version courante (mêmes en-têtes que
l'image : `no-store`, `ETag`, `nosniff` ; `scene.blend` en pièce jointe), au créateur, au MJ et aux services délégués.
Un joueur (ou `projection=players`) reçoit `not_found` pour tout fichier, ambiances comprises : l'image complète montre le
non-exploré et la pièce derrière une porte secrète. Pour la même raison, `GET …/image` d'une carte 3D lui répond
`not_found` (son `image_url` reste dans la vue), sauf sur une carte de région ou du monde à zones, voilée hors des terres
connues comme une carte 2D (MO-2). Une carte 2D de combat n'a pas encore cette règle.

## Droits sur les modèles et textures (DC-22)

`scene3d.rights` `{declared, by, at}` garde la déclaration du paquet, le membre qui l'a envoyé et la date ; un paquet
sans déclaration est accepté et signalé (`droits_non_declares`).

## Région et cartes découpées (lot 4, DC-11)

- **Carte de région** : un paquet dont `carte.json` porte `map.level: "region"` (kit lancé avec `--region`) crée une
  carte de niveau `region` (le `level` de l'envoi l'emporte, par exemple `world` pour en faire la carte du monde). Le
  niveau du paquet ne sert qu'à la création : une carte remplacée ne change de niveau qu'avec `level` à l'envoi.
  **Niveau effectif** d'un envoi : `level` de l'envoi, sinon celui de la carte remplacée, sinon celui du paquet. Une
  carte dont le niveau effectif est `region` ou `world` n'a pas les contrôles propres au combat (`aucun_mur`,
  `ambiance_manquante`), qu'une carte de combat garde même remplacée par un paquet marqué région ; sa grille
  (cases de 100 m par exemple) donne son étendue en mètres. Zones, lieux et connaissance du groupe : comme toute carte
  de région ([carte du monde](universe-maps.md#carte-du-monde-et-voyages-lot-0)).
- **Carte de combat découpée dans la région** (`--decoupe` du kit) : `carte.json` porte `region: {map_id, bbox}`,
  l'emprise de la carte sur l'image de la carte de région, en fractions. Une emprise vide ou hors de [0, 1], un `map_id`
  mal écrit ou `region` sur une carte dont le niveau effectif n'est pas `place` sont refusés (`map_package_invalid`,
  noté dans `origin.last_rejected` d'une carte existante), par `POST …/maps/3d` comme par une adresse d'envoi. Le lien est gardé dans
  `scene3d.region` et rendu au créateur et au MJ seulement (jamais dans la projection joueur) ; il ne crée pas de zone
  sur la carte de région (les zones cliquables restent dessinées par le créateur, avec la connaissance du groupe).
- **Contrôles, sans bloquer** (rapport de la carte découpée, à la réception) :

| Code | Contrôle |
|---|---|
| `region_inconnue` | la carte de région n'existe pas (encore) dans l'univers, ou c'est la carte elle-même |
| `region_niveau` | la carte visée est un lieu (`place`) : une carte de combat se découpe dans une région (ou le monde) |
| `region_sans_scene` | la carte de région est en 2D : pas d'étendue en mètres à comparer |
| `decoupe_incoherente` | la largeur ou la hauteur de l'emprise, en mètres sur la carte de région, diffère de plus d'une case de celle de la grille de la carte découpée (`detail` : `bbox_m`, `grid_m`) |

  Le contrôle est fait à la réception de la carte découpée : une carte de région envoyée ou changée ensuite ne le
  relance pas (renvoyer la carte découpée). Les intérieurs (donjons, bâtiments) ont leur propre scène, sans `region`.

## Liste de tâches, bilan et séance suivante (lot 3, DC-14, DC-15, DC-17)

- **Cartes à construire** (DC-15) : `GET /universes/{slug}/tasks` et `get_universe_tasks` listent des tâches `map_3d`
  (filtre `kind=map_3d`) : chaque **carte encore en 2D**, 2D de secours comprise (`todo`, `result` `{way, version, level}`) ;
  chaque **carte 3D dont le dernier paquet a été refusé** (`error`, `error_code` `map_package_invalid`, jusqu'au paquet
  accepté suivant) ; chaque **lieu d'une scène placé sur aucune carte** (`todo`, cible le lieu). Une carte 3D reçue est
  `ready`. Ces tâches n'ont pas de file (l'IA du créateur les traite avec le guide et le kit) : « Lancer » n'y touche pas.
- **Bilan** (DC-14) : `GET /universes/{slug}/dashboard` ajoute un manque `map.<contrôle>` par carte et par code du rapport
  (`scene3d.report`), gravité `suggestion`, élément la carte (`entity_type` `map`), message en/fr
  (« Carte « Crypte » : une porte n’est pas alignée sur la grille. », « (×3) » s'il y en a plusieurs), et `map.package_rejected`
  (`important`) tant que le dernier paquet est refusé. Règles de calcul : version 3.
- **Prise d'effet à la séance suivante** (DC-17, option B : pas de signal de séance) : le hub rappelle `POST
  /universes/{slug}/campaigns` à chaque préparation de partie (idempotent) ; cet appel **épingle**, pour la campagne, la
  version de chaque carte (`codex_campaign_maps`). Lu avec `campaign_ref` (`list_maps`, `get_map`, image, fichiers), une
  campagne épinglée voit la version épinglée : une **nouvelle version** reste invisible (le contenu d'avant est gardé dans
  `codex_map_snapshot`, ses fichiers dans `codex_map_file`), une **carte 3D neuve** n'existe pas (`not_found`) ; une carte 2D
  neuve ou modifiée à la main est visible tout de suite. Le `POST` suivant ré-épingle, libère les versions que plus aucune
  campagne ne joue (`DELETE …/campaigns/{slug}` aussi). Sans `campaign_ref`, ou pour une campagne jamais rattachée, on
  sert la dernière version.
  **Limite admise** : « Réessayer » la préparation d'une partie déjà en cours rappelle le `POST` et ré-épingle en pleine séance.
- **Carte 2D de secours** (DC-16) : enregistrée par la préparation de rpg-gm-agents quand une scène approche sans carte
  (la plateforme ne sait pas qui a Blender : « sans carte » suffit). Elle est une carte 2D comme une autre (tâche `map_3d`
  à faire) et le paquet 3D de même id la remplace (`expected_revision`).
  - `PUT /universes/{slug}/fallback-maps/{location_slug}` et l'outil MCP `store_fallback_map`, corps `{asset_ref, name?}` :
    **scope de service `codex:prepare` seulement** (membre, MJ, joueur, service sans ce scope : `forbidden`).
  - `asset_ref` : image vue du dessus déjà produite par rpg-media **pour cet univers** (lue avec `media.file`, un asset d'un
    autre univers est `not_found`). Crée `map/<slug du lieu>` : source `generated`, niveau `place`, visibilité `gm`, lieu au
    centre (0,5 ; 0,5), auteur vide, `origin.fallback = true`, provenance « ai ».
  - Ne remplace jamais rien : lieu déjà placé sur une carte de niveau `place` (un lieu seulement sur la carte du monde ou d'une région n'a pas de carte de combat) ou id déjà pris (ou supprimé, un id n'est jamais réutilisé) →
    `200 {"status": "skipped", "reason": "location_has_map" | "map_exists"}`, sans écriture ni lecture de l'image. Rejouer
    l'appel est donc sans effet. Créée : `{"status": "stored", "map": …}`.
  - `get_preparation_material` d'une scène porte `location_map` : l'id de la carte qui place son lieu, sinon `null` (la
    préparation n'écrit une 2D de secours que dans ce second cas).
  - Une carte créée en cours de séance reste vue des campagnes (voir ci-dessus) même si le paquet 3D la remplace ensuite.

## Migration 35

Tables `codex_campaign_maps` (`campaign_ref`, `universe_id`, `pins` `{carte: version}`, `pinned_at`) et `codex_map_snapshot`
(contenu d'une version épinglée puis remplacée : `fields`, `image`). Lancer `rpg-codex migrate`.

## Hors de ce lot

Affichage à la table (lot 2). Notés pour plus tard : envoi d'un gros paquet sans faire passer le base64 par l'IA (adresse d'envoi à usage unique) ; lecture de la
scène par MCP pour un co-créateur ; copie des fichiers 3D avec l'univers (DC-21) ; images en plusieurs tailles (§7).
