# Revue indépendante Studio — ticket 10

Date : 2026-10-15. Commit examiné : `91c27cf6f6e5efdab4761e0646315db750135748`.
Reviewer : agent game_reviewer, distinct du développeur, du reviewer sécurité
et du reviewer principal. Verdict fonctionnel : **PASS**.

## Preuve indépendante

Parcours propre au reviewer : `/tmp/studio_independent_review10.py`, exécuté
avec l'interpréteur du projet, sortie complète dans
`/tmp/studio_independent_review10.log`. Dernière exécution : exit 0, PASS.
La fixture démarre deux vrais serveurs Uvicorn sur ports loopback éphémères,
prépare un hub isolé avec propriétaire, joueur et campagne, puis migre
explicitement la base Codex. SSO navigateur réel et fournisseur rules local
existant en lecture seule (`http://127.0.0.1:8765`), sans simulation du parcours.
Chromium utilise une fenêtre 390 × 844. Tous les serveurs et états temporaires
sont nettoyés à la sortie.

## Parcours vérifiés

- Création par formulaires d'un univers EN/FR, d'un lieu avec terrain et
  population, d'une faction avec raison d'être, puis d'un PNJ.
- PNJ basé sur `rules:monster/wolf`, PV surchargés à 21 ; résolution explicite
  avec valeurs et attributions CC-BY-4.0 visibles. Aucun bloc JSON brut.
  Ajout du récit français, sauvegarde et réouverture : texte conservé.
- Relation PNJ → faction `member_of`, choisie par noms et persistée.
- Scénario avec prémisse française, acte avec objectif, deux scènes avec
  lieu/objectif et issues Gate → Bell → Gate : les retours en jeu sont admis.
  La scène créée sans rencontre ni indice reste utilisable.
- Rencontre ajoutée depuis la scène : créature wolf, effectif 2 puis 4 après
  modification. Aucun éditeur JSON requis pour les données narratives,
  références, créatures ou issues.
- Indice français et mode de découverte distinct. Ressource et deux champs
  admissibles aux joueurs, mais révélation ciblée de `data.text` seulement.
  Prévisualisation et session réelle du joueur montrent le texte, jamais
  `SECRET_DISCOVERY_GM`. Le joueur n'a aucun bouton de modification.
- Recherche en français de « cire », filtrée sur les indices : un résultat
  contenant le texte attendu après exécution explicite du worker d'indexation.
- Retrait du champ depuis le Studio MJ : après rechargement, le texte
  disparaît immédiatement pour le joueur et la présence seule demeure.
  Retrait de la présence : l'indice disparaît entièrement de sa liste.
- À 390 px, absence de débordement horizontal vérifiée dans la projection
  puis dans l'écran de gestion des révélations ; contrôles et textes
  utilisables, aucune exception JavaScript dans le parcours réussi.

## Captures et limites

`/tmp/codex-studio10-player390.png` : capture complète de l'aperçu joueur,
texte de l'indice visible et découverte MJ absente ; inspection visuelle faite.
`/tmp/codex-studio10-stats390.png` : capture de la section PNJ avec références,
PV, attributions et statistiques résolues ; inspection visuelle faite.
Les données sont synthétiques, sans jeton ni secret d'authentification.

L'affichage des statistiques reste long et présente certains noms techniques
rules, mais les PV, actions et attributions sont lisibles et structurés.
Ce constat ergonomique ne bloque pas la livraison v1.

Les tests développeur sur archives, réordonnancement, conflits, indisponibilité
et expiration ont été lus pour comprendre la couverture, sans les compter comme
preuves propres à ce parcours. La revue sécurité et la suite globale restent
les validations séparées des autres reviewers. Aucun blocage fonctionnel
constaté dans le parcours indépendant final.

## Conservation et contrôle final
Parcours conservé dans `tests/test_game_studio_browser.py`, harnais portable
`tests/studio_browser_harness.py`. Root a réexécuté ce parcours après 7f9410b : PASS.
Captures finales conservées dans `docs/proofs/studio-player390.png` et
`docs/proofs/studio-stats390.png`.
