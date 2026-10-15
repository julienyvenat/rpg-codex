# Revue indépendante — MCP 09

PASS — 2026-10-15, commit e0fd3e6, root distinct du coder.

Huit outils métier et diagnostic public, schémas/annotations et erreurs structurées revus. Chaque appel reçoit un acteur vérifié ; HTTP ignore les cookies, stdio relit le fichier privé et revérifie le jeton. Runtime partagé avec REST, connexion métier différée et migrations explicites. SQL et fournisseurs synchrones passent en threadpool avec contexte isolé.

Lecture de lieux avec liens autorisés paginés/dédupliqués, PNJ/rules et attributions, scènes avec enfants et arbre filtré avant total/pagination. Mutations utilisent les mêmes scopes, politiques et révisions que REST.

Suite complète indépendante **227 PASS**, SQLite/PostgreSQL/pgvector, rules et hub réels. Inclut SDK HTTP sur TCP/Uvicorn et subprocess stdio, expiration/rotation/permissions, cohérence REST, concurrence. Deux contrôles root valident les résultats contre les schémas de sortie annoncés, conservés dans tests/test_mcp_contract.py. Sécurité distincte **10 PASS**, docs/security-review-09.md et tests/test_security_mcp.py.

Aucun bloqueur relevé. Studio et conteneurisation restent à livrer.
