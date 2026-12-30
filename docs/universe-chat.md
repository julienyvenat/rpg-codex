# Univers par chat : tableau de bord, liste de tâches, avant / après, IA intégrée (lots 3 à 5 et 7)

CDC « Créer un univers par chat » v1.0 (validé le 27/11/2026), lots 3, 4 et 5 : UC-8, UC-10, UC-13 à UC-18. Le lot 0
(outils MCP d'écriture, provenance, versions par élément) est décrit dans [MCP](mcp.md). Code : `domain/dashboard.py`,
`domain/tasks.py`, `domain/pending.py`. Tests : `tests/test_universe_chat.py`, `tests/test_universe_chat_browser.py`.

## Migration 12

`rpg-codex migrate` crée trois tables :

| Table | Contenu |
| --- | --- |
| `codex_universe_task` | tâche de génération d'un PNJ (portrait, voix) ou d'un lieu (image), sa file et son avancement |
| `codex_pending_change` | modification de l'IA en attente du créateur : avant, après, écriture à rejouer, décision |
| `codex_write_journal` | écritures de l'IA par conversation, pour les annuler |

Les PNJ et lieux existants des univers de base entrent dans la file des tâches (`reason: migration`). Avant la migration,
le codex fonctionne comme avant : les écritures de l'IA restent directes et les nouveaux outils répondent
`schema_not_initialized`. L'export n'inclut pas ces tables : ce sont des états de travail, pas du contenu d'univers.

## Tableau de bord (lot 3, UC-13 à UC-16)

`universe_dashboard` (MCP `get_universe_dashboard`, REST `GET /universes/{slug}/dashboard`, Studio « Tableau de bord »).
Il est calculé par le codex **sans IA**, à partir du seul contenu stocké : le même univers donne le même résultat quelle
que soit l'IA qui l'a écrit, dans le chat comme dans le Studio. `fingerprint` (sha256 du résultat) le vérifie, et
`summary` donne la phrase du bilan en français et en anglais. Les règles sont publiées dans la réponse (`rules`) et
affichées dans le Studio. Ce sont des ordres de grandeur.

- **Durée** : 30 min par scène, +30 min par rencontre, +5 min par indice, sur tous les scénarios, arrondi à la demi-heure.
- **Complexité** : score = scènes + 2 × embranchements (issues supplémentaires menant à une autre scène) + factions +
  (PNJ + lieux + indices) / 2 + liens / 4, en divisions entières. Moins de 10 : simple ; moins de 30 : moyenne ; au-delà :
  complexe.
- **Niveau conseillé** : pour chaque rencontre, le plus grand facteur de puissance (`cr_value` de rpg-rules) de ses
  créatures, arrondi au supérieur et borné entre 1 et 20. La fourchette va de la rencontre la plus faible à la plus forte.
  Statuts : `known`, `partial` (des créatures sans facteur), `no_encounter`, `rules_unavailable`. Les facteurs sont gardés
  en cache par édition et référence.
- **Manques** : une règle fixe par code (liste complète dans `rules.gaps.codes`), gravité `important` ou `suggestion`,
  message en/fr avec le nom de l'élément. Ils sont triés par gravité, puis l'univers, puis l'identifiant d'élément.
  Exemples : `universe.no_scenario`, `scenario.no_act`, `act.no_scene`, `location.no_npc` (« Trouville n'a aucun PNJ »),
  `location.no_faction`, `faction.no_member`, `scene.no_outcome`. Un lieu est **habité** s'il a une population, contient
  d'autres lieux ou est la terre d'origine d'un peuple. Seuls les lieux habités appellent des PNJ et une faction, et ce qui
  se trouve dans un lieu contenu compte pour son parent (une guilde du port compte pour la ville). Cartes (lot 6) :
  sans aucune carte, un seul manque `universe.no_map` ; dès qu'il y en a une, `location.no_map` pour chaque lieu placé
  sur aucune carte. Version des règles du tableau de bord : 2.

Vue MJ complète uniquement (créateur, co-créateur, MJ autorisé, service délégué) : un joueur reçoit `forbidden`.

## Liste de tâches (lot 4, UC-17 et UC-18)

`universe_tasks` (MCP `get_universe_tasks`, REST `GET /universes/{slug}/tasks`, Studio « Tableau de bord ») liste ce
qu'il reste à générer, avec son état (`todo`, `queued`, `in_progress`, `ready`, `error`) :

| Type | Élément | File |
| --- | --- | --- |
| `npc_portrait`, `npc_voice` | chaque PNJ | file des tâches (ci-dessous) |
| `location_image` | chaque lieu | file des tâches |
| `art_direction` | l'univers : fiche proposée et planche de référence ([direction artistique](art-direction.md)) | file des tâches |
| `scene_preparation` | chaque scène | [file de préparation](preparation.md) existante |

**Déclenchement automatique** : créer un PNJ ou un lieu met ses tâches en file, et créer ou modifier une scène la met en
file de préparation. Une modification de texte ne relance pas un portrait ni une voix : l'identité d'un PNJ reste stable
(CDC Identité des PNJ). « Lancer » (`launch_universe_tasks`, `POST /universes/{slug}/tasks/launch`) remet en file ce qui
est à faire ou en erreur, éventuellement filtré par types ou éléments. Avec `redo_ready`, il refait aussi ce qui est prêt.
Supprimer un élément retire ses tâches. Une version de campagne n'a pas de tâches.

**Agent de génération** (rpg-gm-agents, jeton de service, scope `codex:prepare`, comme la préparation) :
`get_task_queue` (`GET /tasks/queue`) renvoie les tâches dont la `revision` n'est pas traitée, de la plus ancienne à la
plus récente. `get_task_material` (`GET /universes/{slug}/tasks/material`) renvoie le PNJ ou le lieu en vue MJ complète,
son univers et sa race. `report_universe_task` (`POST /universes/{slug}/tasks/report`) prend `request_revision` et
`status` : `in_progress`, `ready` avec `result` (références d'assets rpg-media, 32 Kio au plus) ou `error` avec
`error_code`. Une demande arrivée pendant le travail laisse la tâche en file (`pending`). Un échec sans travail
(`request_revision: 0`) la repasse en fin de file. Le portrait et la voix **confirmés** restent ceux du bloc identité de la
fiche PNJ (CDC Identité des PNJ, lot 2) : cette file déclenche et suit la génération, elle ne confirme rien.

## Avant / après (lot 5, UC-8)

Un élément est **corrigé à la main** quand sa dernière écriture est manuelle (Studio, REST, import) ou qu'il est antérieur
au suivi de provenance. Quand l'IA (outils MCP d'écriture, hors campagne) modifie ou supprime un tel élément :

1. l'écriture est validée comme une écriture directe (mêmes droits et validations), dans une transaction annulée. Une
   écriture invalide est refusée avec ses `details`, comme d'habitude ;
2. elle est mise en attente : `pending_change` dans la réponse (`id`, `status: pending`, message pour l'IA), l'élément
   reste inchangé. Une nouvelle proposition sur le même élément remplace la précédente (`superseded`) ;
3. le créateur choisit dans le Studio (« À confirmer », `GET /universes/{slug}/pending-changes`,
   `POST /universes/{slug}/pending-changes/{id}/decision` `{decision: accept|reject}`). `accept` rejoue l'écriture
   validée, avec la provenance `ai` de la conversation. `reject` garde la version du créateur. Seul un jeton utilisateur
   avec les droits d'écriture décide : jamais un service ni l'IA par MCP (`list_pending_changes` est en lecture seule).

La règle s'applique à toute écriture de l'IA sur l'univers de base, avec ou sans `campaign_ref` (co-créateurs et
services délégués compris). Seule l'écriture dans la version d'une campagne reste directe. Un réordonnancement par l'IA
déplace un élément corrigé à la main sans avant / après, car seule sa position change. Il garde sa provenance manuelle,
et la modification suivante de son contenu par l'IA reste donc retenue.

Si l'élément a changé depuis la proposition, elle devient obsolète (`stale`) : elle ne peut plus être que refusée. Les
éléments écrits par l'IA restent modifiables directement par l'IA (confirmation jamais bloquante, UC-6). Le Studio et
REST ne sont jamais mis en attente.

## Annulation (lot 5, UC-10)

Chaque écriture de l'IA qui porte un `conversation_id` (aussi accepté par `delete_entity` et `delete_relation`) est
journalisée dans sa transaction : contenu et provenance d'avant, révision d'après. Un appel d'outil forme un groupe, qui
est l'unité d'annulation. Une modification acceptée depuis l'avant / après est journalisée dans sa conversation.

- `list_conversation_writes` (`GET /universes/{slug}/conversations`) : conversations et appels, du plus récent au plus
  ancien, annulables ou déjà annulés.
- `undo_conversation_writes` (`POST /universes/{slug}/conversations/undo` `{conversation_id, count: n | "all"}`) défait
  les `n` derniers appels, du plus récent au plus ancien, en une seule transaction. Une création est supprimée, une
  modification ou un réordonnancement retrouve son contenu d'avant, et une suppression recrée l'élément avec son id et sa
  provenance d'origine (sans ses révélations de campagne).
- Si un élément a été modifié depuis par quelqu'un d'autre (à la main ou dans une autre conversation), l'annulation
  s'arrête sans rien changer : `conflict`, `details[0].issue = "changed_since"`.

Le créateur annule depuis le Studio, et l'IA peut le faire à sa demande dans le chat. La création de l'univers lui-même
n'est pas annulable.

## Interfaces

MCP (droits habituels du codex, vue MJ) : `get_universe_dashboard`, `get_universe_tasks`, `launch_universe_tasks`,
`list_pending_changes`, `list_conversation_writes`, `undo_conversation_writes`. Pour l'agent (`codex:prepare`) :
`get_task_queue`, `get_task_material`, `report_universe_task`. Le profil « créateur d'univers » de la passerelle
rpg-gm-agents les expose (`creator_get_universe_dashboard`, etc.).

Studio : « Tableau de bord » (bilan, manques, règles de calcul, liste de tâches et « Lancer ») et « À confirmer »
(avant / après, annulation par conversation).

## IA intégrée au Studio (lot 7, UC-1)

La 2e voie d'accès, pour le créateur qui branche sa propre clé (OpenRouter ou OpenAI) au lieu de son Claude.

- **Studio** : onglet « Assistant IA », réservé au créateur et aux co-créateurs invités, sur l'univers de base. Le membre
  choisit son fournisseur et son modèle (`openrouter/auto` par défaut) et colle sa clé. La clé reste dans la mémoire de
  l'onglet : elle n'est enregistrée ni par la plateforme, ni dans le stockage du navigateur.
- **REST** : `POST /universes/{slug}/assistant` avec `{conversation_id, lang, provider, model, api_key, messages}`
  (40 messages au plus, texte seul). Le codex vérifie le rôle (créateur ou co-créateur, jamais un MJ invité, un joueur
  ou un service), puis relaie à rpg-gm-agents (`POST /api/v1/studio/assistant`) avec le **jeton utilisateur du
  membre** (celui de sa session Studio ou de son en-tête Bearer). Réponse : `{reply, writes, stopped}`, revalidée.
- **Écritures** : gm-agents fait tourner l'IA du membre avec le guide et les outils du profil « créateur d'univers ».
  Ses écritures passent par le MCP du codex avec ce jeton : mêmes validations, mêmes droits, provenance « ai » avec
  la conversation, avant / après et annulation comme pour Claude. Le codex lui-même n'appelle aucun fournisseur LLM.
- **Configuration** : `CODEX_GM_AGENTS_ORIGIN` (HTTPS ; HTTP loopback en développement). Sans elle, la route répond
  503 `assistant_unavailable`.
- **Erreurs** : 422 `member_key_rejected` (clé, crédit ou modèle refusés par le fournisseur du membre) ; 429
  `member_rate_limited` (le fournisseur du membre limite sa clé) et `assistant_busy` (un message précédent est encore en
  cours) ; 503 `assistant_unavailable` (gm-agents injoignable, en erreur ou réponse invalide). La clé n'est jamais
  journalisée ni renvoyée. Après une erreur, le Studio recharge le plan de l'univers, car l'IA a pu écrire avant.
- **Durée** : gm-agents s'arrête au bout de 240 s et rend les écritures déjà faites (`stopped: "deadline"`) ; le codex
  attend 300 s.
- **Tests** : `tests/test_studio_assistant.py` (droits, relais, erreurs) et `tests/test_studio_assistant_browser.py`
  (Studio réel : message, écriture MCP avec le jeton de session, annulation de la conversation).
