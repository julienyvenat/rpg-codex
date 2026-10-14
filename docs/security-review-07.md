# Revue sécurité indépendante — ticket 07

Date : 2026-10-14. Commits revus : `4d3b8c5c736767b0fd39a323d3936527774db50f`
et correction `0adf8ec94e31c2cb591923a5946c55b19bbe561a`.
Verdict sécurité : **PASS**, aucun contournement de droits ou défaut
d'atomicité identifié dans le périmètre import/export.

Revue de `domain/archive.py`, politiques AccessService, modèles et migration 5,
format documenté dans `docs/markdown.md`, exigences import/export et identité.
Aucun code métier modifié par le reviewer.

## Contrôles

- ZIP traité en mémoire sans extraction ; plafond 20 Mio pour payload et
  somme décompressée, 10 000 entrées. Chemins absolus/parents/drive/backslash,
  doublons de casse, liens symboliques et chiffrement refusés, y compris pour
  les fichiers inconnus. Ces fichiers sont annoncés sans import ni suppression.
- YAML SafeLoader, refus explicite des tags/ancres/aliases et doublons de clés.
  Extensions JSON avec profondeur limitée, nombres finis et clés textuelles.
  Les documents reconnus exigent version/champs/chemin canoniques.
- Le fichier ne crée pas l'identité ni le membership. L'identité vérifiée,
  les scopes et les politiques actuelles contrôlent les mutations ; ownership
  forgée est refusée. Extensions owner_sub/campaigns/scopes/roles restent
  privées et inertes. Liens, accords et révélations passent par les politiques
  communes, avec vérification hub des campagnes et destinataires.
- Export complet autorisé au propriétaire ou éditeur MJ can_edit actuel ;
  service avec délégation read/write dans la campagne ; joueurs, lecture seule
  et machine hors délégation refusés. Le full backup comprend les politiques
  de l'univers, conformément au format documenté.
- Dry-run exécute les validations dans une transaction annulée : ressources,
  extensions et jobs sont identiques avant/après. Apply avec révision absente
  ou périmée refuse sans changement ; un échec tardif annule les premières
  mutations. Les fichiers absents ne déclenchent aucune suppression.
- Les snapshots légaux rules falsifiés sont refusés après revalidation métier ;
  aucune source FAKE n'est réinjectée après génération par le fournisseur.
- Consentement embeddings ignoré par défaut ; restore_consent=True exige le
  propriétaire et constitue son option explicite. Co-MJ refusé sans mutation.
  Import n'exécute pas le worker ni d'appel embeddings.

## Vérification

Suite `tests/test_archive.py` : **12 PASS** sur SQLite et PostgreSQL 14 réel.
Probes indépendantes `/tmp/test_security_codex07.py` : **12 PASS**, mêmes
moteurs, base PostgreSQL dédiée `codex_security06` avec isolation par schéma.
Cas : dry-run/jobs et rollback tardif, expected_revision périmée, extensions
de droits inertes, provenance rules falsifiée, matrice export et exclusion
hub actuelle, limite du nombre d'entrées ZIP, YAML profond/tags/ancres/clés
dupliquées, consentement implicite ignoré et explicite réservé au propriétaire.
Script transmis au root pour conservation dans les tests du dépôt.

Point de validation corrigé dans `0adf8ec` : les modèles de politiques sont
validés strictement et resource_id d'une révélation doit être un id local
valide. Booléen, nombre, liste, format invalide et traversal produisent
désormais validation_error sans mutation, au lieu d'une erreur interne.

Complément indépendant après correction : **24 PASS** dans
`/tmp/test_security_codex07.py`, SQLite et PostgreSQL/pgvector. Les 12 probes
initiales restent réussies ; cinq variantes de resource_id malformed et le
contrôle complet du preview ajoutent 12 vérifications. Le dry-run annonce
les accords MJ/services modifiés, le consentement skipped par défaut ou
updated sur option explicite propriétaire, et les extensions créées ;
archive persistée et jobs restent identiques. L'apply produit les mêmes
policy_changes/extension_changes que le preview. Verdict final **PASS** sur
le commit correctif ; script actualisé transmis au root pour conservation.

Pour les tickets REST/MCP, ne jamais accepter le paramètre interne
_restoring_history depuis le client ; utiliser import_archive, garder les
bornes de payload et rendre les erreurs génériques. Aucun fichier JSON
volumineux, SQLite ou .venv lu par le reviewer.

Probes finales conservées dans `tests/test_security_archive.py`.
