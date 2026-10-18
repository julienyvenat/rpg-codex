# API REST v1

Documentation interactive `/api/docs`, contrat `/api/openapi.json`. Les routes
`/api/v1` adaptent exclusivement AccessService. Les chemins prennent les slugs
séparément du type ; les identifiants dans les corps restent `universe/coast`,
`location/port`, `campaign/a`, etc. Les routes de la section REST de spec-v1 sont
implémentées, avec `/universes/{slug}/reorder` pour ordonner actes/scènes et
`GET/PUT /universes/{slug}/embedding-consent` réservé au propriétaire.

Les entités POST ont un schéma discriminé par type et des données typées. PATCH
requiert expected_revision, DELETE d'entité/relation le query expected_revision.
Les listes admettent lang=en|fr, limit=1..200, offset>=0 ; entités/recherche
admettent types et tags répétés. Relations admet source_id, target_id et kind,
filtrés sur la projection autorisée avant total/pagination. Les paramètres inconnus,
doublons scalaires, booléens différents de true/false et nombres non canoniques
sont refusés. Aucun champ absent de la projection joueur n'est ajouté à la réponse.
Vue `view=bilingual` réservée aux éditeurs, `resolve_rules=true` résout uniquement
les références présentes dans cette projection. Source légale reste inchangée.

Authentification : Bearer JWT vérifié ou session SSO opaque. La présence d'un
header Authorization vide ou malformé produit 401, même avec une session valide.
Chaque mutation par cookie nécessite Origin exactement égal à CODEX_UI_ORIGIN et
X-CSRF-Token obtenu par GET /auth/me. Les scopes sont codex:read/write/reveal ;
recherche/export utilisent read et import utilise write. Membership actuel et
politiques de visibilité sont ceux d'AccessService. Aucun paramètre de restauration
interne ni fournisseur/upstream configurable par un client.

Le service lit le credential membership depuis CODEX_HUB_MEMBERSHIP_TOKEN_FILE :
fichier régulier privé (permissions 0600), sans symlink, au plus 16 Kio, relu lors
de chaque vérification pour permettre la rotation. Le token de service doit avoir
l'audience hub et scope hub:membership. CODEX_HUB_ORIGIN configure l'origine hub
HTTPS (HTTP loopback seulement en développement). X-Request-ID UUID est propagé
au hub, retourné dans chaque réponse et dans l'enveloppe d'erreur. Le token ne
figure ni dans OpenAPI, ni dans les réponses, ni dans repr(Settings).

CODEX_DATABASE_URL reste optionnelle : santé/docs/SSO démarrent sans connexion
métier. Une route métier avec DB absente, indisponible ou non migrée donne 503.
`rpg-codex migrate` reste une opération explicite ; HTTP ne crée aucune table.
Les connexions créées par l'application sont fermées à l'arrêt. Les injections
create_app(access_service=..., membership=..., membership_transport=...) sont
réservées au serveur/tests et absentes des entrées HTTP.

Export GET `/universes/{slug}/export` rend application/zip. Import POST
`/universes/{slug}/import` reçoit le ZIP brut en application/zip, streaming borné
à 20 Mio ; dry_run=true par défaut. Pour appliquer, dry_run=false ; transmettre
X-Expected-Revisions sous forme d'objet JSON id→révision pour les ressources
existantes modifiées. restore_consent=true est le choix explicite du propriétaire.
Le rapport expose aussi politiques/extensions et consentement ignoré ; aucun
token ni index n'est importé. Les limites et validations de docs/markdown.md restent
applicables.

Les erreurs connues, validation et routes absentes emploient la même enveloppe
`{error:{code,message,details:[]},request_id}`. Elles n'incluent jamais corps,
valeurs rejetées, texte upstream ou traces. Cache-Control: no-store est systématique ;
WWW-Authenticate et Retry-After des erreurs sont conservés.

## Capacités d'univers (`ability`)

`GET /api/v1/universes/{slug}/entities/ability/{slug}?campaign_ref=campaign/a`
avec le jeton de service grant (scope `codex:read`) ; équivalent MCP `get_ability`.
Réf locale `ability/<slug>`, réf longue `codex:ability/<slug>`. Les effets sont
du texte descriptif : aucun moteur d'effet exécutable, characters et gm-agents
interprètent le texte. Les capacités des règles restent côté rules ; ce type ne
couvre que les éléments hors règles. Réponse réelle (jeton MJ, `lang=en`) :

```json
{"id":"ability/night-sight","type":"ability","universe_id":"universe/coast","name":{"text":"Night sight","content_lang":"en"},"body":null,"data":{"kind":"blessing","effect":{"text":"The bearer sees in the dark.","content_lang":"en"},"cost":{"text":"One prayer","content_lang":"en"},"usage":{"max_uses":2,"recharge":"long_rest"},"prerequisites":[{"text":"Initiated of the Lantern","content_lang":"en"}]},"tags":[],"sources":[],"visibility":"gm","field_visibility":{},"revision":1,"created_at":"2026-10-18T08:13:19.733559Z","updated_at":"2026-10-18T08:13:19.733595Z","lang":"en"}
```
