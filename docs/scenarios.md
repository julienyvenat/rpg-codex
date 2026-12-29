# Scénarios structurés — ticket 04

Les types scenario, act, scene, encounter et clue utilisent les mêmes ids,
révisions, langues, provenances et autorisations que les autres entités.
`AccessService` reste l'unique couche d'accès pour les futures façades.
Les tables de stockage ne deviennent pas des endpoints publics.

La hiérarchie est scenario → act → scene → encounter/clue. Chaque enfant
porte l'id du parent, un entier position >= 0 et des données narratives
validées. Les liens appartiennent au même univers et ont le type attendu.
Les positions sont uniques par univers/parent/type, garanties par la table
codex_scenario_position (FK + UNIQUE) et mises à jour avec les données JSON
dans la même transaction. Une scène peut rester sans rencontre ni indice.
Actes/scènes ont des objectifs ; scène peut référencer un lieu, des PNJ et
des issues. Une issue a un id stable, un texte et une next_scene_id éventuelle.
Les boucles entre issues sont permises ; aucun lien pendant n'est accepté.

Jalons (CDC XP et montée de niveau, XP-3) : un scénario peut prévoir des
`milestones`, chacun avec un id stable (slug unique dans le scénario), un
titre localisé et un `kind` (`chapter_end` pour une fin de chapitre,
`objective` par défaut pour un objectif atteint). Ils restent des données du
MJ, lues par `get_entity`. Un jalon atteint est désigné ailleurs par
`codex:scenario/<slug>#<id>` ; le MJ (ou le MJ IA, qui le propose) le valide
dans rpg-characters, qui en tient le journal. Le MJ peut aussi déclarer un
jalon non prévu.

Une rencontre contient une ou plusieurs entrées créature : référence
rules:monster/<slug> avec edition_id de l'univers et count entier strict
1..200. Une entrée peut relier un npc_id du codex pour une créature nommée.
Les refs sont validées ici par forme/type/édition ; leur résolution distante
et validation statistique appartiennent au ticket 05. Les indices portent
texte, mode de découverte et liste de cibles existantes du même univers.

## Personnages prêts à jouer (`data.pregens`, YVE-120 R-5)

Un scénario peut proposer jusqu'à 6 personnages prêts à jouer dans
`data.pregens` (liste, vide par défaut ; aucun nouveau type ni migration).
Chaque entrée porte un `id` slug unique dans le scénario, un `name` et un
`summary` bilingues (accroche montrée dans « Rejoindre »), puis :

- soit les références de création rules `class_ref` (`class/<slug>`),
  `species_ref` (`species/<slug>`) et `background_ref` (`background/<slug>`),
  ensemble ou pas du tout ; en Starfinder 2e, `ancestry_ref`
  (`ancestry/<slug>`) et, au besoin, `heritage_ref` (`heritage/<slug>`)
  remplacent `species_ref` (l'un ou l'autre, jamais les deux ; le hub en tire
  la fiche à règles calculée par rpg-characters, YVE-505, YVE-506) ;
- soit une `text_sheet` bilingue (fiche en texte seul, univers sans système
  de règles, ≤ 20000 caractères par langue) ; les deux sont permis ;
- `portrait_prompt` (≤ 600 caractères) et `portrait_asset`
  (`media:asset/<uuid>`, portrait produit par l'architecte), facultatifs.

Les références nouvelles (absentes de la version précédente du scénario)
sont confirmées par rpg-rules dans l'édition de l'univers
(`GET /api/v1/editions/{edition}/entities/{type}/{slug}`) : 404 →
`validation_error`, rules injoignable → `service_unavailable`. Un
changement d'édition est refusé tant qu'un prêt-à-jouer porte des
références rules. Les chemins `data.pregens`, `data.pregens.name`, etc.
s'utilisent dans `field_visibility` comme les autres listes ; la recherche
indexe noms, accroches et fiches texte, pas les références ni l'asset.

`AccessService.list_children` vérifie l'accès au parent demandé, filtre les
enfants puis calcule total/pagination. Ordre : position, id. Reorder demande
la liste complète des enfants du parent/type avec nouvelles positions et
expected_revision de chacun. Il retire les positions antérieures puis les
réécrit dans la même transaction verrouillée ; doublon, élément manquant,
révision périmée ou mauvais parent annule toute la mutation. La liste vide
est valide seulement si le parent ne possède aucun enfant de ce type.

Une suppression est refusée si l'entité est encore citée par le graphe,
la hiérarchie, un lieu/PNJ de scène, une issue, une créature nommée ou un
indice. La position de l'entité supprimée est retirée transactionnellement ;
son id reste réservé. Un changement d'édition d'univers ayant des rencontres
est refusé tant qu'une migration validée des références n'existe pas.

La projection joueur filtre récursivement les champs et les références.
Les chemins de visibilité n'utilisent aucun index de liste :
data.issues.next_scene_id s'applique à toutes les issues. Chaque parent et
le champ enfant doivent être players et couverts par une révélation.
Les textes `{en, fr}` sont atomiques afin de garder le repli de langue.
Un acte/PNJ/lieu/scène/cible d'indice invisible disparaît des ids exposés.
Le texte admissible d'une issue peut rester visible tandis que son lien
vers une scène secrète est retiré. Une créature liée à un PNJ invisible est
retirée entièrement, y compris sa référence rules et son effectif. Un count
marqué gm est retiré indépendamment des autres champs de la créature.

Exemple de chemins pour montrer une référence de créature et son effectif :

- data, data.creatures, data.creatures.rules_ref ;
- data.creatures.rules_ref.ref, data.creatures.rules_ref.edition_id ;
- data.creatures.count.

Une révélation d'entité ne publie jamais ses parents, enfants ou PNJ liés.
Une liste appelée sur un parent secret renvoie not_found. Le CRUD d'entités
permet néanmoins de lire une scène expressément révélée, sans exposer son
parent caché. Les totaux ne comptent que les projections admissibles.

Migration 3 : vraie évolution du CHECK des types sur PostgreSQL ; reconstruction
transactionnelle SQLite des tables entité/relations avec copie des données
et FK actives, puis table des positions. La baseline 1 garde son CHECK à cinq
types, même dans le code actuel ; la migration 2 reste additive. Les tests
font évoluer une base v2 contenant entités, graphe et révélations, vérifient
leur conservation et exercent les nouveaux types ainsi que les contraintes
SQL sur SQLite et PostgreSQL réel. Les tests de sécurité antérieurs restent
exécutés dans la suite complète.
