# Revue indépendante game design — ticket 04

Reviewer : agent game_reviewer, distinct du développeur et du reviewer fonctionnel.
Commits examinés : d6245011d25cfd11ee2d636adc1ec6d0a30959e0 puis
fe59e6abbe1ae199009af25289df2d0e4bbd2d48.
Date : 2026-10-14.

Verdict final : PASS sur fe59e6abbe1ae199009af25289df2d0e4bbd2d48.
Verdict initial : FAIL sur d624501 ; blocage corrigé et recontrôlé.

## Blocage observé

Une révélation ciblée de `data.issues.text`, alors que `data`,
`data.issues` et `data.issues.text` sont admissibles `players`, ne publie
aucun texte d'issue. Le joueur reçoit uniquement id/type/lang.
`AccessService._fields.project` exige que le conteneur `data` soit lui-même
couvert avant de parcourir le sous-champ explicitement révélé.
Cela empêche le MJ de dévoiler progressivement une issue ou un indice sans
révéler tous ses autres champs. Les ancêtres admissibles doivent pouvoir être
parcourus en conservant uniquement les descendants effectivement couverts.

Reproduction indépendante : `/tmp/test_game_review04.py`, test
`test_targeted_issue_revelation`, exécuté avec PYTHONPATH du dépôt : 1 FAIL.

## Contrôles satisfaits sur le commit initial

Lecture indépendante de la spécification scénario, du ticket, des schémas,
du repository, de la projection et de la documentation de scénarios.
Suite `pytest -q tests/test_scenarios.py` : 5 PASS SQLite.
Deux probes supplémentaires indépendants : 2 PASS SQLite.

- Hiérarchie typée scénario → acte → scène → rencontre/indice ; références
  appartenant au même univers ; rejets des références absentes/mal typées.
- Une scène vide de rencontres et d'indices est valide ; l'issue terminale
  peut ne pas désigner de scène suivante.
- Les boucles entre scènes et la boucle d'une scène sur elle-même sont
  admises : revisiter un lieu n'impose pas une progression linéaire.
- Identifiants d'issues locaux, doublons refusés, textes bilingues.
- Effectifs entiers stricts 1–200, référence `rules:monster/...` et édition
  de l'univers ; résolution distante réservée au ticket 05.
- Ordre position/id, permutations atomiques avec révisions et ensemble
  complet des enfants ; positions uniques par parent/type.
- Suppression des ressources référencées refusée ; erreurs de modification
  sans changement de révision.
- Vue joueur : parents, PNJ, destinations d'issues et cibles d'indices cachés
  filtrés ; créature liée à un PNJ caché retirée avec son effectif.
- Liste de rencontres : total et pagination excluent les rencontres secrètes,
  tandis qu'une rencontre révélée par présence publie seulement id/type/lang.

Aucun contrôle PostgreSQL indépendant n'a encore été exécuté par cet agent ;
les preuves développeur/fonctionnelles restent distinctes de cette revue.

## Recontrôle du correctif — PASS

Le diff de fe59e6a permet de parcourir les conteneurs dont un descendant est
explicitement révélé, sous réserve de visibilité admissible de chaque
ancêtre. Les champs frères non couverts restent filtrés, les textes bilingues
restent atomiques et les créatures liées à des PNJ cachés restent retirées.

Exécution indépendante de `/tmp/test_game_review04.py` après correctif :
9 PASS, comprenant les 6 tests du ticket et 3 probes propres au reviewer.
Une quatrième probe a ensuite été ajoutée : les 4 probes du reviewer PASS.
Cette dernière vérifie une révélation ciblée du texte français d'un indice,
la non-publication de son mode de découverte, l'isolation entre campagnes
et le retrait immédiat du texte après révocation de sa portée `field`,
avec maintien de la présence seule.

Le blocage initial sur le texte d'issue est donc levé. Aucun blocage game
design restant constaté dans le périmètre du ticket 04. Les adaptateurs
rules distants et les façades REST/MCP restent les tickets ultérieurs,
conformément à la spécification.

Probes indépendantes conservées après revue : `tests/test_game_scenarios.py`.
