# Audit final de cohérence sécurité — clôture 12

2026-10-15 — état audité : `2dbcd57`. **PASS**, aucun blocage sécurité réel
restant identifié dans les preuves acquises. Audit documentaire et lecture
des tests conservés ; aucune nouvelle implémentation ni répétition de suite.
L'Objectif global n'a pas été consulté.

| Périmètre | Preuve durable et conclusion |
| --- | --- |
| 03 — autorisation | `security-review-03.md`, `tests/test_security_access.py` : propriétaire/MJ/joueur/service, scopes, hub actuel, campagne/univers, portées et contraintes SQL. |
| 06 — recherche | `security-review-06.md`, `tests/test_security_search.py` : secrets sans influence sur score/total/extrait/pending, révocation, consentement externe. S06-01 corrigé avant worker. |
| 07 — archives | `security-review-07.md`, `tests/test_security_archive.py` : ZIP/YAML bornés, extensions inertes, provenance rules, dry-run et apply atomiques ; métadonnées mal typées corrigées et preview des politiques complet. |
| 08 — REST | `security-review-08.md`, `tests/test_security_rest.py` : cookie/Bearer, CSRF/Origin, erreurs sanitizées, délégation, streaming ZIP ; validation métier POST corrigée en 422. |
| 09 — MCP | `security-review-09.md`, `tests/test_security_mcp.py` : aucun cookie HTTP, fichier stdio relu, scopes/expiration, contexte concurrent isolé et erreurs SDK sans fuite. |
| 10 — Studio | `security-review-10.md`, `tests/test_security_studio.py` : SSO réel, XSS inerte, preview serveur, options privées absentes, 409/503 sans perte du draft, expiration/logout. |
| 11 — image | `security-review-11.md`, `review-11.md`, scripts de contrôle Docker : contexte corrigé et canaris exclus, non-root/RO, credentials privés, volume persistant, runtime installé et migrations explicites. |

Les frontières sont cohérentes : REST/MCP/Studio appellent la même couche
AccessService ; MCP n'accepte pas la session navigateur, Studio exige SSO,
REST distingue l'absence de Bearer d'un header invalide. Les mutations cookie
exigent Origin/CSRF et les actions d'écriture/MJ contrôlent le hub actuel.
La preview ne reçoit aucune vue MJ brute ; le paramètre de restauration
historique reste interne aux archives. Les erreurs et logs ne publient ni
JWT, prose secrète, arguments rejetés ni trace fournisseur.

La limite historique du rapport 03 (« façades non exposées ») est couverte
par les revues 08/09/10. `tests/test_final_facades.py` conserve aussi la preuve
d'équivalence sémantique REST/MCP, d'isolation des campagnes et de révocation
machine après édition privée. Les chiffres de chaque rapport sont historiques,
non additionnables ; la dernière suite complète **259 PASS** est documentée
par le root dans `review-11.md`, sans nouvelle exécution ici.

Limites finales documentées :

- Embeddings désactivés par défaut ; fournisseur, modèle et dimensions sont
  configurés côté serveur. Les vecteurs déterministes servent au développement,
  sans promesse de qualité sémantique d'un modèle de production. L'externe
  exige le consentement propriétaire ; aucune bascule silencieuse en text.
- Générer reste désactivé tant que gm-agents ne publie pas son contrat
  d'architecte ; aucun faux résultat ni clé fournisseur dans le navigateur.
- Traefik n'est pas déployé. Seuls la configuration explicite TLS/net-multimedia
  et le runtime Docker local isolé sont prouvés. Le contrôle installé en image
  utilise un membership synthétique ; le vrai hub/SSO est prouvé séparément
  par les parcours navigateur, sans prétendre à une mise en production.

Ces limites ne rouvrent aucun des blocages corrigés. Aucun service existant
n'a été modifié ou arrêté par cet audit.
