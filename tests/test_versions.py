"""Versions d'univers par campagne (mémoire de campagne, lot 4 : MC-12 à MC-15, §13 et §14.4 du CDC)."""
import pytest
from sqlmodel import Session, select

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.models import EmbeddingConsent, Revelation, Universe, UniverseVersion
from rpg_codex.domain.onboarding import OnboardingService
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, RelationCreate, UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_rest import http  # noqa: F401

A, B, C, D = "campaign/a", "campaign/b", "campaign/c", "campaign/d"
CAMPAIGNS = {A: "gm", B: "gm", C: "gm", D: "gm"}
U = "universe/realm"


@pytest.fixture
def realm(engine, actors):
    migrate(engine)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors(campaigns=CAMPAIGNS)
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                 name={"en": "Realm", "fr": "Royaume"}))
    access.create_entity(owner, EntityCreate(id="location/castle", universe_id=U, type="location",
                                             name={"en": "Castle", "fr": "Château"}, visibility="players",
                                             field_visibility={"name": "players", "body": "players"},
                                             body={"en": "The royal castle.", "fr": "Le château royal."}))
    access.create_entity(owner, EntityCreate(id="npc/king", universe_id=U, type="npc", name={"en": "King Aldric", "fr": "Roi Aldric"},
                                             body={"en": "The king rules.", "fr": "Le roi règne."}, tags=["alive"],
                                             visibility="players", field_visibility={"name": "players", "body": "players", "tags": "players"}))
    access.create_entity(owner, EntityCreate(id="faction/court", universe_id=U, type="faction", name={"en": "Court", "fr": "Cour"}))
    return access, owner


def king(access, actor, campaign_ref=None):
    return access.get_entity(actor, U, "npc/king", campaign_ref=campaign_ref, bilingual=True)


def kill_king(access, actor, campaign_ref):
    current = king(access, actor, campaign_ref)
    return access.update_entity(actor, U, "npc/king", EntityPatch(
        expected_revision=current["revision"], tags=["dead"],
        body={"en": "The king was slain by the party.", "fr": "Le roi a été tué par le groupe."}), campaign_ref=campaign_ref)


def test_king_killed_only_in_its_campaign_version_and_new_campaigns_choose_their_start(realm):
    access, owner = realm
    access.link_campaign(owner, U, A, version_from="base")
    killed = kill_king(access, owner, A)
    assert killed["universe_id"] == U  # l'identifiant interne de la version ne sort jamais
    assert king(access, owner, A)["tags"] == ["dead"]
    assert king(access, owner)["tags"] == ["alive"]  # base intacte (MC-14)

    access.link_campaign(owner, U, B, version_from="base")      # repartir de la base : rien de la campagne A
    access.link_campaign(owner, U, C, version_from=A)           # repartir de la version de A : tout de A
    assert king(access, owner, B)["tags"] == ["alive"]
    assert king(access, owner, C)["tags"] == ["dead"]
    access.create_entity(owner, EntityCreate(id="npc/regent", universe_id=U, type="npc", name={"en": "Regent"}), campaign_ref=C)
    assert {item["id"] for item in access.list_entities(owner, U, campaign_ref=C)["items"]} >= {"npc/regent", "npc/king"}
    with failure("not_found"):
        access.get_entity(owner, U, "npc/regent", campaign_ref=A)
    with failure("not_found"):
        access.get_entity(owner, U, "npc/regent")

    # Ce que chaque campagne a changé, vu du créateur ; C hérite des écarts de A.
    assert [(c["resource_id"], c["change"]) for c in access.version_changes(owner, U, campaign_ref=A)["items"]] == [("npc/king", "modified")]
    assert [(c["resource_id"], c["change"]) for c in access.version_changes(owner, U, campaign_ref=C)["items"]] == [
        ("npc/king", "modified"), ("npc/regent", "added")]
    assert access.version_changes(owner, U, campaign_ref=B)["items"] == []
    versions = {v["campaign_ref"]: v for v in access.list_versions(owner, U)["items"]}
    assert versions[C]["source"] == A and versions[B]["source"] == "base" and versions[A]["local_changes"] == 1


def test_promotion_to_base_is_explicit_and_only_proposed_to_other_versions(realm):
    access, owner = realm
    for campaign_ref in (A, B, D):
        access.link_campaign(owner, U, campaign_ref, version_from="base")
    kill_king(access, owner, A)
    assert access.base_updates(owner, U, campaign_ref=B)["items"] == []

    result = access.promote(owner, U, campaign_ref=A, resource_ids=["npc/king"])
    assert result["promoted"] == ["npc/king"]
    assert king(access, owner)["tags"] == ["dead"]                       # remonté dans la base
    assert access.version_changes(owner, U, campaign_ref=A)["items"] == []
    assert access.base_updates(owner, U, campaign_ref=A)["items"] == []  # rien à reproposer à la campagne d'origine

    # Proposé aux autres versions, jamais imposé (MC-15).
    assert king(access, owner, B)["tags"] == ["alive"]
    proposals = access.base_updates(owner, U, campaign_ref=B)["items"]
    assert [(p["resource_id"], p["change"], p["conflict"]) for p in proposals] == [("npc/king", "modified", False)]
    assert proposals[0]["name"] == {"text": "King Aldric", "content_lang": "en"}
    access.decide_base_updates(owner, U, campaign_ref=B, resource_ids=["npc/king"], decision="decline")
    assert king(access, owner, B)["tags"] == ["alive"]
    assert access.base_updates(owner, U, campaign_ref=B)["items"] == []     # refus retenu
    # La campagne qui a refusé diverge désormais de la base : son roi vivant peut à son tour être remonté.
    assert [(c["resource_id"], c["conflict"]) for c in access.version_changes(owner, U, campaign_ref=B)["items"]] == [("npc/king", False)]

    access.decide_base_updates(owner, U, campaign_ref=D, resource_ids=["npc/king"], decision="accept")
    assert king(access, owner, D)["tags"] == ["dead"]
    assert access.base_updates(owner, U, campaign_ref=D)["items"] == [] and access.version_changes(owner, U, campaign_ref=D)["items"] == []
    with failure("not_found"):  # déjà traité
        access.decide_base_updates(owner, U, campaign_ref=D, resource_ids=["npc/king"], decision="accept")


def test_promotion_of_additions_deletions_and_relations_keeps_references_valid(realm):
    access, owner = realm
    access.link_campaign(owner, U, A, version_from="base")
    access.link_campaign(owner, U, B, version_from="base")
    access.create_entity(owner, EntityCreate(id="npc/assassin", universe_id=U, type="npc", name={"en": "Assassin"}), campaign_ref=A)
    access.create_relation(owner, RelationCreate(id="relation/assassin-court", universe_id=U, source_id="npc/assassin",
                                                 target_id="faction/court", kind="member_of"), campaign_ref=A)
    castle = access.get_entity(owner, U, "location/castle", campaign_ref=A)
    access.delete_entity(owner, U, "location/castle", castle["revision"], campaign_ref=A)    # château brûlé
    changes = {c["resource_id"]: c["change"] for c in access.version_changes(owner, U, campaign_ref=A)["items"]}
    assert changes == {"npc/assassin": "added", "relation/assassin-court": "added", "location/castle": "deleted"}

    with failure("validation_error"):  # la relation sans son PNJ improvisé : rien n'est écrit
        access.promote(owner, U, campaign_ref=A, resource_ids=["relation/assassin-court"])
    with failure("not_found"):
        access.get_relation(owner, U, "relation/assassin-court")
    access.promote(owner, U, campaign_ref=A, resource_ids=["relation/assassin-court", "npc/assassin", "location/castle"])
    assert access.get_relation(owner, U, "relation/assassin-court")["source_id"] == "npc/assassin"
    with failure("not_found"):
        access.get_entity(owner, U, "location/castle")

    updates = {p["resource_id"]: p["change"] for p in access.base_updates(owner, U, campaign_ref=B)["items"]}
    assert updates == {"npc/assassin": "added", "relation/assassin-court": "added", "location/castle": "deleted"}
    access.decide_base_updates(owner, U, campaign_ref=B, resource_ids=sorted(updates), decision="accept")
    assert access.get_relation(owner, U, "relation/assassin-court", campaign_ref=B)["target_id"] == "faction/court"
    with failure("not_found"):
        access.get_entity(owner, U, "location/castle", campaign_ref=B)


def test_rights_players_and_privacy_of_versions(realm, actors, engine):
    access, owner = realm
    gm = actors("user/gm", campaigns={A: "gm"})
    access.grant_gm(owner, U, gm.sub, can_edit=False)
    access.link_campaign(owner, U, A, version_from="base")
    access.reveal(owner, U, "npc/king", A, scope="all_fields")

    # Le MJ délégué en lecture seule improvise dans la version de sa campagne, jamais dans la base.
    kill_king(access, gm, A)
    with failure("not_found"):  # sa campagne lui sert la version : la base ne lui est pas adressable
        access.update_entity(gm, U, "npc/king", EntityPatch(expected_revision=1, tags=["x"]))
    assert king(access, owner)["tags"] == ["alive"]
    assert access.studio_context(gm, U, campaign_ref=A)["can_edit"] is True
    assert access.studio_context(gm, U, campaign_ref=A)["campaign_version"] is True
    # Il voit les écarts et décide des mises à jour proposées, mais seul le créateur remonte dans la base.
    assert access.version_changes(gm, U, campaign_ref=A)["total"] == 1
    with failure("not_found"):
        access.promote(gm, U, campaign_ref=A, resource_ids=["npc/king"])
    with failure("not_found"):
        access.list_versions(gm, U)

    player = actors("user/player", campaigns={A: "player"})
    seen = access.get_entity(player, U, "npc/king", campaign_ref=A)
    assert seen["tags"] == ["dead"] and "universe_id" not in seen
    assert access.get_universe(player, U, campaign_ref=A)["id"] == U
    for call in (lambda: access.version_changes(player, U, campaign_ref=A),
                 lambda: access.base_updates(player, U, campaign_ref=A),
                 lambda: access.decide_base_updates(player, U, campaign_ref=A, resource_ids=["npc/king"], decision="accept")):
        with pytest.raises(Exception) as error:
            call()
        assert error.value.code in ("not_found", "forbidden")

    # La version est interne : ni listée, ni adressable directement, ni administrable.
    with Session(engine) as session:
        internal = session.exec(select(UniverseVersion)).one().universe_id
        assert session.get(Universe, internal) is not None
    assert [u["id"] for u in access.list_universes(owner)["items"]] == [U]
    with failure("not_found"):
        access.get_universe(owner, internal)
    with failure("not_found"):
        access.get_entity(owner, internal, "npc/king")
    with failure("not_found"):
        access.get_entity(owner, internal, "npc/king", campaign_ref=B)
    with failure("not_found"):
        access.grant_gm(owner, internal, "user/x")
    assert internal not in str(access.list_entities(owner, U, campaign_ref=A))
    assert internal not in str(access.list_revelations(owner, U, campaign_ref=A))


def test_versions_copy_revelations_of_the_same_players_and_stay_idempotent(realm, actors):
    access, owner = realm
    access.link_campaign(owner, U, A)                     # rattachement d'avant les versions : lit la base en direct
    access.reveal(owner, U, "location/castle", A, scope="all_fields")
    access.update_entity(owner, U, "location/castle", EntityPatch(expected_revision=1, tags=["live"]))
    assert access.get_entity(owner, U, "location/castle", campaign_ref=A)["tags"] == ["live"]
    player = actors("user/player", campaigns={A: "player", C: "player"})
    assert access.get_entity(player, U, "location/castle", campaign_ref=A)["name"]["text"] == "Castle"

    access.link_campaign(owner, U, A, version_from="base")    # la campagne reçoit sa version, révélations comprises
    access.update_entity(owner, U, "location/castle", EntityPatch(expected_revision=2, tags=["base-only"]))
    assert access.get_entity(owner, U, "location/castle", campaign_ref=A)["tags"] == ["live"]
    assert access.get_entity(player, U, "location/castle", campaign_ref=A)["name"]["text"] == "Castle"
    access.link_campaign(owner, U, A, version_from="base")    # idempotent
    access.link_campaign(owner, U, B, version_from="base")
    access.link_campaign(owner, U, A, version_from=B)  # version existante gardée : le hub peut la renvoyer à chaque préparation
    assert access.get_version(owner, U, campaign_ref=A)["source"] == "base"
    assert access.get_entity(owner, U, "location/castle", campaign_ref=A)["tags"] == ["live"]

    access.link_campaign(owner, U, C, version_from=A)          # mêmes joueurs : ce qu'ils savaient reste révélé
    assert access.get_entity(player, U, "location/castle", campaign_ref=C)["name"]["text"] == "Castle"
    with failure("forbidden"):  # campagne dont l'appelant n'est pas MJ
        access.link_campaign(owner, U, D, version_from="campaign/unknown")
    outsider = actors(campaigns={D: "gm"})
    with failure("forbidden"):
        access.link_campaign(outsider, U, D, version_from=A)   # pas MJ de la campagne d'origine
    for bad in ("castle", "campaign/A", D):
        with failure("validation_error"):
            access.link_campaign(owner, U, D, version_from=bad)


def test_search_follows_the_campaign_version_and_copies_the_index(realm):
    from rpg_codex.domain.search import IndexWorker
    access, owner = realm
    worker = IndexWorker(access.repository)
    worker.run(limit=1000)
    access.link_campaign(owner, U, A, version_from="base")
    copied = access.search(owner, U, "royal", campaign_ref=A)     # index copié : rien à recalculer
    assert copied["index_pending"] is False and [item["id"] for item in copied["items"]] == ["location/castle"]
    kill_king(access, owner, A)
    worker.run(limit=1000)
    assert [item["id"] for item in access.search(owner, U, "slain", campaign_ref=A)["items"]] == ["npc/king"]
    assert access.search(owner, U, "slain")["items"] == []
    assert [item["id"] for item in access.search(owner, U, "rules")["items"]] == ["npc/king"]


def test_rest_routes_of_campaign_versions(http):  # noqa: F811
    """Le hub rattache avec `version_from` ; le créateur voit les écarts, remonte, et la campagne décide des mises à jour."""
    client, token, access, membership, owner = http
    king_body = {"id": "npc/king", "universe_id": "universe/coast", "type": "npc", "name": {"en": "King"}, "tags": ["alive"]}
    assert client.post("/api/v1/universes/coast/entities", json=king_body).status_code == 201
    linked = client.post("/api/v1/universes/coast/campaigns", json={"campaign_ref": "campaign/a", "version_from": "base"})
    assert linked.status_code == 201 and linked.json()["universe_id"] == "universe/coast"  # jamais l’identifiant interne
    assert client.post("/api/v1/universes/coast/campaigns", json={"campaign_ref": "campaign/b",
                                                                  "version_from": "universe/x"}).status_code == 422
    assert client.patch("/api/v1/universes/coast/entities/npc/king?campaign_ref=campaign/a",
                        json={"expected_revision": 1, "tags": ["dead"]}).status_code == 200
    assert client.get("/api/v1/universes/coast/entities/npc/king").json()["tags"] == ["alive"]
    assert client.post("/api/v1/universes/coast/campaigns", json={"campaign_ref": "campaign/b",
                                                                  "version_from": "campaign/a"}).status_code == 201
    assert client.get("/api/v1/universes/coast/entities/npc/king?campaign_ref=campaign/b").json()["tags"] == ["dead"]

    versions = client.get("/api/v1/universes/coast/versions").json()["items"]
    assert [(v["campaign_ref"], v["source"], v["local_changes"]) for v in versions] == [
        ("campaign/a", "base", 1), ("campaign/b", "campaign/a", 1)]
    assert client.get("/api/v1/universes/coast/version?campaign_ref=campaign/a").json()["universe_id"] == "universe/coast"
    changes = client.get("/api/v1/universes/coast/version/changes?campaign_ref=campaign/a").json()["items"]
    assert [(c["resource_id"], c["change"], c["name"]["text"]) for c in changes] == [("npc/king", "modified", "King")]
    promoted = client.post("/api/v1/universes/coast/version/promote?campaign_ref=campaign/a", json={"resource_ids": ["npc/king"]})
    assert promoted.status_code == 200 and promoted.json()["promoted"] == ["npc/king"]
    assert client.get("/api/v1/universes/coast/entities/npc/king").json()["tags"] == ["dead"]
    # B avait déjà le roi mort : la remontée ne lui propose qu'un alignement de référence, refusable.
    updates = client.get("/api/v1/universes/coast/version/base-updates?campaign_ref=campaign/b").json()
    assert [u["resource_id"] for u in updates["items"]] == ["npc/king"]
    assert client.post("/api/v1/universes/coast/version/base-updates?campaign_ref=campaign/b",
                       json={"resource_ids": ["npc/king"], "decision": "maybe"}).status_code == 422
    decided = client.post("/api/v1/universes/coast/version/base-updates?campaign_ref=campaign/b",
                          json={"resource_ids": ["npc/king"], "decision": "decline"})
    assert decided.status_code == 200 and decided.json()["decision"] == "decline"
    assert client.get("/api/v1/universes/coast/version/base-updates?campaign_ref=campaign/b").json()["items"] == []

    # Un joueur ne voit ni les versions ni leurs écarts ; une campagne sans version n'en a pas.
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    for path in ("versions", "version?campaign_ref=campaign/a", "version/changes?campaign_ref=campaign/a"):
        assert client.get("/api/v1/universes/coast/" + path).status_code == 404
    client.headers["Authorization"] = "Bearer " + token()
    assert client.get("/api/v1/universes/island/version?campaign_ref=campaign/b").status_code == 404


def test_unlinking_drops_the_campaign_version_and_relinking_starts_fresh(realm, actors, engine):
    access, owner = realm
    player = actors("user/player", campaigns={A: "player"})
    access.link_campaign(owner, U, A, version_from="base")
    access.reveal(owner, U, "location/castle", A, scope="all_fields")
    kill_king(access, owner, A)
    assert access.get_entity(player, U, "location/castle", campaign_ref=A)
    access.unlink_campaign(owner, U, A)
    with Session(engine) as session:
        assert session.exec(select(UniverseVersion)).all() == []
        assert session.exec(select(Revelation).where(Revelation.campaign_ref == A)).all() == []
        assert [row.id for row in session.exec(select(Universe))] == [U]
    assert access.list_versions(owner, U)["items"] == []
    access.link_campaign(owner, U, A)
    with failure("not_found"):  # révélations retirées avec le rattachement
        access.get_entity(player, U, "location/castle", campaign_ref=A)
    access.link_campaign(owner, U, A, version_from="base")
    assert king(access, owner, A)["tags"] == ["alive"]   # nouvelle copie de la base


def test_version_follows_the_external_embedding_consent_of_its_base(realm, engine):
    from rpg_codex.domain.search import external_allowed
    access, owner = realm
    access.set_embedding_consent(owner, U, True)
    access.link_campaign(owner, U, A, version_from="base")
    with Session(engine) as session:
        internal = session.exec(select(UniverseVersion)).one().universe_id
        assert session.get(EmbeddingConsent, internal) is None and external_allowed(session, internal)
    access.set_embedding_consent(owner, U, False)
    with Session(engine) as session:
        assert not external_allowed(session, internal)


def test_onboarding_and_archives_with_a_campaign_act_on_its_version_only(realm, actors):
    access, owner = realm
    gm, read_only = actors("user/gm", campaigns={A: "gm"}), actors("user/ro", campaigns={A: "gm"})
    access.grant_gm(owner, U, gm.sub, can_edit=True)
    access.grant_gm(owner, U, read_only.sub, can_edit=False)
    access.link_campaign(owner, U, A, version_from="base")
    onboarding = OnboardingService(access)
    ready = onboarding.set_start_location(gm, U, "location/castle", campaign_ref=A)
    assert ready["universe_id"] == U
    assert access.get_entity(owner, U, "location/castle", campaign_ref=A, bilingual=True)["tags"] == ["lieu-de-depart"]
    assert access.get_entity(owner, U, "location/castle", bilingual=True)["tags"] == []
    regent = access.create_entity(gm, EntityCreate(id="npc/regent", universe_id=U, type="npc", name={"en": "Regent"}), campaign_ref=A)
    assert onboarding.readiness(gm, U, campaign_ref=A)["counts"]["npc"] == 2
    removed = onboarding.remove(gm, U, [{"id": "npc/regent", "expected_revision": regent["revision"]},
                                        {"id": "faction/court", "expected_revision": 1}], campaign_ref=A)
    assert sorted(removed["removed"]) == ["faction/court", "npc/regent"]
    assert access.get_entity(owner, U, "faction/court")["id"] == "faction/court"  # base intacte
    onboarding.all_gm_only(read_only, U, campaign_ref=A)   # dans sa version, le MJ en lecture seule improvise
    assert access.get_entity(owner, U, "npc/king")["visibility"] == "players"
    with failure("forbidden"):
        access.export_archive(owner, U, campaign_ref=A)    # les archives portent sur la base
    assert access.export_archive(owner, U)


def test_new_campaign_continuing_a_campaign_without_version_copies_the_base(realm):
    access, owner = realm
    access.link_campaign(owner, U, A)                    # A lit la base en direct
    access.link_campaign(owner, U, B, version_from=A)
    access.link_campaign(owner, U, C, version_from=D)    # D jamais rattachée (partie jamais préparée) : la base aussi
    for campaign_ref, source in ((B, A), (C, D)):
        assert access.get_version(owner, U, campaign_ref=campaign_ref)["source"] == source
        assert access.version_changes(owner, U, campaign_ref=campaign_ref)["items"] == []
    kill_king(access, owner, B)
    assert king(access, owner, A)["tags"] == ["alive"] and king(access, owner, C)["tags"] == ["alive"]


def test_review_round_two_reveals_archive_probe_and_requeued_version_index(realm, actors, engine):
    from rpg_codex.domain.models import IndexJob
    access, owner = realm
    player = actors("user/player", campaigns={B: "player"})
    access.link_campaign(owner, U, A, version_from="base")
    access.link_campaign(owner, U, B)                         # B lit la base et reçoit une révélation
    access.reveal(owner, U, "location/castle", B, scope="all_fields")
    access.link_campaign(owner, U, B, version_from=A)         # préparation par le hub : suite de A
    assert access.get_entity(player, U, "location/castle", campaign_ref=B)["name"]["text"] == "Castle"
    stranger = actors("user/stranger", campaigns={D: "gm"})
    with failure("not_found"):                                # ni l'univers ni la version ne se devinent
        access.export_archive(stranger, U, campaign_ref=A)
    with Session(engine) as session:
        internal = session.exec(select(UniverseVersion).where(UniverseVersion.campaign_ref == A)).one().universe_id
        job = session.exec(select(IndexJob).where(IndexJob.universe_id == internal)).first()
        job.state = "error"
        session.add(job); session.commit()
    access.set_embedding_consent(owner, U, True)
    with Session(engine) as session:
        assert session.exec(select(IndexJob).where(IndexJob.universe_id == internal, IndexJob.state == "error")).all() == []
