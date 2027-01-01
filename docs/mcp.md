# MCP v1

SDK Python officiel `mcp>=2,<3`. Streamable HTTP `/mcp`, sans redirection ;
`rpg-codex mcp` en stdio. `service_info` est un diagnostic public et n'accorde
aucun droit. Initialisation et tools/list restent publics, sans données métier.

HTTP : Bearer audience rpg-codex vérifié à chaque requête portant Authorization,
puis acteur revérifié pour chaque outil protégé. Header vide/malformé/invalide :
401, même avec une session SSO valide. Aucun cookie ne sert à authentifier MCP.
Sans Bearer, les appels métier retournent isError=true/unauthorized. HTTPS requis
à l'exposition publique ; le mode local utilise une écoute loopback.

Stdio : RPG_TOKEN_FILE désigne un fichier régulier privé, sans symlink, au plus
16 Kio. Il est relu avant chaque outil protégé et sa signature, ses claims et
son expiration sont revérifiés. Rotation du fichier sans redémarrage. Les JWKS
de la source serveur de confiance utilisent le même cache borné et rafraîchissement
anti-rafale que REST : une nouvelle clé inconnue reste refusée pendant le délai
minimal de 30 s, puis un rafraîchissement peut l'autoriser. Aucun paramètre d'outil
ne configure token, JWKS, base ou fournisseur. Logs structurés sur stderr ; stdout
est réservé au protocole SDK. Le runtime ferme ses connexions à l'arrêt.

| Outil | Résultat et usage |
| --- | --- |
| service_info | service/version, aucun accès métier |
| search_lore | Page de lore autorisé, q/mode text ou semantic, campagne, langue, types/tags, limit/offset |
| get_location | location projetée et relations incidentes autorisées paginées |
| get_npc | PNJ projeté, statistiques rules seulement si référence visible, attribution exacte |
| get_ability | capacité d'univers `ability/...` projetée selon visibilité/campagne (`view`), texte descriptif sans moteur d'effet |
| get_scene | scène projetée, pages ordonnées de rencontres et indices autorisés |
| list_scenes | scènes d'un scénario, acte facultatif, ordre acte/scène/id ; parents secrets exclus avant total |
| reveal | mutation scope codex:reveal, campagne et portée presence/all_fields/field explicites |
| create_entity | mutation scope codex:write, schéma discriminé complet, visibilité MJ par défaut |
| update_entity | mutation scope codex:write, patch typé avec expected_revision ; conflit si obsolète |
| list_house_rules, get_house_rules_context, propose_house_rule, decide_house_rule | règles maison, voir [règles maison](house-rules.md) |
| list_random_tables, get_random_table, get_random_table_rules_context, create_random_table, update_random_table, delete_random_table | tables aléatoires de l'univers (vue MJ seule), voir [tables aléatoires](random-tables.md) |
| list_universe_music, request_universe_music | bibliothèque musicale de l'univers (vue MJ ou `codex:prepare`) et demande de morceaux par l'agent de préparation (`codex:prepare`) ; garder ou rejeter seulement au Studio, voir [musique](music.md) |
| list_songs_to_write, store_song_lyrics | chansons du monde du jeu : paroles écrites par l'agent de préparation depuis le lore, avec les thèmes touchés (`codex:prepare`) ; validation seulement au Studio, voir [musique](music.md) |
| get_authoring_schema, list_my_universes, create_universe, get_universe, update_universe, list_entities, get_entity, delete_entity, create_relation, update_relation, delete_relation, reorder_children, get_provenance | écriture du codex par l'IA du créateur, voir ci-dessous |
| get_universe_dashboard, get_universe_tasks, launch_universe_tasks, list_pending_changes, list_conversation_writes, undo_conversation_writes ; get_task_queue, get_task_material, report_universe_task (scope service codex:prepare) | tableau de bord, liste de tâches, avant / après et annulation (univers par chat, lots 3 à 5), voir [univers par chat](universe-chat.md) |
| get_preparation_queue, get_preparation_material, store_prepared_elements, list_prepared_elements, get_preparation_progress, add_improvised_element, mark_improvised, record_usage, get_scenario_usage, get_upcoming | préparation du scénario en amont (et ce qui arrive bientôt en partie), voir [préparation](preparation.md) ; les trois premiers exigent le scope service codex:prepare |
| get_world_news, mark_world_news_seen, propose_world_events | monde partagé entre campagnes : nouvelles officielles des autres campagnes pour le MJ (IA) de la campagne, et propositions d'événements marquants, validées seulement par le MJ humain (REST, Studio), voir [monde partagé](shared-world.md) |
| get_npc_identity, list_npc_identities, propose_npc_identity, update_npc_identity, set_npc_lines | identité des PNJ et des types de créatures (portrait, voix, cri, répliques fétiches) ; aucune confirmation par MCP, voir [identité des PNJ](npc-identity.md) |
| resolve_visual_effects | effet visuel associé à chaque élément d'une action de combat (lecture seule), voir [effets visuels](visual-effects.md) |
| list_visual_effects | Studio des effets : objets et capacités inventés et éléments modifiés, avec leur effet, et style de l'univers (vue MJ) |
| set_visual_effect | modifier l'effet d'un élément pour tout l'univers (origine `modified`, `expected_revision`) |
| reset_visual_effect | revenir à l'effet généré d'un élément |
| set_visual_effects_style | style « effets » de la direction artistique de l'univers : description, rendu, couleurs par thème |
| get_art_direction | fiche « direction artistique » de l'univers, voir [direction artistique](art-direction.md) ; un joueur n'en lit que l'interface |
| set_art_direction | remplacer cette fiche d'un bloc : images, son, voix, interface, notes du MJ |
| propose_art_direction | proposition de la fiche par l'architecte (scope `codex:prepare`), refusée si le créateur l'a modifiée |

### Écriture par l'IA du créateur (CDC « Créer un univers par chat », lot 0)

L'IA d'un membre crée et modifie **tout ce que fait le Studio** : univers, lieux, PNJ, factions,
races (`race/…`), objets, capacités, lore, calendrier (`calendar/…`), scénarios, actes, scènes,
rencontres, indices et liens. Les outils appellent les mêmes méthodes d'`AccessService` que REST :
mêmes droits (créateur, MJ autorisé à modifier), mêmes validations (ids `type/slug` jamais réutilisés,
liens vers des éléments existants du bon type, positions, visibilité, édition des règles).

- **Un appel, un élément, une transaction.** Un appel refusé ne change rien.
- **Version par élément.** `update_*`, `delete_*` et `reorder_children` exigent l'`expected_revision`
  lue juste avant. Une écriture concurrente sur le même élément est refusée (`conflict`,
  `details[0].issue = "stale_revision"`, `current_revision`). Les écritures d'un univers sont
  sérialisées par le verrou de l'univers.
- **Provenance (UC-9).** Chaque écriture enregistre `origin` (`ai` par ces outils, `manual` par le Studio
  et REST), l'auteur (`sub` du jeton), `conversation_id` (argument facultatif des écritures) et la date,
  pour la création et la dernière écriture (table `codex_provenance`, migration 10). `get_provenance`
  la lit en vue complète ; `null` pour un élément antérieur au suivi.
- **Erreurs exploitables.** Pour ces outils seulement, `validation_error`, `conflict` et `not_found`
  issus de la validation portent des `details` : `{path, issue, message}` (ex. `data.race_id`,
  `wrong_reference_type`, « This field must reference a race… »). Ils sont construits à partir du
  schéma et de nos propres messages : jamais de valeur fournie ni de lore stocké. Les refus d'accès
  (`unauthorized`, `forbidden`, `not_found` d'un univers inaccessible) restent scellés, `details: []`,
  comme pour les outils de lecture.
- `get_authoring_schema` donne les types, le schéma JSON de `data` par type, les natures de liens et
  les conventions d'écriture, pour n'importe quel LLM capable d'utiliser MCP.

- **Élément corrigé à la main (lot 5).** `update_*` et `delete_*` sur un élément dont la dernière écriture est manuelle
  ne l'écrivent pas : la réponse porte l'élément inchangé et `pending_change` (avant / après en attente du créateur).
  `delete_entity` et `delete_relation` acceptent `conversation_id`. Voir [univers par chat](universe-chat.md).

Tests : `tests/test_mcp_authoring.py` (univers complet créé par un client MCP, écritures invalides
expliquées, deux écritures concurrentes, droits, provenance, migration 10).

### Co-créateurs et jetons par univers (CDC « Créer un univers par chat », lot 1)

- **Co-créateur invité (UC-4).** Le hub garde les co-créateurs qu'un créateur invite. Les jetons
  utilisateur du codex portent leurs univers dans le claim `universes` (`{"universe/x": "co_creator"}`).
  Le codex ne s'y fie pas seul : à chaque accès, il demande au hub le rôle COURANT
  (`GET /api/v1/identity/universe-check`). Un co-créateur retiré n'écrit plus et ne lit plus, même
  avec un jeton encore valable. Hub indisponible : `service_unavailable`.
- Un co-créateur a les droits du créateur sur l'univers de base : lecture complète, écritures, Studio
  (`studio-context` renvoie `can_edit: true` et `co_creator: true`). Les réglages de l'univers
  restent réservés au créateur : droits MJ, campagnes, délégations de service, versions.
- **Contributeur** (partage d'univers, lot 2 : PU-17). Claim `{"universe/x": "contributor"}`, rôle courant revérifié
  de même. Il lit tout l'univers de base ; ses outils d'écriture (`create_entity`, `update_entity`, `delete_entity`,
  relations, cartes, univers) ne modifient rien : la réponse porte `pending_change` (proposition en attente du créateur
  ou d'un co-créateur). Voir [co-création](cocreation.md).
- **Jeton limité à un univers.** La passerelle Claude de rpg-gm-agents (profil « créateur
  d'univers ») reçoit du hub des jetons de 5 min au plus, sans campagne, avec le claim
  `universe`. Tout autre univers répond `not_found`, et `create_universe` n'accepte que cet
  identifiant. Sans `universe`, le jeton est en lecture seule et sert à `list_my_universes`.
- `list_my_universes` liste les univers créés (`role: creator`) et co-créés (`role: co_creator`),
  avec leur révision.
- Une forme inattendue de `universes` ou `universe`, ou leur présence sur un jeton de service,
  invalide le jeton entier.

Tests : `tests/test_co_creators.py`.

Les identifiants sont canoniques : universe/coast, location/port, scenario/light,
act/arrival, scene/dock et campaign/a. lang=en|fr (défaut en), limit=1..200,
offset>=0 ; la recherche limite par défaut à 20, les autres pages à 50. Chaque
collection de get_scene reçoit la même pagination. Les relations get_location
sont dédupliquées, triées par id et filtrées sur leurs champs autorisés. Les
projections, total, langue de repli, attributions et règles d'accès proviennent
d'AccessService comme REST ; les champs absents des vues joueurs restent absents.
Les comptes service ont besoin d'une délégation explicite par univers/campagne
et du membership MJ actuel. Aucune autorité implicite attachée au nom d'un outil.

### Cartes et univers en texte seul (même CDC, lots 6 et 8)

`list_rule_editions`, `attach_rules_system`, `list_maps`, `get_map`, `generate_map`, `import_map`,
`import_foundry_scene`, `place_locations`, `update_map`, `delete_map` : mêmes droits et validations que REST,
provenance « ai » avec `conversation_id`. Règles : [cartes et texte seul](universe-maps.md).
`import_universal_vtt` et `set_map_walls` (murs, portes, fenêtres, lumières, terrain difficile, zones d'altitude et hauteur des murs d'une carte) : voir [murs](walls.md).
Carte du monde et voyages, lot 0 : `set_map_areas` (zones d'une carte, outil du créateur) et `set_place_knowledge`
(lieu entendu ou visité par le groupe, MJ de la campagne, scope `codex:reveal`) ; `list_maps` et `get_map` acceptent
`view: "player"` (projection joueur de la campagne). Voir [cartes](universe-maps.md#carte-du-monde-et-voyages-lot-0).
Décors et cartes de combat en 3D, lot 1 : `import_map_3d` (paquet du kit Blender en base64 ; refus détaillé
`map_package_invalid`). Voir [cartes 3D](maps-3d.md).

### Vue joueur (`view`)

Les six outils de lecture de lore (`search_lore`, `get_location`, `get_npc`, `get_ability`,
`get_scene`, `list_scenes`) acceptent `view: "gm" | "player"` (défaut `gm`, enum fermé, autre valeur =
`validation_error`). Les autres outils, dont les écritures, n'exposent pas
l'argument. `view="player"` ne fait que **réduire** les droits : un accès en vue complète
(propriétaire, MJ, service délégué) est servi avec la projection joueur de la campagne, celle
de `GET .../preview-player` (même `_project_entity`/`_project_relation`, révélations par campagne
comprises). Une entité `gm` ou sans révélation de présence → `not_found` ; les champs non
`players` ou non révélés sont absents ; ni `revision`, ni `visibility`, ni `field_visibility`.
Identité, délégation de service et membership MJ actuel restent vérifiés comme pour la vue
complète (un jeton sans délégation reste refusé). Jamais d'élévation : un joueur reçoit la même
chose avec `view="gm"`, `view="player"` ou sans argument. Le service d'accès n'est pas modifié :
`AccessService.as_player_view()` renvoie une copie dédiée à l'appel (aucun état global ni partagé,
donc pas de contamination entre appels concurrents). Il sert à un agent qui doit raconter sans
dévoiler le lore réservé au MJ ; tests : `tests/test_mcp_player_view.py`.

Outils et entrées/sorties ont un JSON Schema ; champs inconnus refusés. Les
annotations précisent lecture, idempotence et risque de remplacement des données.
Les résultats portent structuredContent ainsi qu'un contenu texte JSON équivalent.
Les erreurs métier/validation portent isError=true et
`{error:{code,message,details:[]},request_id}` (`details` renseignés pour les outils d'écriture
du créateur, voir ci-dessus). Noms inconnus et erreurs SDK avant
l'exécution sont assainis ; aucun argument rejeté, secret ou texte upstream n'est
retourné. Les erreurs d'enveloppe JSON-RPC restent celles du protocole MCP.
X-Request-ID UUID HTTP est propagé aux vérifications Hub ; stdio génère un UUID
par appel. SQL et appels synchrones aux fournisseurs s'exécutent en threadpool
avec propagation du contexte ; aucun acteur n'est mis en cache entre appels.

Runtime partagé REST/MCP configuré côté serveur, DB optionnelle et chargement
métier différé. Aucun outil n'applique de migration. Voir [REST](rest.md),
[stockage](storage.md) et [recherche](search.md) pour configuration et opérations.

Validation : SDK sur TCP HTTP réel et subprocess stdio, SQLite/PostgreSQL,
cohérence REST joueur/MJ/service, scénarios/parents secrets, provenance rules,
scopes, erreurs sans fuite, relecture/expiration/permissions/symlink token,
rotation JWKS et appels concurrents sans mélange d'acteurs.
