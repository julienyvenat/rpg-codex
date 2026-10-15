# Revue indépendante — Docker 11

PASS — 2026-10-15, commits 89a2046 et e77755f, root distinct du développeur.

Build indépendant : `rpg-codex:review11-e77755f`, image
`sha256:c94f082759acdf051fa4865636b720b9e9b42247ffec77a71995fc32aec930ee`.
Dockerfile multi-étapes Python3.12, wheels sans checkout, utilisateur non root,
assets Studio inclus et /healthz autonome. Compose local : rootfs RO, volume
privé, tmpfs, capacités supprimées, no-new-privileges et port loopback.
Traefik reste désactivé ; override net-multimedia/TLS validé statiquement.

Correction demandée par sécurité : exclusions du contexte devenues récursives
pour credentials et bases/auxiliaires. BuildKit réel : **51 canaries exclus**
avec témoin public conservé, script scripts/docker-context-check.py ;
reprobe indépendante de sécurité19canaries PASS. Aucun secret réel utilisé.

Root a reconstruit l'image et exécuté son propre contrôle installé, conservé
dans scripts/docker-runtime-review.py : santé HTTP, headers/CSP/assets, UID
non root, absence de DB métier implicite, migration5 explicite, identité
synthétique vérifiée, CRUD REST et conflit409, FTS, équivalence MCP/REST,
redémarrage et volume persistant **PASS**. Le code métier tourne dans l'image
Python3.12, sans montage du checkout ni installation de dépendances de test.
Le membership de ce contrôle est synthétique ; le SSO hub réel est prouvé
séparément par les tests/captures du Studio.

Deux variantes compose config --quiet PASS. Le smoke développeur vérifie
aussi un fichier credential600 UID aligné monté RO et la commande Docker
healthcheck. Tous les conteneurs et volumes de test ont été supprimés ;
aucun service existant ni proxy touché. Image locale conservée.

Suite applicative complète : **259 PASS**, SQLite/PostgreSQL/pgvector, rules,
hub réels et Chromium. Aucun fichier métier modifié par le ticket11.
Preuve sécurité : docs/security-review-11.md.
