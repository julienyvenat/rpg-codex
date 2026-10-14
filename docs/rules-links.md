# PNJ et objets liés aux règles — ticket 05

Un PNJ narrative peut rester sans statistiques. Son stat_block éventuel
conserve uniquement `base: {ref: rules:monster/<slug>, edition_id}` et les
surcharges `hit_points`, `resistances`, `actions`. Aucun stat block complet
n'est dupliqué en base codex. Les listes remplacent le champ original,
sans concaténation ; omettre une surcharge pour utiliser la base, une valeur
null explicite est refusée.

L'adapter serveur `RulesProvider` récupère les contrats réels :
`/api/v1/editions/{edition}/entity-types` contient la liste sous `data`, chaque
type porte sa `schema`. L'entité est sous `data` de l'enveloppe, ses nombres
sous `data.data` et sa prose de langue sous `data.localized`. Les métadonnées
license/attribution sont à la racine. L'adapter vérifie id/type/édition/langue,
les données neutres identiques EN/FR et les schémas JSON Schema 2020-12.

Les surcharges sont adaptées aux champs de rules :

- hit_points remplace data.hp.average, en gardant la formule source ;
- resistances remplace data.damage_resistances, validé contre les codes de
  dégâts du schéma de l'édition ;
- actions fournit une ou deux langues EN/FR de listes `{name, text_md}`.
  La liste choisie remplace localized.actions et met à jour
  data.action_counts.actions. Deux traductions doivent avoir le même nombre
  d'actions. Chaque liste est bornée à 200 éléments.

Après fusion, les données sont à nouveau validées contre le schéma effectif
du fournisseur. La prose hp/resistances devenue obsolète est retirée de la
vue résolue ; les valeurs structurées font autorité. Une action EN servant
de repli à une lecture FR indique son content_lang de champ. Les attributions
légales originales ne sont ni traduites ni réécrites ; la réponse résolue
ajoute séparément la mention déterministe des surcharges appliquées.

Les objets sont maison (mode homebrew, catégorie, poids kg/valeur non négatifs,
unité de valeur et propriétés narratives) ou mode rules, avec seulement une
référence rules:equipment/... ou rules:magic_item/... et édition. Le mode rules
est inféré si rules_ref est fourni sans mode. On ne mélange pas poids, valeur
ou propriétés maison avec un objet référencé en v1. Une mécanique maison
arbitraire reste hors périmètre.

Créer une nouvelle référence ou modifier les statistiques/rencontres passe
par le fournisseur avant écriture. Édition incorrecte, référence absente ou
surcharge invalide : validation_error. Dépendance indisponible, enveloppe ou
schéma fournisseur invalide : service_unavailable sans mutation ni réservation
partielle d'id. Éditer seulement narration/nom/visibilité, avec recette
statistique inchangée, ne sollicite pas rules et reste possible hors ligne.
Retirer entièrement une référence ne nécessite pas de requête amont.

Les sources EN et FR exactes sont enregistrées avec édition/langue et un
field_path attaché à la référence. Les métadonnées de ces chemins sont gérées
par le serveur ; une édition narrative de sources ne peut pas falsifier leurs
licences/attributions. Les sources utilisateur d'autres champs sont conservées.
Aucune présence d'une surcharge secrète n'est inscrite dans ce snapshot : les
mentions de modification de la vue résolue dérivent uniquement des surcharges
visibles au lecteur.

`AccessService.get_entity` reste une lecture narrative par défaut.
`get_npc`, `get_item` ou `get_entity(resolve_rules=True)` résolvent les règles
à partir de la projection déjà autorisée. Une base/ref dont ref ou edition_id
est caché n'entraîne aucun appel au fournisseur, aucune métadonnée amont ni
fausse statistique résolue. Les joueurs reçoivent la base publique et seulement
les surcharges explicitement visibles ; cette vue ne déclare pas exposer les
surcharges MJ cachées. Les créatures liées à un PNJ caché et leurs sources
restent retirées de la rencontre. Une référence rules dans un corps de lore
peut toujours conserver sa provenance utilisateur, indépendamment d'un lien
statistique de même ref.

Configuration serveur : CODEX_RULES_ORIGIN, URL HTTPS d'origine sans path,
identifiants ni query ; HTTP seulement pour localhost/127.0.0.1/::1 avec
CODEX_DEVELOPMENT=true. L'instance RulesProvider est injectée par le serveur,
jamais fournie dans une requête utilisateur. Timeout 5 s par appel, réponse
1 Mio maximum, aucune redirection, aucune URL dictée par le contenu ou le
schéma ; refs JSON Schema externes refusées, profondeur/volume du schéma bornés.
Le UUID de corrélation HTTP est transmis à rules. Aucun secret ou message
fournisseur brut n'est renvoyé. Sans provider configuré, les écritures qui
exigent rules répondent service_unavailable.

Les champs restent dans le JSON discriminé existant ; aucune évolution SQL
supplémentaire n'est nécessaire. La migration 3 et les contraintes de positions
restent celles du ticket 04. Les tests SQLite/PostgreSQL couvrent références,
éditions, surcharges, rollback, narration hors ligne, références secrètes,
provenance et métadonnées protégées. CODEX_TEST_RULES_URL active un test en
lecture seule contre le vrai service : schéma monster/wolf, HP/actions/dégâts,
objets equipment/torch et magic_item/bag-of-holding, attributions exactes EN/FR.
Les tests n'arrêtent ni ne modifient ce service et n'accèdent pas à ses fichiers
de données.
