# Recherche et indexation — ticket 06

Migration 4 ajoute segments de champs, jobs et consentement externe d'univers.
Elle conserve les tables antérieures et planifie les entités existantes.
PostgreSQL requiert l'extension pgvector provisionnée par l'opérateur ; le CLI
ne l'installe pas. SQLite vérifie FTS5. Aucune migration ni indexation implicite
au démarrage du serveur.

Les mutations d'entités, suppressions et réordonnancements écrivent leur job
dans la transaction métier. Les fragments modifiés/retirés sont immédiatement supprimés ; les fragments
identiques champ/langue/texte de toutes les générations modèle/dimension sont
promus à la nouvelle révision. Une édition privée ne rend pas le contenu public
indisponible et ne révèle aucun état pending, même avant le worker.
Le worker ignore les anciennes révisions et traite les jobs de manière
idempotente ; les tombstones de suppression restent dans les jobs. Les textes
indexés comprennent noms, prose, tags et données narratives, sans ids de
référence ni métadonnées d'autorisation. Les fragments sont distingués par
champ, langue et contenu, découpés en blocs déterministes de 12 000 caractères.
Leur révision, modèle et dimension sont persistés avec les vecteurs.

`AccessService.search` exige un acteur JWT vérifié, codex:read et un univers
accessible ; la campagne est requise en vue joueur. La projection courante
est construite avant sélection des segments. Chaque fragment doit avoir la
révision actuelle et le même champ/langue/texte dans cette projection.
Champs cachés, sources secrètes, voisins et univers étrangers ne participent
ni aux scores, ni aux extraits, totaux ou filtres de tags.

Mode text (défaut) : PostgreSQL applique ts_rank_cd sur l'agrégat autorisé,
avec dictionnaire anglais/français. SQLite utilise FTS5 et un corpus TEMP
contenant uniquement les documents autorisés. Cela évite que les statistiques
BM25 d'un index global de secrets changent les scores publics. Le corpus TEMP
est supprimé après chaque appel. Les scores sont propres au moteur ; le repli
de développement ne promet pas leur égalité entre SQLite et PostgreSQL.

Mode semantic explicite : cosine pgvector réel en PostgreSQL, produit scalaire
de vecteurs normalisés dans le repli SQLite. Le jeu autorisé est matérialisé
avant la distance ; modèle et dimension doivent correspondre exactement.
Aucun mélange de générations. Un nouveau modèle peut être reconstruit à côté
de l'ancien ; les requêtes au nouveau modèle répondent 503 jusqu'à ce que
les fragments accessibles soient prêts. L'ancien modèle reste utilisable
jusqu'à bascule de configuration. Aucun repli semantic → text.

Résultats : items/total/limit/offset/lang, mode et index_pending. Ordre score
décroissant puis id, défaut limit 20 (1..200), offset >= 0. Les extraits gardent
content_lang et les attributions autorisées exactes. index_pending text porte
seulement sur les textes accessibles non indexés ; aucun compte ni état de
job privé n'est retourné. Une recherche semantic sans fournisseur/capacité,
ou dont les vecteurs accessibles du modèle choisi sont absents, répond 503.

Fournisseurs serveur :

- disabled par défaut : index lexical disponible, semantic indisponible ;
- deterministic : vecteurs SHA-256 de développement/test, exige explicitement
  CODEX_DEVELOPMENT=true ; aucune prétention à la qualité sémantique réelle ;
- http : URL HTTPS d'origine (loopback HTTP dev explicite seulement), POST
  /embed avec model/texts, réponse model/vectors. Timeout 5 s, réponse 2 Mio,
  lots <= 64, validation des dimensions, finitude et norme non nulle.

Configuration : CODEX_EMBEDDING_PROVIDER, CODEX_EMBEDDING_MODEL,
CODEX_EMBEDDING_DIMENSIONS (2..2048), CODEX_EMBEDDING_ORIGIN et clé éventuelle
CODEX_EMBEDDING_API_KEY. La clé reste côté serveur et hors repr/config logs.
Le UUID de corrélation est transmis ; ni prose ni vectors ne sont journalisés.

Un fournisseur externe reçoit du lore seulement après opt-in du propriétaire
via set_embedding_consent. Co-MJ, joueurs et services ne gèrent pas ce choix.
Sans consentement, le worker conserve l'index lexical et marque uniquement le
job interne embedding_not_allowed ; aucun texte/query n'est transmis à ce
fournisseur. Une révocation bloque immédiatement les nouveaux appels et les
requêtes semantic externes. Un échec embeddings conserve le texte indexé et
un code d'erreur générique ; retry explicite, sans message fournisseur brut.

Commandes opérateur internes (ne pas exposer telles quelles en REST/MCP) :

```sh
.venv/bin/rpg-codex migrate
.venv/bin/rpg-codex reindex --universe universe/demo
.venv/bin/rpg-codex index-worker --limit 100
.venv/bin/rpg-codex index-worker --retry-errors
```

Le reindex planifie la révision courante sans supprimer la génération valide
existante ; les mutations métier invalident immédiatement les fragments modifiés de
toutes les générations, en conservant les fragments inchangés. Le worker utilise le fournisseur de la configuration.
Les imports futurs doivent appeler les mêmes méthodes transactionnelles pour
obtenir leurs jobs automatiquement.

Tests : SQLite/FTS5 et PostgreSQL/pgvector réels, champs et corpus secrets sans
influence sur scores/totaux, deux univers/campagnes, langues/provenance,
révisions anciennes, texte injecté incompatible avec la projection, visibilité
et suppressions immédiates, consentement et échecs externes, modèle/dimension,
migration 3→4, jobs du reorder et commandes CLI. Les précédentes suites sécurité,
game design et rules continuent de s'exécuter.
