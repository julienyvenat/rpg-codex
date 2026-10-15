# Revue sécurité indépendante — ticket 09

Date : 2026-10-15. Commit revu : `e0fd3e60654b818081b93c0c4e187e9e278df7ee`.
Verdict : **PASS**, aucun défaut bloquant identifié.

Périmètre : serveur MCP et interception des erreurs SDK, contexte HTTP,
runtime partagé, CLI stdio, ajout list_scenes et journalisation. Lecture du
contrat MCP de `docs/spec-v1.md`, de `docs/mcp.md` et des tests du développeur.
Aucun code métier modifié par le reviewer.

## Contrôles

- HTTP vérifie le Bearer à la frontière de chaque requête qui en porte un,
  puis crée un acteur vérifié pour chaque outil protégé. Cookie SSO valide
  sans Bearer ne donne aucun accès MCP ; header vide, Basic, incomplet ou
  invalide donne 401 avec WWW-Authenticate et no-store. Initialisation,
  catalogue et service_info publics ne renvoient aucune donnée métier.
- Contexte d'identité issu du transport, sans principal global ni cache
  d'acteurs. Le champ client ctx est refusé. Les appels concurrents
  propriétaire/joueur gardent leurs projections et leur request_id séparés
  au passage SDK/threadpool ; aucune prose GM ne rejoint la vue joueur.
- Stdio relit le fichier avant chaque outil protégé : permission privée,
  fichier régulier sans symlink, taille bornée ; JWT/signature/scopes et
  expiration revérifiés. Rotation vers scope vide, JWT expiré, fichier public,
  symlink ou autre identité est prise en compte sans redémarrer le serveur.
- Toutes les lectures et écritures utilisent AccessService, y compris les
  agrégats lieu/relations et scène/rencontres/indices. Scope write ne donne
  pas read ; délégation service limitée à la campagne/opération, révocation
  immédiatement effective. Hub indisponible refuse la mutation sans révision
  supplémentaire. Les parents cachés sont filtrés avant total dans list_scenes.
- Schémas fermés et contrôle explicite avant validation SDK : noms inconnus,
  arguments sensibles invalides, mauvais types, champs supplémentaires et
  _restoring_history donnent des erreurs communes sans echo de valeur.
  isError=true, structuredContent et contenu texte JSON restent cohérents.
- Les schémas d'outils ne permettent aucune configuration d'issuer/JWKS,
  base, token ou fournisseur. Les sources et projections des résultats sont
  celles du service partagé ; le getter PNJ ne résout rules que selon les
  champs autorisés. Les agrégats lisent dans la même transaction.
- Opérations synchrones SQL/fournisseurs exécutées dans le threadpool avec
  propagation du contexte. Logs sur stderr, noms d'outils inconnus remplacés
  par unknown, aucun argument ou message d'exception journalisé. Le CLI ferme
  le runtime à l'arrêt ; stdout reste réservé au protocole du SDK.

## Preuves

Probes indépendantes `/tmp/test_security_codex09.py` : **10 PASS** sur
SQLite et PostgreSQL 14/pgvector réel, base codex_dev03 et schémas isolés.
Script transmis au root pour conservation dans les tests du dépôt.

Cas : cookie sans Bearer et injection de contexte, erreurs de schéma/outil
inconnu/flag historique sans fuite, écriture refusée hub indisponible,
scope service write seul puis révocation, appels HTTP concurrents avec
projections et UUID séparés, relecture stdio et rotation des droits,
expiration, permissions et symlink du fichier token.

Les tests du développeur examinés couvrent en complément SDK sur TCP HTTP
réel et subprocess stdio, protocole stdout, rotation JWKS bornée, équivalence
REST des textes/provenances et scènes sous parents secrets. La suite complète
et les fournisseurs réels restent vérifiés par le root ; aucune seconde
exécution de la suite complète par ce reviewer.

Aucun fichier JSON volumineux, SQLite ou .venv lu par le reviewer.

Probes conservées dans `tests/test_security_mcp.py`.
