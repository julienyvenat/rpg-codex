# Monde partagé (CDC « Partage d'univers, monde partagé et co-création », lot 3)

Plusieurs campagnes d'un même univers, avec des MJ humains ou IA différents, vivent dans un même monde et le font évoluer
ensemble (PU-5 à PU-12). Règles dans `rpg_codex/domain/world.py`.

## Modèle

Schéma **v28** (`rpg-codex migrate`) :

| Table | Rôle |
| --- | --- |
| `codex_world` | Monde partagé (« version commune ») d'un univers de base : `world/<slug>`, nom |
| `codex_world_campaign` | Campagne reliée au monde (une seule par campagne) ; `seen_seq` : dernier événement officiel dont son MJ a été prévenu |
| `codex_world_event` | Événement marquant : campagne d'origine, entrée de mémoire d'origine (`origin_key`), titre, résumé pour les MJ, rumeur pour les joueurs, éléments de l'univers touchés, statut, conflit éventuel, ordre `seq` des officiels |

Chaque campagne garde **sa version** de l'univers et ses scénarios ([versions par campagne](campaign-versions.md)) : le
monde partagé ne porte que les événements officiels, jamais le contenu d'une version (PU-5). Un événement ne vise que des
éléments de l'univers de base hors scénarios (lieux, PNJ, factions…) ; un élément de scénario ou improvisé dans une seule
campagne est écarté en silence, l'événement le raconte par son texte.

## Cycle d'un événement

1. **Proposé** (`proposed`) : par le MJ IA, à la fin d'une séance, à partir de la mémoire de campagne (rpg-gm-agents,
   outil MCP `propose_world_events`, idempotent par `origin_key`), ou par le MJ lui-même. Il ne sort pas de la campagne :
   seul son MJ le voit, pas même le créateur s'il n'en est pas MJ (PU-12).
2. **Validé** par le MJ **humain** de la campagne, après relecture et correction (titre, résumé, rumeur, éléments) : il
   devient **officiel** (`official`, numéro `seq`), ou il est **écarté** (`dismissed`, reste dans la campagne). Le MJ IA
   ne valide jamais (PU-9).
3. **Conflit** (`conflict`) : à la validation, l'événement touche un élément qu'un événement officiel d'une autre campagne,
   pas encore vu par celle-ci, a touché (deux groupes qui tuent le même PNJ la même semaine). Un événement d'une autre
   campagne encore en conflit n'est pas publié : il n'entre jamais en compte, rien ne le trahit. Il ne part nulle part ; le créateur le voit et **tranche** : officiel (éventuellement réécrit) ou rejeté
   (`rejected`) (PU-11).
4. **Nouvelles** : à la séance suivante d'une autre campagne du monde, son MJ lit les événements officiels qu'il n'a pas vus
   (`world/news`), avec la rumeur pour ses joueurs, puis les marque comme vus. Le MJ IA le fait en début de séance
   (rpg-gm-agents) ; le MJ humain dans le Studio (PU-10). Une campagne reliée en cours de route ne reçoit en nouvelles que
   ce qui arrive après ; le reste est dans la chronique.

La campagne d'origine d'un événement n'est montrée qu'au créateur. Une campagne qui quitte le monde (ou l'univers) emporte
ses événements non validés ; ses événements officiels restent dans l'histoire du monde.

## Droits

| Qui | Peut |
| --- | --- |
| Créateur | Créer, renommer un monde, y relier ou en retirer ses campagnes ou celles des membres qui ont reçu l'univers ; voir les événements officiels, en conflit et rejetés ; trancher un conflit |
| MJ humain de la campagne | Proposer, valider, écarter ses événements ; lire la chronique officielle et les nouvelles ; les marquer comme vues |
| MJ IA délégué (`service-grants` de la campagne, `read` suffit : c'est ce que le hub accorde au lancement de la partie) | Lire les nouvelles ; avec le scope `codex:write` de son jeton, proposer des événements et marquer les nouvelles comme vues (rien n'est écrit dans l'univers ni dans la version). Les nouvelles qu'il a marquées vues restent dans la chronique du MJ humain |
| Joueur (y compris le MJ d'une autre campagne, PU-6) | Rien : `404`, comme une campagne inconnue. Les joueurs entendent la rumeur par la narration |

## REST

| Route | Qui | Effet |
| --- | --- | --- |
| `GET /universes/{slug}/worlds` | Créateur | Mondes, campagnes reliées, conflits à trancher |
| `PUT /universes/{slug}/worlds/{world_slug}` `{name}` | Créateur | Crée ou renomme |
| `POST /universes/{slug}/worlds/{world_slug}/campaigns` `{campaign_ref}` | Créateur | Relie une campagne de l'univers (`409` si elle est déjà dans un autre monde) |
| `DELETE /universes/{slug}/worlds/{world_slug}/campaigns/{campaign_slug}` | Créateur | Retire la campagne du monde |
| `GET /universes/{slug}/world-events` | Créateur | Événements officiels, en conflit, rejetés, avec leur campagne d'origine et `conflict_with` |
| `POST /universes/{slug}/world-events/{hex}/resolve` `{decision: official\|rejected, title?, summary?, rumor?}` | Créateur | Tranche un conflit |
| `GET /universes/{slug}/world?campaign_ref=` | MJ de la campagne | Ses événements (tous statuts) et la chronique officielle des autres (`origin: own\|other`) |
| `POST /universes/{slug}/world/events?campaign_ref=` `{proposals: [{title, summary, rumor, resource_ids, origin_key?}]}` | MJ, MJ IA | Propose (au plus 20) ; `{created, skipped}` |
| `POST /universes/{slug}/world/events/{hex}/validate?campaign_ref=` `{decision: official\|dismissed, title?, summary?, rumor?, resource_ids?}` | MJ humain | Valide ou écarte |
| `GET /universes/{slug}/world/news?campaign_ref=` | MJ, MJ IA | Nouvelles non vues, `upto_seq` |
| `POST /universes/{slug}/world/news/seen?campaign_ref=` `{upto_seq}` | MJ, MJ IA | Marque comme vues |

MCP (MJ IA) : `get_world_news`, `mark_world_news_seen`, `propose_world_events`, mêmes règles.

## Studio

Écran **Monde partagé** : sans campagne choisie, le créateur gère ses mondes et tranche les conflits ; avec une campagne
dont il est MJ, chacun voit les nouvelles du monde, valide ou écarte les événements proposés et lit la chronique.

## Tests

`tests/test_world.py` : un événement validé dans A arrive à la séance suivante de B (proposé par le MJ IA, jamais validé
par lui, idempotent) ; un conflit remonte au créateur qui tranche ; un MJ joueur dans une autre campagne n'en voit rien
(vue joueur) ; propositions écartées ou d'une campagne retirée jamais publiées ; réglages au créateur ; REST et MCP.
