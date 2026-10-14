# Revue indépendante — import/export 07

PASS — 2026-10-14, commits 4d3b8c5 et 0adf8ec, root distinct du coder.

Format Markdown/YAML/wikilinks, exemple complet et migration additive 5 revus. Aller-retour sans perte, éditions du corps, validation ZIP/YAML, révisions attendues et restauration atomique contrôlés sur SQLite et PostgreSQL réel.

Deux corrections demandées puis vérifiées : les politiques sont validées strictement avant transaction ; le dry-run annonce aussi campagnes, accords, révélations, consentement et extensions. Les extensions restent privées et sans autorité.

Suite complète après correction : **144 PASS**, SQLite/PostgreSQL/pgvector et rules réel. Revue sécurité distincte : **24 PASS**, rapport docs/security-review-07.md ; probes conservées dans tests/test_security_archive.py.

Export intégral réservé aux éditeurs autorisés. Import sans suppression implicite, consentement externe ignoré par défaut. Le paramètre interne de restauration historique ne doit pas devenir une entrée REST/MCP.
