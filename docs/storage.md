# Stockage codex — socle ticket 02

Le stockage métier est interne : aucune nouvelle route ni outil n'expose les
méthodes `raw_*` du repository. Le ticket 03 ajoutera le contrôle d'accès
commun avant livraison des façades métier. Le socle SSO/JWT existant reste
indépendant de ces tables.

Production : `CODEX_DATABASE_URL=postgresql+psycopg://…`, tables préfixées
`codex_` dans le PostgreSQL commun. Le pilote psycopg est déclaré dans le
packaging. Développement : SQLite autorisé seulement avec
`CODEX_DEVELOPMENT=true` et `CODEX_DATABASE_URL=sqlite:///…`.
Sans URL, santé/SSO/MCP diagnostique démarrent comme auparavant ; le socle
métier n'est ni connecté ni migré au démarrage.

```sh
CODEX_DEVELOPMENT=true CODEX_DATABASE_URL=sqlite:///var/codex/domain.db \
  .venv/bin/rpg-codex migrate
CODEX_DEVELOPMENT=true CODEX_DATABASE_URL=sqlite:///var/codex/domain.db \
  .venv/bin/rpg-codex db-status
```

Créer le dossier cible avant la commande SQLite. Ne pas ajouter les URLs
avec secrets dans les commandes enregistrées ; utiliser l'environnement
privé en production. Le CLI ne restitue pas les erreurs fournisseur brutes.

La migration baseline version 1 est explicite, transactionnelle et idempotente.
Elle ne modifie aucune table d'un autre service. Elle refuse une version
inconnue, un schéma incomplet ou des tables codex non versionnées. Les tickets
suivants ajouteront des migrations de version supérieure ; ne pas modifier
une baseline déjà appliquée sur une installation persistante.

Les modèles d'entrée stricts sont dans `domain/schemas.py` ; les tables dans
`domain/models.py`. `Repository` valide à nouveau chaque écriture, contrôle
les références de même univers, réserve les ids et vérifie `expected_revision`.
Les mises à jour ne modifient jamais id/type/univers. Les liens hiérarchiques
imposent un seul parent et aucun cycle. Chaque mutation prend un verrou de
ligne sur l'univers en PostgreSQL ; SQLite de développement sérialise les
transactions avec BEGIN IMMEDIATE. Les ids supprimés restent réservés.

Le socle 02 valide les données narratives location/npc/faction/item/lore.
Les statistiques rules et les scénarios restent aux tickets 04–05 ; les
accords/révélations et la politique d'accès au ticket 03. Aucune autorisation
n'est déduite de ces méthodes de stockage internes.

Validation : persistence SQLite après recréation du moteur, rollback,
révisions, identifiants réservés, contraintes de graphe et compilation DDL
PostgreSQL. Aucune instance PostgreSQL locale n'est disponible ; l'exécution
réelle PostgreSQL reste à valider lors de l'intégration plateforme.
