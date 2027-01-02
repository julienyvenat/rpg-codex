# API REST v1

Documentation interactive `/api/docs`, contrat `/api/openapi.json`. Les routes
`/api/v1` adaptent exclusivement AccessService. Les chemins prennent les slugs
séparément du type ; les identifiants dans les corps restent `universe/coast`,
`location/port`, `campaign/a`, etc. Les routes de la section REST de spec-v1 sont
implémentées, avec `/universes/{slug}/reorder` pour ordonner actes/scènes et
`GET/PUT /universes/{slug}/embedding-consent` réservé au propriétaire.

Les entités POST ont un schéma discriminé par type et des données typées. PATCH
requiert expected_revision, DELETE d'entité/relation le query expected_revision.
Les listes admettent lang=en|fr, limit=1..200, offset>=0 ; entités/recherche
admettent types et tags répétés. Relations admet source_id, target_id et kind,
filtrés sur la projection autorisée avant total/pagination. Les paramètres inconnus,
doublons scalaires, booléens différents de true/false et nombres non canoniques
sont refusés. Aucun champ absent de la projection joueur n'est ajouté à la réponse.
Vue `view=bilingual` réservée aux éditeurs, `resolve_rules=true` résout uniquement
les références présentes dans cette projection. Source légale reste inchangée.

Authentification : Bearer JWT vérifié ou session SSO opaque. La présence d'un
header Authorization vide ou malformé produit 401, même avec une session valide.
Chaque mutation par cookie nécessite Origin exactement égal à CODEX_UI_ORIGIN et
X-CSRF-Token obtenu par GET /auth/me. Les scopes sont codex:read/write/reveal ;
recherche/export utilisent read et import utilise write. Membership actuel et
politiques de visibilité sont ceux d'AccessService. Aucun paramètre de restauration
interne ni fournisseur/upstream configurable par un client.

Credential membership, mode recommandé : CODEX_HUB_SECRET_FILE (fichier privé 0600,
secret ASCII de 32 à 128 caractères du client hub `codex`, qui doit avoir le grant
`rpg-hub: [hub:membership]`). Codex appelle `POST /api/v1/auth/service-token`
({service: codex, secret, audience: rpg-hub, scopes: [hub:membership]}), met le jeton
en cache jusqu'à 30 s avant expiration (une seule émission concurrente), attend 5 s
après un échec (Retry-After respecté pour un 429) et 300 s après un 401/403 sauf si
le fichier de secret change. Le secret n'est jamais journalisé ni placé dans une
erreur. Si le secret et le fichier de jeton sont configurés, le secret l'emporte.

Repli (rétrocompatibilité) : sans CODEX_HUB_SECRET_FILE, le service lit le credential
depuis CODEX_HUB_MEMBERSHIP_TOKEN_FILE :
fichier régulier privé (permissions 0600), sans symlink, au plus 16 Kio, relu lors
de chaque vérification pour permettre la rotation. Le token de service doit avoir
l'audience hub et scope hub:membership. CODEX_HUB_ORIGIN configure l'origine hub
HTTPS (HTTP loopback seulement en développement). X-Request-ID UUID est propagé
au hub, retourné dans chaque réponse et dans l'enveloppe d'erreur. Le token ne
figure ni dans OpenAPI, ni dans les réponses, ni dans repr(Settings).

CODEX_DATABASE_URL reste optionnelle : santé/docs/SSO démarrent sans connexion
métier. Une route métier avec DB absente, indisponible ou non migrée donne 503.
`rpg-codex migrate` reste une opération explicite ; HTTP ne crée aucune table.
Les connexions créées par l'application sont fermées à l'arrêt. Les injections
create_app(access_service=..., membership=..., membership_transport=...) sont
réservées au serveur/tests et absentes des entrées HTTP.

Export GET `/universes/{slug}/export` rend application/zip. Import POST
`/universes/{slug}/import` reçoit le ZIP brut en application/zip, streaming borné
à 20 Mio ; dry_run=true par défaut. Pour appliquer, dry_run=false ; transmettre
X-Expected-Revisions sous forme d'objet JSON id→révision pour les ressources
existantes modifiées. restore_consent=true est le choix explicite du propriétaire.
Le rapport expose aussi politiques/extensions et consentement ignoré ; aucun
token ni index n'est importé. Les limites et validations de docs/markdown.md restent
applicables.

Les erreurs connues, validation et routes absentes emploient la même enveloppe
`{error:{code,message,details:[]},request_id}`. Elles n'incluent jamais corps,
valeurs rejetées, texte upstream ou traces. Cache-Control: no-store est systématique ;
WWW-Authenticate et Retry-After des erreurs sont conservés.

Chaque réponse 5xx laisse dans les journaux un événement `service_error` (WARNING)
avec le `request_id`, `status`, `code`, `origin` (module:fonction du codex qui a
levé l'erreur, ex. `rpg_codex.api.routes:prepared_media` quand CODEX_MEDIA_ORIGIN
manque) et `cause` (type de l'exception d'origine, ex. `ConnectError`). Jamais
son message ni une valeur reçue.

## Marchand préparé par la créatrice (CDC Butin, BU-15)

| Route | Rôle |
|---|---|
| `POST /universes/{slug}/prepared/merchants` | Corps : `owner_id` (une scène) et les données d'un marchand (`name`, `kind`, `settlement`, `stock`, `haggle_dc`, `buys`). 201 : élément `merchant` `ready`, `origin: creator`, `corrected: true`. `?campaign_ref=` : écrit dans la version de la campagne. `codex:write`, vue MJ ; 403 pour un joueur. |
| `DELETE /universes/{slug}/prepared/{element}?expected_revision=N` | Supprime un marchand de la créatrice (204) ; 409 si la révision est périmée ; `validation_error` pour tout autre élément. |

`PATCH /prepared/{element}` le corrige ; `POST /prepared/{element}/regenerate` répond `validation_error`. Voir [préparation](preparation.md).

## Capacités d'univers (`ability`)

`GET /api/v1/universes/{slug}/entities/ability/{slug}?campaign_ref=campaign/a`
avec le jeton de service grant (scope `codex:read`) ; équivalent MCP `get_ability`.
Réf locale `ability/<slug>`, réf longue `codex:ability/<slug>`. Les effets sont
du texte descriptif : aucun moteur d'effet exécutable, characters et gm-agents
interprètent le texte. Les capacités des règles restent côté rules ; ce type ne
couvre que les éléments hors règles. Réponse réelle (jeton MJ, `lang=en`) :

```json
{"id":"ability/night-sight","type":"ability","universe_id":"universe/coast","name":{"text":"Night sight","content_lang":"en"},"body":null,"data":{"kind":"blessing","effect":{"text":"The bearer sees in the dark.","content_lang":"en"},"cost":{"text":"One prayer","content_lang":"en"},"usage":{"max_uses":2,"recharge":"long_rest"},"prerequisites":[{"text":"Initiated of the Lantern","content_lang":"en"}]},"tags":[],"sources":[],"visibility":"gm","field_visibility":{},"revision":1,"created_at":"2026-10-18T08:13:19.733559Z","updated_at":"2026-10-18T08:13:19.733595Z","lang":"en"}
```

## Nouvel univers (lot 4)

Un seul parcours, quatre points de départ, une vérification commune.

| Route | Rôle |
|---|---|
| `POST /universes/from-example` | Corps `UniverseCreate`. Crée l'univers et l'exemple « Côte des lanternes » (lieux, PNJ, faction, lore, objet, scénario avec acte, scènes et indice). Identifiants propres à l'univers (schéma 7 : deux univers d'exemple ont les mêmes identifiants courts), tout en « MJ seul ». |
| `POST /universes/{slug}/notes-import?lang=fr` | ZIP brut `application/zip` (20 Mio, 500 notes de 1 Mio au plus) de notes Markdown libres ou d'un coffre Obsidian. Une note `.md` = une fiche « MJ seul » taguée `import-notes`. Type : front matter `type:` (lieu, pnj, faction, lore, objet, scénario…) sinon nom de dossier (Lieux, PNJ, Factions, Lore, Objets, Scénarios…), sinon lore. Titre : `title`/`name`, sinon premier `# titre`, sinon nom du fichier. `depart: true` désigne le lieu de départ. Dossiers cachés (`.obsidian`), `_modèles`, images et autres fichiers sont listés dans `ignored`. Les identifiants existants ou retirés ne sont jamais réutilisés (suffixe `-2`). |
| `GET /universes/{slug}/readiness` | Minimum jouable : `name`, `rules` (édition), `start_location` (lieu tagué `lieu-de-depart`), `scenario`. Renvoie `done`/`total`, `ready`, une suggestion de lieu (lieu de la première scène, ou lieu unique), le nombre de fiches par type et de fiches éligibles aux joueurs, et `launch_url` (création de campagne du hub, univers et édition préremplis) seulement quand `ready`. Vue complète requise. |
| `PUT /universes/{slug}/start-location` | `{location_id}` : un seul lieu de départ par univers. |
| `POST /universes/{slug}/review/gm-only` | « Tout passer en MJ seul » : fiches et relations repassent en `gm` sans champ éligible, en une transaction. Les révélations existantes deviennent inactives. |
| `POST /universes/{slug}/review/remove` | `{items: [{id, expected_revision}]}` : retire les fiches, l'arborescence de scénario rattachée (actes, scènes, rencontres, indices), leurs relations et révélations, et nettoie les références des fiches gardées (lieu ou PNJ d'une scène, cible d'indice, scène suivante). Tout ou rien ; 409 sur révision périmée. |

Toutes ces écritures exigent `codex:write` et les mêmes droits d'éditeur que les fiches.

## Univers par chat : tableau de bord, tâches, avant / après (lots 3 à 5)

| Route | Rôle |
|---|---|
| `GET /universes/{slug}/dashboard` | Bilan (durée, complexité, niveau) et manques, calculés sans IA ; même résultat que MCP `get_universe_dashboard`. Vue complète. |
| `GET /universes/{slug}/tasks` | Liste de tâches (portraits, voix, images de lieux, scènes, cartes 3D à construire `map_3d`) et avancement ; filtres `kind`, `state`. |
| `POST /universes/{slug}/tasks/launch` | Corps facultatif `{kinds, target_ids, redo_ready}` : remet en file ce qui est à faire ou en erreur. `codex:write`. |
| `GET /tasks/queue`, `GET /universes/{slug}/tasks/material`, `POST /universes/{slug}/tasks/report` | File de l'agent de génération, scope service `codex:prepare`. |
| `GET /universes/{slug}/pending-changes` | Modifications de l'IA en attente (avant / après), filtre `status`. |
| `POST /universes/{slug}/pending-changes/{slug}/decision` | `{decision: accept\|reject}` ; jeton utilisateur éditeur ; 409 si déjà décidée ou obsolète. |
| `GET /universes/{slug}/conversations` | Écritures de l'IA par conversation. |
| `POST /universes/{slug}/conversations/undo` | `{conversation_id, count}` : annule les derniers appels ; 409 `changed_since` si un élément a changé depuis. |
| `POST /universes/{slug}/assistant` | IA intégrée au Studio (lot 7) : `{conversation_id, lang, provider, model, api_key, messages}` relayé à rpg-gm-agents avec le jeton du membre ; créateur et co-créateurs ; 422 `member_key_rejected`, 503 `assistant_unavailable`. |

Règles et contrats : [univers par chat](universe-chat.md).

## Univers par chat : cartes et texte seul (lots 6 et 8)

| Route | Rôle |
|---|---|
| `GET /rule-editions` | Éditions de rpg-rules ; `text_only` marque l'édition `text-only` (système absent). |
| `POST /universes/{slug}/attach-rules` | `{edition_id, expected_revision}` : rattache un système à un univers en texte seul ; rend `to_link`. Le codex le fait aussi seul dès que rpg-rules publie le système ([texte seul](universe-maps.md)). |
| `GET /universes/{slug}/maps` | Cartes de l'univers et lieux placés (vue joueur : cartes `players`, lieux révélés). |
| `POST /universes/{slug}/maps/import` | Carte PNG, JPEG ou WebP (`image_base64`) et lieux placés. 201. |
| `POST /universes/{slug}/maps/foundry` | Scène Foundry VTT (`scene`) et son image de fond (`image_base64`). 201. |
| `POST /universes/{slug}/maps/generate` | Carte générée par rpg-media (`prompt`, `width`, `height`) ; 503 `map_generation_pending` : rappeler à l'identique. 201. |
| `GET /universes/{slug}/maps/{map_slug}`, `GET …/image` | Carte et son image. |
| `PATCH /universes/{slug}/maps/{map_slug}` | `{expected_revision, name?, visibility?, world?, level?}`. |
| `PUT /universes/{slug}/maps/{map_slug}/places` | `{expected_revision, places, remove}` : place, déplace ou retire des lieux. |
| `DELETE /universes/{slug}/maps/{map_slug}?expected_revision=` | Supprime la carte et ses placements. 204. |
| `GET`, `POST /universes/{slug}/random-tables`, `GET`, `PATCH`, `DELETE …/random-tables/{table}`, `GET …/{table}/rules-context` | Tables aléatoires de l'univers, vue MJ seule (un joueur : 403) ; voir [tables aléatoires](random-tables.md). |
| `GET /universes/{slug}/base-random-tables`, `POST …/random-tables/{table}/try` | Tables de base du système (lecture seule) et tirage d'essai du Studio via rpg-rules, vue MJ seule ; voir [tables aléatoires](random-tables.md). |
| `POST /universes/{slug}/random-tables/propose` (202), `POST …/random-tables/proposed` | Proposition des tables par l'IA : demande (tâche `random_tables`), puis enregistrement par l'architecte (`codex:prepare`) ; une table corrigée n'est jamais réécrite. |
| `GET /universes/{slug}/music`, `POST …/music/requests` (202), `POST …/music/{id}/decision`, `GET …/music/{id}/file` | Bibliothèque musicale de l'univers (musique générée) : vue MJ seule, garder/rejeter par un humain du Studio ; voir [musique](music.md). |
| `POST /universes/{slug}/songs` (202), `POST …/songs/{id}/decision` | Chansons du monde du jeu : demande, puis validation des paroles (ou réécriture, abandon) par un humain du Studio avant toute génération ; voir [musique](music.md). |
| `POST /universes/{slug}/maps/uvtt` | Fichier Universal VTT (`uvtt`, image incluse ou `image_base64`) avec murs, portes et lumières. 201. |
| `PUT /universes/{slug}/maps/{map_slug}/walls` | `{expected_revision, walls?, lights?, difficult_terrain?, elevation_zones?, wall_height?}` : remplace les murs, les lumières, le terrain difficile, les zones d'altitude et/ou la hauteur par défaut des murs (outil de dessin du Studio). |
| `POST /universes/{slug}/maps/{map_slug}/walls/detect` | Murs et portes proposés par l'IA (lot 2) ; rien n'est enregistré. 503 `wall_detection_unavailable` / `wall_detection_busy` sans le PC de calcul. |
| `PUT /universes/{slug}/maps/{map_slug}/areas` | `{expected_revision, areas}` : zones de la carte (terres, régions, carte qu'elles ouvrent, connues au départ), d'un bloc (CDC Carte du monde, lot 0). |
| `PUT /universes/{slug}/place-knowledge/{location_slug}?campaign_ref=` | `{state: heard \| visited \| none}` : lieu entendu ou visité par le groupe ; MJ de la campagne seul. |
| `GET …/maps`, `GET …/maps/{map_slug}`, `GET …/image` avec `projection=players&campaign_ref=` | Vue exacte des joueurs de la campagne pour le MJ et la table (télé) ; `…/image` d'une carte de combat (niveau `place`, 2D ou 3D) : `not_found` ; d'une carte 3D du monde ou de région : voilée par ses zones, sinon `not_found` ; `GET …/image?size=512\|1024\|2048` : image réduite pour le téléphone. |
| `POST /universes/{slug}/maps/3d` | `{package_base64, expected_revision?, visibility?, level?, places?}` : paquet d'une carte 3D (zip du kit Blender) ; 201 carte créée, 200 carte remplacée ; 422 `map_package_invalid` (rien n'est changé), 413 `map_too_large` (CDC Décors et cartes 3D, lot 1). |
| `GET /universes/{slug}/maps/{map_slug}/files/{chemin}` | Fichier d'une carte 3D : ambiance, calque, `scene.blend`, `controle.png` ; un joueur (ou `projection=players`) reçoit `not_found` pour tout fichier ; la table lui sert ce qu'il voit (YVE-563). |

Règles et contrats : [cartes et texte seul](universe-maps.md), [murs, portes et lumières](walls.md), [cartes 3D](maps-3d.md).

## Identité des PNJ et des types de créatures (CDC Identité des PNJ, lots 2 et 4)

`/universes/{slug}/identities…` : portrait, voix et cri d'un PNJ (`npc/<slug>`) ou d'un type de créature
(`monster/<slug>`), proposés par l'architecte, confirmés par le seul créateur humain, relancés avec une description plus
précise ; répliques fétiches ; relais des fichiers. Les joueurs ne reçoivent que `has_portrait`. Les tâches `npc_lines`
et `creature_cry` rejoignent la liste de tâches. Règles et routes : [identité des PNJ](npc-identity.md).

## Démo de recette (CDC Parcours jusqu'à la première séance, lot 0)

`GET /demo` : paquet de la démo de recette « Le Phare des Brumes » (univers, fiches, passages par fonctionnalité,
profils des personnages prêts), identique pour tout utilisateur connecté, sans paramètre. Contenu et règles de mise à
jour : [démo de recette](demo.md).

## Effets visuels de combat (CDC Effets visuels de combat, lot 1)

`POST /universes/{slug}/visual-effects/resolve` : effet associé à chaque élément d'une action de combat (sort, action de
monstre, état, arme, objet ou capacité inventés), généré d'après l'école de magie, le type de dégâts et la forme de zone.
Lecture seule. Voir [effets visuels](visual-effects.md).

Studio (lot 4), vue MJ ; écriture par le créateur, un co-créateur ou un MJ délégué `can_edit` :

- `GET /universes/{slug}/visual-effects` : objets et capacités inventés et éléments modifiés, avec leur effet et leur
  origine, et le style « effets » de l'univers ;
- `PUT /universes/{slug}/visual-effects/associations` : modifier l'effet d'un élément (`expected_revision` dès la deuxième
  modification) ;
- `DELETE /universes/{slug}/visual-effects/associations?element=<clé>` : revenir à l'effet généré ;
- `PUT /universes/{slug}/visual-effects/style` : description, rendu et couleurs par thème.

## Direction artistique (CDC Direction artistique par univers, lot 0)

`GET` et `PUT /universes/{slug}/art-direction` : fiche de style de l'univers ; `GET …/art-direction/generation` : sa partie « images », pour rpg-media seulement ; `POST …/art-direction/proposal` : proposition de l'architecte (`codex:prepare`) ; `GET …/art-direction/board/{npc|place|item|music-<n>}` : fichiers de la planche de référence, vue MJ. `GET`, `PUT` et `DELETE /universes/{slug}/style-precisions/{npc|location|scene}/{élément}` : précision de style d'un élément, vue MJ ; `…/art-direction/generation?subject_ref=codex:<type>/<slug>` la rend à rpg-media. Voir [direction artistique](art-direction.md).
