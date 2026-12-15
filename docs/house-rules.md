# Règles maison par univers (moteur de règles, lot 8)

Le CDC « Moteur de règles exploitable par des routines » (RM-26) définit les règles maison d'un univers comme une
surcouche des règles du système. Elles sont stockées et gouvernées par le codex, exécutées par rpg-rules, et ne valent
que pour leur univers.

## Modèle

Table `codex_house_rule` (schéma **v8**, migration `rpg-codex migrate`) :

| Champ | Rôle |
| --- | --- |
| `id` | `house-rule/<slug>`, unique dans l'univers |
| `target` | Règle visée : `condition/<slug>`, `activity/<type>`, `spell/<slug>`, `monster/<slug>/<action>`, ou un paramètre du système : `parameter/<slug>` (mode `replace`, recette `{"value": …}`, ex. `parameter/zones-coverage-threshold` pour le seuil de couverture des zones d'effet, `0 < value ≤ 1`, `parameter/distances-diagonal-method` pour la méthode des diagonales, `equal`, `alternate` ou `euclidean`, `parameter/distances-difficult-terrain-multiplier` pour le coût du terrain difficile, `0 < value ≤ 10` ; rpg-rules contrôle la valeur à la validation) |
| `mode` | `replace` (remplace la recette de base), `extend` (la complète), `add` (nouvel état ou nouvelle activité) |
| `recipe` | Recette en briques, au format de rpg-rules (64 Kio maximum) |
| `title`, `text` | Libellé et texte de la règle (EN et/ou FR) |
| `status` | `proposed`, `validated`, `rejected`, `superseded`, `withdrawn` |
| `author_sub`, `validator_sub`, `validated_at`, `revision`, `history` | Traçabilité : qui, quand, quelle révision, note |

## Droits

- **Proposer ou modifier** : ceux qui peuvent écrire dans l'univers (propriétaire, MJ délégué `can_edit`, service
  autorisé en écriture). Une modification remet la règle à `proposed` : elle ne s'applique plus jusqu'à une nouvelle
  validation.
- **Valider, refuser, retirer** : le **MJ de l'univers** seul, c'est-à-dire son propriétaire, avec un jeton utilisateur
  et une appartenance courante. Un MJ délégué, un service ou un joueur reçoit 404.
- **Lire** (liste, contexte) : vue MJ complète (propriétaire, MJ délégué, service autorisé en lecture). Les joueurs
  n'y ont pas accès.
- Valider une règle sur une cible remplace la règle validée précédente sur la même cible (`superseded`) : rpg-rules
  n'accepte qu'une règle validée par cible.

À la validation, le codex demande à rpg-rules un **contrôle à blanc** : une résolution neutre portant la règle en
contexte, avec les mêmes contrôles qu'en partie. Si rpg-rules répond 422, la validation est refusée et la règle reste
proposée. Si rpg-rules est injoignable, la validation passe : l'historique porte `rules_checked: false`, et rpg-rules
refusera de toute façon une règle invalide en partie.

## Transmission à rpg-rules (sans mémoire, RM-2)

`GET /api/v1/universes/{slug}/house-rules/context` (MCP `get_house_rules_context`) renvoie les règles **validées**,
triées par cible, au format `context.house_rules` de rpg-rules, avec `edition_id` et une empreinte `sha256`. La table
ou l'agent MJ les joint à chaque requête de résolution d'une partie de cet univers. Une autre partie, d'un autre
univers, n'en reçoit aucune.

## API

| Route REST | MCP |
| --- | --- |
| `GET /universes/{slug}/house-rules?status=` | `list_house_rules` |
| `GET /universes/{slug}/house-rules/context` | `get_house_rules_context` |
| `POST /universes/{slug}/house-rules` | `propose_house_rule` |
| `GET /universes/{slug}/house-rules/{rule}` | — |
| `PATCH /universes/{slug}/house-rules/{rule}` (`expected_revision`) | — |
| `POST /universes/{slug}/house-rules/{rule}/decision` (`validate`/`reject`/`withdraw`, `expected_revision`, `note`) | `decide_house_rule` |

## Limites actuelles

- L'archive d'univers (export/import ZIP) n'inclut pas encore les règles maison.
- Le studio n'a pas encore d'écran dédié ; les règles se gèrent par l'API ou par MCP.
