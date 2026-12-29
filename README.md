# rpg-codex

[![tests](https://github.com/julienyvenat/rpg-codex/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/julienyvenat/rpg-codex/actions/workflows/tests.yml) [![verifications](https://github.com/julienyvenat/rpg-codex/actions/workflows/verifications.yml/badge.svg?branch=main)](https://github.com/julienyvenat/rpg-codex/actions/workflows/verifications.yml)

Service FastAPI/SQLModel de la plateforme JDR : univers et lore bilingue,
scénarios structurés, PNJ/objets référencés dans rules, projections MJ/joueurs,
recherche textuelle/sémantique, archives Obsidian, API REST et MCP HTTP/stdio.

## Installation et démarrage local

```sh
python3.11 -m venv .venv      # ou plus récent
.venv/bin/pip install -e ".[dev]"
echo "1cba45d139ae7a4abb571dd66b20755260de1303f5260f0f0e3c799684e835b1  vendor/rpg_kit-0.1.1-py3-none-any.whl" | sha256sum -c -
.venv/bin/pip install --no-index --no-deps --force-reinstall vendor/rpg_kit-0.1.1-py3-none-any.whl
mkdir -p var/codex
export CODEX_DEVELOPMENT=true
export CODEX_DATABASE_URL=sqlite:///./var/codex/codex.db
.venv/bin/rpg-codex migrate
.venv/bin/rpg-codex db-status
.venv/bin/rpg-codex serve --host 127.0.0.1 --port 8000
```

Santé `/healthz`, contrat `/api/openapi.json`, documentation `/api/docs`, MCP
`/mcp`. DB optionnelle pour santé/SSO/docs ; aucune migration implicite au démarrage
ou pendant une requête. PostgreSQL via CODEX_DATABASE_URL utilisant le pilote
postgresql+psycopg est la cible de production ; SQLite nécessite explicitement
CODEX_DEVELOPMENT=true. pgvector doit être disponible pour la migration/indexation
PostgreSQL. Voir [stockage et migrations](docs/storage.md).

Image multi-étapes, Compose local et activation Traefik séparée :
[exécution Docker](docs/docker.md).

## Identité et services
La vérification d'identité vient de la bibliothèque partagée
[rpg-kit](../rpg-kit/README.md) (`rpg_kit.identity`, cache JWKS `rpg_kit.jwks`,
client identity-check `rpg_kit.hub`, lecture des fichiers de jeton
`rpg_kit.secrets`). Codex garde ses dépendances FastAPI, scopes par route,
politiques d'accès, enveloppes d'erreur, SSO et logs. La roue est vendue dans
`vendor/` et épinglée par sha256 ; `rpg-kit` n'est **jamais** déclaré dans les
dépendances de `pyproject.toml` (nom libre sur PyPI : risque de confusion de
dépendances). Après `pip install -e`, installer la roue par son chemin exact
comme ci-dessus ; `tests/test_rpg_kit_origin.py` vérifie que la distribution
installée est exactement cette roue. Mise à jour : `../rpg-kit/scripts/vendor.sh
.` (nouvelle version de rpg-kit), puis reporter le sha256 dans le README, le
Dockerfile et ce test.

Comportements changés par la migration vers rpg-kit (codes et messages d'erreur
visibles des clients inchangés : 401 `unauthorized`, 503 `service_unavailable`) :

- JWKS : rafraîchissement **seulement** pour un jeton bien formé au `kid` inconnu
  (avant : sur tout échec de vérification, jeton expiré compris), au plus un
  téléchargement par 30 s ; TTL strict de 300 s compté depuis le début du
  téléchargement ; document JWKS contrôlé en entier (`kid` distincts, aucune partie
  privée) ; réponse compressée refusée.
- Fichiers de jeton (`RPG_TOKEN_FILE`, `CODEX_HUB_MEMBERSHIP_TOKEN_FILE`) :
  `O_NONBLOCK` (une FIFO ne bloque plus), propriétaire = UID du processus, mode 600
  ou 400, dossier contenant non lien symbolique, appartenant à cet UID ou à root et
  sans écriture groupe/autres ; chemins avec composant `.`, `..` ou vide refusés.
- identity-check hub : réponse bornée à 16 Kio (avant 64 Kio), `role` exigé
  exactement pour une appartenance active à une campagne, `X-Request-ID` toujours
  un UUID (généré si absent). La cause rpg-kit (`hub_forbidden` pour un 403,
  `token_insecure`…) n'est pas exposée : tout échec reste `service_unavailable`.


Configurer CODEX_JWT_ISSUER et CODEX_JWKS_URL sur le hub de confiance. En développement
seulement, CODEX_JWKS_FILE peut fournir des clés publiques de test. Les jetons doivent
être signés pour l'audience rpg-codex, avec scopes codex:read/write/reveal selon l'action.
Aucun compte, rôle ou consentement n'est créé à partir de l'identité d'un outil.

SSO : CODEX_UI_ORIGIN et CODEX_HUB_ORIGIN sont des origines HTTPS exactes (HTTP
loopback permis en développement). Mutations REST par cookie : Origin exact et
X-CSRF-Token obtenu depuis /auth/me. Par Bearer, JWT revérifié sans repli cookie.
Les contrôles de membership actuel du hub nécessitent un jeton service audience
rpg-hub/scope hub:membership. Recommandé : CODEX_HUB_SECRET_FILE (secret du client hub
`codex`, fichier privé 0600) ; codex émet et renouvelle lui-même ses jetons (JWT de
300 s maximum). Repli : CODEX_HUB_MEMBERSHIP_TOKEN_FILE (jeton déjà émis, relu pour
rotation, sans renouvellement), ignoré si le secret est configuré. Les opérations
concernées échouent (503 `service_unavailable`) sans credential.
Les tokens ne doivent jamais être exposés dans les arguments navigateur.

CODEX_RULES_ORIGIN configure le fournisseur rules de confiance pour les nouvelles
références et statistiques. Une édition narrative dont les références restent
inchangées continue à fonctionner hors ligne. Voir [REST](docs/rest.md) pour
routes, erreurs, droits, pagination et import/export, et [spec v1](docs/spec-v1.md)
pour le contrat interservices.

Le [Studio](docs/studio.md), accessible depuis la page SSO sur `/studio`, fournit
les formulaires bilingues, l’arbre, les scénarios, la recherche, les révélations
et les archives. Générer reste désactivé en attente du contrat gm-agents.

## Recherche et MCP

```sh
.venv/bin/rpg-codex reindex --universe universe/coast
.venv/bin/rpg-codex index-worker --limit 100
export RPG_TOKEN_FILE=/run/secrets/codex-actor.jwt
.venv/bin/rpg-codex mcp
```

Les mutations planifient les jobs d'index ; le worker est une opération explicite.
Embeddings désactivés par défaut : recherche sémantique sans fournisseur = 503.
CODEX_EMBEDDING_PROVIDER=deterministic est réservé au développement/tests ; un
fournisseur externe exige la configuration serveur et le consentement explicite
de chaque univers. Voir [recherche](docs/search.md).

MCP propose service_info, search_lore, get_location/get_npc/get_scene, list_scenes,
reveal, create_entity et update_entity, les règles maison et les outils d'écriture
de l'IA du créateur (univers, éléments, liens, ordre, provenance). HTTP utilise uniquement Bearer, sans cookie ;
stdio relit RPG_TOKEN_FILE privé avant chaque appel protégé, stdout étant réservé
au protocole. Voir [MCP](docs/mcp.md).

Archives Markdown/YAML/wikilinks : [format Obsidian](docs/markdown.md).
Exemple synthétique complet : [Lantern Coast](examples/lantern-coast/universe.md).

## Règles maison (moteur de règles, lot 8)

Chaque univers peut porter des règles maison (`house-rule/<slug>`) qui remplacent, complètent ou ajoutent une recette
du système. Elles sont proposées par les éditeurs de l'univers et validées par son MJ (propriétaire) seul. Les règles
validées sont publiées pour `context.house_rules` de rpg-rules. Voir [docs/house-rules.md](docs/house-rules.md).

## Tables aléatoires (CDC Tables aléatoires, lot 0)

Chaque univers range ses tables aléatoires (`random-table/<slug>` : noms, rumeurs, rencontres, butin), proposées par l'IA
ou écrites par le MJ, lisibles par le MJ seul. rpg-rules les tire, avec ses tables de base. Voir
[docs/random-tables.md](docs/random-tables.md).

## Versions d'univers par campagne (mémoire de campagne, lot 4)

Chaque campagne joue sur sa version de l'univers, copiée de la base ou de la version d'une campagne précédente. Ce qui
s'y passe ne touche pas la base ; le créateur remonte explicitement ce qu'il veut garder, et les modifications de la
base sont proposées aux campagnes, jamais imposées. Voir [docs/campaign-versions.md](docs/campaign-versions.md).

## Partage d'univers (lot 0)

Le créateur partage son univers (privé, personnes choisies, public) sans ses scénarios ni ses quêtes, qui se partagent à
part. Qui le reçoit le rattache à sa campagne : elle a sa version, copiée sans les scénarios non reçus, et ne lit
jamais rien d'autre. Voir [docs/sharing.md](docs/sharing.md).

## Monde partagé (partage d'univers, lot 3)

Le créateur relie plusieurs campagnes à un même monde. Les événements marquants d'une campagne, proposés par le MJ IA à
partir de la mémoire de campagne, deviennent officiels quand son MJ les valide et parviennent aux autres campagnes à leur
séance suivante ; un conflit est tranché par le créateur. Voir [docs/shared-world.md](docs/shared-world.md).

## Co-création (partage d'univers, lot 2)

Le créateur invite des co-créateurs (ils modifient tout) et des contributeurs (leurs écritures sont des propositions,
validées par le créateur ou un co-créateur). Historique de toutes les modifications avec leur auteur et retour en
arrière ; dans le Studio, chacun voit en direct qui modifie quoi et la version de l'autre avant d'enregistrer. Schéma
**v30**. Voir [docs/cocreation.md](docs/cocreation.md).

Univers par chat : le tableau de bord de l'univers (durée, complexité, niveau, manques) est calculé sans IA et partagé
par le chat et le Studio ; la liste de tâches lance portraits, voix, images de lieux et préparation des scènes ; une
modification de l'IA sur un élément corrigé à la main attend le créateur (avant / après) et les écritures d'une
conversation s'annulent. Voir [docs/universe-chat.md](docs/universe-chat.md).

Identité des PNJ : portrait, voix et cri d'un PNJ ou d'un type de créature, proposés par l'architecte d'univers et
confirmés ou relancés par le créateur dans le Studio ; répliques fétiches ; rien de tout cela n'atteint un joueur, hormis
la présence d'un portrait confirmé. Voir [docs/npc-identity.md](docs/npc-identity.md).

Effets visuels de combat : chaque élément d'une action de combat (sort, arme, état, objet ou capacité inventés) reçoit un
effet visuel généré d'après l'école de magie, le type de dégâts et la forme de zone. Le créateur ou le MJ le modifie
dans le Studio (écran « Effets visuels »), et le style « effets » de l'univers ajuste couleurs et rendu. Voir
[docs/visual-effects.md](docs/visual-effects.md).

Direction artistique : chaque univers a sa fiche de style (images, son, voix, interface), modifiable dans le Studio. Voir
[docs/art-direction.md](docs/art-direction.md).

## Validation

```sh
.venv/bin/pytest -q
```

CODEX_TEST_POSTGRES_URL active les tests sur schémas PostgreSQL isolés (extension
vector requise), CODEX_TEST_RULES_URL les lectures du service rules réel, et
CODEX_TEST_HUB_ROOT les parcours avec le dépôt hub local. Aucun de ces tests ne
publie ni ne déploie l'application.

Pour les parcours navigateur réels avec le dépôt hub local, installer aussi les
dépendances de validation puis Chromium :

```sh
.venv/bin/pip install playwright 'argon2-cffi>=23.1,<26' 'alembic>=1.13,<2'
.venv/bin/playwright install chromium
CODEX_TEST_HUB_ROOT=/chemin/vers/rpg-hub \
CODEX_TEST_RULES_URL=http://127.0.0.1:8765 \
CODEX_TEST_POSTGRES_URL=postgresql+psycopg://user:password@localhost/codex_test \
.venv/bin/pytest -q
```

La base de test doit disposer de pgvector et permettre la création de schémas
isolés. Bilan de livraison et preuves : [revue finale](docs/review-12.md).
