# Revue indépendante — Studio 10

PASS — 2026-10-15, commits 91c27cf et 7f9410b, root distinct du développeur.

Studio privé à sessions SSO opaques ; formulaires typés EN/FR, références par sélection, lieux/relations, PNJ/factions/objets/lore, scénario/actes/scènes/rencontres/indices, recherche, révélations/retrait et archives revus. Les données viennent exclusivement des politiques AccessService ; l'aperçu joueur charge une projection serveur distincte. Assets embarqués et CSP locale.

Suite complète root sur 91c27cf : **251 PASS**, SQLite/PostgreSQL/pgvector, rules et hub réels, Chromium. Inclut preuve indépendante sémantique REST/MCP et révocation gm-agents dans tests/test_final_facades.py. Deux textes simplifiés dans 7f9410b, sans changement de comportement.

Revue fonctionnelle game distincte PASS : création/édition ENFR, PNJ wolf PV21 et attribution réelle, relation, scénario avec boucle, rencontre2→4, indice partiellement révélé, recherche FR et révocation effective joueur. Revue sécurité distincte PASS : cookies/Origin/CSRF, XSS, absence de JWT navigateur, options privées, expiration, brouillons sur409/503 sans mutation.

Après le dernier commit, les preuves indépendantes durables **8 PASS** : tests/test_game_studio_browser.py et tests/test_security_studio.py, dont deux parcours Chromium avec SSO réel. Harnais tests/studio_browser_harness.py. Captures finales docs/proofs/studio-player390.png et studio-stats390.png inspectées ; aucun secret d'authentification.

Les récits préservent EN/FR et retours à la ligne ; 409/503 gardent le brouillon. Importer une autre archive invalide le preview précédent. Génération IA désactivée conformément à la condition gm-agents du ticket. Statistiques rules longues et quelques intitulés techniques : limite ergonomique documentée, non bloquante pour v1.
