# Autorisation et révélations — ticket 03

`domain/access.py:AccessService` est le point d'entrée métier commun. Les
façades REST/MCP/Studio des tickets suivants doivent utiliser cette couche,
jamais `Repository.raw_*`, `Session` ni les tables directement. Chaque méthode
publique reçoit un `VerifiedActor` issu de `IdentityVerifier.actor(token)`
après validation de signature/issuer/audience/claims. Un dict de claims, un
acteur construit à la main, un JWT expiré ou un scope absent sont refusés.
`core/auth.py:verified_actor` et `SSOClient.actor(cookie)` fournissent ces
acteurs côté serveur, sans transmettre un JWT au navigateur.

Aucune route métier ni outil métier n'est exposé par ce ticket. Les mutations
par cookie des futures façades doivent ajouter le contrôle Origin/CSRF du
socle SSO ; un acteur vérifié ne remplace pas ces contrôles de transport.

Scopes existants : `codex:read`, `codex:write`, `codex:reveal`. Le propriétaire
utilisateur gère les accords et les liens de campagne. Un MJ utilisateur
reçoit une vue complète seulement avec accord d'univers et rôle MJ dans une
campagne liée ; l'accord `can_edit` est exigé pour modifier ou révéler.
Un service reçoit des droits seulement avec sa délégation explicite limitée
à univers/campagne/opération et un rôle MJ. Aucun rôle `admin` ne donne
implicitement accès à l'univers. Une délégation machine ne crée pas de
propriété et ne permet pas de gérer les accords.

Toutes les écritures et vues MJ déléguées vérifient le membership actuel.
L'écriture du propriétaire sans campagne vérifie son compte actif global ;
révéler exige aussi son rôle MJ actuel dans la campagne. Les lectures
propriétaire/joueur peuvent utiliser les claims non expirés, conformément
au contrat commun. Les révocations d'accord et changements de visibilité
codex prennent effet immédiatement ; aucune projection n'est mise en cache.

`HubMembership` appelle `/api/v1/identity/check` avec un jeton service du hub,
obtenu d'un provider serveur injecté ; audience `rpg-hub`, scope
`hub:membership`, campagnes permises et `global_membership` doivent être
configurés au hub. TLS obligatoire, sauf loopback dev explicite, délai 5 s,
réponse bornée à 64 Kio, aucune redirection. L'écho subject/campaign, bool
active et rôle sont validés. Réponse invalide ou dépendance indisponible :
`service_unavailable`, sans message brut ni mutation. Sans adapter configuré,
les écritures échouent fermées. Un adapter de test peut être injecté en Python ;
il n'est jamais choisi depuis une requête utilisateur.

Les écritures de politique et métier partagent la même transaction et le
même verrou d'univers. Une autorisation ne peut pas être révoquée localement
entre son contrôle et la mutation ; erreur de révision/contrainte annule
également les changements de révélations. La migration 2 ajoute des tables
sans modifier les tables de la baseline 1.

Une ressource est admissible aux joueurs seulement si `visibility=players`.
Les champs doivent aussi être `players`, chacun de leurs parents compris.
Défaut : `gm`. Une révélation conserve sa campagne et sa portée explicite :

- `presence` : existence, id et type seulement ;
- `field` : un chemin validé admissible et ses descendants admissibles ;
- `all_fields` : tous les champs actuellement admissibles, ainsi que ceux
  rendus admissibles plus tard.

Une portée field/all_fields crée aussi presence. Les portées presence/global
stockent le champ absent sous forme de chaîne vide afin que l'unicité SQL
reste effective en PostgreSQL ; les réponses utilisent `field_path=null`.
Retirer presence retire toutes les portées de cette ressource/campagne ;
retirer une portée field/global conserve les autres. Les ids des révélations
et délégations supprimées restent réservés. Révéler ne change pas la visibilité.

Les projections joueur omettent révision/dates, carte des visibilités, champs
secrets et index/jobs. Les attributions rattachées aux champs cachés sont
retirées ; celles du contenu visible restent exactes. Une provenance sans
field_path désigne le contenu commun de l'entité et est affichée seulement
avec un texte/donnée visible. Pour une provenance propre à un secret, renseigner
son field_path. Une relation exige sa propre révélation et deux extrémités
visibles ; une scène/lieu ne révèle jamais un voisin automatiquement.
Les filtres tags ne portent que sur les tags autorisés ; totals/pagination
sont calculés après projection. Une existence privée inaccessible donne 404.

Les tests couvrent deux univers/campagnes, partial/global/presence, parents
secrets et provenance, relations/cibles cachées, révisions/rollback,
propriétaire/MJ/joueur/admin/service, scopes/expiration, révocation locale et
membership actuel, indisponibilité du hub, upgrade 1→2 et transport membership.
Ils s'exécutent sur SQLite et, avec CODEX_TEST_POSTGRES_URL, PostgreSQL réel.
