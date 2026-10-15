# Revue sécurité indépendante — ticket 11

Date : 2026-10-15. Commits examinés : `89a20468d1c8b9a10587ab842fdb9a61a44e6f2d`
et correction `e77755f9c8c8e230f564c777470147d6729b4511`.
Verdict final : **PASS**, exclusion du contexte corrigée et vérifiée.

## S11-01 — corrigé : exclusions non récursives et annexes SQLite

Probe réelle BuildKit sur contexte temporaire synthétique, Dockerfile scratch
avec COPY du seul contexte canari et les règles .dockerignore du dépôt :
les fichiers suivants restent acceptés :

- rpg_codex/private.jwt et rpg_codex/state.sqlite-wal ;
- state.sqlite-wal, state.sqlite-shm et state.sqlite3 ;
- credential.token et credentials/private-note.

Les patterns racine *.jwt/*.sqlite/*.db ne couvrent donc pas les fichiers
privés imbriqués ou les journaux annexes. COPY rpg_codex transmettrait un
credential imbriqué au stage builder/cache, même si le wheel final ne le
distribue pas. Il faut des entrées récursives séparées pour credentials et
formats privés/DB, ainsi que leurs répertoires. Dockerignore ne prend pas
en charge une liste d'extensions par brace expansion.

Reproduction : `/tmp/codex_security_docker_context11.py`, qui ne lit aucune
base réelle ni credential et ne touche aucun service existant.

## Autres contrôles effectués

Dockerfile multi-étapes, copies explicites du package et installation de
wheels ; utilisateur codex non root, répertoire de données 0700, assets
inclus dans le package, entrypoint serve sans migrate ni index-worker.
Healthcheck HTTP local indépendant de PostgreSQL et des fournisseurs.

Configurations Compose réellement résolues avec .env.example : **PASS**
sur rootfs read_only, cap_drop ALL, no-new-privileges, port 127.0.0.1,
volume persistant de sessions, Traefik désactivé et seul réseau default.
Override séparé : **PASS** sur activation explicite, TLS et réseau externe
net-multimedia ; aucune commande up ni modification du proxy effectuée.

Montage du credential documenté en bind read_only, create_host_path false,
fichier 0600 compatible avec UID/GID ; rotation de contenu et limites du bind
par inode documentées. Le smoke ne modifie que son fichier synthétique et
ses ressources Docker temporaires. Build/runtime applicatif vérifiés par
le root indépendamment ; pas de double exécution du smoke par ce reviewer.

## Recontrôle après correction

`e77755f` ajoute les patterns récursifs privés séparés et les variantes
SQLite/DB, fichiers token et répertoires credentials/secrets/.env/.venv/.ai/.git.
Nouvelle exécution indépendante de la probe BuildKit : **19 canaries exclus**,
y compris JWT et WAL sous rpg_codex, puis .env/.git/.ai/.venv/secrets imbriqués.
Aucun canari privé n'atteint désormais le contexte exporté.

Le script durable `scripts/docker-context-check.py` est examiné : 51 canaries
sur trois niveaux et un fichier public témoin, uniquement données synthétiques,
sans modification de service existant ni lecture d'un vrai secret. Les smokes
et builds Docker réels après correction sont exécutés par développeur/root ;
le contrôle indépendant présent porte sur le contexte et la configuration.
Verdict **PASS** sur le commit correctif, aucun autre défaut bloquant identifié.

Root confirme build indépendant et runtime installé REST/MCP/FTS/migrations/restart PASS ; preuve docs/review-11.md et script scripts/docker-runtime-review.py.
