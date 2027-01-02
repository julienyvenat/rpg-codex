# Stockage codex — socle tickets 02–07

Le stockage métier est interne : aucune nouvelle route ni outil n'expose les
méthodes `raw_*` du repository. `AccessService` applique le contrôle d’accès
commun et produit les projections autorisées avant livraison des façades métier. Le socle SSO/JWT existant reste
indépendant de ces tables.

Production : `CODEX_DATABASE_URL=postgresql+psycopg://…`, tables préfixées
`codex_` dans le PostgreSQL commun. Le pilote psycopg est déclaré dans le
packaging. Développement : SQLite autorisé seulement avec
`CODEX_DEVELOPMENT=true` et `CODEX_DATABASE_URL=sqlite:///…`.
Sans URL, santé/SSO/MCP diagnostique démarrent comme auparavant ; le socle
métier n'est ni connecté ni migré au démarrage.

```sh
CODEX_DEVELOPMENT=true CODEX_DATABASE_URL=sqlite:///var/codex/domain.db \
  .venv/bin/rpg-codex migrate
CODEX_DEVELOPMENT=true CODEX_DATABASE_URL=sqlite:///var/codex/domain.db \
  .venv/bin/rpg-codex db-status
```

Créer le dossier cible avant la commande SQLite. Ne pas ajouter les URLs
avec secrets dans les commandes enregistrées ; utiliser l'environnement
privé en production. Le CLI ne restitue pas les erreurs fournisseur brutes.

Les migrations versions 1–7 sont explicites, transactionnelles et idempotentes.
La liste des tables baseline 1 est figée ; la version 2 ajoute uniquement
accords MJ/services, liens de campagne et révélations. Une migration depuis
la version 1 conserve les univers, entités, relations et ids réservés.
La version 3 élargit réellement le CHECK des types, par ALTER TABLE en
PostgreSQL et reconstruction transactionnelle entité/relations en SQLite
(FK toujours actives). Elle conserve les révélations et ajoute les positions
scénaristiques avec clés étrangères et unicité parent/type/position.
La version 4 ajoute les segments/jobs et le consentement embeddings, avec
bootstrap des jobs des entités existantes ([recherche](search.md)).
La version 5 ajoute les extensions privées des documents import/export
([Markdown](markdown.md)), sans modifier les données ni contraintes antérieures.
La version 6 élargit le CHECK des types d'entité à `ability` (ALTER TABLE en
PostgreSQL, reconstruction transactionnelle en SQLite), additivement : aucune
donnée ni table existante n'est modifiée ; l'écriture d'une capacité avant la
version 6 échoue en `schema_not_initialized`.
La version 7 rend les ids d'entités, de relations, de positions et de réservations
uniques par `(universe_id, id)` au lieu de globalement (voir
[migration 7](migration-7-universe-ids.md) : procédure, vérification, retour arrière).
Les baselines 1–6 créent désormais la forme d'origine de ces cinq tables
(`database.legacy_table`), figée, et la migration 7 les convertit : PostgreSQL par
`ALTER TABLE` transactionnels, SQLite par reconstruction transactionnelle (FK actives).
Les versions 8 à 11 ajoutent les règles maison, les versions de campagne, la provenance et la
[préparation](preparation.md) ; la version 12 ajoute la liste de tâches, l'avant / après et le journal
d'annulation des écritures de l'IA ([univers par chat](universe-chat.md)) ; la version 13 ajoute
les cartes, leurs lieux placés et la colonne `rules_system` de l'univers (système nommé d'un univers en
texte seul, même CDC, lots 6 et 8). La version 29 ajoute la colonne `editions` de l'univers (systèmes
compatibles, CDC « Systèmes de règles multiples », lot 3), y range l'édition de chaque univers existant, et les tables
`codex_text_only_wait` et `codex_rules_edition` du rattachement des univers en texte seul. La version 34 ajoute la voie,
la version, l'auteur et la description 3D des cartes (les cartes existantes restent en 2D) et la table `codex_map_file`
des fichiers des paquets ([cartes 3D](maps-3d.md)). La version 35 ajoute les tables `codex_campaign_maps` et
`codex_map_snapshot` (versions de carte épinglées par campagne, prise d'effet à la séance suivante).
La version 36 ajoute la colonne `campaign_ref` des tables aléatoires (table personnelle du MJ, TA-13) ; les tables
existantes la gardent vide et restent des tables de l'univers ([tables aléatoires](random-tables.md)). La version 37 ajoute la table
`codex_style_precision` (précisions de style par élément, [direction artistique](art-direction.md), lot 3).
Elle ne modifie aucune table d'un autre service. Elle refuse une version
inconnue, un schéma incomplet ou des tables codex non versionnées. Les tickets
suivants ajouteront des migrations de version supérieure ; ne pas modifier
une baseline déjà appliquée sur une installation persistante.

Les modèles d'entrée stricts sont dans `domain/schemas.py` ; les tables dans
`domain/models.py`. `Repository` valide à nouveau chaque écriture, contrôle
les références de même univers, réserve les ids et vérifie `expected_revision`.
Les mises à jour ne modifient jamais id/type/univers. Les liens hiérarchiques
imposent un seul parent et aucun cycle. Chaque mutation prend un verrou de
ligne sur l'univers en PostgreSQL ; SQLite de développement sérialise les
transactions avec BEGIN IMMEDIATE. Les ids supprimés restent réservés.

Le socle 02 valide les données narratives location/npc/faction/item/lore.
Les scénarios structurés sont livrés au ticket 04 ; la résolution des
statistiques rules et les objets référencés sont livrés au ticket 05
([contrat et configuration](rules-links.md)). Les
accords/révélations et la politique d’accès sont livrés au ticket 03. Aucune autorisation
n'est déduite de ces méthodes de stockage internes.

Validation : persistence SQLite après recréation du moteur, rollback,
révisions, identifiants réservés, contraintes de graphe et compilation DDL
PostgreSQL. La suite d’accès/migration est aussi exécutée sur PostgreSQL 14
réel temporaire, dans des schémas isolés de la base de test. Pour relancer
ces cas, définir `CODEX_TEST_POSTGRES_URL=postgresql+psycopg://…` avant pytest ;
sans cette variable les mêmes cas utilisent le repli SQLite. Le test supprime
seulement les schémas temporaires qu’il crée, pas les données existantes.
