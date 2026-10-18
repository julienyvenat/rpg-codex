# Markdown / Obsidian — ticket 07

AccessService.export_archive produit un ZIP de dossier Markdown UTF-8 ; import_archive
lit ce format sans extraction sur disque. Full export réservé au propriétaire ou
éditeur MJ autorisé ; service seulement avec délégation d'édition. Les joueurs,
MJ lecture seule et rôles admin sans accord sont refusés. Import exige codex:write,
droits actuels et le même universe_id ; un nouvel univers appartient au sujet
utilisateur vérifié, jamais à un propriétaire choisi arbitrairement dans le fichier.

Format version 1 : universe.md, entities/<type>/<slug>.md, relations/<slug>.md,
campaigns/<slug>.md, grants/gm/<user_slug>.md, grants/services/<id_slug>.md,
revelations/<id_slug>.md et policies/embedding-consent.md. Frontmatter contient
resource (tous champs persistés), extensions JSON privé, wikilinks de navigation,
et informations du bloc de prose. Les corps EN/FR et traductions null restent
persistés ; la langue principale du bloc Markdown est EN si présente, sinon FR.

Le bloc entre codex:body:start et codex:body:end est éditable : un changement
remplace uniquement cette langue, avec espaces/newlines conservés exactement.
Une modification YAML seule de la prose est aussi acceptée. Si YAML et bloc ont
changé en désaccord, import refuse le conflit. Les autres champs structurés
s'éditent en YAML. Wikilinks servent à naviguer ; les références structurées
restent autoritatives et ne tirent aucun droit du label ou du chemin d'un lien.

Les extensions sont conservées en table additive version 5, par ressource/dossier,
pour chaque type exporté. Elles sont privées et ne servent jamais à interpréter
owner_sub, visibilité, scopes ou membership. Un objet extensions vide explicitement
importe la suppression de ses anciennes extensions, sans supprimer la ressource.

Dry-run est le défaut : mêmes validations, opérations simulées dans une transaction
annulée, liste created/updated/unchanged, required_revisions et unknown_files.
Apply exige expected_revisions pour chaque ressource existante modifiée ; une
révision périmée ou absente provoque conflict sans mutation. L'import est atomique,
absence d'un fichier ne supprime rien. Les swaps de positions sont validés avec
staging transactionnel, sans modifier les enfants absents du fichier.

Création fraîche : révisions/dates UTC d'origine, ids, provenance et métadonnées
sont restaurés après validation métier. Dans un univers existant, ids/propriétaire
ne changent pas, révisions restent monotones et dates de création locales sont
conservées ; une archive ancienne ne rabaisse pas les révisions. Les jobs d'index
sont générés via les mêmes mutations et pour la révision finale de chaque nouvelle
entité. Ni index/vecteurs/jobs, ni JWT, sessions, clés ou secrets d'authentification
n'appartiennent au format.

Chaque nouvelle/modifiée référence rules est validée par l'adapter métier ; les
attributions gérées doivent correspondre aux données légales du fournisseur, pas
à une valeur falsifiée dans le fichier. Règles indisponibles : annulation. Les
campagnes et destinataires d'accords sont contrôlés actuellement au hub ; liens,
accords et révélations passent par les politiques communes. Les révélations
historiques devenues inactives sont restaurables sans lever les plafonds gm des
entités/champs. L'archive ne crée aucun membership hub ni rôle utilisateur.

Consentement externe embeddings est exporté, mais ignoré par défaut à l'import
(consent_restore_skipped dans le rapport). restore_consent=True constitue le choix
explicite du propriétaire pour un backup complet ; co-MJ/service ne peuvent pas
activer cette politique. Le choix du fichier seul ne transmet jamais de lore à
un fournisseur. Aucune indexation automatique ni appel embeddings durant l'import.

ZIP : 20 Mio décompressés, 10 000 entrées, taille de payload bornée ; chemins
absolus, '..', backslashes/drive, doublons y compris de casse, symlinks et fichiers
chiffrés refusés. YAML safe : tags/objets Python, ancres/aliases et clés dupliquées
refusés. Champs/types/versions inconnus dans un document connu sont invalides.
Les fichiers étrangers sont annoncés en unknown_files, sans import ni suppression.
Le rapport comprend policy_changes (campagnes, accords, révélations, consentement)
et extension_changes, chaque entrée identifiée par path/kind avec change égal à
created, updated, unchanged, removed (extension) ou skipped (consentement ignoré).
Les changements de can_edit et d'opérations déléguées sont annoncés avant application.

Exemple synthétique : examples/lantern-coast, 12 entités (lieux, PNJ, faction,
objet, capacité, scénario, acte, deux scènes et indice), trois relations, prose EN/FR,
secret MJ et boucle d'issues. Aucune source AIGM ni contenu externe repris.
Owner user/julien et campagne campaign/lantern-coast doivent être autorisés par
l'identité/hub du lecteur pour import ; les fichiers ne fournissent pas ces droits.
Le script scripts/build-example.py reconstruit le dossier via une identité dev
signée et l'API métier en environnement temporaire, sans clé persistée/versionnée.

Validation : roundtrip complet fresh restore avec dates/révisions/langues/provenance,
dry-run sans écritures, apply/conflits atomiques, éditabilité exacte du Markdown,
ACL/membership et consentement, policies historiques, rules hors ligne, ZIP/YAML
adversarial. Source PostgreSQL et SQLite, cibles fraîches SQLite ; aucune lecture
par l'agent des fichiers SQLite ou des gros JSON.
