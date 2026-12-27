# Direction artistique d'un univers (CDC « Direction artistique par univers », lot 0)

Chaque univers porte une fiche de style, une partie par type de média. Elle s'ajoute à la charte commune de l'application :
une partie vide laisse la charte telle quelle. Ce lot stocke la fiche et la rend modifiable ; **aucun média ne la suit
encore** (rpg-media : lot 1, proposition par l'IA et planche de référence : lot 2, interface des parties : lot 6).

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

## Stockage

Schéma **v26** (`rpg-codex migrate`) : colonnes `status`, `images`, `sound`, `voice`, `interface` et `gm_notes` de
`codex_art_direction`, vides au départ. Les réglages d'effets existants sont gardés.
