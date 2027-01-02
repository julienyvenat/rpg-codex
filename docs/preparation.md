# Préparation du scénario en amont (lots 0 et 3)

CDC « Préparation du scénario en amont » v1.0 (validé le 27/11/2026), lot 0 : modèle de données
des éléments préparés, statuts, « corrigé à la main », marquage « improvisé », suivi d'usage
(PS-5, PS-6, PS-8, PS-13). Code : `rpg_codex/domain/preparation.py`. Tests : `tests/test_preparation.py`.

## Migration 11

Quatre tables, créées par `rpg-codex migrate` (le codex ne migre jamais au démarrage) :

| Table | Contenu |
| --- | --- |
| `codex_prepared_element` | élément préparé d'une scène ou de l'univers ; versionné (`revision`) |
| `codex_preparation_request` | file : une ligne par scène ou univers, `requested_revision` > `processed_revision` = à préparer |
| `codex_improvisation` | marque « improvisé en partie » d'une entité : campagne, session, auteur (`human_gm` / `ai_gm`) |
| `codex_scenario_usage` | éléments de l'univers joués dans un scénario d'une campagne |

La migration met en file l'existant (chaque univers de base et ses scènes, `reason: migration`) : il est préparé sans
devoir être réenregistré. Avant la migration 11, le codex fonctionne comme avant : rien n'est mis en file, l'export
ignore ces tables, et les outils de préparation comme un import qui en contient répondent `schema_not_initialized`.

## Éléments préparés

- **Rattachement** : une scène (`scene/<slug>`) ou l'univers lui-même (stock de textes d'attente, PS-7).
- **Types** : `narration`, `image` (prompt), `music`, `npc_line`, `waiting_text`, `loot` (butin, voir plus bas),
  `merchant` (marchand, voir plus bas). Une scène peut tout porter ; l'univers ne porte que des `waiting_text`.
- **Clés stables** : `main` (narration, image, musique), `encounter/<slug>` (carte de combat d'une rencontre de la scène), `<n>` (texte d'attente, cachette d'un butin, marchand), `<npc>#<n>`
  (réplique d'un PNJ présent), `encounter/<slug>` ou `location/<slug>` (butin d'une rencontre ou du lieu de la scène),
  `live-<hex>` (élément improvisé). L'id `prepared/…` est dérivé de (rattachement, type, clé) : il est le même d'une
  préparation à l'autre et d'un export à l'import.
- **Statuts** : `in_progress`, `ready`, `error` (avec `error_code`). « Corrigé par le créateur » est le drapeau `corrected`.
- **Origine** : `generated`, `sound_bank` (licence obligatoire : source, licence, attribution, PS-4), `creator`, `improvised`.
- **Empreinte d'entrée** (`source_hash`) : calculée par l'agent sur ce qui a servi à produire l'élément. Le codex la garde ;
  l'agent compare pour ne repréparer que les éléments touchés (PS-3).
- **MJ seul** : ces éléments ne se lisent qu'en vue MJ complète (créateur, MJ autorisé, service délégué). Aucune vue ni
  projection joueur ne les sert.

## Cycle de vie

1. **Mise en file automatique** (PS-1, PS-3) : créer ou modifier une scène la met en file ; modifier un PNJ, un lieu,
   un acte ou un scénario met en file les scènes qui le lisent (`reason: dependency`) ; créer un univers met en file son
   stock, le modifier met en file son stock et toutes ses scènes. L'agent compare ses empreintes : une demande sans
   changement réel n'appelle pas le modèle. Une remontée d'une version de campagne vers la base est mise en file comme
   un enregistrement au Studio.
2. **Préparation** par l'agent de rpg-gm-agents : `preparation_queue`, puis `preparation_material` (scène, lieu, PNJ
   présents, acte, scénario, éléments existants), puis `store_prepared_elements` avec la `request_revision` lue.
   Une modification arrivée pendant la préparation laisse la demande en file (`pending: true`). Un échec de l'agent
   (`request_revision: 0`) repasse la demande en fin de file.
3. **Corrigé à la main** (PS-6) : `correct_prepared_element` verrouille l'élément. `store_prepared_elements` ne l'écrit
   ni ne le retire jamais, même si l'agent le renvoie (`skipped_corrected`). L'agent ne doit même pas le regénérer.
4. **Regénération explicite** : seule `regenerate_prepared_element` (le créateur) déverrouille un élément corrigé et
   remet sa scène en file (`reason: regenerate`).
5. **Validation jamais bloquante** (PS-5) : tout élément `ready` est jouable ; un élément manquant ou en erreur ne bloque rien.
6. **Avancement** (`preparation_progress`) : par scène `todo`, `in_progress`, `ready` ou `review` (au moins une erreur),
   et le stock de l'univers.

Supprimer une scène supprime ses éléments, sa demande en file, sa marque d'improvisation et son suivi d'usage.

**Versions de campagne** (mémoire de campagne) : une version n'est jamais mise en file ni préparée. Le contenu préparé
appartient à l'univers de base, que le Studio édite. Dissocier une campagne supprime sa version (avec ses éventuelles
lignes de préparation) et le suivi d'usage de la campagne ; les marques « improvisé » restent sur les entités.

## Improvisation (PS-12, PS-13) et suivi d'usage (PS-15)

- `add_improvised_element` : élément inventé en direct (texte, réplique, image…), `origin: improvised`, session et auteur.
- `mark_improvised` : marque une entité créée en partie ; la première marque fait foi. `list_entities(improvised=…)` et
  `list_prepared_elements(improvised=…)` filtrent pour le Studio ; `unmark_improvised` la range parmi les éléments ordinaires.
- `record_usage` / `scenario_usage` : par campagne et scénario, éléments joués ; les PNJ, lieux, scènes et éléments
  préparés inutilisés, ceux du scénario d'abord, servent aux suggestions hors scénario.

Ces trois écritures exigent un `campaign_ref` : une improvisation vient toujours d'une partie.

**Campagne servie par sa version** (lot 6) : marques « improvisé », suivi d'usage et suggestions suivent le routage des
versions, comme `create_entity` : un PNJ inventé en partie est créé, marqué et compté dans la version de la campagne, jamais
dans la base. Il en va de même d'un texte ou d'une réplique ajouté en direct (`add_improvised_element`) : la campagne le
lit avec les éléments de la base (`list_prepared_elements`, `get_prepared_element` avec son `campaign_ref`), ni la base ni
une autre campagne ne le voient. Les éléments préparés restent ceux de l'univers de base (`record_usage` les reconnaît,
`unused_prepared` les liste). Aucune donnée n'est à reprendre : avant ce lot, aucun service n'écrivait de marque ni
d'usage pour une campagne pourvue de sa version. La table, qui improvise depuis la vue du MJ, écrit avec la délégation `write` que le hub lui donne sur la campagne.

**Studio** : avec la campagne choisie, les listes (PNJ, lieux, scènes…) montrent le badge « Improvisé en partie » et un
filtre « Seulement ce qui a été improvisé en partie » ; la fiche indique l'auteur (MJ humain ou MJ IA) et la session
d'origine. Le créateur trie ensuite : remonter dans la base (écran Versions) ou retirer la marque. Test :
`tests/test_improvised_studio_browser.py`.

## Butin préparé et improvisé (CDC Butin, lot 2 : BU-8, BU-9)

Migration **17** (`rpg-codex migrate`) : le type `loot` entre dans la contrainte des éléments préparés. Avant elle, tout
butin répond `schema_not_initialized`.

- **Rattachement** (BU-8) : un butin appartient à une scène, jamais au stock de l'univers. Sa clé dit d'où il vient :
  `encounter/<slug>` (une rencontre **de cette scène**), `location/<slug>` (le lieu de la scène) ou `<n>` (une cachette :
  coffre, cache…). Toute autre ancre répond `validation_error`. `preparation_material` donne les rencontres de la scène
  (`encounters`) ; modifier ou supprimer une rencontre remet sa scène en file (`dependency`).
- **Contenu** (`data`, validé et rangé sous sa forme canonique) : `title` et `discovery` (comment le trouver) localisés,
  `items` (au plus 100 : `name`/`description` localisés, `quantity`, `weight_lb`, `price` par monnaie, `ref`
  `rules:equipment|magic_item/<slug>`, `identified`, `properties`) et `coins` par monnaie (≥ 0). C'est la forme de
  l'inventaire du groupe de rpg-characters (`prepare_loot`) : un objet inconnu porte le nom montré aux joueurs, ses
  `properties` restent côté serveur. Poids et prix d'un objet du SRD viennent du moteur de règles par sa `ref` ; rien
  n'est recopié ici.
- **Proposé par l'IA, modifiable** : l'agent de préparation propose le butin des rencontres et du lieu ; le créateur le
  corrige (`PATCH …/prepared/{id}` avec `data`, écran Préparation du Studio en JSON). Corrigé, il n'est plus jamais
  réécrit (PS-6).
- **MJ seul** : comme tout élément préparé, un butin n'est lu qu'en vue MJ complète (créateur, MJ autorisé, service
  délégué) ; un joueur reçoit `forbidden`, une projection joueur n'en sert jamais. Il ne parvient aux joueurs que quand
  le MJ (ou le MJ IA) le pose dans l'inventaire du groupe de rpg-characters comme trouvé.
- **Improvisé en partie** (BU-9) : `add_improvised_element` avec `kind: loot`, dans une scène, écrit le butin dans la
  **version de la campagne** (session et auteur `human_gm` / `ai_gm`), avec les mêmes contrôles de contenu. La table
  l'écrit avec sa délégation `write` ; le MJ IA, en lecture seule sur le codex, passe par elle. Une campagne encore
  sans version propre (rattachée avant le schéma 9) l'écrit dans l'univers de base, comme toute improvisation.
- **À revoir** : un butin en erreur (`status: error`, sortie manquante ou échec du modèle) peut rester vide ; seul un
  butin prêt est validé. Il ne bloque jamais l'enregistrement du reste de la scène.
- **Sans doublon** : `add_improvised_element` accepte une clé `key` (`live-<12 hex>`) dérivée de l'opération de
  l'appelant. Le même renvoi (après une coupure) rend le même élément ; un contenu différent sous la même clé répond
  `conflict`. Sans clé, une clé aléatoire est tirée comme avant.

## Marchand préparé (CDC Butin, lot 4 : BU-15)

Migration **18** (`rpg-codex migrate`) : le type `merchant` entre dans la contrainte des éléments préparés. Avant elle, tout
marchand répond `schema_not_initialized`.

- **Rattachement** : une scène, clé `<n>` (le marchand n de la scène) ; jamais le stock de l'univers.
- **Contenu** (`data`, validé et rangé sous sa forme canonique) : `name` localisé, `npc_id` (`npc/<slug>`, facultatif),
  `kind` (`blacksmith`, `general_store`, `stable`, `alchemist`, `magic_shop`) et `settlement` (`village`, `town`,
  `city`) pour un stock généré, `stock` (au plus 100 marchandises, de la forme d'un objet de butin, plus `hidden` : stock
  caché), `haggle_dc` (difficulté de marchandage, 1 à 40) et `buys` (rachète-t-il aux joueurs, oui par défaut). Il faut
  un stock, ou `kind` et `settlement` pour que la table le génère à partir des règles (action `merchant_stock` de
  rpg-rules, avec une graine). Prix d'un objet du SRD et prix de rachat (moitié, BU-18) viennent du moteur de règles ;
  un `price` donné ici est le prix du MJ.
- **MJ seul** : comme tout élément préparé ; un joueur ne voit le marchand qu'à travers l'étal de la table, sans stock
  caché ni difficulté. Improvisé en partie (`add_improvised_element`, `kind: merchant`), il va dans la version de la
  campagne, comme un butin.
- **Préparé par la créatrice au Studio** (BU-15, écart de la recette du lot 5) : `POST /universes/{slug}/prepared/merchants`
  (corps : `owner_id` de la scène et les données ci-dessus ; `?campaign_ref=` pour la version de la campagne) crée un
  marchand de la scène, clé `<n>` (premier numéro libre de la scène), `origin: creator`, `corrected: true`, `ready`
  dès sa création : l'agent de préparation ne l'écrit ni ne le retire jamais (PS-6), même par un `retire` visant sa clé.
  Droit : celui de la correction (`codex:write`, vue MJ complète) ; un joueur reçoit 403 et ne le lit jamais. Avec
  `campaign_ref`, il est écrit dans la version de la campagne (pas dans la base) et `GET /prepared?kind=merchant&campaign_ref=…`
  le rend. Données invalides, ou propriétaire qui n'est pas une scène (le stock de l'univers non plus) : `validation_error`,
  rien n'est écrit ; scène inconnue : `not_found`. Il se corrige (`PATCH`, `expected_revision`) et se supprime
  (`DELETE /universes/{slug}/prepared/{element}?expected_revision=…`, 204) ; il ne se regénère pas
  (`regenerate` : `validation_error`, il n'y a pas de matière d'IA à refaire). Seul un marchand de la créatrice se supprime ;
  tout autre élément préparé : `validation_error`. Pas d'outil MCP : la proposition de marchands par l'agent de préparation
  reste à faire côté rpg-gm-agents.
- **Studio** : écran Préparation d'une scène, « Ajouter un marchand » ouvre un formulaire (nom fr/en, type de marchand,
  taille du lieu, marchandises avec prix en po, quantité et « cachée », difficulté de marchandage, rachat) ; la carte
  « Marchand » s'ouvre dans le même formulaire pour modification et propose « Supprimer ».

## Ambiance préparée d'une scène (CDC Pupitre d'ambiance, lot 2 : PA-1, PA-2)

La musique préparée d'une scène (`music`, clé `main`) porte le **ton** de la scène dans `data.ambiance` : `calme`,
`tension`, `mystere`, `victoire`, `repos` ou `taverne`, le vocabulaire de la bibliothèque libre de rpg-media. Les modes
(`narration`, `exploration`, `combat`) suivent la partie et ne se préparent pas. Aucun ton : la scène garde l'ambiance du
mode (préparations d'avant ce lot). Pas de migration : le champ est facultatif, contrôlé à chaque écriture
(`store_prepared_elements`, correction, improvisation ; `validation_error` sinon).

- **Proposé par l'IA** : l'agent de préparation choisit le ton avec l'humeur et la recherche de la musique.
- **Modifiable par le MJ seulement** : le créateur le change au Studio (écran Préparation, « Ton de l'ambiance ») ; la
  musique devient « corrigée à la main » et l'agent ne la réécrit plus (PS-6). Le Studio ne le propose qu'une fois la
  musique prête ou en erreur : corrigée pendant sa préparation, elle ne recevrait jamais son fichier. Un joueur reçoit
  `forbidden`. Une musique de
  banque garde sa source et sa licence : le Studio les renvoie avec la correction.
- **En partie** : la table met ce ton au lancement de la scène, avec la musique préparée, sauf ambiance verrouillée par
  le MJ (rpg-table, `docs/ambiance.md`).

Musique générée (CDC « Musique générée en local », lot 2) : quand rien ne colle, la préparation demande un morceau au
codex (`request_universe_music`) ; ses versions arrivent dans la [bibliothèque musicale de l'univers](music.md), et
`preparation_material` d'une scène la contient (`music`). Une version arrivée, gardée ou rejetée remet la scène
d'origine en file (`reason: music`).

## Agent de préparation : scope `codex:prepare`

La préparation a lieu dans le Studio, avant toute campagne : la délégation par campagne (`codex_service_grant`) ne s'y
applique pas. `codex:prepare` est donc une autorité d'opérateur de confiance, comme l'indexeur : réservée aux jetons
**service** (un jeton humain portant ce scope est refusé, `forbidden`), émise par le hub au seul compte de service de
rpg-gm-agents. Elle donne la file de tous les univers, leur matière en vue MJ complète et l'écriture des seuls éléments
préparés (jamais des entités), à une exception près : les thèmes sensibles du scénario (ci-dessous).

## Thèmes sensibles du scénario (garde-fous de table, GF-5)

Deux champs de `ScenarioData`, avec la même liste de thèmes que « Mes limites » de rpg-hub (`SENSITIVE_THEMES`) :

- `proposed_sensitive_themes` : la **proposition de la préparation**, à relire. L'agent joint à un rendu de scène
  `sensitive_themes` (identifiants) ; le codex les réunit avec ceux des autres scènes du même scénario (ordre de la
  liste ; rapport `proposed`, `unchanged` ou `kept`). Écriture sans provenance « IA », ce qui garde la protection des
  textes du créateur face à l'IA du chat, et sans relancer la préparation des scènes. Jamais dans une version de
  campagne (`not_found`).
- `sensitive_themes` : la **déclaration du créateur** (`{theme, treatment}`, traitement `normal`, `veil` ou
  `removed`). Elle fait foi dès qu'elle existe, **même vide** ; l'IA ne l'écrit jamais et la proposition est alors
  ignorée (`kept`). Dans le Studio, retirer tous les thèmes d'une déclaration existante enregistre une liste vide ;
  un scénario jamais déclaré reste sans déclaration.

Le contrôle au lancement (avertissement anonyme, GF-6) est fait par rpg-gm-agents : déclaration si elle existe, sinon
proposition (traitement normal). Il lit le scénario de la version de la campagne : une proposition ou une déclaration
faite après la création de la campagne n'y apparaît qu'une fois la mise à jour de l'univers acceptée (MC-15). Les
deux champs sont exclus de l'index de recherche.

## Export / import (PS-8)

Les éléments préparés (`prepared/…md`) et les marques d'improvisation (`improvisations/…md`) font partie de l'archive.
À l'import, ils sont créés ou remplacés à l'identique ; le rapport liste `preparation_changes`. Remplacer un élément
préparé qui diffère exige sa révision (`required_revisions` / `expected_revisions`), comme pour une entité : une
correction du créateur n'est jamais écrasée par une archive plus ancienne sans demande explicite.

## Studio : avancement, écoute et corrections (lot 3)

Vue **Préparation** du Studio (vue MJ complète de l'univers de base) : chaque scène et le stock de l'univers avec son
état (à faire, en cours, prête, à revoir), le nombre d'éléments par type, de corrections et d'erreurs. Une scène ouverte
montre chaque élément : statut, « corrigé à la main », texte, image, voix ou ambiance à écouter, humeur et recherche de
l'ambiance, et pour un son de banque sa source, sa licence et son attribution (PS-4). Rien n'attend de validation (PS-5) :

- **Corriger un texte** (narration, réplique, texte d'attente) : `PATCH …/prepared/{id}`. L'élément devient « corrigé à la
  main » (PS-6). Pour une narration ou une réplique, la voix enregistrée ne dit plus ce texte : elle est retirée (la
  table lira le texte corrigé en voix directe) ; aucune génération n'est relancée pour un élément corrigé.
- **Remplacer le fichier** (image PNG/JPEG ; voix ou ambiance WAV/MP3 ; 8 Mio au plus) :
  `POST …/prepared/{id}/media?expected_revision=N`, corps brut avec son `Content-Type`. Le codex vérifie le droit
  d'écriture, la révision et le format, envoie le fichier à rpg-media (`POST /api/v1/preparation-assets`), puis corrige
  l'élément (`origin: creator`, `media.assets`). Un même fichier pour la même révision donne le même asset.
- **Regénérer** : `POST …/prepared/{id}/regenerate` (seule voie pour un élément corrigé, voir plus haut).
- **Écouter / regarder** : `GET …/prepared/{id}/media/{n}` relaie le n-ième fichier de `media.assets` depuis rpg-media,
  après contrôle de la vue MJ complète et seulement si l'asset appartient au même univers (`Cache-Control: no-store`).
  Le navigateur ne reçoit jamais de jeton ni d'URL media.

Le codex lit et envoie ces fichiers avec son propre jeton de service `media:read media:prepare` (audience `rpg-media`),
obtenu du hub avec `CODEX_HUB_SECRET_FILE` ; `CODEX_MEDIA_ORIGIN` donne l'origine de rpg-media. Sans elle, le Studio
montre les textes et ces deux routes répondent `service_unavailable`. Tests : `tests/test_preparation_studio.py`.

## Interfaces

REST (`/api/v1`) : `GET /preparation/queue`, `GET|POST /universes/{slug}/preparation/material|elements`,
`GET /universes/{slug}/preparation/progress`, `GET|POST /universes/{slug}/prepared`, `GET|PATCH
/universes/{slug}/prepared/{id}`, `POST /universes/{slug}/prepared/{id}/regenerate`, `GET
/universes/{slug}/prepared/{id}/media/{n}`, `POST /universes/{slug}/prepared/{id}/media`, improvisations et usage.

MCP : `get_preparation_queue`, `get_preparation_material`, `store_prepared_elements` (scope `codex:prepare`) ;
`list_prepared_elements`, `get_preparation_progress`, `add_improvised_element`, `mark_improvised`, `record_usage`,
`get_scenario_usage` (droits habituels du codex). Voir [MCP](mcp.md).

## Ce qui arrive bientôt (CDC Accès rapide aux tables, lot 5 : ART-14, ART-15, ART-17)

`GET /api/v1/universes/{slug}/upcoming?scene_id=scene/…&campaign_ref=campaign/…&depth=1` (outil MCP `get_upcoming`) :
matière de la préparation anticipée pendant la partie, lue par rpg-gm-agents. Vue MJ complète de la campagne (créateur,
MJ autorisé, service délégué) ; un joueur reçoit 403. Suit la version de la campagne, comme `list_prepared_elements`.

- **Horizon** : la scène où joue le groupe (`distance: 0`), puis ses suites jusqu'à `depth` (0 à 2, défaut 1 : le court
  terme probable). Suites d'une scène : les `next_scene_id` de ses issues ; une scène sans issue écrite enchaîne sur la
  scène suivante de son acte.
- **Par scène** : `secret` (les joueurs de cette campagne ne l'ont pas encore vue : pas de révélation de présence),
  `location_id`, `prepared` (éléments préparés : `id`, `kind`, `key`, `npc_id`, `status`, `ready`, `media`, `corrected`,
  `improvised` : ces deux-là ne sont jamais repréparés), `npcs`
  (`id`, `secret`, `portrait`, `voice`, `cry` : assets que la table utilisera, ceux du PNJ ou de son type confirmé, sinon
  `null`), `encounters` (`id`, `secret`, `battlemap` : id de l'élément carte de combat, `creatures` : `type_id`, `count`,
  `npc_id`, portrait, voix et cri).
- **Prêt** (`ready`) : élément `ready` et, pour une voix, une image ou une musique, son fichier rattaché. Exception : une
  narration ou une réplique dont le texte a été corrigé perd sa voix enregistrée (elle ne dit plus ce texte) ; la table
  la lit en direct, elle est donc prête sans fichier.
- **Carte de combat d'une rencontre** : élément `image` de la scène à la clé `encounter/<slug>` (une rencontre de cette
  scène), préparé comme les autres par l'agent et gardé avec eux : ce qui n'a pas servi reste pour une séance suivante
  (ART-18).

Rien de cette lecture n'est envoyé aux joueurs : la table ne montre un élément qu'au moment où le MJ le révèle (ART-17).
