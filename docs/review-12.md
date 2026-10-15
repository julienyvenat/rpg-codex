# Revue finale indépendante — rpg-codex v1

**PASS — 2026-10-15.** Reviewer principal root distinct du développeur coder,
avec revues indépendantes sécurité et fonctionnelle/game. Périmètre : l'ensemble
de la définition de fini, relue dans l'Objectif par le reviewer principal.
Implémentation finale : e77755f ; preuves Docker dans 2dbcd57. Aucun bloqueur restant.

| Critère de fini | Preuve et résultat |
| --- | --- |
| Univers complet créé, édité et consulté en web UI | Formulaires EN/FR, lieux/relations, PNJ/factions/objets/lore, scénario/actes/scènes/rencontres/indices. Deux parcours Chromium développeur et parcours game indépendant à390px, SSO réel MJ/joueur. [Revue Studio](review-10.md), [revue game](game-review-10.md), [capture joueur](proofs/studio-player390.png), [capture PNJ](proofs/studio-stats390.png). PASS. |
| Secrets MJ protégés par façade | Politiques centralisées, projection avant recherche/total/pagination, révélations par campagne ; owner/co-MJ/player/admin/service, scopes, délégation, révocation, hub indisponible, XSS et sessions. [Audit final sécurité](security-review-12.md) et revues03/06/07/08/09/10. PASS sur REST, MCP et Studio. |
| Recherche textuelle/sémantique isolée et disponible via MCP | PostgreSQL14.24 et pgvector0.8.7 réels, SQLite explicite de développement ; worker incrémental, révisions et opt-in externe. tests/test_final_facades.py compare semantic REST/MCP, isole campagnes/univers, vérifie absence de variation après édition GM et révocation gm-agents. [Recherche](review-06.md), [MCP](review-09.md). PASS. |
| Markdown aller-retour sans perte et import interapplications | Archives ZIP Markdown/YAML/wikilinks, corps/ENFR/relations/politiques/extensions, exemple synthétique complet, dry-run, révisions attendues et rollback atomique. REST import/export et parcours navigateur. [Revue archives](review-07.md), [format](markdown.md). PASS. |
| Docker construit et démarré | Image Python3.12 non root, assets installés, rootfs RO et volume persistant, migrations explicites, santé/redémarrage, runtime REST/MCP/FTS contrôlé dans l'image. BuildKit51canaries privés exclus après correction ; reprobe sécurité19canaries. [Revue Docker](review-11.md). PASS. |
| Toutes les tâches précédentes done avec revue PASS | Tickets01–11 et13 contrôlés, rapports01–11 présents et commits de développement vérifiés ; ticket12 clôt cette revue. SSO13 revalidé par hub réel et Studio. PASS. |

## Validation globale

Commande exécutée depuis le dépôt, avec DSN de base temporaire dédiée et origine
rules locale en lecture seule :

```sh
CODEX_TEST_HUB_ROOT=/home/julieny/rpg-platform/rpg-hub \
CODEX_TEST_POSTGRES_URL=postgresql+psycopg://julieny@127.0.0.1:55671/codex_dev03 \
CODEX_TEST_RULES_URL=http://127.0.0.1:8765 \
.venv/bin/pytest -q
```

**259 PASS en289,19s.** Inclut PostgreSQL/pgvector, rules et hub réels, SDK
MCP HTTP sur TCP et stdio subprocess, quatre parcours Chromium avec SSO réel.
Le code applicatif testé et celui livré ont le même arbre Git rpg_codex :
02581a66a9c77014266a15c2f40ec9a92100223e. Les changements ultérieurs portent
sur Docker, scripts de contrôle et documentation. Pas de répétition inutile
de la suite après ses résultats réussis. Voir README pour prérequis de reproduction.

Contrôles Docker indépendants supplémentaires réellement exécutés :

```sh
sg docker -c 'docker build -t rpg-codex:review11-e77755f .'
sg docker -c 'docker compose --env-file .env.example config --quiet'
sg docker -c 'docker compose --env-file .env.example -f compose.yaml -f compose.traefik.yaml config --quiet'
python3 scripts/docker-context-check.py
python3 scripts/docker-runtime-review.py rpg-codex:review11-e77755f
```

Tous PASS. Image locale conservée :
c94f082759acdf051fa4865636b720b9e9b42247ffec77a71995fc32aec930ee.
Les ressources Docker temporaires sont nettoyées ; aucun service existant touché.

## Conditions d'exploitation et limites du périmètre

SSO nécessite le hub de confiance et le credential privé membership configurés.
Le worker doit être planifié explicitement. Embeddings désactivés par défaut ;
la sémantique exige un fournisseur configuré, avec consentement du propriétaire
avant envoi externe. Générer reste désactivé jusqu'au contrat gm-agents, comme
prévu par la spécification. Les statistiques rules sont lisibles mais longues.
Traefik est préparé et validé statiquement ; aucun déploiement ni push réalisé.
Ces conditions sont documentées, sans bloquer la livraison du référentiel v1.

Objectif et roadmap synchronisés à done pour rpg-codex uniquement.
