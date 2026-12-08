# Image et exécution Docker

L'image multi-étapes installe les wheels et les assets Studio sans checkout, avec
Python 3.12. La roue vendue `vendor/rpg_kit-0.1.1-py3-none-any.whl` est contrôlée
par `sha256sum -c` puis installée par son chemin exact (`--no-index --no-deps
--force-reinstall`), jamais résolue par son nom. Le processus utilise `codex` UID/GID 10001, un système de fichiers en
lecture seule dans Compose et un volume persistant `/var/lib/rpg-codex` privé.
Le healthcheck `/healthz` répond toujours 200 et n'appelle aucun service distant.
Son corps (page santé, lot 1) donne `version` (argument de construction
`RPG_VERSION`, `null` sinon), `started_at` et `dependencies.database` (`SELECT 1`
gardé 10 s, absent sans `CODEX_DATABASE_URL`) ; une base en panne rend `degraded`.
Avec `X-Sante-Token` égal à `RPG_SANTE_TOKEN` (vide = jamais), il ajoute
`metrics` (`{}` pour le codex) et `GET /healthz/journaux?after=&limit=` rend les
5 000 dernières lignes de log, déjà filtrées et numérotées (`seq`), sans les
accès à `/healthz` ; sans le jeton, cette route répond 404.
Aucune migration ni indexation n'est lancée par l'entrypoint.

## Démarrage local isolé

```sh
cp .env.example .env
chmod 600 .env
docker compose -p codex-local config --quiet
docker compose -p codex-local build
docker compose -p codex-local up -d
curl --fail http://127.0.0.1:8766/healthz
docker compose -p codex-local down
```

Si les groupes du shell ne sont pas rafraîchis, utiliser `sg docker -c 'docker
compose …'`. Le port est publié uniquement sur 127.0.0.1. Cette configuration
n'utilise aucun réseau/proxy existant. `down` conserve le volume ; `down -v`
supprime les sessions de ce projet et, si SQLite est utilisé, ses données.
Le smoke sans URL de DB démarre santé/docs/assets ; le métier reste indisponible.
Pour un Studio local fonctionnel, configurer une identité hub accessible depuis
le conteneur et le navigateur, avec callback enregistré. Le HTTP n'est permis
qu'en développement et pour les origines loopback ; `localhost` dans le conteneur
ne désigne pas l'hôte. La configuration HTTPS reste le défaut.

## Persistance, configuration et credentials

`.env.example` liste les paramètres serveur. Garder `.env` privé ; ne jamais
commiter de secret ni l'inclure dans l'image. L'environnement d'un conteneur est
lisible par les administrateurs Docker : protéger leur accès. PostgreSQL est
externe au Compose ; utiliser une URL réseau accessible depuis le conteneur,
un compte dédié et des sauvegardes de la base. Préparer l'extension `vector` avec
les droits DBA avant les migrations. Le volume conserve `sso.sqlite` (0600),
sessions opaques et jetons serveur. Sauvegarder ce volume de façon privée ainsi
que PostgreSQL. Ne pas partager le volume entre plusieurs instances simultanées.

Le contrôle des memberships exige un credential service du hub (`hub:membership`,
contrôle global autorisé). Placer son JWT dans un fichier régulier privé 0600 (ou 0400),
appartenant à l'UID du processus, dans un dossier sans droit d'écriture
groupe/autres appartenant à cet UID ou à root (`/run` convient ; lecture par
`rpg_kit.secrets`), puis ajouter un override local non versionné :

```yaml
services:
  codex:
    environment:
      CODEX_HUB_MEMBERSHIP_TOKEN_FILE: /run/codex-membership.jwt
    volumes:
      - type: bind
        source: /chemin/prive/membership.jwt
        target: /run/codex-membership.jwt
        read_only: true
        bind:
          create_host_path: false
```

Ne pas utiliser un fichier public 0444 ou un lien symbolique. Pour les fichiers
appartenant à l'utilisateur hôte, renseigner `CODEX_UID`/`CODEX_GID` avant le build
avec ses identifiants numériques ; un volume existant doit garder le propriétaire
compatible. Ces arguments construisent un utilisateur non root. Le jeton est
relu à chaque contrôle : renouveler le contenu du fichier monté en conservant ses
permissions. Avec un bind de fichier, un remplacement atomique sur l'hôte peut
conserver l'ancien inode dans le montage : recréer alors le conteneur. Le même
principe s'applique à `RPG_TOKEN_FILE` pour MCP stdio. Aucun JWT dans le navigateur.

## Migrations et worker explicites

Après configuration de `CODEX_DATABASE_URL` dans `.env` privé :

```sh
docker compose -p codex-local run --rm codex migrate
docker compose -p codex-local run --rm codex db-status
docker compose -p codex-local run --rm codex reindex --universe universe/coast
docker compose -p codex-local run --rm codex index-worker --limit 100
```

Planifier le worker avec l'ordonnanceur de l'exploitant ; chaque commande traite
un lot puis termine. Réessayer les erreurs explicitement avec `--retry-errors`.
Le fournisseur embeddings est désactivé par défaut. Pour `http`, configurer le
modèle/dimension/origine/clé serveur et recueillir le consentement de chaque
univers avant tout envoi de lore. Voir [stockage](storage.md), [recherche](search.md),
[REST](rest.md) et [MCP](mcp.md).

## Traefik : activation séparée

`compose.traefik.yaml` prépare uniquement une activation explicite, avec réseau
externe `net-multimedia`, route HTTPS et TLS. Il ne crée ni ne modifie le proxy.
Adapter domaine, entrypoint et certresolver à l'installation ; définir
`CODEX_ALLOWED_HOSTS` pour le domaine MCP, les origines HTTPS SSO et le callback
hub. La vérification suivante ne lance aucun conteneur :

```sh
docker compose -f compose.yaml -f compose.traefik.yaml config --quiet
```

Seul un lancement explicite avec les deux fichiers activerait les labels et le
réseau externe. Aucun déploiement Traefik n'a été exécuté dans le cadre du ticket.

## Preuve locale du ticket 11

Build réel et les deux variantes `compose config --quiet` validés le 15 octobre
2026, sans activation Traefik. Le smoke reproductible :

```sh
sg docker -c 'docker build -t rpg-codex:ticket11-smoke .'
python3 scripts/docker-context-check.py
python3 scripts/docker-smoke.py rpg-codex:ticket11-smoke
```

Il démarre un conteneur isolé avec volume temporaire, UID non root, rootfs en
lecture seule et port loopback aléatoire ; vérifie santé et assets installés,
fichier synthétique 0600 possédé par cet UID et monté en lecture seule, absence
de création de la DB métier avant migration explicite, migration vers version 6,
persistance après restart et commande du healthcheck. Il nettoie ses conteneurs,
volume et credential temporaires. Aucun service existant n'est arrêté. Le smoke
utilise SQLite en développement ; les preuves PostgreSQL du métier restent
celles de la suite d'intégration, et aucun hub réel n'est requis par ce smoke.

Le contrôle BuildKit exporte un contexte synthétique et vérifie l’exclusion de
51 chemins sensibles à trois profondeurs : credentials, secrets, environnements
privés, jetons/clefs et fichiers SQLite, y compris WAL/SHM. Aucun secret réel
n’est lu. Les exclusions récursives sont explicites dans `.dockerignore`.
