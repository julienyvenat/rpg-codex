# Effets visuels de combat : association automatique (CDC « Effets visuels de combat », lot 1)

Chaque action de combat résolue par rpg-rules porte des événements (`events[]`), chacun avec l'élément qui l'a causée
(voir `docs/resolution-contract.md` de rpg-rules, « Événements de combat »). Le codex associe à cet élément un effet
visuel (EV-8) : une **famille** (EV-3) et des **paramètres**. La table (lot 2) choisit l'animation JB2A ou les particules
PixiJS à partir de ces valeurs.

## Route et outil

| REST | MCP |
| --- | --- |
| `POST /api/v1/universes/{slug}/visual-effects/resolve` (`campaign_ref` facultatif) | `resolve_visual_effects` |

Corps : `{"elements": [element, …]}`, de 1 à 50 éléments. Un élément reprend `events[].element` de rpg-rules :

```json
{"kind": "spell", "ref": "spell/fireball", "label": null, "school": "evocation", "damage_types": ["fire"],
 "shape": "sphere", "delivery": "save", "range": "feet", "healing": false}
```

`kind` peut valoir `spell`, `monster_action`, `condition`, `action`, `item` ou `ability`. Pour un objet ou une capacité
inventés dans l'univers, `ref` vaut `codex:item/<slug>` ou `codex:ability/<slug>`. La table, qui sait quelle arme elle a
envoyée, peut aussi renseigner cette référence pour une action `action` de rpg-rules.

Réponse : une association par élément, dans le même ordre (avec le lot 4, `params` porte aussi `style`).

```json
{"universe_id": "universe/coast",
 "associations": [{"element": "spell/fireball", "effect": "zone_burst",
                   "params": {"theme": "fire", "color": "#ff6a1a", "size": "large", "style": "default"},
                   "origin": "generated"}]}
```

`element` est la clé de l'élément : `ref`, sinon `label:<libellé>`, sinon `kind`.

## Génération (EV-8)

La génération est déterministe : sans IA ni hasard, les mêmes entrées donnent le même effet.

- **Famille** : `healing` si l'élément soigne. Sinon `condition` pour un état. Ensuite, la forme de zone décide : `sphere`,
  `cylinder`, `cube` et `cone` donnent `zone_burst`, `line` donne `ray`, `emanation` donne `aura`. Sans zone,
  `ranged` donne `projectile` ; une attaque au contact, une sauvegarde, une action de monstre ou une action de la
  table donnent `impact`. En dernier recours, la famille vient des mots du texte (rayon, aura, explosion, lance,
  trait…), et à défaut c'est `impact`.
- **Thème** :
  - `healing` pour un soin ;
  - sinon le premier type de dégâts (`fire`, `cold`, `slashing`…) ;
  - sinon l'école de magie (évocation → `force`, nécromancie → `necrotic`, enchantement, divination et illusion →
    `psychic`, abjuration, invocation et transmutation → `arcane`) ;
  - sinon, pour un état, un thème qui lui est propre (empoisonné → `poison`, à terre → `physical`…) ;
  - sinon les mots du nom et du texte (feu, glace, foudre, poison, ombre, lumière…, en FR et EN) ;
  - sinon `arcane`.
- **Couleur** : celle du thème. **Taille** : `large` pour une zone, un rayon ou une aura ; `small` pour un état ;
  `medium` pour le reste.
- **Élément inventé** (sort, objet ou capacité de l'univers, sans données de règles) : le codex lit son nom et ses
  données (`effect`, `properties`…) **avec les droits de l'appelant**.
  - Une entité cachée, absente ou non révélée au joueur donne l'effet générique (`impact`, `arcane`), sans erreur : la
    réponse ne trahit pas son existence.
  - Un élément inconnu ne bloque jamais le tour (CDC §7, robustesse).

## Modifier une association dans le Studio (lot 4, EV-9)

Le créateur ou le MJ remplace l'effet d'un élément pour tout l'univers : sort du SRD (`spell/fireball`), état, action de
créature, arme décrite par son libellé (`label:Épée longue`), objet ou capacité inventés (`codex:item/…`,
`codex:ability/…`). L'écran « Effets visuels » du Studio liste les objets et capacités inventés de l'univers, avec leur
effet généré, puis chaque élément modifié ; un formulaire ouvre n'importe quel autre élément par sa référence.

Une modification porte la famille, le thème, la taille et, au choix, une couleur. Sans couleur choisie, c'est celle du
thème, dans le style de l'univers. L'association répond alors avec `origin: modified`. « Revenir à l'effet généré »
efface la modification : l'élément reprend l'effet du lot 1, `origin: generated`.

| REST | MCP |
| --- | --- |
| `GET /api/v1/universes/{slug}/visual-effects` | `list_visual_effects` |
| `PUT /api/v1/universes/{slug}/visual-effects/associations` | `set_visual_effect` |
| `DELETE /api/v1/universes/{slug}/visual-effects/associations?element=<clé>` | `reset_visual_effect` |
| `PUT /api/v1/universes/{slug}/visual-effects/style` | `set_visual_effects_style` |

Corps d'une modification :

```json
{"element": {"kind": "ability", "ref": "codex:ability/ice-lance"}, "effect": "ray", "theme": "cold", "size": "large",
 "color": null, "expected_revision": 1}
```

`expected_revision` est absent pour une première modification, puis vaut la révision lue (sinon `conflict`). `DELETE` accepte
aussi `expected_revision`. La référence doit avoir la forme que les événements emploient (`spell/<slug>`,
`condition/<slug>`, `monster/<slug>/<action>`, `codex:item/<slug>`, `codex:ability/<slug>`), sinon c'est le libellé
d'une arme ou d'une action : une clé que la table n'envoie jamais est refusée (422).

## Style de l'univers (lot 4, EV-10)

La partie « effets » de la fiche de direction artistique de l'univers (CDC « Direction artistique par univers », DAU-2)
ajuste couleurs et rendu de **tous** les effets de l'univers :

```json
{"description": {"fr": "Magie glacée et cristalline"}, "render": "auto", "colors": {"fire": "#aa2200"}, "expected_revision": 1}
```

- `render` : `crystalline` (glacé et cristallin), `smoky` (sombre et fumeux) ou `default`. Avec `auto`, la valeur par
  défaut, le rendu vient des mots de la description (cristal, glace, givre, éclat… ; fumée, brume, cendre…, FR et EN),
  sinon `default`. La réponse donne le rendu appliqué dans `applied`.
- Couleurs : `crystalline` tire chaque couleur de thème vers un bleu-blanc glacé, `smoky` vers un gris-violet de fumée.
  `colors` impose la couleur d'un thème. Une couleur choisie pour un élément dans le Studio l'emporte sur tout.
- Chaque association porte le rendu dans `params.style`. La table le transmet tel quel à la battlemap, qui l'applique
  aux particules (docs/visual-effects.md de rpg-table).

```json
{"element": "spell/fireball", "effect": "zone_burst",
 "params": {"theme": "fire", "color": "#f4ab81", "size": "large", "style": "crystalline"}, "origin": "generated"}
```

Les autres parties de la fiche (images, son, voix, interface) sont décrites dans [direction artistique](art-direction.md).
Elles partagent la ligne et la révision de `codex_art_direction`.

## Stockage et versions de campagne

Schéma **v16** (`rpg-codex migrate`) : tables `codex_visual_effect` (une ligne par élément modifié : univers, clé, type,
libellé, effet, paramètres, révision, auteur) et `codex_art_direction` (une ligne par univers). Les effets et leur style restent ceux de
l'univers de base, même pour une campagne qui joue sur sa propre version de l'univers. Depuis la v26, `codex_art_direction`
porte aussi le reste de la fiche, dont chaque version de campagne a sa copie ([direction artistique](art-direction.md)).
L'archive d'univers (export ZIP) ne les contient pas encore.

## Droits

- Résolution : droit de lecture de l'univers (propriétaire, MJ délégué, service autorisé, ou joueur de la campagne avec
  `campaign_ref`). Un inconnu reçoit `not_found`. Rien n'est écrit.
- Studio : la liste est en vue MJ (un joueur reçoit `forbidden`). Modifier : propriétaire, co-créateur, MJ délégué
  `can_edit` ou service autorisé en écriture.
- Une modification sur un élément inventé caché au joueur ne lui parvient pas : il reçoit l'effet générique (`impact`,
  `arcane`, `origin: generated`), qui ne trahit pas l'existence de l'élément. En vue joueur, une modification attachée à un **libellé**
  (`label:…`) n'est pas appliquée non plus : un joueur ne peut pas sonder le nom d'une arme préparée par le MJ. La table,
  avec son jeton de service, reçoit l'effet modifié. Le style, lui, n'est pas un secret : il
  s'applique à tous.

## Suite

- Lot 2 (rpg-table) : rendu des familles, coup critique, échec et mort (portés par les événements : `critical`, `hit`,
  `dropped_to_zero`).
- Les clips JB2A ne sont pas recolorés par le style (sauf l'aura, teintée), seules les particules le sont.
