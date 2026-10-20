# Migration 7 — ids uniques par univers

## Pourquoi

Jusqu'au schéma 6, `codex_entity.id`, `codex_relation.id` et `codex_reserved_id.id` étaient
des clés primaires **globales**. Créer `location/rusty-flagon` dans un second univers
donnait `409 conflict` : fuite d'existence entre univers (et collisions entre MJ).
Depuis le schéma 7, l'identité est `(universe_id, id)` :

| Table | Clé avant | Clé après |
| --- | --- | --- |
| `codex_entity` | `id` | `(id, universe_id)` |
| `codex_relation` | `id` | `(id, universe_id)` |
| `codex_reserved_id` | `id` | `(id, universe_id)` (nouvelle colonne `universe_id`) |
| `codex_scenario_position` | `entity_id` | `(entity_id, universe_id)` |
| `codex_index_job` | unique `(resource_id, revision)` | unique `(universe_id, resource_id, revision)` ; `id` = sha256 `universe:resource:revision` |
| index partiel `codex_one_location_parent` | `(target_id)` | `(universe_id, target_id)` |

Les ids d'univers restent globaux (ce sont les références du hub). Les ids de
révélation et de grant de service (`revelation/<uuid>`, `service-grant/<uuid>`) restent
des clés globales aléatoires ; leur réservation est inscrite dans l'univers concerné.

Code : toutes les lectures/écritures passent par `(univers, id)` ; les requêtes sur les
relations, révélations, segments et jobs d'index filtrent par univers ; un `409` ne peut
plus provenir d'un autre univers ; une référence vers un id d'un autre univers se comporte
exactement comme une référence vers un id inexistant (`not_found`).
Nouveau code sur un schéma < 7 : toute écriture échoue en `schema_not_initialized`
(appliquer la migration d'abord ; `rpg-codex-migrate` s'exécute avant `rpg-codex` dans Compose).

## Ce que fait la migration

Transactionnelle, idempotente (chaque étape inspecte le schéma réel et saute ce qui est déjà
converti), verrou consultatif PostgreSQL, **comptage avant/après de chaque table touchée**
dans la transaction : un écart annule tout (`Identity migration did not preserve the data`).

- PostgreSQL : `ALTER TABLE` (ajout de la colonne, remplissage, `NOT NULL`, remplacement de
  la clé primaire, de l'index partiel et de la contrainte d'unicité des jobs). Les noms de
  contraintes sont lus dans le catalogue, pas supposés.
- SQLite (développement) : reconstruction de chaque table depuis le modèle, FK actives,
  `PRAGMA foreign_key_check` à la fin.
- `codex_reserved_id.universe_id` est déduit de la ligne vivante portant cet id (entité,
  relation, univers, révélation, grant), sinon d'un job d'index de suppression, sinon `''`.
  Une réservation `''` (tombale de relation supprimée, avant migration) est **conservée**
  mais ne bloque plus aucune réutilisation : l'univers d'origine n'est pas récupérable.
  Le nombre de ces lignes est donné par la requête de vérification ci-dessous.
- Les ids de `codex_index_job` sont recalculés avec l'univers ; l'état des jobs est conservé.

## Procédure (production PostgreSQL)

1. **Sauvegarde** (indispensable : c'est le seul retour arrière fiable) :
   `pg_dump -Fc -h <hôte> -U codex codex > codex-avant-v7-$(date +%F).dump`
2. État de départ : `rpg-codex db-status` doit afficher `codex schema version: 6`. Relever :
   ```sql
   SELECT 'entity' t, count(*) FROM codex_entity UNION ALL SELECT 'relation', count(*) FROM codex_relation
   UNION ALL SELECT 'reserved', count(*) FROM codex_reserved_id UNION ALL SELECT 'position', count(*) FROM codex_scenario_position
   UNION ALL SELECT 'job', count(*) FROM codex_index_job;
   ```
3. Appliquer : `docker compose run --rm rpg-codex-migrate` (ou `docker compose up -d`, le service
   `rpg-codex-migrate` s'exécute avant `rpg-codex`). Sortie attendue : `codex schema version: 7`.
   Relancer est sans effet (idempotent).
4. **Vérifier** (mêmes comptes qu'à l'étape 2, plus) :
   ```sql
   SELECT max(version) FROM codex_schema_version;                                   -- 7
   SELECT conrelid::regclass, pg_get_constraintdef(oid) FROM pg_constraint
    WHERE contype='p' AND conrelid::regclass::text IN ('codex_entity','codex_relation','codex_reserved_id','codex_scenario_position');
                                                                                    -- PRIMARY KEY (id, universe_id) etc.
   SELECT indexdef FROM pg_indexes WHERE indexname='codex_one_location_parent';     -- (universe_id, target_id) WHERE kind = 'contains'
   SELECT count(*) FROM codex_reserved_id WHERE universe_id = '';                   -- tombales non attribuables (tolérées)
   SELECT count(*) FROM codex_entity e LEFT JOIN codex_reserved_id r ON r.id=e.id AND r.universe_id=e.universe_id
    WHERE r.id IS NULL;                                                             -- 0
   ```
   Puis en fonctionnel : créer le même id d'entité dans deux univers de test → `201` deux fois ;
   le recréer dans le même univers → `409`.
5. Rollback documenté ci-dessous si une vérification échoue.

## Retour arrière

La migration n'a pas de « downgrade » automatique (`Schema downgrades are not supported`).

- **Échec pendant la migration** : rien à faire, la transaction est annulée (PostgreSQL : DDL
  transactionnel ; SQLite : idem). La base reste en version 6.
- **Après succès, avant toute écriture avec des ids dupliqués** : restaurer la sauvegarde de
  l'étape 1 (`pg_restore --clean --if-exists -d codex codex-avant-v7-….dump`) et redéployer
  l'image précédente. C'est la voie recommandée.
- **Après succès, avec des écritures nouvelles** : la restauration perd ces écritures. Un retour
  manuel n'est possible que si **aucun id n'est dupliqué entre univers** (sinon l'ancienne clé
  globale est impossible) :
  ```sql
  SELECT id FROM codex_entity GROUP BY id HAVING count(*) > 1
  UNION SELECT id FROM codex_relation GROUP BY id HAVING count(*) > 1;   -- doit être vide
  ```
  Alors, dans une transaction, avec l'ancienne image : recréer les clés d'origine
  (`ALTER TABLE codex_entity DROP CONSTRAINT codex_entity_pkey, ADD PRIMARY KEY (id)` ; idem
  `codex_relation`, `codex_reserved_id` après `DELETE` des lignes `universe_id=''` doublonnées et
  `DROP COLUMN universe_id`, `codex_scenario_position (entity_id)`), rétablir l'index partiel
  `CREATE UNIQUE INDEX codex_one_location_parent ON codex_relation (target_id) WHERE kind='contains'`,
  l'unicité `(resource_id, revision)` des jobs, et `DELETE FROM codex_schema_version WHERE version=7`.
  Cette séquence n'a **pas** été exécutée sur PostgreSQL (voir limites) : préférer la restauration.

## Limites et vérifications effectuées

- Les tests ont été exécutés sur SQLite. PostgreSQL n'était pas disponible localement : la voie
  `ALTER TABLE` n'a pas été exécutée ; les tests de migration utilisent la fixture `engine` et
  s'exécutent aussi sur PostgreSQL réel si `CODEX_TEST_POSTGRES_URL` est défini (voir
  [stockage](storage.md)) — à lancer avant la production. Le DDL PostgreSQL cible est vérifié à la
  compilation, et la forme d'origine des tables à l'identique du DDL de la version précédente
  (`tests/fixtures/legacy_schema_v6_*.sql`).
- Les tombales de relation supprimées avant la migration ne bloquent plus la réutilisation de l'id.
