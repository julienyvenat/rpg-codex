# Revue indépendante — scénarios 04

PASS — 2026-10-14, commits d624501/fe59e6a, root distinct du coder.

Modèle hiérarchique typé, références même univers, positions uniques et
réordonnancement transactionnel avec révisions vérifiés. Scènes vides,
rencontres rules/édition/count strict, indices et issues en boucle supportés.
Migration3 modifie vraiment la contrainte des types : reconstruction SQLite
et ALTER CHECK PostgreSQL ; upgrade conserve graphes/révélations.

Le reviewer root et le game reviewer ont reproduit indépendamment un défaut
de révélation ciblée des sous-champs. Ticket remis doing, correctif fe59e6a
recontrôlé : descendant révélé affiché, frères et parents secrets exclus.

Validation root : suite59 PASS SQLite+PostgreSQL ; probe sous-champ population
sans frère PASS ; vraie base PostgreSQL1→3 conserve le graphe original.
Game review distincte PASS : docs/game-review-04.md. Ses quatre probes sont
conservées dans tests/test_game_scenarios.py pour les régressions futures.
