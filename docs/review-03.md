# Revue indépendante — visibilité et révélations 03

PASS — 2026-10-14, commit `cfdcc18`, reviewer root distinct du coder.

AccessService fournit les projections communes ; VerifiedActor vient de
la validation signée. Les contrôles owner/MJ/joueur/machine, accords, scopes
et membership actuel précèdent les mutations dans la même transaction.
Les portées presence/field/all_fields, parents, provenance, extrémités de
relations et totals filtrés correspondent à la spec validée.

Validation root : suite entière SQLite+PostgreSQL14 réel, 35 PASS.
Migration1→2 conserve les données ; diff commit sans défaut de format.
Revue sécurité distincte : docs/security-review-03.md, PASS avec 21 tests
et 12 probes indépendantes SQLite/PostgreSQL.

Les futures façades REST/MCP/Studio doivent réutiliser cette couche et leurs
contrôles de transport. Ce ticket ne déclare pas ces façades métier livrées.
