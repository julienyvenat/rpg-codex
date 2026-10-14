# Revue sécurité indépendante — ticket 08

Date : 2026-10-14. Commits examinés : `90a7ec05342206c24c20ee7286d5d88abf16ba6b`
et correctif `34ea2d98114c2e59b5621e5d9cc2cc8dc477563e`.
Verdict : **PASS**, aucun contournement d'autorisation identifié.

Périmètre : routes REST, dépendances, schémas, erreurs, initialisation ASGI,
changements auth/membership et méthodes d'accès ajoutées. Revue en lecture
seule du code métier ; contrat REST et politiques de `docs/spec-v1.md`.

## Contrôles

- Les routes adaptent AccessService et les schémas métier. Aucun accès brut
  au repository ni aux tables dans les handlers. Le DTO joueur garde absents
  les champs privés ; pagination, filtres, recherche et révocations conservent
  la projection commune.
- Authorization absent permet le cookie ; présent vide, Basic, Bearer absent
  ou invalide, schéma non supporté ou malformed donnent 401 sans fallback,
  même avec session valide. WWW-Authenticate: Bearer est préservé.
- Mutations cookie exigent Origin exact et CSRF associé à cette session ;
  Origin absent/null/domaine voisin et mauvais CSRF refusés sans mutation.
  Les requêtes Bearer utilisent leurs propres droits et scopes.
- Machine avec codex:write seul peut écrire uniquement dans sa délégation
  write et sa campagne ; aucun read implicite. La révocation par propriétaire
  write seul prend effet immédiatement. Campagne étrangère et ressources
  privées restent 404 ; interdiction sur contexte accessible reste 403.
- Les erreurs de validation, JSON malformé, route absente et hub indisponible
  portent l'enveloppe commune sans input sensible, prose, token ou erreur
  fournisseur brute. request_id est UUID canonique, identique body/header ;
  Cache-Control: no-store est présent. Les détails de validation restent vides.
- Import lit le flux réellement reçu et refuse plus de 20 Mio, même sans
  Content-Length ; Content-Type ZIP et X-Expected-Revisions sont contrôlés.
  Le dry-run reste le défaut ; aucune révélation historique ne peut être
  créée par un champ _restoring_history soumis au handler public.
- Delta fonctionnel corrigé par `34ea2d9` : le validateur EntityCreate après
  parsing du schéma discriminé rend désormais 422 pour id/type incohérent
  ou carte de visibilité invalide, en routes génériques et imbriquées.
  La réponse ne publie pas le contenu privé de l'input et ne crée rien.

## Probes indépendantes

Script `/tmp/test_security_codex08.py`, transmis au root pour conservation.
Les 10 premières vérifications passent sur `90a7ec0` ; après correctif,
**16 vérifications PASS** avec les deux cas de validation métier ajoutés et
une erreur fournisseur imprévue injectée : 500 interne générique, aucune
trace ni secret dans la réponse, corrélation et no-store conservés.
Moteurs : SQLite et PostgreSQL 14/pgvector réel, base codex_dev03 avec
schémas de tests isolés. La suite complète reste exécutée par le root.

Probes : matrice cookie/Bearer/Origin/CSRF, erreurs sanitizées et corrélation,
search joueur sur deux campagnes/univers, édition GM sans changement du
résultat public avant worker, visibilité révoquée immédiatement, limites
streaming ZIP et headers d'import, flag interne interdit, machine write seul
et délégation révoquée, validation métier générique et nested, erreur 500
imprévue sans fuite de message privé.

La restauration historique demeure interne à ArchiveService ; ne jamais
exposer ce paramètre dans les futurs outils MCP. Aucun fichier JSON
volumineux, SQLite ou .venv lu par le reviewer.

Probes conservées dans `tests/test_security_rest.py`.
