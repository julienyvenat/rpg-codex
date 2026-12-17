# Tables aléatoires des univers (CDC Tables aléatoires, lot 0)

Le codex range les tables propres à un univers (TA-2, TA-3) : noms, rumeurs, rencontres, butin, événements. Les tables
de base (TA-1 : babioles, objets magiques par rareté, rencontres par environnement, trésor selon le niveau) sont celles
de rpg-rules, en lecture seule (`GET …/resolution/random-tables` du moteur). **Le codex ne tire jamais** : rpg-rules
tire (action `roll_table`, voir `docs/resolution-contract.md` de rpg-rules), la table de jeu note le tirage au journal de
la partie.

## Modèle (§9)

Table `codex_random_table` (schéma **v21**, migration `rpg-codex migrate`), une ligne par table et par univers :

| Champ | Contenu |
|---|---|
| `id` | `random-table/<slug>`, unique dans l'univers |
| `name` | `{fr, en}` (une langue au moins) |
| `category` | `encounter`, `loot`, `name`, `rumor`, `event` ou `other` |
| `dice` | `{count: 1, faces}` (2 à 1000) pour une table à plages ; absent : tirage par poids |
| `rows` | 1000 au plus : `id`, `label {fr, en}`, `ref` (`codex:<type>/<slug>` ou `rules:<type>/<slug>`), `weight` **ou** `range [de, à]`, `table` (renvoi : `random-table/<slug>` de l'univers ou `rules:random_table/<slug>` de base), `levels {min, max}` (niveau du groupe), `themes` (thèmes sensibles de la ligne, liste de « Mes limites » de rpg-hub : une ligne dont un thème est sur la ligne d'un joueur n'est jamais tirée, rpg-rules l'écarte via `action.lines`) |
| `origin` | `ai` (jeton de service ou passerelle Claude) ou `gm` (créateur, co-créateur, MJ) ; fixée à la création |
| `status` | `proposed` (écrite par l'IA) ou `corrected` (écrite ou corrigée par une personne) |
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

## Tirage

`GET /universes/{slug}/random-tables/{table}/rules-context` (MCP `get_random_table_rules_context`) renvoie la table et
les tables de l’univers qu’elle atteint par renvoi (50 tables au plus, celle de départ comprise), au format de rpg-rules : `table` pour `action.table`,
`tables` pour `action.tables`. Les ids et les renvois de l'univers y sont préfixés `codex:` (`codex:random-table/<slug>`) ;
les renvois `rules:random_table/<slug>` restent tels quels, rpg-rules les tire dans ses tables de base. `origin` et `status` suivent la
table : rpg-rules les recopie dans chaque étape du tirage, pour le journal. Un renvoi vers
une table supprimée : `conflict`, rien n'est envoyé à tirer. Les cycles et les chaînes de plus de 5 renvois sont refusés
par rpg-rules avant tout tirage.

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
