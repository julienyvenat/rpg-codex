# Importer un univers extérieur

Dans le Studio, choisir **Importer un univers**, nommer le nouvel univers et
sélectionner ses règles et la langue du contenu. Les sources disponibles sont :

- fichier PDF contenant du texte, texte UTF-8, Markdown, HTML ou JSON ;
- texte collé ;
- page web ou API JSON accessible par une adresse HTTPS publique ;
- ressources d’un serveur MCP distant compatible Streamable HTTP : lister puis
  sélectionner une ressource, ou indiquer son URI précise.

Le bouton **Préparer l’aperçu** ne sauvegarde rien. Relire les fiches proposées,
modifier leur nom, catégorie et texte, décocher celles à exclure, ajuster la
provenance et l’attribution, puis **Créer l’univers avec les fiches sélectionnées**.
L’univers et les fiches sont créés ensemble. Les fiches restent privées au MJ ;
aucune campagne, révélation, délégation ou autorisation d’embedding n’est importée.
L’univers devient sélectionnable dans les formulaires de création d’aventure.

Les titres Markdown/HTML deviennent des sections ; les PDF sont divisés par page.
Les longues sections sont divisées sans suppression de texte. Cette extraction
ne classe pas sémantiquement les personnages ou les lieux : choisir les catégories
dans l’aperçu. Elle n’effectue aucun appel à une IA ou à un service payant.
Les statistiques des règles et les graphes de scénario ne sont pas reconstruits
à partir de prose. Pour restaurer un univers Codex complet, utiliser **Archives**.

## Données JSON

Exemple accepté directement, en fichier ou en réponse d’une API :

```json
{
  "entries": [
    {"name": "Le port", "type": "location", "description": "Un port dans la brume."},
    {"name": "Ada", "type": "npc", "description": "La capitaine du navire."}
  ]
}
```

Une liste JSON directe, ou les clés `entries`, `entities`, `items`, `results`, sont
reconnues. Dans les options, indiquer un chemin de liste (`data.items` par exemple)
et les champs du nom, du texte et de la catégorie si le fournisseur emploie un
format différent. Les chemins du nom et du texte acceptent les clés séparées par
des points. Catégories : `location`, `npc`, `faction`, `item`, `ability`, `lore`,
`scenario`. Les catégories inconnues deviennent Lore avec une indication dans
l’aperçu ; les champs complémentaires restent présents comme texte source.
Les données de politique éventuellement présentes sont seulement du texte,
jamais des instructions appliquées au nouvel univers.

## Connexions et limites

Un jeton Bearer externe facultatif peut être fourni. Il sert aux lectures en cours,
ne va pas dans l’univers et n’est jamais remplacé par les identifiants RPG Hub.
Le navigateur ne conserve ni brouillon ni jeton dans son stockage local.
La provenance proposée retire les paramètres de requête et fragments des URL.
Les connexions utilisent HTTPS/443 public uniquement, sans proxy ambiant ni accès
au réseau local ; les IP DNS sont vérifiées puis épinglées avec Host et TLS/SNI
conservés. Les redirections portant un jeton ou une requête MCP sont refusées.

Limites : 8 Mio par source, 200 fiches, 250 000 caractères cumulés, 20 000 caractères
par fiche, PDF non chiffré de 200 pages maximum. Le PDF est traité dans un processus
jetable, limité à 512 Mio, 8 secondes CPU et 12 secondes réelles. Le DNS dispose
d’un processus jetable avec délai maximal de 5 secondes. Deux préparations/imports
au maximum sont admis simultanément. Une réponse trop volumineuse est refusée,
sans tronquer silencieusement le contenu. Le fournisseur peut aussi refuser l’accès.

Les PDF scannés nécessitent une reconnaissance de texte préalable. L’import web
ne lance aucun JavaScript et ne télécharge pas les images, styles ou autres pages.
Un site exigeant une connexion interactive ou une API avec une authentification
différente devra fournir un export de fichier pour cette première version.
Aucune pagination API ni exploration complète de site n’est automatique.

MCP : seuls `initialize`, `notifications/initialized`, `resources/list` et
`resources/read` sont envoyés. Aucun `tools/call`, processus stdio ou commande
système fourni par l’utilisateur n’est exécuté. La première page de ressources
est affichée (200 maximum) ; une autre ressource peut être lue par son URI.
Une URI MCP est opaque : elle n’est jamais ouverte comme fichier ou URL locale.
Les ressources binaires et les serveurs fournissant uniquement des outils ne
sont pas pris en charge par ce parcours initial.

## API

Toutes les routes exigent un utilisateur authentifié `codex:write` actif. Pour
une session navigateur, les protections Origin/CSRF habituelles s’appliquent.

- `POST /api/v1/external-import/file-preview?format=markdown` : corps brut ;
  formats `text`, `markdown`, `html`, `json`, `pdf`, options de correspondance JSON.
- `POST /api/v1/external-import/url-preview` : JSON `url`, `bearer` facultatif,
  `format` (`auto` par défaut), `list_path`, `name_key`, `body_key`, `type_key`.
- `POST /api/v1/external-import/mcp-preview` : même objet, `mcp_uri` facultative ;
  son absence liste les ressources, sa présence prépare le contenu de la ressource.
- `POST /api/v1/external-import/confirm` : `operation_id` UUID et `draft` contenant
  `name`, `edition_id`, `lang`, `source`, `attribution`, `license`, `entries`.
  Chaque entrée possède `name`, `body`, `type`.

La confirmation valide de nouveau tout le brouillon. Le propriétaire vient de
l’identité vérifiée, les politiques ne sont pas des paramètres. L’opération
crée un univers neuf et privé dans une transaction ; une reprise identique ne
crée rien de plus, une reprise modifiée sous le même identifiant répond409.
Les droits sont rafraîchis aux frontières réseau/parsing et avant commit.
