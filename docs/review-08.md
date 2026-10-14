# Revue indépendante — REST 08

PASS — 2026-10-14, commits 90a7ec0 et 34ea2d9, root distinct du coder.

CRUD typé, routes de scénario, accords/campagnes/révélations, recherche, consentement et archives passent exclusivement par AccessService. Pagination et filtres portent sur les projections autorisées ; les champs absents restent absents. Schéma discriminé des créations et erreurs uniformes contrôlés.

Correction demandée puis vérifiée : validation métier EntityCreate après conversion des schémas HTTP rend422 sans mutation sur routes génériques et imbriquées, sans masquer les erreurs internes de réponse.

Suite complète indépendante : **195 PASS**, SQLite/PostgreSQL/pgvector, rules réel et hub réel. Sécurité distincte : **16 PASS**, docs/security-review-08.md et tests/test_security_rest.py.

Preuve hub réel : **4 PASS** dans tests/test_hub_integration.py avec CODEX_TEST_HUB_ROOT pointant au dépôt sibling ; issuer/JWKS, PKCE/consentement SSO, cookie opaque, Origin/CSRF, création/révélation/projection joueur et compte propriétaire désactivé refusé sans mutation. Les lectures joueur peuvent employer des claims non expirés selon spec ; une nouvelle connexion après exclusion n’obtient plus de campagne.

Aucune migration métier implicite au démarrage ; token membership dans fichier privé serveur. Studio et MCP métier restent dans leurs tickets suivants.
