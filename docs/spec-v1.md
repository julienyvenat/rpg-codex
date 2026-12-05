# rpg-codex — spécification v1

Date : 2026-10-14. Contrat cible du ticket 01 ; les fonctionnalités métier
ci-dessous restent à implémenter dans les tickets 02–11. Le dépôt actuel
fournit un squelette FastAPI, le diagnostic MCP et le socle client SSO ;
ces éléments ne prouvent aucune conformité métier ni autorisation codex.

## 1. Périmètre et décisions

Codex conserve et édite les univers, leur graphe de lore et les scénarios.
Il sert les mêmes données autorisées via REST, MCP et Studio. Les campagnes
et leurs membres appartiennent au hub ; codex conserve leurs références et
les révélations propres à chaque campagne. Les règles et statistiques de
créatures appartiennent à rules ; les médias restent dans media.

| Sujet | Décision v1 |
|---|---|
| Application | Python 3.10+, FastAPI, SQLModel ; schémas de transport distincts des tables |
| Stockage | PostgreSQL commun à la plateforme, tables/schéma codex isolés et migrations versionnées ; aucun accès aux tables privées des autres services |
| Recherche | FTS PostgreSQL et pgvector ; fournisseur d'embeddings configurable ; repli SQLite de développement explicite et testable |
| Génération | gm-agents possède les agents et les jobs ; codex reçoit des mutations autorisées, sans fournisseur LLM intégré |
| PNJ | Référence `rules:monster/<slug>` avec édition et surcharges validées ; aucun stat block dupliqué comme source de vérité |
| Accès | Propriétaire d'univers, MJ explicitement autorisé, joueur limité aux champs révélés de sa campagne |
| Échange | Markdown UTF-8, frontmatter YAML et wikilinks Obsidian, aller-retour des données persistées sans perte |
| Façades | REST `/api/v1`, MCP HTTP `/mcp` et stdio, UI Studio avec SSO hub |

Les contrats normatifs sont [conventions inter-services](../../docs/conventions-inter-services.md)
et [identité et autorisation](../../docs/identity-v1.md). Toute divergence
requiert de modifier le contrat avant l'implémentation ; aucun ticket ne
revendique une conformité sur la seule présence de ce document.

## 2. Identités, langues et versionnement

Un identifiant local est `<type>/<slug>` ; la référence externe correspondante
est `codex:<type>/<slug>`. Types et slugs suivent
`[a-z0-9]+(?:[_-][a-z0-9]+)*`. Exemples : `universe/grey-coast`,
`location/old-port`, `npc/mara`, `scenario/missing-light`, `scene/arrival`.
Les identifiants d'univers sont uniques dans codex. Ceux des entités et des
relations sont uniques **par univers** : `(univers, id)` (schéma version 7), le même
`location/rusty-flagon` peut exister dans deux univers sans interférence ni
signal d'existence (un `conflict` ne se produit que pour un doublon dans l'univers
visé). Le slug est
créé à partir du nom EN si disponible, sinon de la langue d'origine ; une
collision reçoit un suffixe stable. Renommer/traduire ne change jamais l'id.
Un id supprimé est réservé dans son univers et ne peut pas y être réattribué.

Chaque référence rules est un objet `{ref, edition_id}`. Son édition doit
correspondre à celle de l'univers. Un changement d'édition exige une
revalidation explicite de toutes les références ; v1 refuse un changement
quand des références existantes ne peuvent pas être validées.

Les champs traduisibles persistés sont des objets `{en, fr}` ; une traduction
absente est `null`. Le contenu utilisateur garde sa langue d'origine.
REST/MCP acceptent `lang=en|fr`, défaut `en`, autre valeur : validation.
Une projection indique `lang` ; tout repli EN indique `content_lang: en`
au niveau du texte concerné. Les vues d'édition/export explicitement bilingues
conservent les objets `{en, fr}` indépendamment du paramètre `lang`.

Toute ressource mutable porte `revision` (entier croissant), `created_at` et
`updated_at` UTC. Les mutations d'une ressource existante portent
`expected_revision` ; une révision périmée donne `conflict` sans écriture.
Les schémas import/export portent `schema_version: 1`.

## 3. Modèle de données

### Univers et graphe

| Modèle | Champs et contraintes principales |
|---|---|
| `Universe` | `id`, `owner_sub`, `edition_id`, `name`, `description`, révision/dates ; propriétaire = identité utilisateur hub |
| `UniverseServiceGrant` | `id`, `universe_id`, `service_sub`, `campaign_ref`, opérations autorisées, dates ; délégation explicite du propriétaire |
| `UniverseGMGrant` | `universe_id`, `user_sub`, `can_edit`, dates ; accord explicite du propriétaire, révocable |
| `CampaignUniverse` | `campaign_ref`, `universe_id` ; lien créé par propriétaire/MJ éditeur après vérification actuelle au hub |
| `Entity` | `id`, `universe_id`, `type`, `name`, `body`, `visibility`, `field_visibility`, `data`, `tags`, `sources`, révision/dates |
| `Relation` | `id`, `universe_id`, `source_id`, `target_id`, `kind`, `visibility`, `field_visibility`, données/révision/dates |
| `Revelation` | `campaign_ref`, `universe_id`, `resource_id`, `scope=presence|all_fields|field`, `field_path` requis seulement pour `field`, `revealed_by`, `revealed_at` ; clé unique campagne/ressource/scope/champ |
| `EntityIndex` | ressource, champ/langue, révision, modèle/dimension embedding, texte/vector ; donnée dérivée, jamais vérité métier |
| `IndexJob` | ressource/révision, état, tentatives ; créé transactionnellement avec une mutation |
| `ReservedId` | `(universe_id, id)` ; identifiant supprimé réservé dans son univers ; empêche sa réutilisation |

Les types de base sont `location`, `npc`, `faction`, `item`, `ability`, `lore` ;
`scenario`, `act`, `scene`, `encounter`, `clue` complètent le même modèle.
`data` est validé par un schéma discriminé selon `type`, jamais un objet
libre utilisé directement comme réponse. Aucun champ interne (`owner_sub`,
index, jobs, notes de validation) n'est envoyé implicitement aux joueurs.

Relations v1 : `contains` (lieu → lieu), `member_of` (PNJ → faction),
`located_in` (PNJ/faction/objet → lieu), `knows` (PNJ → PNJ),
`allied_with` / `opposed_to` (faction → faction), `related_to` (lore → entité, y compris capacité).
`knows` est dirigée ; les relations symétriques sont stockées une fois avec
ordre canonique des ids. Les extrémités sont dans le même univers.
Un lieu a au plus un parent `contains` ; aucun cycle, y compris indirect.
Les autres graphes peuvent avoir des cycles. La hiérarchie scénaristique
utilise les liens parentaux ci-dessous plutôt que des relations libres.

Une suppression référencée est refusée (`conflict`) ; le client supprime ou
réaffecte explicitement les liens enfants, rencontres, indices et références
avant la ressource. Une suppression retire index et révélations associés
transactionnellement et réserve l'id ; pas de suppression implicite d'un
univers entier en v1.

### Scénarios structurés

| Type | Données spécifiques |
|---|---|
| `scenario` | résumé, objectifs, prémisse, conditions de départ et conclusions possibles |
| `act` | `scenario_id`, `position`, titre et objectif |
| `scene` | `act_id`, `position`, objectif, `location_id` nullable, `npc_ids`, issues |
| `encounter` | `scene_id`, `position`, créatures `{rules_ref: {ref, edition_id}, count}`, contexte |
| `clue` | `scene_id`, `position`, texte, mode de découverte, `target_entity_ids` |

Les ids liés appartiennent au même univers et ont le type attendu. Positions
entières positives ou nulles, uniques par parent et type ; un réordonnancement
est une mutation transactionnelle. Une scène peut n'avoir aucune rencontre.
`count` est un entier de 1 à 200, pas une chaîne ni un nombre flottant.
Les issues contiennent un id local stable, des textes, et éventuellement
`next_scene_id` ; boucles de jeu autorisées, références pendantes refusées.
L'ordre exposé est `position`, puis `id`. La progression jouée et l'historique
de session appartiennent au hub/table, sans modifier le scénario de préparation.

### PNJ, objets et provenance

Un PNJ porte identité narrative, faction/lieu via relations et un
`stat_block` nullable `{base: {ref, edition_id}, overrides}`. `base.ref`
est obligatoirement `rules:monster/...`. Surcharges admises en v1 :
`hit_points` entier positif, `actions` et `resistances` selon les schémas
structurés de l'édition rules. Aucun champ inconnu ni remplacement de
l'identifiant/édition. Le validateur récupère le schéma et la créature via rules
`/api/v1/editions/{edition}/entities/{type}/{slug}` dans
l'édition enregistrée, valide le résultat fusionné et conserve la liste des
modifications. La fusion remplace le champ indiqué, jamais une concaténation
implicite de listes. Sans rules disponible, la lecture narrative reste
possible ; validation/création/modification statistique échoue en 503 sans
mutation. Une référence inexistante produit `validation_error`.

Un objet est soit lié à `rules:equipment/...` ou `rules:magic_item/...`
avec édition, soit maison : `name`, description, catégorie, poids nullable
(nombre positif ou nul, unité kg), valeur nullable (nombre positif ou nul,
unité indiquée), propriétés textuelles bilingues. Les propriétés maison
n'accordent pas de mécanique implicite ; un schéma de règles supplémentaire
exige une future version. Le schéma réellement accepté par rules prévaut sur
les noms illustratifs de ses catégories.

Une capacité `ability/<slug>` (réf longue `codex:ability/<slug>`) décrit un
pouvoir, une technique ou une bénédiction propre à un univers, absent des
règles : les capacités de rules restent référencées côté rules (`rules:spell/...`,
`rules:feat/...`), le codex ne les duplique pas. `data` strict : `kind`
(catégorie libre, défaut `other`), `effect` et `cost` (textes bilingues),
`usage` (`max_uses` 1..1000 et `recharge` `short_rest|long_rest|none`) et
`prerequisites` (liste de textes bilingues). Les effets sont purement
descriptifs : aucun moteur d'effet exécutable en v1, characters et gm-agents
interprètent le texte. Visibilité, révélations par champ, recherche, export
Markdown et sources suivent les autres types. Introduit par la migration 6.

`sources` conserve référence, licence, attribution exacte et mention des
modifications pour chaque contenu externe. Réponses REST/MCP, extraits,
exports et Studio conservent les métadonnées applicables au contenu affiché.
La résolution de statistiques compose les attributions rules et codex.
Une provenance attachée à un champ secret reste secrète avec ce champ.

## 4. Autorisation et révélations

Audience JWT `rpg-codex`, validation RS256/issuer/JWKS et claims selon le
contrat commun. Les scopes existants du hub sont exacts : `codex:read`,
`codex:write`, `codex:reveal`. Recherche et export exigent `codex:read` ;
import et gestion des accords/liens exigent `codex:write` en plus des droits
détaillés ci-dessous. Aucun nouveau scope hub n’est requis en v1.
Le scope est nécessaire mais ne suffit jamais. Un rôle global `admin`
n'accorde pas de contenu privé. Toute écriture et action MJ vérifie en plus
l'appartenance actuelle auprès du hub ; hub indisponible : refus en 503,
sans mutation. Les lectures privées peuvent employer les claims non expirés.
Le contrôle actuel utilise `GET /api/v1/identity/check` du hub avec `subject`
et, pour une campagne, `campaign_ref` ; il exige `active=true` et le rôle
attendu. Codex reçoit un jeton service audience `rpg-hub`, scope
`hub:membership`, et est enregistré avec `global_membership` pour vérifier
le compte actif du propriétaire lors d’une écriture sans campagne. Une
assertion de propriété ne contourne jamais ce contrôle actuel.

| Opération | Propriétaire | MJ utilisateur | Joueur | Service gm-agents |
|---|---|---|---|---|
| Lire vue complète | Oui | Accord d'univers explicite et campagne liée dont il est MJ | Non | Campagne liée, rôle `gm` et délégation explicite à ce service |
| Modifier lore/scénario | Oui | Accord `can_edit` et rôle MJ actuel | Non | Même contexte MJ et délégation autorisant l'écriture |
| Révéler/retirer une révélation | Oui, dans une campagne dont il est MJ | Accord `can_edit` et rôle MJ actuel | Non | Délégation autorisant `codex:reveal` et rôle MJ actuel |
| Lire vue joueur | Oui | Oui | Membre de la campagne liée, champs révélés | Selon délégation et rôle de campagne |
| Gérer accords/liens d'univers | Oui, avec `codex:write` | Non | Non | Non |
| Importer/exporter univers complet | Oui, scope read/export ou write/import | Accord `can_edit` et rôle MJ actuel | Non | Seulement si délégation et scopes de lecture/écriture |

La délégation machine est enregistrée dans codex par le propriétaire, limitée
à un univers, une campagne et des opérations. Elle ne transforme pas le
service en propriétaire et ne reprend pas implicitement un accord utilisateur.
Créer un univers exige un `sub=user/...` et `codex:write`. Le lien campagne
requiert une appartenance MJ actuelle ; un joueur ne choisit pas une campagne
arbitraire pour étendre ses permissions.

`visibility` vaut `gm` (défaut) ou `players`. `field_visibility` mappe les
chemins de champs exposables à ces mêmes valeurs ; défaut `gm`. Les chemins
sont des chemins canoniques validés contre le schéma, sans wildcard ni index
de liste instable. Pour un sous-champ, chaque parent doit être admissible.
Une entité ou relation `gm` reste invisible à un joueur. Pour la rendre
révélable, le MJ la marque `players`, puis crée une révélation de campagne.
Les champs `gm` ne sont jamais publiés par une révélation globale.

Pour un joueur, accès à une ressource = lien campagne/univers valide,
appartenance de campagne, ressource `players` et révélation d'entité dans
cette campagne. Un champ est retourné seulement s'il est `players` et couvert
par la révélation globale ou une révélation explicite du champ. Révéler un
champ implique une révélation d'entité qui ne publie que l'id/type minimaux
et les champs expressément choisis ; la révélation globale ajoute tous les
champs actuellement `players`. La réponse au MJ précise cette portée, y
compris qu'un futur champ rendu `players` devient visible sous révélation
globale. Retirer la révélation d'entité retire aussi ses révélations de champs.
Au stockage, `presence` ne révèle que l’existence/id/type ; `all_fields`
couvre tous les champs admissibles et `field` couvre uniquement son chemin
validé. Une contrainte de stockage et le service garantissent un seul marqueur
par campagne/ressource/portée, y compris lorsque `field_path` est nul ;
la présence de NULL ne doit pas permettre des doublons PostgreSQL.
Une écriture `field` ou `all_fields` crée aussi le marqueur `presence`
si absent, dans la même transaction. `field_path=null` n’implique donc jamais
une publication globale : seul `scope=all_fields` la demande explicitement.
Retirer `presence` retire les trois portées ; retirer `field` ou `all_fields`
conserve `presence` et les autres révélations.
Une révélation ne change aucune visibilité et ne se propage pas à une autre
campagne. Les résultats d'écriture sont idempotents pour la même portée.

Relations et références de scénario sont projetées seulement si leur propre
visibilité et les deux ressources concernées sont autorisées. Une scène
révélée ne révèle pas automatiquement PNJ, lieu, rencontres ou indices.
Aucun titre, id cible, nombre, facette ou suggestion ne révèle une ressource
cachée. Ressource privée inaccessible : 404 ; opération interdite sur une
ressource déjà accessible : 403. Les joueurs n'obtiennent ni carte des champs
secrets ni métadonnées de révélations d'autres campagnes.

La politique est appliquée dans le repository/service d'accès avant recherche,
total, pagination, sérialisation et cache. REST/MCP/UI ne reconstituent jamais
une vue filtrée depuis une réponse brute. Les éventuels caches sont segmentés
par univers, campagne, identité/permissions et révision d'autorisation ; une
révocation ou modification de visibilité les invalide. Les façades privées
répondent `Cache-Control: no-store`.

## 5. Recherche et indexation

Recherche obligatoirement limitée à un univers autorisé, avec `campaign_ref`
obligatoire pour la vue joueur. Modes `text` (défaut) et `semantic` explicites ;
filtrage par type/tag, limites communes et langue. L'ordre textuel est rang
FTS décroissant puis id ; sémantique distance croissante puis id. Les résultats
portent id, type, textes/extraits autorisés et provenance ; pas d'extrait
fabriqué depuis des champs cachés.

L'index est construit par champ/langue avec segmentation stable. Un joueur
classe uniquement les segments de champs actuellement autorisés ; le texte
secret n'influence ni score, ni total, ni ordre. Filtres d'univers et
autorisation sont appliqués avant sélection vectorielle/limite. Une relation
ou le texte d'un voisin privé ne contribue pas à un résultat public.

Chaque mutation écrit un job d'indexation dans la même transaction. Le worker
traite les révisions de manière idempotente, remplace les segments concernés
et ignore un job plus ancien que la révision courante. Suppression et changement
de visibilité retirent immédiatement l'accès aux segments concernés, même si
le worker est en retard. Les requêtes écartent un segment dont la révision ne
correspond plus à la ressource ; une réponse indique `index_pending` si des
ressources accessibles attendent leur index, sans compter les ressources privées.
Une commande de réindexation reconstruit l'index dérivé sans modifier le lore.

Modèle d'embeddings, dimension et version d'index sont enregistrés ; changement
de modèle = reconstruction séparée puis bascule, jamais mélange de dimensions.
Un fournisseur distant reçoit du lore seulement si autorisé par la configuration
de l'univers ; défaut fournisseur local ou mode sémantique indisponible.
Texte, secrets et embeddings ne sont pas journalisés.

En développement SQLite : recherche textuelle via FTS5, embeddings de test
locaux déterministes et distance calculée sur les seuls segments autorisés.
Ce repli n'est pas la configuration de production. Si une capacité requise
manque, le mode concerné répond 503, sans bascule sémantique → textuelle cachée.
Les tests de production vérifient aussi SQL PostgreSQL/pgvector ; le repli ne
prouve pas à lui seul leur compatibilité.

## 6. REST

Préfixe `/api/v1`, schéma `/api/openapi.json`, documentation `/api/docs`.
Dans les routes, `{type}/{slug}` sont deux segments ; aucun id contenant `/`
n'est traité comme un segment unique. Les corps/réponses sont typés et les
champs/filtres inconnus refusés. PATCH ne peut changer id, type ou univers.

| Route relative | Méthodes / usage |
|---|---|
| `/universes` | GET liste autorisée ; POST création |
| `/universes/{slug}` | GET ; PATCH métadonnées/édition avec revalidation |
| `/universes/{slug}/gm-grants` | GET/POST propriétaire ; DELETE `/{user_slug}` |
| `/universes/{slug}/service-grants` | GET/POST propriétaire ; DELETE `/{grant_slug}` |
| `/universes/{slug}/campaigns` | GET/POST propriétaire ; DELETE `/{campaign_slug}` |
| `/universes/{slug}/entities` | GET liste (type/tag/campagne) ; POST schéma discriminé |
| `/universes/{slug}/entities/{type}/{entity_slug}` | GET/PATCH/DELETE ; `view=localized|bilingual` explicite, bilingue réservé aux éditeurs |
| `/universes/{slug}/relations` | GET liste filtrée ; POST |
| `/universes/{slug}/relations/{relation_slug}` | GET/PATCH/DELETE |
| `/universes/{slug}/scenarios/{scenario_slug}/acts` | GET ordonné ; POST `act` |
| `/universes/{slug}/acts/{act_slug}/scenes` | GET ordonné ; POST `scene` |
| `/universes/{slug}/scenes/{scene_slug}/encounters` | GET ; POST `encounter` |
| `/universes/{slug}/scenes/{scene_slug}/clues` | GET ; POST `clue` |
| `/universes/{slug}/scenes/{scene_slug}/reorder` | POST positions révisées en transaction |
| `/universes/{slug}/search` | GET `q`, `mode`, `types`, `tags`, `campaign_ref`, `lang` |
| `/universes/{slug}/revelations` | GET MJ, filtrée par campagne ; POST ressource/campagne/portée explicite et champ éventuel |
| `/universes/{slug}/revelations/{revelation_slug}` | DELETE retrait |
| `/universes/{slug}/export` | GET archive Markdown complète, propriétaire/MJ éditeur |
| `/universes/{slug}/import` | POST archive, `dry_run=true` par défaut, puis application explicite |

Les scénarios/actes/scènes/rencontres/indices sont aussi modifiables via
le CRUD d'entités ; les routes imbriquées utilisent exactement les mêmes
services et validations. Les identifiants techniques d'accord/révélation
utilisent un UUID comme slug. Les révélations conservent leur clé d'unicité
métier en plus de cet identifiant.

POST crée avec 201, PATCH/GET avec 200, DELETE avec 204. Les listes produisent
`items,total,limit,offset,lang`, filtre avant total ; `limit=1..200` défaut 50
(recherche 20), `offset>=0`, ordre stable terminé par id. Les détails d'édition
conservent les objets bilingues annoncés par leur schéma. La santé
`GET /healthz` retourne `{status, service: rpg-codex, version, started_at,
dependencies}` (base seulement ; voir `docs/docker.md`, page santé lot 1).

Les erreurs REST utilisent toujours `{error: {code, message, details: []},
request_id}` : 400 bad_request, 401 unauthorized, 403 forbidden,
404 not_found, 409 conflict, 422 validation_error, 429 rate_limited,
500 internal_error, 503 service_unavailable. Validation FastAPI, route
absente et erreur imprévue sont incluses. Ni valeurs brutes sensibles ni
traces dans les réponses. `WWW-Authenticate` / `Retry-After` sont préservés.

## 7. MCP et logique partagée

SDK Python officiel `mcp`, version compatible déclarée dans le packaging.
Streamable HTTP `/mcp` sans redirection, lifespan FastAPI ;
`rpg-codex mcp` en stdio (protocole seul sur stdout, logs stderr).
HTTP reçoit le Bearer sous TLS ; stdio lit/recharge le fichier privé
`RPG_TOKEN_FILE` avant chaque outil protégé. Sans identité, seul
`service_info` est public. Un MJ IA ne reçoit sa vue MJ qu'avec campagne,
rôle et délégation validés ; le nom de l'outil ne donne aucun privilège.

| Outil | Arguments principaux et effet |
|---|---|
| `search_lore` | univers, q, mode, campagne, types/tags, lang, limit/offset ; page autorisée |
| `get_location` | univers, id `location/...`, campagne/lang ; lieu et liens autorisés |
| `get_npc` | univers, id `npc/...`, campagne/lang ; narrative, statistiques résolues si autorisées, sources |
| `get_ability` | univers, id `ability/...`, campagne/lang ; capacité autorisée (lecture seule) |
| `get_scene` | univers, id `scene/...`, campagne/lang ; scène, rencontres/indices autorisés |
| `list_scenes` | univers, scenario_id, act_id facultatif, campagne/lang, limit/offset ; ordre scénario/acte/scène puis id |
| `reveal` | univers, campagne, resource_id, scope presence/all_fields/field, field_path requis pour field ; mutation, scope `codex:reveal` |
| `create_entity` | univers et schéma discriminé complet ; mutation, scope `codex:write` |
| `update_entity` | univers, id, patch typé, expected_revision ; mutation, scope `codex:write` |

Descriptions documentées : quand appeler l'outil, arguments, résultat,
écriture éventuelle. Les résultats portent `lang`, provenance et pagination
identiques à REST. Les erreurs métier sont `isError=true` avec code commun
structuré ; erreurs JSON-RPC/MCP restent celles du protocole. Les ressources
MCP futures doivent aussi passer par la même politique ; pas de ressource
brute de base exposée.

## 8. Studio et SSO

Studio navigue par univers, arbre des lieux, fiches PNJ/factions/objets/lore,
éditorial scénario → actes → scènes, rencontres/indices, recherche et édition
des relations. Le MJ choisit une campagne pour contrôler/révoquer ses
révélations ; la prévisualisation joueur utilise le même repository filtré.
Le joueur voit uniquement les ressources/champs autorisés de sa campagne.

Le bouton Générer est activé uniquement lorsque gm-agents expose l'architecte
d'univers et son contrat d'appel. Il déclenche un job de ce service ; ses
résultats sont validés comme toute mutation codex. Aucun faux contenu généré
ni clé fournisseur dans le navigateur. Une indisponibilité est affichée sans
perdre le brouillon courant.

Réutiliser le socle SSO du ticket 13 : code/PKCE S256, jetons côté serveur,
cookie opaque `__Host-rpg-session` Secure/HttpOnly/SameSite=Lax/Path=/ sans
Domain. Toute mutation par cookie exige Origin exact et CSRF ; GET sans effet
d'écriture. Expiration/logout et erreurs d'autorisation sont traités par l'UI.
Aucun JWT en URL, localStorage ou réponse navigateur. HTML/Markdown et
wikilinks sont rendus sans script exécutable ni requête réseau automatique.
UI lisible à 390 px, assets locaux, attribution visible, aucune erreur console.

## 9. Markdown / Obsidian

Export complet réservé aux éditeurs, dans une archive de dossier autonome :
`universe.md`, `entities/<type>/<slug>.md`, `relations/<slug>.md`,
`campaigns/<slug>.md`, `revelations/<slug>.md`, `grants/<slug>.md`.
Les noms de fichiers dérivent des ids, jamais des titres. Frontmatter YAML
conserve schema_version, ids, édition, langues, visibilité des champs,
relations structurées, données de scénario, provenance, révisions/dates,
liens de campagne et accords. Le corps contient la prose d'origine ; les
traductions additionnelles sont conservées explicitement. Les liens de
navigation sont des wikilinks de chemin/id avec label facultatif ; les
références structurées du frontmatter restent autoritatives. Notes et champs
extension admis sont conservés sous un namespace `extensions`, sans pouvoir
modifier une règle d'autorisation.

Aller-retour = égalité des données persistées exportables après import dans
un dépôt vierge, y compris secrets, langues absentes, relations et provenance ;
les octets/ordre YAML, index dérivés, jobs et secrets d'authentification ne font
pas partie de cette égalité. Les attributions légales restent exactes.
Les accords importés sont validés par le propriétaire et les liens de campagne
par le hub avant application : un fichier n'est jamais une autorisation.

Import dans un univers existant : dry-run renvoie changements/conflits,
application atomique avec révisions attendues ; id/type/univers incompatible
ou référence pendante annule l'ensemble. Aucun overwrite implicite et aucune
suppression par simple absence de fichier. Les fichiers non reconnus sont
signalés, jamais silencieusement supprimés. Import refuse chemin absolu,
traversée `..`, symlink, archive excessive (20 Mio décompressés, 10 000
fichiers maximum), YAML à tags exécutables et version inconnue. Une archive
complète est confidentielle ; l'UI affiche son niveau MJ avant export.
Un petit univers d'exemple synthétique versionné sert au test d'aller-retour,
sans reprendre de contenu AIGM sous licence non vérifiée.

## 10. Exploitation, phases et critères de livraison

Configuration via environnement, sans secret commité : URL PostgreSQL,
mode SQLite dev explicite, issuer/JWKS, URLs hub/rules/gm-agents,
paramètres embeddings et limites import. `.env.example` décrit les noms et
valeurs factices. Les migrations et réindexations sont des commandes explicites,
pas des transformations silencieuses au démarrage.

Logs JSON UTF-8 par ligne : timestamp UTC `Z`, level, service, event, message ;
UUID `X-Request-ID` propagé aux dépendances, rendu dans réponse/erreur,
durée de requête et modèle de route sans id utilisateur. Pas de corps, prompts,
jetons, cookies, query string, secrets, prose ou erreurs fournisseur brutes.
Chaque invocation stdio reçoit une corrélation propre.

| Ticket | Livrable et preuve requise avant revue PASS |
|---|---|
| 01 | Cette spec, décisions et contrôle indépendant de cohérence avec les contrats |
| 02 | Tables/migrations, configuration/CLI/JWT, hiérarchie et graphes ; tests types, unicité, cycles, éditions et transactions |
| 03 | Politique unique ; tests propriétaire/MJ/joueur/machine, deux campagnes et univers, secrets dans liens/listes ; revue sécurité indépendante |
| 04 | Scénarios et contraintes ; tests ordre/liens/rencontres/issues ; revue indépendante game design |
| 05 | Références rules/surcharges/objets ; tests édition, schémas, indisponibilité et provenance |
| 06 | FTS/pgvector + repli dev ; tests secrets sans influence score/total, jobs obsolètes, révocation, suppression et isolation univers |
| 07 | Import/export et exemple ; test aller-retour complet, conflits atomiques, YAML/archives et validation des accords |
| 08 | REST CRUD complet ; tests pagination/erreurs/OpenAPI, scopes, membership actuel et aucune fuite |
| 09 | MCP ; tests HTTP `/mcp` sans redirection, stdio et équivalence REST des vues/erreurs/provenance |
| 10 | Studio ; tests navigateur à 390 px, MJ/joueur, édition, CSRF/Origin, expiration/logout et SSO hub réel |
| 11 | Dockerfile multi-étapes non root, compose local réseau `net-multimedia`, healthcheck, `.dockerignore` ; build et démarrage vérifiés, aucune mise en ligne |

Chaque ticket dépend du PASS du précédent. Développement : état doing,
vérification, ajout ciblé, commit `feat/fix(NN): ...`, puis review.
Seul le reviewer indépendant peut déclarer done et mettre à jour l'Objectif.
Le ticket 12 réalise la revue finale ; le ticket 13 déjà livré ne remplace
pas les pages métier, la politique codex ni leurs tests d'intégration.

## 11. Questions ouvertes et hors v1

Aucune décision utilisateur ne bloque la spec. Points d'intégration à résoudre
sur les contrats concrets dans les tickets concernés : schémas exacts des
statistiques rules (05), modèle/configuration du fournisseur d'embeddings
et dimension (06), endpoint de job architecte gm-agents (10), accès au moteur
Docker local (11). gm-agents est actuellement un squelette : le bouton
Générer reste désactivé. Le socket Docker local refuse actuellement l’accès ;
si ce refus persiste au ticket 11, celui-ci passe en `human_decision`. Chaque adaptateur documentera sa configuration et ses tests.
Si une décision appartient à Julien plutôt qu'à l'implémentation, le ticket
concerné passe en `human_decision` avec question ; un blocage technique en
`blocked`. L'absence de capacité Générer n'empêche pas l'édition manuelle.

Hors v1 : agent LLM interne, génération automatique de lore en session,
éditeur collaboratif temps réel, historique/revert complet, transfert de
propriété, changement d'édition automatique, graphiques avancés, partage
public anonyme, format arbitraire de règles maison, conversion automatique
de vieux seeds non validés, synchronisation continue de vault, déploiement
ou push sans instruction explicite.
