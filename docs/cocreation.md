# Co-création d'un univers (CDC « Partage d'univers, monde partagé et co-création », lot 2)

Plusieurs personnes créent un univers ensemble (PU-17 à PU-21). Règles dans `rpg_codex/domain/cocreation.py`,
`pending.py` (propositions) et `live.py` (édition simultanée), appliquées par `AccessService` pour toutes les façades.
Le hub garde les invités et leur rôle (voir rpg-hub `docs/universe-co-creators.md`).

## Rôles (PU-17, PU-20)

| Rôle | Univers de base, sans campagne |
| --- | --- |
| Créateur (`owner_sub`) | Tout, et seul les réglages : partage, droits des MJ, campagnes, services, versions |
| Co-créateur | Modifie tout directement ; valide ou refuse les propositions ; revient en arrière dans l'historique |
| Contributeur | Lit tout ; chacune de ses écritures devient une **proposition** ; ne décide jamais |

Le claim `universes` des jetons vaut `co_creator` ou `contributor` ; le rôle **courant** est revérifié au hub à chaque
accès (`identity/universe-check`), un retrait prend effet tout de suite. `studio-context` renvoie `co_creator`,
`contributor`, `can_propose` (contributeur), `live` (vue complète de l'univers de base) et `sub`.

## Propositions d'un contributeur (PU-17)

Création, modification ou suppression d'un élément, d'une relation, d'une carte, ou modification de l'univers : depuis le
Studio, la REST ou son IA (MCP), l'écriture est validée comme une écriture directe (mêmes règles, transaction annulée)
puis rangée dans la file de l'avant / après (`codex_pending_change`, `origin`, `proposed_by_name`). La REST répond `202`
pour une création ou une suppression proposée, `200` avec `pending_change` pour une modification ; l'élément ne change
pas. Les autres écritures (préparation, tâches, révélations, annulation d'une conversation…) sont refusées (`403`).

`GET /universes/{slug}/pending-changes` liste les propositions (avec leur auteur), `POST …/decision {accept|reject}` :
créateur ou co-créateur (ou MJ autorisé à modifier l'univers de base, qui peut déjà l'écrire directement). La file et le
journal de l'IA ne se lisent jamais depuis la campagne d'un membre qui a reçu l'univers : une proposition peut nommer un
scénario qu'il n'a pas reçu (`403`). Acceptée, la proposition est appliquée au nom de celui qui l'accepte ; l'historique
garde le contributeur (`proposed_by`). Une proposition dépassée (élément changé, id pris) ne peut plus que se refuser ;
une nouvelle proposition ne remplace que celles de son propre auteur sur le même élément.

## Historique et retour en arrière (PU-19)

Schéma **v29** : `codex_history`. Toute écriture signée de l'univers de base (Studio, REST, MCP, IA, proposition
acceptée, annulation, retour en arrière) y entre dans sa transaction : élément, opération, auteur (`sub` et nom du claim
`name`), provenance, avant / après, révision. Les versions de campagne n'y entrent pas. Une carte y figure sans son image
et ne se rétablit pas depuis l'historique.

| Route | Effet |
| --- | --- |
| `GET /universes/{slug}/history?resource_id=&limit=&offset=` | entrées, la plus récente d'abord (créateur, co-créateurs, contributeurs) |
| `POST /universes/{slug}/history/{seq}/restore {expected_revision}` | remet l'élément tel qu'il était **avant** l'entrée : modification défaite, élément supprimé recréé avec son id, création défaite par suppression (créateur ou co-créateur) |

`expected_revision` est la révision courante lue par le Studio (`null` si l'élément est supprimé) ; sinon `409`.
Le retour en arrière est une nouvelle écriture (`restored_from`), qui se défait à son tour.

## Édition simultanée (PU-18, PU-21)

- `GET /universes/{slug}/live` : Server-Sent Events, pour qui a la vue complète de l'univers de base (jamais un joueur,
  un membre qui a reçu l'univers ni un service). Événements `ready` et `presence` (`people` : `sub`, nom, élément
  ouvert), `change` (élément, opération, révision, auteur ; jamais le contenu, que le Studio relit avec ses droits),
  `proposals`. Publiés après la validation de la transaction, en moins d'une seconde. Le flux réautorise le membre
  toutes les 15 s, à échéance fixe même dans un univers actif, et se ferme si son rôle est retiré ou son jeton expiré ; le navigateur se reconnecte.
- `POST /universes/{slug}/presence {resource_id}` : élément ouvert (`null` : aucun, `leave` : départ), renvoyé toutes
  les 15 s par le Studio ; sans nouvelle depuis 40 s, la présence disparaît.
- Rien n'est conservé hors mémoire : un seul processus codex sert le Studio ; un redémarrage vide les présences.

Dans le Studio : « Aussi dans l'univers : … » sous l'en-tête et « X a aussi ouvert cet élément » sur la fiche. Quand un
autre enregistre l'élément que l'on modifie, un avertissement propose « Voir sa version » ou « Reprendre sa version » ;
enregistrer sans l'avoir repris est refusé (révision attendue, `409`), le brouillon reste à l'écran.

## Tests

`tests/test_cocreation.py` : contributeur sans écriture directe et proposition validée qui apparaît, propositions
d'auteurs différents, historique et retour en arrière, versions de campagne hors historique, présence, claims, REST
(`202`, `403`), flux SSE réel (uvicorn) reçu en moins d'une seconde, refus des joueurs et étrangers.
`tests/test_cocreation_browser.py` (hub et Chromium réels, `CODEX_TEST_HUB_ROOT`) : un contributeur propose une faction
que le créateur valide ; deux éditeurs sur la même fiche, présence, avertissement, version de l'autre, historique et
retour en arrière.
