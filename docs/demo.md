# Démo de recette : « Le Phare des Brumes »

CDC « Parcours jusqu'à la première séance et démo de recette » (v1.0), lot 0. La démo sert à deux choses : la
**partie de démonstration** d'un débutant (environ 30 minutes, personnages prêts, MJ IA) et la **recette de référence
de chaque nouvelle version** en préprod (PRS-11). Le codex en détient le contenu ; la liste de contrôle et les joueurs
simulés sont dans rpg-platform (`recette/demo/`).

## Le paquet

`rpg_codex/demo/phare-des-brumes.json`, livré avec le service, lu par `rpg_codex.demo.package()` et servi tel quel par
`GET /api/v1/demo` à tout utilisateur connecté. Contenu entièrement fictif : aucun compte, aucune campagne, aucun
identifiant généré (vérifié par `tests/test_demo.py`). Le paquet complet, secrets MJ compris, est lisible par tout
utilisateur connecté : c'est assumé pour une démo fictive, les écrans de jeu ne montrent que la vue joueur.

| Champ | Contenu |
|---|---|
| `version` | Version du format du paquet (1). |
| `universe` | `id` (`universe/cote-des-brumes`), `edition_id`, `name`, `description`, de quoi faire un `POST /universes`. |
| `scenario` | Identifiant du scénario (`scenario/phare-des-brumes`). |
| `entities` | Fiches au format de `POST /universes/{slug}/entities` (sans `universe_id`) : lieux, PNJ, objets, scénario, deux actes, six scènes, indices et rencontre. |
| `random_tables` | Tables aléatoires de l'univers au format de `POST /universes/{slug}/random-tables` : « Rumeurs du Noroît », dont une ligne porte le thème `spiders-insects` (passage `tables-aleatoires`), et « Routes du royaume », rencontres en route (passage `carte-du-monde`). |
| `maps` | Cartes au format de `POST /universes/{slug}/maps/import` (image PNG en base64, lieux placés), à importer dans l'ordre, puis leurs `areas` par `PUT …/maps/{map_slug}/areas` : la carte de la baie (région ; quai, phare et Port-Granit connus au départ, ruine du Cairn inconnue, repaire des naufrageurs « MJ seul ») puis la mappemonde (carte du monde ; Côte des Brumes connue qui ouvre la baie, Terres de l'Est et mer intérieure connues, nord inconnu sous les nuages). |
| `passages` | Un passage par fonctionnalité : `id`, `scene_id`, `title`, `feature`, `cdc` (CDC d'origine), `enabled`, `minutes`. |
| `characters` | Quatre personnages prêts : `id`, `name`, `label`, `pitch`, `build` (`class_ref`, `species_ref`, `background_ref`), créés par rpg-characters (`POST /api/v1/characters/pregen`). |

Tous les textes sont en français et en anglais. Chaque fiche est validée par les schémas du codex, chaque référence
pointe vers une fiche du paquet, et les scènes s'enchaînent de la première à la dernière par leurs issues.

## Déroulé (passages activés, 35 minutes)

| Passage | Scène | Fonctionnalité | Minutes |
|---|---|---|---|
| `arrivee` | Le quai | Narration du MJ IA, scène préparée, ambiance sonore | 4 |
| `garde-fous` | Le quai | Limites privées, avertissement anonyme, « Corriger » et « Annuler le dernier tour » | 1 |
| `taverne` | La taverne | Dialogue avec un PNJ (portrait et voix), indice | 2 |
| `tables-aleatoires` | La taverne | Tirage d'une table d'un clic par le MJ, en privé, relance ; rumeur montrée sur la télé ; un thème refusé par un joueur n'est jamais tiré | 1 |
| `sentier` | Le sentier dans la brume | Brouillard de guerre levé au fil des déplacements | 1 |
| `porte` | La porte verrouillée | Jet contre une difficulté cachée (DD 13) | 1 |
| `combat` | L'embuscade | Initiative, attaques, état « empoisonné », zone d'effet (fiole de gaz), règle, portée et « Demander au MJ », déplacement dans la boue | 3 |
| `jets-un-clic` | L'embuscade | Jets en un clic : attaque au vrai dé avec l'avantage proposé et sa raison, « Touché » sans la défense de la cible, dégâts tapés ; critique ; « Perception pour tout le monde » demandée par le MJ, Perception demandée par le MJ IA ; faute de frappe corrigée ; jet secret jamais chez un joueur | 1 |
| `effets-de-combat` | L'embuscade | Effets visuels : les coups et l'état « empoisonné » s'animent sur la carte | 1 |
| `butin` | L'embuscade | Objets remis par le MJ et ajoutés à la fiche | 1 |
| `inventaire-de-groupe` | La lanterne (`scene/le-phare`) | Partage du butin, un dé en cas de conflit, la bourse dans la caisse commune | 1 |
| `fin` | La lanterne (`scene/le-phare`) | Récapitulatif et mémoire de campagne | 2 |
| `carnet` | La lanterne (`scene/le-phare`) | Carnet du joueur : PNJ rencontrés ajoutés seuls et sans secret, note dictée retrouvée par la recherche, lettre du MJ partagée au groupe, carnet de groupe cité par le MJ IA, carnets privés fermés au MJ, au MJ IA et aux autres joueurs | 1 |
| `exports-pdf` | La lanterne (`scene/le-phare`) | Exports PDF : fiche et carnet dans le style de l'univers, encre légère sans fond sombre, fiche et carnet d'un autre joueur refusés ; journal de campagne sans secret pour les joueurs, complet et « MJ seul » pour le MJ ; journal souvenir proposé à tous en fin de campagne | 1 |
| `ecran-salle` | Le quai | Écran salle : appairage par code et point de ralliement (QR, joueurs connectés), suivi de la partie et pilotage par le MJ (lettre en plein écran, zoom, pause), vidéoprojecteur en plus, retour sans nouvel appairage après une coupure, rien que ce que le groupe voit | 1 |
| `observateur` | Le quai | Rôle observateur : deux observateurs invités par code, vus des joueurs au salon, l'un refusé par l'opposition anonyme d'un joueur, sixième invitation refusée ; l'admis voit la partie comme la télé, sans secret ni action ; chat des observateurs fermé aux joueurs jusqu'à la fin de la séance ; résumé ouvert puis refermé par l'hôte ; retrait | 1 |
| `vision` | La porte verrouillée | Murs et lumière : la porte fermée bloque la vue, la lanterne n'éclaire qu'autour d'elle | 1 |
| `hauteur` | L'embuscade | Hauteur et altitude : un naufrageur vole (règle et sphère avec la hauteur), tombe ; d'un toit, on voit par-dessus la palissade | 1 |
| `xp` | La lanterne (`scene/le-phare`) | XP de fin de séance partagée par le groupe, montée au niveau 2 pas à pas avec l'assistant | 1 |
| `carte-du-monde` | La lanterne (`scene/le-phare`) | Carte du monde et voyages : mappemonde connue dès le départ, nord sous les nuages ; monde → baie en moins d'une seconde ; voyage de trois jours vers Port-Granit arrêté le deuxième jour par une rencontre (« Routes du royaume »), puis repris, horloge juste ; ruine du Cairn entendue puis découverte ; épingle retrouvée dans le carnet ; aucun lieu secret chez un joueur ni sur la télé | 1 |
| `musique-generee` | La lanterne (`scene/le-phare`) | Musique générée : la veille, une complainte elfique générée en deux versions (PC de calcul simulé sur la pile locale), écoutée, la deuxième gardée ; pendant la partie, une nouvelle demande attend la fin de la partie ; le morceau gardé joue en boucle sans coupure au pupitre | 1 |
| `chat-vocal` | La taverne | Chat vocal : deux joueurs à distance et le salon se parlent sans rien installer ; le MJ coupe un micro ; « je fouille discrètement la poche du garde » dit au MJ seul ; avec le MJ IA, retranscrit en message privé écrit ; connexion trop faible, la voix se coupe proprement et le joueur continue à l'écrit | 1 |
| `saisie-vocale` | La taverne | Saisie vocale : bouton micro maintenu, phrase revenue en 1 à 2 s avec « Corentin » bien orthographié (noms connus du joueur), corrigée puis envoyée au MJ IA comme un texte tapé ; carte saturée : avertissement avant tout envoi à l'extérieur ; aucun audio gardé (PC de calcul simulé sur la pile locale) | 1 |
| `dessin` | L'embuscade | Dessin et pointeur partagé : un joueur pointe et trace au doigt un contournement, dans sa couleur, chez tous et sur la télé (moins de 150 ms) ; flèche épinglée par le groupe, les autres traits s'effacent au bout de 8 s ; le MJ IA lit le plan épinglé, pointe où il mène et le cite ; rien ne se pointe sous le brouillard (même refus sur une case vide ou occupée) ; dessin privé du MJ jamais chez un joueur ni sur la télé, puis montré ; « Tout effacer » et dessin coupé pour les joueurs | 1 |
| `acces-rapide` | La porte verrouillée | Accès rapide et transitions sans attente : l'embuscade déjà prête devant la porte, réplique validée et narration corrigée par le MJ dans « À venir » ; la porte ouverte, le combat affiché en moins d'une seconde avec la narration corrigée ; rien de préparé chez un joueur avant ; « Reprendre » en moins de 3 s, « Mes parties » en moins de 2 s, chaque vue en moins d'une seconde | 1 |
| `systemes-de-regles` | L'embuscade | Systèmes de règles multiples : pendant l'embuscade en 5e, une campagne Starfinder 2e se joue sur la Station Kepler (univers de test créé par la recette) ; système choisi parmi ceux de l'univers et gardé, trois actions et une réaction, quatre degrés de réussite, aucun avantage, états de Starfinder ; la partie 5e n'en voit rien | 1 |
| `partage-univers` | La lanterne (`scene/le-phare`) | Partage d'univers : « L'Archipel des Vents » (univers de test créé par la recette) partagé par un lien sans le scénario que son créateur garde ; le créateur joueur chez l'ami n'a que la vue joueur ; partage retiré sans toucher la campagne en cours ; deux campagnes dans un même monde, conflit tranché par le créateur, nouvelle et rumeur chez l'autre ; un contributeur propose, la co-créatrice valide, historique et crédits | 1 |
| `cartes-3d` | La lanterne (`scene/le-phare`) | Décors et cartes de combat en 3D : un créateur sans Blender a une carte 2D de secours avant la scène ; avec Claude et Blender, sa crypte arrive en 3D (murs, porte secrète, lumières tirés de la scène, aucun contrôle en défaut) ; une clairière découpée dans la carte de région en garde la géographie ; à la table, la nuit affiche l'ambiance nuit et la porte secrète n'existe pour le joueur qu'une fois découverte, sans scène 3D ni calque du MJ | 1 |

Passage désactivé, en attente de la livraison de son CDC : `pupitre`.

## Ajouter ou activer un passage (PRS-12, PRS-14)

Une tâche n'est terminée que lorsque la démo est à jour. Quand un CDC livre une fonctionnalité qui se voit en partie :

1. Ajouter son passage dans `passages` (ou passer `enabled` à `true` s'il existe déjà), sur une scène existante ; ajouter
   les fiches nécessaires dans `entities` (et ses tables aléatoires dans `random_tables`), en français et en anglais.
2. Ajouter ses étapes dans la liste de contrôle de rpg-platform (`recette/demo/liste-de-controle.json`).
3. Garder la durée des passages activés entre 25 et 35 minutes. Si la démo complète dépasse 45 minutes, la découper en
   chapitres (risque noté par le CDC).

Si la fonctionnalité ne se voit pas en partie, le CDC l'indique « sans objet » avec une raison.
