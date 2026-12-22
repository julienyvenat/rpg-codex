# Bibliothèque musicale de l'univers (Musique générée en local, lot 2)

CDC « Musique générée en local » v1.1, lot 2 (MG-4, MG-5, MG-10, §9, §13). Quand la bibliothèque libre n'a rien qui
colle, des morceaux instrumentaux sont générés sur le PC de calcul local (rpg-media, `docs/music.md`, lot 1). Le codex
tient la **bibliothèque musicale de l'univers** : chaque version arrive « à écouter », le créateur l'écoute dans le
Studio et la garde ou la rejette. La musique générée **complète** la bibliothèque libre sans la remplacer (MG-1).
Code : `rpg_codex/domain/music.py`, `rpg_codex/core/media.py` (`PreparedMedia.submit_music`, `music_job`,
`music_asset`), vue « Musique » de `studio/studio.js`. Tests : `tests/test_music_library.py`, `tests/test_music_browser.py`
(Chromium).

## Migration 24

Deux tables, créées par `rpg-codex migrate` : `codex_music_request` (demandes et leur job rpg-media) et
`codex_music_track` (morceaux). Avant elle, ces routes répondent `schema_not_initialized`.

## Demande : le codex soumet le job

rpg-media ne laisse lire un job qu'à son demandeur et ne montre pas ses paramètres de génération : **le codex soumet
lui-même** le job `music` (`POST /api/v1/music`, jeton de service `media:generate media:prepare media:read`, `universe_ref` de
l'univers), puis le suit. L'agent de préparation (lot 3) passe donc par le codex, jamais directement par rpg-media.

| Champ | Rôle |
|---|---|
| `description` | Ce que la scène demande (500 caractères au plus), ex. « chant elfique mélancolique » |
| `style` | Style de l'univers (MG-7), facultatif. La partie « son » de la direction artistique n'existe pas encore (YVE-250) : la préparation le tire du ton et du genre de l'univers et de l'ambiance de la scène |
| `scene_id` | Scène d'origine (`scene/…`), facultative |
| `bpm` | Tempo (40 à 220), facultatif |
| `versions` | 2 ou 3 (3 par défaut, MG-6) |

Le codex tire une graine au hasard : redemander la même description donne d'autres versions, c'est « **une autre
version** » (MG-5). Qui demande : l'agent de préparation (service `codex:prepare`, outil MCP) ou une personne qui écrit
dans l'univers (Studio). Au plus **10 demandes en attente** par univers (`conflict` au-delà) : la carte graphique est
partagée. rpg-media absent, PC de calcul non configuré : `service_unavailable`, rien n'est enregistré, **la bibliothèque
libre reste la source** (jamais de blocage). La génération elle-même attend en dernière priorité et jamais pendant une
partie (rpg-media, MG-3).

## Suivi des jobs

À chaque lecture de la bibliothèque (Studio, pupitre de la table, outil MCP), le codex relit au plus 5 jobs en attente,
chacun au plus toutes les 30 s. rpg-media injoignable : la demande reste en attente.

- **Job fini** : chaque version devient un morceau `to_review` (« à écouter ») : titre `<description> — version <n>`,
  durée lue dans l'en-tête du WAV, fournisseur, modèle, licence (`source`, `license` de la provenance rpg-media). Une
  version d'un autre univers est ignorée.
- **Job en échec** : la demande passe `failed` avec le code de rpg-media (`loop_not_found`, `provider_unavailable`…) ;
  le Studio l'affiche et propose de redemander.
- Dans les deux cas, la **scène d'origine repart en préparation** (`reason: music`) : l'agent peut y placer le morceau.

## Écoute et choix (MG-5)

`POST …/music/{id}/decision {expected_revision, status}` : `kept` (gardé), `rejected` (rejeté) ou `to_review`. **Un
humain du Studio seulement** (jeton utilisateur, hors passerelle Claude) ; ni un service, ni la passerelle, ni un outil
MCP (aucun outil ne décide). Garder une version **rejette les autres versions encore « à écouter » de la même demande** ;
le créateur peut revenir sur chaque choix. La scène d'origine repart en préparation.

| Statut | Bibliothèque de l'univers | Pupitre de la table | Studio |
|---|---|---|---|
| `kept` | oui (MG-4) | proposé | écoute |
| `to_review` | oui, marqué « à écouter » (MG-10) | proposé, marqué « à écouter » | écoute |
| `rejected` | non (seulement avec `include_rejected`) | **jamais** : ni listé, ni relayé | écoute |

Un élément préparé qui pointe vers un morceau rejeté n'est plus relayé non plus (`GET …/prepared/{id}/media/{n}` : 404).

## Visibilité

La bibliothèque est « MJ seul » : descriptions et scènes d'origine peuvent annoncer la suite. Lecture en vue MJ complète
(créateur, co-créateur, MJ autorisé, service délégué de la campagne comme la table) ou par l'agent de préparation ; un
joueur reçoit `forbidden`, en REST comme en MCP. La bibliothèque appartient à l'univers de base : une campagne qui joue sur
sa version de l'univers lit celle de la base. Les fichiers sont relayés comme les médias préparés (le navigateur ne reçoit
ni jeton ni adresse rpg-media).

## Interfaces

REST (préfixe `/api/v1/universes/{slug}`) :

| Route | Rôle |
|---|---|
| `GET /music?scene_id=&include_rejected=` | `{items: [morceau], requests: [demandes pending ou failed]}` ; gardés, puis à écouter, puis rejetés |
| `POST /music/requests` (202) | Nouvelle demande ou autre version |
| `POST /music/{id}/decision` | Garder, rejeter, remettre à écouter (humain du Studio) |
| `GET /music/{id}/file` | Fichier relayé depuis rpg-media (`Cache-Control: no-store`) ; un rejeté, pour un humain seulement |

Morceau : `{id: music/<12 hex>, request_id, asset_ref, title, description, style, scene_id, duration_seconds, version,
version_count, provider, model, license, status, decided_by, decided_at, revision, created_at, updated_at}`.

MCP : `list_universe_music` (vue MJ ou `codex:prepare`) et `request_universe_music` (`codex:prepare` seulement).
`get_preparation_material` d'une scène contient aussi `music`, la bibliothèque sans les rejetés (lot 3 : chercher avant
de demander).

## Configuration

| Variable | Défaut | Rôle |
|---|---|---|
| `CODEX_MEDIA_ORIGIN`, `CODEX_HUB_SECRET_FILE` | absents | Déjà utilisés par le Studio ; sans eux, demander répond `service_unavailable` |
| `CODEX_MUSIC_PROVIDER` | `default` | `default` (PC de calcul local) ou `fake-music` (piles de test sans carte graphique) |

## Hors de ce lot

Demande par la préparation et placement du morceau dans la scène (lot 3, rpg-gm-agents) ; recette et passage de démo
(lot 4) ; chansons (lot 5). Les morceaux ne font pas partie de l'archive Markdown de l'univers (les fichiers restent dans
rpg-media).
