# Direction artistique d'un univers (CDC « Direction artistique par univers », lot 0)

Chaque univers porte une fiche de style, une partie par type de média. Elle s'ajoute à la charte commune de l'application :
une partie vide laisse la charte telle quelle. Le lot 0 stocke la fiche et la rend modifiable ; rpg-media applique sa partie
« images » depuis le lot 1 (ci-dessous) ; l'IA la propose et génère sa planche de référence depuis le lot 2 (ci-dessous).
Interface des parties : lot 6.

| REST | MCP |
| --- | --- |
| `GET /api/v1/universes/{slug}/art-direction` (`campaign_ref` facultatif) | `get_art_direction` |
| `PUT /api/v1/universes/{slug}/art-direction` | `set_art_direction` |

```json
{"images": {"style": {"fr": "Gravure sombre, brume", "en": "Dark engraving, mist"}, "references": ["media:asset/<uuid>"],
            "palette": ["#112233"], "avoid": {"fr": "Couleurs vives"}},
 "sound": {"music": {"fr": "Orgue et cordes"}, "effects": {"fr": "Bois qui grince"}},
 "voice": {"tone": {"fr": "Grave et lent"}},
 "interface": {"accent": "#8fd8ff", "title_font": "Cormorant SC"},
 "gm_notes": {"fr": "La crypte est sous le phare."}, "expected_revision": 1}
```

- `PUT` remplace la fiche d'un bloc : une partie absente est vidée. `expected_revision` est absent tant que la révision lue
  est vide, puis vaut la révision lue (sinon `conflict`).
- Textes en FR et EN, 2000 caractères au plus ; 8 images de référence et 8 couleurs au plus. L'existence des images de
  référence n'est pas vérifiée. Le contraste de l'accent (DAU-19) et la liste des polices libres (DAU-20) viennent au lot 6.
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
  identités ou de l'élément préparé, ou choix des images à regénérer, lot 4 ci-dessous).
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

## Changement de style : choix des images à regénérer (lot 4)

Après un changement de fiche, le Studio (écran « Direction artistique », section « Images de l'univers ») montre les images
de l'univers de base et le créateur choisit celles à regénérer, ou lance « Tout regénérer » (DAU-13 à DAU-15).

| REST (vue MJ de l'univers de base ; `campaign_ref` : `forbidden`) | |
| --- | --- |
| `GET /api/v1/universes/{slug}/art-direction/images` | images, repères, nombre et temps estimé de « Tout regénérer » |
| `POST /api/v1/universes/{slug}/art-direction/regenerate` | `{"ids": ["npc_portrait:npc/keeper"], "all_previous": false}` |
| `GET …/art-direction/images/location_image/location/{lieu}/file` | image d'un lieu, relayée depuis rpg-media |

```json
{"universe_id": "universe/brumes", "revision": 3, "revisions_known": true,
 "all_previous": {"count": 2, "estimated_seconds": 120, "seconds_per_image": 60},
 "items": [{"id": "npc_portrait:npc/keeper", "kind": "npc_portrait", "target_id": "npc/keeper", "name": {"fr": "Gardien"},
            "detail": null, "image": "identities/npc/keeper/media/portrait/confirmed", "corrected": false, "state": null,
            "revision": 2, "previous_style": true, "precision_changed": false, "selected_by_all": true}]}
```

- Images listées : portrait de chaque PNJ et type de créature (le confirmé, sinon le dernier candidat), image de chaque lieu
  (résultat de sa tâche), images des scènes préparées et cartes de rencontre (hors improvisées), cartes générées. `image` :
  chemin de son fichier sous `/api/v1/universes/{slug}/`. Hors liste : planche de référence (refaite à chaque changement
  important), couverture, images de référence, portraits des prêts-à-jouer et des joueurs (proposés à chaque joueur au
  lot 5, jamais regénérés d'ici).
- `revision` : révision de la fiche avec laquelle rpg-media a fait l'image (DAU-8), lue en une requête
  (`POST /api/v1/assets/art-directions` de rpg-media, réservée au compte `service/codex`). `previous_style` : ce n'est
  plus la révision courante (une image faite sous la charte alors qu'une fiche existe l'est aussi) ; `precision_changed` :
  la précision de style de son élément a changé depuis. rpg-media injoignable : `revisions_known: false`, repères à `null`,
  rien n'est compté ni relancé par « Tout regénérer ».
- `corrected` (DAU-15) : élément préparé corrigé à la main (PS-6), portrait confirmé importé par le créateur (sans prompt),
  carte générée qui porte des murs ou des lumières. `all_previous` ne le relance jamais : seulement s'il est dans `ids`.
- `state` : `queued` ou `in_progress` (déjà relancée : écartée avec la raison `pending`), `error` (dernière génération en
  échec), `to_confirm` (portrait confirmé à côté de nouveaux candidats, que le créateur choisit dans l'écran Identités :
  « Tout regénérer » ne le refait pas, une case cochée oui), sinon `null`. Réponse : `{"launched": [...], "skipped": [{"id": "...", "reason": "pending|not_found|..."}]}`.
- Relances (§7 Coût et charge GPU) : portrait et lieu remettent leur tâche en file, une image de scène repasse comme
  « Regénérer » de l'élément (PS-6), toutes avec la raison `restyle` ; rpg-gm-agents soumet alors ses images à rpg-media en
  priorité `background`, servie après les autres et retenue pendant une partie sur le PC de calcul. Une carte repart en job
  `universe-maps` pour le créateur (jeton utilisateur seulement) ; sa nouvelle image remplace l'ancienne à la lecture
  suivante de la liste, avec ses lieux placés, murs et lumières ; job en échec : l'ancienne reste (`state: error`).
- Temps estimé : 60 s par image, un ordre de grandeur du PC de calcul, affiché « environ ».
- Version de campagne : les images de l'univers suivent la fiche et les précisions de l'univers de base (préparation et
  identités ne passent pas la campagne à rpg-media) ; celles d'une version ne servent qu'aux images demandées en partie
  (MJ, MJ IA). Le Studio le dit dans cet écran et sous « Précision de style ».

## Stockage

Schéma **v26** (`rpg-codex migrate`) : colonnes `status`, `images`, `sound`, `voice`, `interface` et `gm_notes` de
`codex_art_direction`, vides au départ. Les réglages d'effets existants sont gardés. Schéma **v33** : le type de tâche
`art_direction` (contrainte de `codex_universe_task` reconstruite) ; les univers existants n'ont pas de tâche en file.
Schéma **v37** : table `codex_style_precision` (précisions de style par élément), vide au départ.
