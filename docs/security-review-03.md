# Revue sécurité indépendante — ticket 03

Date : 2026-10-14. Commit revu : `cfdcc18d3a9e310663a55ca951d21c00cf3dac3e`.
Verdict : **PASS**, aucun défaut bloquant identifié sur le périmètre du ticket.

Contrats examinés : section accès de `docs/spec-v1.md`, contrat plateforme
`../docs/identity-v1.md`, baseline `8b800e6`. Revue indépendante de
`core/actor.py`, `core/auth.py`, `core/membership.py`, changements SSO,
`domain/access.py`, transactions, migration 2 et contraintes de stockage.
Aucun code métier modifié par le reviewer.

## Résultats

- Acteur obtenu après vérification JWT, identité immuable, scopes exacts et
  expiration revérifiée à chaque opération. Un admin global ne gagne aucun
  accès privé ; un service ne reprend ni propriété ni accord utilisateur.
- Toute écriture vérifie l'appartenance actuelle. Les lectures MJ déléguées
  vérifient aussi le rôle actuel. Hub absent/invalide : refus générique et
  aucune mutation. Origine hub configurée, TLS hors loopback dev, absence de
  redirection, réponse et délai bornés, jeton service hors URL.
- Accords, campagne liée, rôle et délégation par opération sont contrôlés
  dans la couche commune. Contrôle et mutation partagent transaction/verrou
  d'univers ; les révocations locales ne peuvent s'intercaler.
- Vue joueur : présence explicite, visibilité de ressource et des parents,
  champs admissibles couverts par une portée ; aucun secret ni carte de
  visibilité, révision ou date. Les relations exigent leurs deux extrémités
  visibles. Filtres tags et pagination portent sur les projections autorisées.
- Portées presence/field/all_fields distinctes ; global ne publie pas les
  champs GM. Retrait de presence retire les portées associées. Les marqueurs
  utilisent une chaîne vide non nullable : doublons et NULL refusés en SQL.
- Les sources sont dérivées du contenu visible conformément aux obligations
  d'attribution ; les provenances attachées à un champ caché sont retirées.
  Le propriétaire conserve sa lecture privée même sans claim de campagne ;
  un MJ sans accord est limité à la projection joueur de sa campagne.

## Vérification exécutée

`tests/test_access.py tests/test_identity.py` : **21 PASS**, avec SQLite et
PostgreSQL 14 réel dans une base dédiée `codex_security03`.

Six probes supplémentaires indépendantes, écrites dans
`tests/test_security_access.py` (conservées après revue) : **12 PASS** sur les deux moteurs. Elles
vérifient la séparation campagne/opération des services, le rôle service
player refusé, la révocation hub, l'absence d'influence des ressources/tags
cachés sur les pages, le refus sans mutation des révélations/créations lorsque
le hub manque, les contraintes SQL de présence, les frontières propriétaire/MJ
sans accord, les nouveaux champs sous portée globale et la révocation de
visibilité. Aucune lecture directe de fichier SQLite/JWKS/.venv effectuée.

Limite de périmètre : le ticket n'expose encore aucune façade métier REST/MCP/UI.
Leur revue devra vérifier l'utilisation exclusive d'AccessService, la traduction
des erreurs 401/403/404/503, le header no-store et les protections Origin/CSRF
des mutations authentifiées par cookie.
