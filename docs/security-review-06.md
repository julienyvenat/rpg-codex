# Revue sécurité indépendante — ticket 06

Date : 2026-10-14. Commits examinés : implémentation
`c071565484f5a856067ce7b66dc91b3e249ad490`, correction
`cccef943eede8fb99951291ec9ab3a7e39356a32`.
Verdict final : **PASS**, bloqueur S06-01 corrigé et reproductions réussies.

Périmètre : recherche, segmentation champ/langue, modèles/dimensions,
fournisseur embeddings, consentement, transactions/jobs et migration 4.
Contrats : recherche et accès de `docs/spec-v1.md` et contrat identité commun.
Aucun code métier modifié par le reviewer.

## S06-01 — corrigé : changement secret observable avant passage du worker

Une entité révélée possède un nom public indexé et un body GM. Modifier
uniquement ce body retire tous ses segments via `Repository._enqueue_index`.
La projection joueur reste identique, mais sa recherche textuelle passe de
total=1 à total=0 et index_pending=false à true ; le résultat public disparaît.
La recherche semantic passe de succès à service_unavailable.

Reproduction indépendante :
`/tmp/test_security_codex06.py::test_hidden_field_mutation_does_not_change_search_before_worker`.
La variante text échoue sur SQLite et PostgreSQL réel. Le test Dev existant
compare après worker et ne couvre pas cette fenêtre.

Correction examinée : conservation des fragments champ/langue/texte strictement
inchangés avec leur modèle/dimension et promotion de leur révision dans la
transaction métier. Retrait immédiat des fragments modifiés/supprimés.
Le verrou d'univers et la comparaison avec la projection courante restent
actifs. La mutation secrète laisse désormais identiques résultat, score,
ordre, total, extrait et index_pending avant worker, en text et semantic.

## Autres contrôles

- Le jeu de fragments autorisés est construit avant FTS ou cosine ; les
  références/ids, sources et prose cachée ne servent pas au classement.
  Les extraits proviennent de fragments identiques à la projection actuelle.
- PostgreSQL matérialise les seuls ids autorisés avant distance ; SQLite
  calcule BM25 dans un corpus TEMP autorisé supprimé en finally. L'alternance
  propriétaire/joueur/campagne ne laisse aucun corpus secret réutilisé.
- Une ressource privée, un job privé en attente ou un univers étranger ne
  change ni résultats ni scores ni index_pending des joueurs, avant/après worker.
  Révocation de révélation retire immédiatement les résultats des deux modes.
- Révisions obsolètes et texte incompatible avec la projection sont exclus.
  Le worker ignore les jobs périmés ; une suppression effective retire les
  segments, tandis qu'un faux ancien job delete n'efface pas la version courante.
- Sans consentement propriétaire, aucun lore ni query ne part vers un
  fournisseur externe. Après opt-in, une recherche transmet uniquement la
  query ; la révocation bloque immédiatement recherches et worker externes.
  Les échecs restent génériques et semantic ne bascule pas silencieusement
  en text. Origine configurée TLS, aucune redirection, bornes de réponse,
  lots, dimensions et finitude vérifiées.

## Vérification indépendante

Probes `/tmp/test_security_codex06.py` : **12 PASS** sur SQLite/FTS5 et
PostgreSQL 14/pgvector réel, base dédiée `codex_security06`. Elles comprennent
les deux reproductions initialement bloquantes (text/semantic), l'alternance
des acteurs/campagnes et le nettoyage TEMP, les jobs privés/univers étrangers,
la révocation sans worker et les appels externes soumis au consentement.
Le script est transmis au root pour conservation dans les tests du dépôt.
Suite métier `tests/test_search.py` répétée après correction : **19 PASS**
sur les deux moteurs, contre 17 PASS avant correction (la fenêtre avant
worker est maintenant couverte aussi par les tests du développeur).

Les futures façades doivent continuer à utiliser `AccessService.search` ;
worker/reindex sont des opérations opérateur internes à ne pas exposer avec
un acteur utilisateur. Aucun fichier JSON volumineux, SQLite ou .venv lu.

Probes conservées après revue : `tests/test_security_search.py`.
