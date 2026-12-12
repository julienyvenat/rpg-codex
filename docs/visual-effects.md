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

Réponse : une association par élément, dans le même ordre.

```json
{"universe_id": "universe/coast",
 "associations": [{"element": "spell/fireball", "effect": "zone_burst",
                   "params": {"theme": "fire", "color": "#ff6a1a", "size": "large"}, "origin": "generated"}]}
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

## Droits

Il faut le droit de lecture de l'univers : propriétaire, MJ délégué, service autorisé, ou joueur de la campagne avec
`campaign_ref`. Un inconnu reçoit `not_found`. Rien n'est écrit.

## Ce qui viendra ensuite

- Lot 4 : modifier une association dans le Studio (`origin: modified`, stockée par univers) et appliquer la partie
  « effets » de la direction artistique de l'univers (EV-9, EV-10). D'ici là, toute association est `generated`.
- Lot 2 (rpg-table) : rendu des familles, coup critique, échec et mort (portés par les événements : `critical`, `hit`,
  `dropped_to_zero`).
