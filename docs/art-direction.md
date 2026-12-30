# Direction artistique d'un univers (CDC « Direction artistique par univers », lot 0)

Chaque univers porte une fiche de style, une partie par type de média. Elle s'ajoute à la charte commune de l'application :
une partie vide laisse la charte telle quelle. Le lot 0 stocke la fiche et la rend modifiable ; rpg-media applique sa partie
« images » depuis le lot 1 (ci-dessous). Proposition par l'IA et planche de référence : lot 2, interface des parties : lot 6.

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

## Stockage

Schéma **v26** (`rpg-codex migrate`) : colonnes `status`, `images`, `sound`, `voice`, `interface` et `gm_notes` de
`codex_art_direction`, vides au départ. Les réglages d'effets existants sont gardés.
