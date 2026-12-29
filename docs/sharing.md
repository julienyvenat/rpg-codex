# Partage d'univers (CDC « Partage d'univers, monde partagé et co-création », lot 0)

Un créateur partage son univers sans rien révéler de ses scénarios (PU-1 à PU-4). Règles dans
`rpg_codex/domain/sharing.py`, appliquées par `AccessService` pour toutes les façades (REST, MCP, Studio, MJ IA).

## Modèle

Schéma **v27** (`rpg-codex migrate`) :

| Table | Rôle |
| --- | --- |
| `codex_share` | Niveau de partage de l'univers (`resource_id` vide) ou d'un scénario partagé à part : `private` (défaut, sans ligne), `people`, `public` |
| `codex_share_recipient` | Personnes choisies (niveau `people`), pour l'univers ou pour un scénario |
| `codex_shared_campaign` | Campagne d'un membre qui a reçu l'univers ; `linked_by` est son MJ au rattachement |

## Ce que voit qui reçoit l'univers

- **Sans campagne** : un catalogue. `GET /universes` liste l'univers avec `owner_sub` (le créateur reste crédité) et
  `shared: true` ; `GET /universes/{slug}` donne son nom et son édition ; `GET /universes/{slug}/entities?types=scenario`
  ne liste que les scénarios qui lui sont partagés à part (nom, résumé). Rien d'autre : tout élément est `404`.
- **Dans sa campagne** : il la rattache lui-même (`POST /universes/{slug}/campaigns`, il en est le MJ) et délègue le MJ IA
  et la table (`POST /universes/{slug}/service-grants` pour cette campagne). La campagne a toujours **sa version**
  ([versions par campagne](campaign-versions.md)), copiée **de la base** (jamais d'une autre version, qui garderait un
  scénario retiré depuis) **sans les scénarios qu'il ne reçoit pas**, ni leurs actes, scènes, rencontres, indices,
  relations, positions, index de recherche, provenance ou ids réservés. Il y voit tout le reste, secrets de l'univers
  compris (PU-4), et y improvise ; il ne modifie jamais l'original, ni lui ni un service qu'il délègue.
- Ce que la campagne lit encore sur l'univers de base (cartes, musique, tables, mises à jour proposées…) passe par un
  filtre posé sur la session SQL (`do_orm_execute` + `with_loader_criteria`, liste `HIDDEN_BY`) : toute ligne qui
  désigne un élément retenu disparaît (entités, relations, préparation, propositions de l'IA, journal des écritures,
  musique, tâches, identités…). Une table nouvelle qui désigne un élément par son id doit y être ajoutée. Les mises à
  jour proposées ignorent aussi ces éléments : un scénario reçu puis retiré reste dans la campagne, sans proposition.
- Les réglages (partage, droits des MJ, liste des campagnes, versions) restent au créateur. Le MJ d'une campagne
  partagée ne gère que les délégations de service et le rattachement de **sa** campagne.
- **Vue joueur** : les joueurs de la campagne, et le créateur s'il y est joueur, n'ont que la projection joueur (PU-6).
  C'est vrai aussi du créateur joueur dans une campagne de son propre univers.

Retirer un partage (niveau `private`, personne retirée) n'empêche que les **nouveaux** rattachements et le catalogue :
une campagne commencée garde sa version (PU-16).

## REST (créateur seul)

| Route | Effet |
| --- | --- |
| `GET /universes/{slug}/sharing` | `{level, recipients, scenarios: [{scenario_id, level, recipients}]}` |
| `PUT /universes/{slug}/sharing` | `{level, scenario_id?}` : niveau de l'univers, ou d'un scénario |
| `POST /universes/{slug}/sharing/recipients` | `{user_sub, scenario_id?}` : ajoute une personne (idempotent) |
| `DELETE /universes/{slug}/sharing/recipients/{user_slug}?scenario_id=` | retire une personne |

Les invitations par lien vivent dans le hub, qui appelle ces routes avec un jeton neuf du créateur.

## Tests

`tests/test_sharing.py` : privé par défaut, membre qui reçoit (catalogue, campagne, secrets de l'univers, aucune trace
des scénarios non partagés par REST, MCP et recherche, mises à jour proposées filtrées), MJ IA délégué, niveau public,
retrait sans effet sur une campagne commencée, vue joueur du créateur, filtre de session sur la base.
