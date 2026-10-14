# Revue indépendante — spécification 01

PASS — 2026-10-14, reviewer root distinct du développeur coder.
Commits contrôlés : `ef6d61a` et correctif `250b1dd`.

Le modèle couvre univers, entités typées, graphe, actes/scènes, rencontres,
indices et liens rules avec édition. Les contrats plateforme sont respectés :
identifiants stables, FR/EN, REST/pagination/erreurs, MCP et attribution,
JWT/SSO, scopes existants et contrôle actuel au hub.

Le correctif demandé distingue présence, tous les champs et champ explicite :
une révélation partielle ne devient pas une révélation globale par NULL.
Les filtrages de relations et recherche empêchent les fuites de secrets.

Validation indépendante : liens locaux résolus, domaines requis vérifiés,
`git show --check` PASS et suite existante `.venv/bin/pytest -q` : 5 PASS.
Aucune implémentation métier déclarée par cette revue documentaire.
Docker demeure un prérequis à résoudre dans le ticket 11.
