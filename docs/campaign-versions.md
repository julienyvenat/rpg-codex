# Versions d'univers par campagne (mémoire de campagne, lot 4)

Le CDC « Mémoire de campagne » (MC-12 à MC-15) donne à chaque campagne **sa version** de l'univers : ce qui se passe
en partie (roi tué, PNJ improvisé) n'existe que dans cette version, et l'univers de base ne change que si son créateur
le décide.

## Modèle

Schéma **v9** (`rpg-codex migrate`) :

| Table | Rôle |
| --- | --- |
| `codex_universe_version` | Version d'une campagne : univers interne complet (`universe_id`), univers de base (`base_id`), campagne, campagne d'origine (`source_campaign_ref`, vide = base), auteur et date |
| `codex_version_baseline` | Pour chaque élément de la version, le contenu de la base qu'elle a vu en dernier (copie, remontée, mise à jour acceptée ou refusée) |

La version est créée par copie (entités, relations, positions, index de recherche, révélations déjà faites aux mêmes
joueurs) au rattachement de la campagne. Son identifiant interne, tiré au hasard, n'est jamais exposé : les réponses
parlent de l'univers de base. Le consentement aux embeddings externes reste celui de la base : un retrait vaut
aussitôt pour toutes ses versions.

Dissocier la campagne supprime sa version (contenu, index, révélations) ; un nouveau rattachement repart à neuf.

## Routage

Toute requête qui porte le `campaign_ref` d'une campagne pourvue d'une version est servie par cette version : REST,
MCP, recherche, Studio, aperçu joueur, vérification et « prêt à jouer » (lieu de départ, retrait, tout en MJ seul,
import de notes). Deux exceptions, qui portent sur l'univers de base : les **règles maison** (validées par le MJ de
l'univers, elles valent pour toutes ses campagnes) et les **archives** Markdown, refusées (403) par une campagne qui a
sa version. Sans `campaign_ref` (créateur dans le Studio), on lit et écrit la base.
Les droits restent ceux de l'univers de base ; dans sa version, le MJ autorisé de la campagne peut improviser même
sans `can_edit` sur la base.

Une campagne rattachée avant le schéma v9 lit la base en direct jusqu'à ce qu'une version lui soit donnée : le hub
l'envoie à la prochaine préparation de la partie.

## API

| Route | Qui | Effet |
| --- | --- | --- |
| `POST /universes/{slug}/campaigns` `{campaign_ref, version_from}` | Créateur, MJ de la campagne | `version_from` : `base`, ou `campaign/…` d'une campagne précédente du même univers dont il est MJ (MC-13 ; si elle n'a pas de version, rattachée ou non, elle lisait la base et la base est copiée). Idempotent : une version existante est gardée telle quelle |
| `GET /universes/{slug}/versions` | Créateur | Versions de l'univers, point de départ, nombre de changements propres et de mises à jour de la base en attente |
| `GET /universes/{slug}/version?campaign_ref=` | Créateur, MJ de la campagne | Même vue pour une campagne |
| `GET /universes/{slug}/version/changes?campaign_ref=` | Créateur, MJ de la campagne | Changements de la campagne par rapport à la base (`added`, `modified`, `deleted`, `conflict`) |
| `POST /universes/{slug}/version/promote?campaign_ref=` `{resource_ids}` | Créateur seul | Remonte les changements choisis dans la base (MC-14). Refusé (422) si un élément remonté référence un élément absent de la base |
| `GET /universes/{slug}/version/base-updates?campaign_ref=` | Créateur, MJ de la campagne | Modifications de la base depuis la copie, proposées à la campagne (MC-15) |
| `POST /universes/{slug}/version/base-updates?campaign_ref=` `{resource_ids, decision}` | Écriture dans la version | `accept` applique à la version, `decline` la garde telle quelle ; dans les deux cas l'élément n'est plus proposé tant que la base ne change pas de nouveau |

Joueurs et campagnes sans version reçoivent 404. Rien n'est jamais appliqué d'office à une version.

## Studio

- Bandeau « Version de la campagne … » sur l'écran Univers quand la campagne choisie a sa version.
- « Point de départ de sa version » au moment d'associer une campagne. Par défaut, la campagne lit la base en direct
  jusqu'au lancement de la partie, où le hub lui donne sa version : ce que le créateur prépare avant la première séance
  y figure. On peut aussi copier la base tout de suite, ou repartir de la version d'une autre campagne.
- Écran **Versions** : le créateur voit chaque version et remonte les changements cochés ; le MJ de la campagne accepte
  ou refuse les mises à jour de la base.

## Tests

`tests/test_versions.py` (domaine et REST : roi tué seulement dans sa version, départ de la base ou d'une version,
remontée, propositions, droits, révélations, recherche) et `tests/test_versions_browser.py` (Studio réel, hub et
Chromium).
