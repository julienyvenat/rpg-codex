# Revue sécurité indépendante — ticket 10

Date : 2026-10-15. Commit revu : `91c27cf6f6e5efdab4761e0646315db750135748`.
Verdict : **PASS**, aucun défaut bloquant identifié.

Périmètre : shell et assets Studio, JavaScript, nouvelles routes de permissions,
vue bilingue d'univers, preview joueur et suggestions rules ; delta AccessService,
SSO et conversion des entrées typées. Code métier examiné en lecture seule.

## Contrôles

- /studio et sa prévisualisation exigent un cookie SSO vérifié avec scope read.
  Bearer seul redirige vers la connexion ; session expirée ne permet plus
  l'ouverture ni les appels métier. Le navigateur ne reçoit aucun JWT.
- Toutes les mutations passent par REST et AccessService. Le helper client
  ajoute le CSRF courant ; le serveur exige Origin exact et CSRF de session,
  y compris édition, reveal, reorder, import et logout. Les refus et
  l'expiration ne modifient ni ressource ni révélation.
- Permissions UI viennent de studio_context ; les endpoints restent l'autorité.
  Joueur sans formulaire d'édition, vue bilingue et suggestions rules refusées.
  Les sélecteurs/références utilisent les entités déjà projetées, sans requête
  brute ni voisins privés dans les options.
- Preview joueur produit ses entités/relations côté serveur par les mêmes
  projections que les vraies lectures joueur et vérifie le rôle MJ actuel.
  Sa page ne charge que preview-player, jamais un payload MJ à masquer.
  Changer de campagne conserve l'isolation ; hub indisponible refuse l'aperçu.
- Titres, prose, attributions, noms d'options et erreurs sont insérés avec
  textContent ou les propriétés value des contrôles. Aucun innerHTML,
  interpréteur Markdown, image distante automatique ou wikilink exécutable.
  Les URL de navigation sont internes ; aucun paramètre ne configure un
  fournisseur externe.
- Assets locaux, CSP sans unsafe-inline, frame-ancestors none, nosniff,
  no-referrer et no-store sur le shell. Aucun draft/token dans localStorage
  ou sessionStorage. Le draft reste dans le formulaire sur conflit/indisponibilité.
- Le changement exclude_unset dans entity_input conserve les omissions de
  surcharge ; les schémas/domaines continuent de refuser les champs inconnus
  et null explicite. Aucun assouplissement des politiques métier constaté.

## Preuves indépendantes

Script `/tmp/test_security_codex10.py` : **7 PASS**, comprenant trois probes
sur SQLite et PostgreSQL 14/pgvector réel, plus un parcours Chromium à 390 px
avec vrai hub/SSO PKCE et sessions propriétaire/joueur séparées. La suite
complète reste exécutée par le root.

Probes HTTP : shell privé/Bearer seul, expiration et refus d'écriture sans
mutation, headers, Origin/CSRF sur les actions Studio, preview identique à la
page joueur, campagne distincte, carte de permissions joueur, refus bilingual
et rules-options, hub indisponible.

Parcours navigateur : XSS combinant fermeture de textarea, img/onerror,
script, lien javascript et wikilink distant ; champ d'édition conservé exact,
aucune exécution ni image créée ni requête extérieure au hub/Codex. Conflit
409 après changement serveur, puis 503 réel par retrait du credential hub :
draft conservé, révision serveur inchangée par les échecs. Après restauration,
preview ne charge que son endpoint projeté ; DOM et options du joueur sans
nom ni corps secrets. Aucun stockage navigateur ni token en HTML/URL ; logout
invalide la session et le shell privé redirige ensuite.

Script transmis au root pour conservation. Aucun fichier JSON volumineux,
SQLite ou .venv lu par le reviewer ; les exécutables et APIs applicatives
ont seuls été utilisés pour les états de test.

Probes conservées dans `tests/test_security_studio.py`, avec le harnais
`tests/studio_browser_harness.py`. Root les a réexécutées après 7f9410b : 7 PASS.
