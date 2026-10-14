# Revue indépendante — recherche 06

PASS — 2026-10-14, commits c071565/cccef94, root distinct du coder.

FTS5 et ts_rank PostgreSQL classent seulement le corpus autorisé ; pgvector
calcule cosine après matérialisation des fragments visibles. Projections,
révisions, modèle/dimension et texte exact contrôlés avant score/pagination.
Migration4, jobs incrémentaux, consentement externe et CLI vérifiés.

Le security reviewer a trouvé une variation publique avant worker lors d’une
édition GM. Correctif contrôlé : fragments strictement inchangés promus à
la nouvelle révision, fragments modifiés retirés. Double validation finale PASS.

Root : suite complète98 PASS SQLite/PostgreSQL/pgvector/rules réel après fix.
Sécurité indépendante :12 probes+19 tests ciblés PASS, preuve
docs/security-review-06.md. Probes conservées tests/test_security_search.py.
Le fournisseur déterministe reste réservé au développement ; production
sans fournisseur configuré retourne503 en semantic, sans repli implicite.
