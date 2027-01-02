# Tables aléatoires des univers (CDC Tables aléatoires, lot 0)

Le codex range les tables propres à un univers (TA-2, TA-3) : noms, rumeurs, rencontres, butin, événements. Les tables
de base (TA-1 : babioles, objets magiques par rareté, rencontres par environnement, trésor selon le niveau) sont celles
de rpg-rules, en lecture seule (`GET …/resolution/random-tables` du moteur). **Le codex ne tire jamais** : rpg-rules
tire (action `roll_table`, voir `docs/resolution-contract.md` de rpg-rules), la table de jeu note le tirage au journal de
la partie.

## Modèle (§9)

Table `codex_random_table` (schéma **v21**, migration `rpg-codex migrate` ; v22 admet la tâche `random_tables`), une ligne par table et par univers :

| Champ | Contenu |
|---|---|
| `id` | `random-table/<slug>`, unique dans l'univers |
| `name` | `{fr, en}` (une langue au moins) |
| `category` | `encounter`, `loot`, `name`, `rumor`, `event` ou `other` |
| `dice` | `{count: 1, faces}` (2 à 1000) pour une table à plages ; absent : tirage par poids |
| `rows` | 1000 au plus : `id`, `label {fr, en}`, `ref` (`codex:<type>/<slug>` ou `rules:<type>/<slug>`), `weight` **ou** `range [de, à]`, `table` (renvoi : `random-table/<slug>` de l'univers ou `rules:random_table/<slug>` de base), `levels {min, max}` (niveau du groupe), `themes` (thèmes sensibles de la ligne, liste de « Mes limites » de rpg-hub : une ligne dont un thème est sur la ligne d'un joueur n'est jamais tirée, rpg-rules l'écarte via `action.lines`) |
| `origin` | `ai` (jeton de service ou passerelle Claude) ou `gm` (créateur, co-créateur, MJ) ; fixée à la création |
| `status` | `proposed` (écrite par l'IA) ou `corrected` (écrite ou corrigée par une personne) |
| `campaign_ref` | vide : **table de l'univers** ; renseigné : **table personnelle** du MJ auteur, dans cette campagne (schéma **v36**, TA-13). Exposé avec `personal` (booléen) |
| `author_sub`, `updated_by`, `revision` | auteur, dernier éditeur, révision (`expected_revision` à chaque écriture) |

Refusé dès l'écriture (`validation_error`), comme rpg-rules le refuserait : ligne sans texte, référence ni renvoi ; id de
ligne en double ; poids et plage sur une même ligne ; plage sans dé ; plages qui ne couvrent pas le dé de 1 à `faces`
sans trou ni chevauchement ; somme des poids au-delà de 1000 ; renvoi de la table vers elle-même. Une table vide reste
enregistrable (brouillon) : au tirage, rpg-rules prévient le MJ (`table_empty`) et ne tire rien.

## Droits

- **Lire** : la vue MJ seule (créateur, co-créateur, MJ de la campagne, service autorisé en lecture). **Un joueur ne lit
  jamais une table** : `forbidden` en REST comme en MCP (TA-11, sécurité §7). Un inconnu : `not_found`.
- **Écrire** : ceux qui écrivent dans l'univers (créateur, co-créateurs, MJ délégué `can_edit`, service autorisé en
  écriture). Une personne qui modifie une table la passe à `corrected` ; l'IA qui la modifie, à `proposed`.
- Les tables appartiennent à l'univers de base : une campagne qui joue sur sa propre version de l'univers lit celles de
  la base (avec `campaign_ref`).

## Tables personnelles et partage (TA-13, v1.1)

- **Table de l'univers** (par défaut) : elle se partage avec l'univers, au même niveau. La campagne du membre qui reçoit
  l'univers la lit ; sa copie à soi l'emporte (mêmes lignes, origine, statut, auteur ; révision de départ gardée). Comme les
  autres données de l'univers (`HIDDEN_BY`), une table dont une ligne nomme (`ref`) un élément d'un scénario qu'il n'a pas
  reçu n'existe pas pour lui : ni lue, ni tirée, ni copiée.
- **Table personnelle** : créée avec `"personal": true` **et** `campaign_ref` (sinon `validation_error`), par une personne
  qui écrit les tables (jamais l'IA : `forbidden` ; une proposition de l'architecte qui en contient une : `validation_error`).
  Elle n'existe que pour son auteur lisant avec sa campagne, et pour les services de cette campagne (table de jeu, MJ IA),
  qui la lisent et la tirent pour lui sans l'écrire (`forbidden`). Pour tous les autres, créateur de l'univers compris :
  `not_found` en lecture, écriture et tirage, absente des listes, de la matière de l'architecte et des copies ; un renvoi
  vers elle se comporte comme un renvoi vers une table supprimée (`conflict`, rien n'est tiré). Une proposition de l'architecte sur
  son id est écartée sans la nommer (ni écrite, ni dans `skipped_corrected`). Un id déjà pris par une
  table personnelle donne `conflict` à la création : seuls ceux qui écrivent l'univers peuvent le constater.
- **Tables existantes** (avant la migration 36) : elles restent des tables de l'univers (`campaign_ref` vide). Rien n'est
  supprimé ni caché : tous ceux qui lisent l'univers les lisaient déjà.
- Une table ne change pas de nature après sa création. Le MJ d'une campagne qui joue un univers reçu n'écrit aucune table
  sur l'univers de base, personnelle comprise.

## Tirage

`GET /universes/{slug}/random-tables/{table}/rules-context` (MCP `get_random_table_rules_context`) renvoie la table et
les tables de l’univers qu’elle atteint par renvoi (50 tables au plus, celle de départ comprise), au format de rpg-rules : `table` pour `action.table`,
`tables` pour `action.tables`. Les ids et les renvois de l'univers y sont préfixés `codex:` (`codex:random-table/<slug>`) ;
les renvois `rules:random_table/<slug>` restent tels quels, rpg-rules les tire dans ses tables de base. `origin` et `status` suivent la
table : rpg-rules les recopie dans chaque étape du tirage, pour le journal. Un renvoi vers
une table supprimée : `conflict`, rien n'est envoyé à tirer. Les cycles et les chaînes de plus de 5 renvois sont refusés
par rpg-rules avant tout tirage.

## Studio (lot 1)

La vue « Tables » du Studio (vue MJ de l'univers de base) liste les tables par catégorie avec leur origine (IA / MJ) et
leur statut (« proposée par l'IA · à relire », « corrigée »), puis les tables de base du système en lecture seule.
Le créateur, un co-créateur ou un MJ qui peut éditer crée, modifie et supprime ; les autres lisent. Une ligne a un texte
FR/EN, un renvoi choisi dans une liste (tables de l'univers ou de base) et un poids ou une plage du dé. Le formulaire
refuse avant tout envoi un poids nul, des plages avec trou ou chevauchement, un renvoi vers une table absente, avec le
numéro de la ligne en cause.

« Tirer pour essayer » passe par le codex, qui ne tire pas : il envoie la table et ses renvois à rpg-rules (action
`roll_table`) avec une **graine** tirée côté serveur ; le dé reste celui du moteur et le même appel avec la même graine
redonne la même ligne. Un niveau de groupe facultatif filtre les lignes. Table vide ou entièrement filtrée : le renvoi au
MJ du moteur (`table_empty`, `table_filtered`) est rendu tel quel, rien n'est tiré. L'essai n'écrit rien et n'est pas
noté au journal d'une partie.

| REST (`/api/v1`) | Rôle |
|---|---|
| `GET /universes/{slug}/base-random-tables?lang=` | Tables de base de l'édition de l'univers (rpg-rules, sans leurs lignes) ; vue MJ seule |
| `POST /universes/{slug}/random-tables/{table}/try` (`party {level, size}`, `difficulty`, `seed`, tous facultatifs) | Tirage d'essai : `{seed, result}`, `result` étant la réponse de `resolve` ; vue MJ seule |

Un joueur reçoit `forbidden` sur les deux routes (TA-11). Ces routes n'ont pas d'outil MCP : le MCP tire par `get_random_table_rules_context` et `roll_table` de rpg-rules.

## REST et MCP

| REST (`/api/v1`) | MCP |
|---|---|
| `GET /universes/{slug}/random-tables?category=&status=` | `list_random_tables` |
| `POST /universes/{slug}/random-tables` (201) | `create_random_table` |
| `GET /universes/{slug}/random-tables/{table}` | `get_random_table` |
| `GET /universes/{slug}/random-tables/{table}/rules-context` | `get_random_table_rules_context` |
| `PATCH /universes/{slug}/random-tables/{table}` (`expected_revision`, `name`, `category`, `dice`, `no_dice`, `rows`) | `update_random_table` |
| `DELETE /universes/{slug}/random-tables/{table}?expected_revision=` (204) | `delete_random_table` |

Toutes acceptent `campaign_ref` (MJ de la campagne, service autorisé).

## Proposition par l'IA (lot 1, TA-2)

1. Le créateur (ou toute personne qui écrit dans l'univers) demande une proposition (bouton « Proposer des tables par
   l'IA » de la vue Tables du Studio) : `POST
   /universes/{slug}/random-tables/propose` (202), MCP `request_random_table_proposal` (l'IA du chat univers peut
   l'appeler). C'est une tâche `random_tables` de la [liste de tâches](universe-chat.md), cible = l'univers ; redemander
   la remet en file (nouvelle révision). Un joueur : `forbidden`.
2. L'architecte de rpg-gm-agents (scope `codex:prepare`) la prend dans la file (`task_queue`) et lit `task_material` :
   l'univers, son lore (fiches `location`, `npc`, `faction`, `race`, `lore`, `item`, 300 au plus, textes coupés à 600
   caractères) et les tables existantes.
3. Il enregistre ses tables : `POST /universes/{slug}/random-tables/proposed` `{tables: [...]}` (20 au plus, modèle du
   lot 0), MCP `store_proposed_random_tables`. Origine `ai`, statut `proposed`. Tout ou rien : une table invalide et rien
   n'est écrit (`validation_error`). Réponse : `written` (ids écrits) et `skipped_corrected`.
   - **Une table `corrected` n'est jamais réécrite** : elle est sautée (`skipped_corrected`). Une table `proposed`
     encore non relue est remplacée (révision + 1).
   - **Rencontres** (`category: encounter`) : chaque ligne cite une créature des fiches de l'univers (`codex:npc/<slug>`
     existant) ou du SRD (`rules:monster/<slug>`, existence confirmée par rpg-rules), ou renvoie vers une autre table.
     Une créature inventée (texte seul, fiche absente, autre type) : `validation_error`.
4. Il rend compte de la tâche (`report_universe_task`, `ready` ou `error`).
