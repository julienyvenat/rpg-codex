# Identité des PNJ et des types de créatures

CDC « Identité visuelle et sonore des PNJ et monstres » v1.0, lots 2 et 4 (ID-1 à ID-5, ID-8, ID-10). Code :
`rpg_codex/domain/identities.py` (règles), table `codex_npc_identity` (migration 14). Tests : `tests/test_npc_identity.py`,
`tests/test_identity_browser.py` (Chromium).

## Bloc identité

Une identité appartient à l'univers de base (jamais à une version de campagne) et porte sur :

- un PNJ : `npc/<slug>` ;
- un type de créature : `monster/<slug>`, pour `rules:monster/<slug>` de l'édition de l'univers. Il n'a pas de fiche :
  le Studio liste les types utilisés par les stat blocks des PNJ et par les rencontres, et on peut en ouvrir d'autres.

Trois volets, chacun `{description, candidates, confirmed, confirmed_by, confirmed_at}` et un état `none`, `proposed`
(des candidats attendent) ou `confirmed` :

| Volet | Candidat (`media:asset/…` + ce qu'il faut pour le refaire) |
|---|---|
| `portrait` | `prompt`, `seed`, `model`, `provider` |
| `voice` | extrait de référence, `transcript` obligatoire, `lang`, `model`, `seed`, `params` |
| `cry` | son de banque ou import, `title`, `license` obligatoire `{source, license, attribution, url?}` |

Plus `speaks` (le PNJ ou le type parle ; sinon il a un cri) et les **répliques fétiches** `lines` :
`{key, text, asset_ref?, voice_asset_ref?}` (clés du CDC `greeting`, `farewell`, `threat`, `refusal`, `bargain`, `fear`,
`thanks`, `anger`, `rumor`, `dont_know`, ou clé libre). L'état d'une réplique se déduit : `ready` (enregistrée avec la voix
utilisée : celle du PNJ, sinon celle de son type), `stale` (enregistrée avec une ancienne voix), `text_only`. Les **répliques de scénario** restent des éléments
préparés `npc_line` des scènes ([préparation](preparation.md)) ; la vue MJ de l'identité les liste (`scenario_lines`).

Le portrait porte aussi `token` : son **jeton détouré** pour la battlemap (ID-12, CDC v1.2),
`{asset_ref, of, source: cutout|upload, model?}`, où `of` est le portrait confirmé dont il est tiré.

`effective` donne, volet par volet, ce que la table utilisera : le choix confirmé du PNJ, sinon celui de son type de
créature (`from` indique l'origine). `speaks` s'hérite de la même façon ; par défaut un PNJ parle.

## Cycle de vie

1. **Proposer** (`propose`) : l'architecte de rpg-gm-agents (jeton de service, scope `codex:prepare`) ou un rédacteur de
   la vue complète ajoute 1 à 5 candidats à un volet (10 gardés au plus). Le créateur peut aussi importer son propre
   fichier depuis le Studio (portrait PNG/JPEG, voix ou cri WAV/MP3 avec sa source et sa licence) : il devient un candidat.
2. **Confirmer** (`confirm`, ID-3) : **seul un humain**, depuis le Studio (REST, jeton utilisateur, hors passerelle
   Claude). Aucun outil MCP ne confirme. Les autres candidats sont écartés. Confirmer une voix met en file la tâche
   `npc_lines` (répliques fétiches à réenregistrer) et les scènes où le PNJ figure (répliques de scénario). La voix d'un
   type de créature fait de même pour chaque PNJ qui la reprend faute de voix propre. Confirmer un portrait demande à
   rpg-media sa version sans fond (rembg sur le PC de calcul local, `POST /api/v1/preparation-assets/{id}/token`) et la
   range dans `portrait.token` ; PC éteint ou à mettre à jour, la confirmation reste, sans jeton. Le créateur refait le
   jeton (`POST …/token`) ou le remplace par son fichier PNG/JPEG (`POST …/token/upload`). Un nouveau portrait confirmé
   efface l'ancien jeton.
3. **Relancer** (`update` avec `relaunch`) : le créateur précise la description d'un volet et la tâche de génération
   repart (`npc_portrait`, `npc_voice` ou `creature_cry` de la [liste de tâches](universe-chat.md)). Le choix confirmé
   reste en place, consultable, jusqu'à la confirmation d'un nouveau candidat (ID-4).
4. **Répliques** (`lines`) : l'architecte écrit textes et audios ; un humain qui change un texte en retire l'audio et remet
   `npc_lines` en file.
5. **Portrait animé** (ID-14, CDC v1.2) : après chaque écriture des répliques et chaque confirmation d'un portrait, le
   codex soumet à rpg-media (`POST /api/v1/animations`, son jeton `media:generate media:prepare media:read`) l'animation
   de chaque réplique prête (enregistrée avec la voix actuelle) d'un PNJ au portrait confirmé, le sien ou celui de son
   type (pour un type, chaque PNJ qui en reprend le portrait). rpg-media la fait la nuit, jamais pendant une partie
   (dernière priorité). La réplique garde `animation` : `{job_ref, of (portrait animé), audio (audio animé),
   asset_ref? (la vidéo), failed?}` ; `animated` (calculé) vaut vrai quand l'animation, faite ou en cours, correspond au
   portrait confirmé et à l'audio actuels. Le relais `media/animation/<clé>` lit le job chez rpg-media tant que la
   vidéo manque et garde sa référence une fois faite ; en attente, 404 ; en échec (visage introuvable…), `failed` et
   `animated` faux. Les mêmes répliques réécrites ne redemandent rien ; un nouvel audio ou un nouveau portrait, si.
   rpg-media injoignable ou sans PC de calcul : rien n'est bloqué, la réplique reste lue avec le portrait fixe, la
   prochaine écriture réessaie. `CODEX_ANIMATION_PROVIDER` : `default` (PC de calcul) ou `fake-animation` (piles de
   test sans carte graphique). Seules les répliques fétiches sont animées : les répliques de scénario gardent le
   portrait fixe.

Supprimer le PNJ supprime son identité ; annuler cette suppression depuis le journal de l'IA rend la fiche, pas son
identité (à reproposer et confirmer). `GET /tasks/material` et la préparation des scènes (`identities`) donnent à
l'agent le bloc complet (descriptions, voix confirmée).

## Visibilité (ID-2)

Descriptions, prompts, transcriptions et répliques sont « MJ seul ». Un joueur ne reçoit que
`{"owner_id", "has_portrait"}`, et seulement pour un PNJ dont la présence lui est révélée dans sa campagne ; il ne peut
relayer que le portrait confirmé (`media/portrait/confirmed`) et son jeton détouré (`media/portrait/token`). Un type de créature n'a rien à révéler (404). La
projection « Prévisualiser joueur » (`view=player`) rend la même réponse. Le MJ IA d'une campagne (service délégué en
lecture) lit le bloc complet pour faire parler le PNJ.

## REST (préfixe `/api/v1/universes/{slug}`)

| Route | Rôle |
|---|---|
| `GET /identities` | PNJ et types de créatures, état de chaque volet, `inherited`. Vue complète. |
| `GET /identities/{npc\|monster}/{name}` | Bloc identité (vue MJ) ou projection joueur. |
| `PATCH /identities/{npc\|monster}/{name}` | `{expected_revision (0 : nouvelle), speaks?, descriptions?, relaunch?}`. |
| `POST /identities/{npc\|monster}/{name}/proposals` | `{facet, description?, candidates}`. |
| `POST /identities/{npc\|monster}/{name}/confirm` | `{expected_revision, facet, candidate_id}` ; humain seulement. |
| `PUT /identities/{npc\|monster}/{name}/lines` | `{lines, retire}`. |
| `GET /identities/{npc\|monster}/{name}/media/{portrait\|voice\|cry\|line\|animation}/{confirmed\|<n>\|<clé>}` | Fichier relayé depuis rpg-media (même voie que les médias préparés) ; `media/portrait/token` : le jeton détouré ; `media/animation/<clé>` : le portrait animé de la réplique (WebM, vue complète seulement). |
| `POST /identities/{npc\|monster}/{name}/token` | Refait le jeton détouré du portrait confirmé ; humain seulement ; PC de calcul indisponible : 503 `token_unavailable`. |
| `POST /identities/{npc\|monster}/{name}/token/upload` | Remplace le jeton par le fichier du créateur (PNG ou JPEG) ; humain seulement. |
| `POST /identities/{npc\|monster}/{name}/upload?facet=…` | Fichier du créateur (`title`, `transcript`, `source`, `license`, `attribution`, `url`) ; droit d'écriture vérifié avant l'envoi à rpg-media. |

## MCP

`get_npc_identity` (`view` gm ou player), `list_npc_identities`, `propose_npc_identity`, `update_npc_identity`,
`set_npc_lines`. Pas de confirmation.

## Archive Markdown (ID-8)

Chaque identité est un fichier `identities/<npc|monster>/<slug>.md` (genre `identity`) : candidats, choix confirmés et
répliques font l'aller-retour. Remplacer une identité qui diffère exige sa révision, annoncée sous le chemin du fichier
dans `required_revisions`. Une archive qui change un choix confirmé n'est acceptée que d'un humain (jeton utilisateur,
hors passerelle Claude), sinon `forbidden`. Les candidats importés sont vérifiés : identifiants uniques, jamais
au-delà du compteur, 10 au plus.

## Cris d'animaux (ID-10)

Les cris viennent des banques de sons de rpg-media (catégorie `cry` : catalogue de MP3 déposés par l'opérateur, par
exemple depuis BigSoundBank, ou Freesound), avec leur source et leur licence, ou d'un MP3 importé par le créateur. Ils
se rattachent au type de créature (`monster/<slug>`) et s'héritent par ses individus nommés.
