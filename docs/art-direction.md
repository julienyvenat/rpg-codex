# Direction artistique d'un univers (CDC « Direction artistique par univers », lot 0)

Chaque univers porte une fiche de style, une partie par type de média. Elle s'ajoute à la charte commune de l'application :
une partie vide laisse la charte telle quelle. Le lot 0 stocke la fiche et la rend modifiable ; rpg-media applique sa partie
« images » depuis le lot 1 (ci-dessous) ; l'IA la propose et génère sa planche de référence depuis le lot 2 (ci-dessous).
Les interfaces des parties prennent l'accent et la police de titres de la fiche depuis le lot 6 (ci-dessous).

| REST | MCP |
| --- | --- |
| `GET /api/v1/universes/{slug}/art-direction` (`campaign_ref` facultatif) | `get_art_direction` |
| `PUT /api/v1/universes/{slug}/art-direction` | `set_art_direction` |

```json
{"images": {"style": {"fr": "Gravure sombre, brume", "en": "Dark engraving, mist"}, "references": ["media:asset/<uuid>"],
            "palette": ["#112233"], "avoid": {"fr": "Couleurs vives"}},
 "sound": {"music": {"fr": "Orgue et cordes"}, "effects": {"fr": "Bois qui grince"}},
 "voice": {"tone": {"fr": "Grave et lent"}},
 "interface": {"accent": "#a8c8ff", "title_font": "Cormorant SC"},
 "gm_notes": {"fr": "La crypte est sous le phare."}, "expected_revision": 1}
```

- `PUT` remplace la fiche d'un bloc : une partie absente est vidée. `expected_revision` est absent tant que la révision lue
  est vide, puis vaut la révision lue (sinon `conflict`).
- Textes en FR et EN, 2000 caractères au plus ; 8 images de référence et 8 couleurs au plus. L'existence des images de
  référence n'est pas vérifiée. L'accent est vérifié et la police des titres vient d'une liste fermée (lot 6, ci-dessous).
- `status` : `none` (aucune fiche), `proposed` (IA, `proposed: true`) ou `modified`. Une proposition est refusée
  (`conflict`) si le créateur a déjà modifié la fiche.
- `effects` est rendu en lecture : il se règle par `/visual-effects/style` ([effets visuels](visual-effects.md)). Les deux
  écritures partagent la même révision.

## Droits et versions de campagne

- Vue MJ : la fiche entière. Un joueur ne reçoit que `interface` : le reste peut trahir un lieu secret.
- Une campagne qui a sa propre version de l'univers a sa propre fiche (DAU-4), copiée à la création de la version puis
  indépendante. Une version créée avant ce lot part d'une fiche vide. Ses effets visuels restent ceux de l'univers de base.
- L'archive d'univers (export ZIP) ne contient pas encore la fiche.

## Lecture par rpg-media (lot 1)

`GET /api/v1/universes/{slug}/art-direction/generation` (`campaign_ref` facultatif), réservé au compte `service/media`
(jeton de service, scope `codex:read`, aucun grant par univers) : tout autre appelant reçoit `not_found`. rpg-media la lit
à chaque génération d'image de l'univers (DAU-5).

```json
{"universe_id": "universe/brumes", "campaign_ref": "campaign/a", "source": "universe", "status": "modified",
 "revision": 3, "images": {"style": {"fr": "…", "en": "…"}, "references": [], "palette": ["#112233"], "avoid": null}}
```

- Seule la partie `images` sort, avec la révision de la ligne (DAU-8) : jamais `gm_notes`, le son, la voix ni l'interface.
- `slug` est l'univers de base. Avec `campaign_ref` (campagne liée, sinon `not_found`), la fiche de la version de la
  campagne si elle en a une ; une version créée avant la fiche de base n'en a pas et prend celle de la base. `source`
  (`campaign` ou `universe`) dit laquelle a été lue.
- Sans fiche : `status: none`, `revision: null`, partie vide ; rpg-media applique alors la charte commune.

## Proposition par l'IA et planche de référence (lot 2)

La tâche `art_direction` de la [liste de tâches](universe-chat.md) (cible : l'univers lui-même) est mise en file :

- à la création d'un univers de base (`created`) ou d'une copie d'univers partagé (`copy`), jamais pour une version de
  campagne ;
- quand le créateur (ou son IA, par `set_art_direction`, même avec `proposed`) modifie les parties images, son ou
  interface de la fiche (`modified`, DAU-11). Les notes du MJ et la voix ne changent pas la planche ;
- par « Lancer » (`kinds: ["art_direction"]`, avec `redo_ready` pour refaire une planche prête) : un univers créé avant ce
  lot la voit « à faire » dans son tableau de bord.

L'architecte de rpg-gm-agents (scope `codex:prepare`) la traite :

1. `get_task_material` rend l'univers, son lore (comme pour les tables aléatoires) et `art_direction` : statut, révision,
   date de la dernière écriture (`updated_at`) et parties images, son, voix, interface. **Jamais les notes du MJ.** Une
   fiche proposée après la demande (`updated_at` ≥ `task.requested_at`) n'est pas reproposée : un architecte relancé
   finit la planche au lieu de changer la fiche à chaque passage.
2. Tant que le créateur n'a pas modifié la fiche, il la propose : `propose_art_direction` (MCP) ou
   `POST /universes/{slug}/art-direction/proposal`, mêmes parties que la fiche sans `gm_notes` ni `proposed`, avec
   `expected_revision` lue. Statut `proposed`, notes du MJ gardées et absentes de la réponse. Une fiche `modified` n'est jamais remplacée
   (`conflict`) : seule la planche est refaite.
3. Il rapporte la planche dans le résultat de la tâche (`ready`, 32 Kio au plus) :

```json
{"sheet_revision": 2, "applied_revision": 2,
 "npc": {"asset": "media:asset/<uuid>", "subject": "Old lighthouse keeper"},
 "place": {"asset": "media:asset/<uuid>", "subject": "…"}, "item": {"asset": "media:asset/<uuid>", "subject": "…"},
 "music": {"assets": ["media:asset/<uuid>", "media:asset/<uuid>"], "description": "…"}}
```

`applied_revision` est la révision de la fiche que rpg-media a appliquée (`null` : il ne l'a pas lue, la charte commune
s'est appliquée). Une partie absente n'a pas pu être générée (pas de musique sans le PC de calcul) : la planche n'est
jamais bloquante (DAU-10), rien n'attend cette tâche.

Vue MJ : `GET …/art-direction` ajoute `board` (`state`, `error_code`, `result`, `updated_at` ; `null` sans tâche), et
`GET …/art-direction/board/{npc|place|item|music-<n>}` relaie le fichier depuis rpg-media. Un joueur ne reçoit ni la
planche ni ses fichiers (`forbidden`). L'aperçu de l'interface n'est pas un fichier : le Studio le dessine avec l'accent
et la police de titres de la fiche.

## Précisions de style par élément (lot 3)

Un PNJ, un lieu ou une scène peut porter une précision de style (DAU-12), pour ses images seulement. Elle est rangée à
part (`codex_style_precision`), jamais dans les données de l'élément : un joueur peut lire un élément révélé, jamais sa
précision (§7). Aucune vue joueur, aucun outil MCP ne la rend.

| REST (vue MJ, `campaign_ref` facultatif) | |
| --- | --- |
| `GET /api/v1/universes/{slug}/style-precisions/{npc\|location\|scene}/{élément}` | précision, champs `null` sans précision |
| `PUT …` | `{"mode": "complete", "text": {"fr": "…", "en": "…"}, "expected_revision": 1}` |
| `DELETE …?expected_revision=1` | retrait (204) |

- `mode` : `complete` (s'ajoute à la partie « images » de la fiche) ou `replace` (la remplace pour cet élément ; les types
  de vue des cartes restent ceux de la charte). Texte FR et/ou EN, 1 à 2 000 caractères. `expected_revision` absent pour
  une première précision, sinon la révision lue (`conflict`).
- L'élément doit exister (`not_found`). Un joueur reçoit `forbidden`, un membre sans lien avec l'univers `not_found`.
- Écrire une précision ne relance aucune génération : elle s'applique à la prochaine image de l'élément (relance des
  identités ou de l'élément préparé). Le choix des images à regénérer vient au lot 4.
- Version de campagne : comme la fiche, elle part des précisions de son origine à sa création, puis garde les siennes.
  Une campagne partagée ne reçoit pas celles des éléments retenus, ni la copie à soi d'un univers reçu (PU-14), qui
  reprend celles des éléments reçus. L'archive d'univers ne les contient pas. Supprimer l'élément supprime sa précision.

rpg-media la reçoit en lisant la fiche pour générer : `GET …/art-direction/generation?subject_ref=codex:npc/<slug>`
(aussi `location/…` et `scene/…`) ajoute `precision` à la réponse, lue dans la version de la campagne s'il y en a une :

```json
{"…": "réponse du lot 1", "precision": {"element_id": "npc/keeper", "mode": "complete", "revision": 2,
                                          "text": {"fr": "…", "en": "…"}}}
```

`precision` vaut `null` sans précision, ou pour un élément inconnu (la fiche reste lue) ; sans `subject_ref`, la réponse
du lot 1 ne change pas. Une précision s'applique même quand la fiche est vide. `subject_ref` mal formé : `validation_error`.

## Interface des parties (lot 6)

La partie `interface` remplace, dans les parties jouées dans l'univers, l'accent de la charte (l'or) et sa police de
titres (Cinzel) (DAU-17). Tout le reste de la charte est commun à tous les univers (DAU-18).

- **Police des titres** (DAU-20) : `Cinzel` (charte), `Cormorant SC`, `IM Fell English SC`, `Grenze Gotisch`,
  `Texturina`, `Sancreek`, `Tektur` ou `Exo 2`. Ces polices sont libres (SIL OFL 1.1 vérifiée, sans nom de police
  réservé, comme la charte). Elles couvrent les lettres accentuées du français, œ et æ compris ; Ÿ manque à
  Cormorant SC, IM Fell English SC et Exo 2, comme à Cinzel. Les fichiers sont servis par rpg-table,
  rpg-characters et rpg-hub (`title-fonts.css`), sans CDN. Une autre valeur est refusée (`PUT` : 422). Dans une
  proposition de l'architecte, elle est remplacée par la police de la charte, pour que la planche se fasse quand même.
- **Accent** (DAU-19) : il doit avoir un contraste d'au moins 4,5:1 sur le fond (#16161a) et sur la surface (#1f1f25)
  de la charte. Il doit aussi être à 0,10 au moins (distance OKLab) de chaque couleur de sens : danger, déplacement,
  bonus, réaction, privé. Sinon, l'écriture garde la teinte voisine conforme la plus proche : même luminosité ou plus
  claire, teinte décalée par pas de 5°. La réponse de l'écriture le signale (absent si rien n'a changé) :

```json
{"…": "fiche", "adjusted": {"accent": {"requested": "#22d3ee", "applied": "#5fedff", "reasons": ["meaning:bonus"]},
                             "title_font": {"requested": "Comic Sans MS", "applied": null, "reasons": ["not_listed"]}}}
```

  `reasons` : `contrast`, puis `meaning:<danger|move|bonus|reaction|private>` ; `not_listed` pour la police (proposition
  seulement).
- **Thème** : chaque vue de la fiche (MJ et joueur) ajoute `theme`, tiré de la seule partie `interface`. Une fiche
  absente, un accent mal formé ou une police hors liste écrite avant ce lot donnent `null`, c'est-à-dire la charte :

```json
{"accent": "#5fedff", "accent_strong": "#d1f9ff", "accent_soft": "#5fedff26", "on_accent": "#16161a",
 "title_font": "Tektur"}
```

  Les interfaces posent `--da-gold`, `--da-gold-strong`, `--da-gold-soft`, `--da-on-gold` et `--da-font-title`. Une
  valeur `null` garde celle de la charte.

`GET /api/v1/universes/{slug}/art-direction/theme` (`campaign_ref` facultatif) rend
`{"universe_id", "campaign_ref", "theme"}`, rien d'autre de la fiche :

- pour tout lecteur de l'univers dans ce contexte, un joueur compris : c'est ainsi que rpg-hub le lit, avec le jeton de
  l'utilisateur ;
- pour `service/table` et `service/characters` (scope `codex:read`), sans grant par univers, comme rpg-media pour
  `/generation`.

`slug` est l'univers de base. Avec `campaign_ref` (campagne liée, sinon `not_found`), la fiche de la version de la
campagne si elle en a une remplie, sinon celle de la base. La règle est la même pour tous les lecteurs et pour le `theme`
des vues : la table, le hub et l'aperçu du Studio montrent le même thème.

## Stockage

Schéma **v26** (`rpg-codex migrate`) : colonnes `status`, `images`, `sound`, `voice`, `interface` et `gm_notes` de
`codex_art_direction`, vides au départ. Les réglages d'effets existants sont gardés. Schéma **v33** : le type de tâche
`art_direction` (contrainte de `codex_universe_task` reconstruite) ; les univers existants n'ont pas de tâche en file.
Schéma **v37** : table `codex_style_precision` (précisions de style par élément), vide au départ.
