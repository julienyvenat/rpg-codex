import json
import os
import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from rpg_codex.config import Settings
from rpg_codex.core.actor import VerifiedActor
from rpg_codex.core.auth import IdentityVerifier
from rpg_codex.core.membership import HubMembership
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import current_version, make_engine, migrate
from rpg_codex.domain.models import Revelation
from rpg_codex.domain.repository import DomainError, Repository
from tests.rules_fixture import RulesFixture
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, RelationCreate, UniverseCreate


class Membership:
    def __init__(self):
        self.denied = set()
        self.unavailable = False
        self.calls = []

    co_creators = frozenset()  # (subject, universe_id) : co-créateurs courants selon le hub
    contributors = frozenset()  # (subject, universe_id) : contributeurs courants (partage d'univers, lot 2)

    def co_creator(self, subject, universe_id):
        self.calls.append((subject, universe_id))
        if self.unavailable:
            raise RuntimeError("private upstream message")
        role = "co_creator" if (subject, universe_id) in self.co_creators else \
            "contributor" if (subject, universe_id) in self.contributors else None
        return {"subject": subject, "universe_id": universe_id, "active": role is not None, "role": role}

    def check(self, subject, campaign_ref=None):
        self.calls.append((subject, campaign_ref))
        if self.unavailable:
            raise RuntimeError("private upstream message")
        return {"subject": subject, "campaign_ref": campaign_ref or "", "active": (subject, campaign_ref) not in self.denied,
                "role": "gm" if campaign_ref else None}


@pytest.fixture
def actors(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid="access-key", alg="RS256", use="sig")
    path = tmp_path / "access-jwks.json"
    path.write_text(json.dumps({"keys": [public]}))
    verifier = IdentityVerifier(Settings(development=True, jwks_file=path, issuer="urn:rpg:dev:local"))

    def actor(sub="user/owner", campaigns=None, scopes=None, roles=None, **extra):
        service = sub.startswith("service/")
        now = int(time.time())
        claims = dict(iss="urn:rpg:dev:local", aud="rpg-codex", sub=sub, iat=now, nbf=now,
                      exp=now+120, jti=str(uuid4()), token_use="service" if service else "user",
                      scope=scopes if scopes is not None else ["codex:read", "codex:write", "codex:reveal"],
                      campaigns=campaigns if campaigns is not None else {"campaign/a": "gm", "campaign/b": "gm"},
                      roles=roles if roles is not None else ["service"] if service else ["user"], **extra)
        token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "access-key", "typ": "at+jwt"})
        return verifier.actor(token)
    return actor


@pytest.fixture(params=["sqlite"] + (["postgres"] if os.environ.get("CODEX_TEST_POSTGRES_URL") else []))
def engine(request, tmp_path):
    if request.param == "sqlite":
        engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'access.db'}"))
        yield engine
        engine.dispose()
    else:
        url = make_url(os.environ["CODEX_TEST_POSTGRES_URL"])
        admin = make_engine(Settings(database_url=url.render_as_string(hide_password=False)))
        schema = "codex_test_" + uuid4().hex
        with admin.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public"))
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = url.update_query_dict({"options": f"-csearch_path={schema},public"})
        engine = make_engine(Settings(database_url=url.render_as_string(hide_password=False)))
        try:
            yield engine
        finally:
            engine.dispose()
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


@pytest.fixture
def setup(engine, actors):
    migrate(engine)
    membership = Membership()
    access = AccessService(Repository(engine), membership, RulesFixture())
    owner = actors()
    for slug in ("coast", "island"):
        access.create_universe(owner, UniverseCreate(id="universe/"+slug, owner_sub=owner.sub,
                                                    edition_id="dnd5e-srd-5.2.1", name={"en": slug},
                                                    description={"en": "UNIVERSE_SECRET"}))
    access.link_campaign(owner, "universe/coast", "campaign/a")
    access.link_campaign(owner, "universe/coast", "campaign/b")
    access.link_campaign(owner, "universe/island", "campaign/b")
    return access, membership, owner


def player(actors, campaign="a"):
    return actors("user/player", campaigns={"campaign/"+campaign: "player"})


def visible(slug="port", universe="coast", type="location", **overrides):
    fields = dict(id=f"{type}/{slug}", universe_id="universe/"+universe, type=type,
                  name={"en": "Public name", "fr": None}, body={"en": "FIELD_SECRET"}, visibility="players",
                  field_visibility={"name": "players", "tags": "players"}, tags=["public"])
    fields.update(overrides)
    return EntityCreate(**fields)


def failure(code):
    return pytest.raises(DomainError, match="^"+code+"$")


def test_upgrade_preserves_version_one_data_and_freezes_baseline_tables(engine, actors, tmp_path):
    from tests.legacy_seed import scratch, transplant
    assert migrate(engine, target_version=1) == 1
    names = inspect(engine).get_table_names()
    assert "codex_entity" in names and "codex_revelation" not in names
    seeded, scratch_engine = scratch(tmp_path, Membership())
    seeded.repository.create_universe(UniverseCreate(id="universe/legacy", owner_sub="user/owner", edition_id="dnd5e-srd-5.2.1", name={"fr": "Ancien"}))
    seeded.repository.create_entity(visible(universe="legacy"))
    transplant(scratch_engine, engine)
    scratch_engine.dispose()
    repo = Repository(engine)
    with failure("schema_not_initialized"):
        AccessService(repo)
    with failure("schema_not_initialized"):  # new code refuses to write a pre-7 schema
        repo.create_entity(visible("other", universe="legacy"))
    assert migrate(engine) == 29 and migrate(engine) == 29
    assert current_version(engine) == 29
    membership = Membership()
    access = AccessService(Repository(engine), membership, RulesFixture())
    assert access.get_entity(actors(), "universe/legacy", "location/port", lang="fr")["body"]["text"] == "FIELD_SECRET"
    assert "codex_revelation" in inspect(engine).get_table_names()


def test_default_secrets_partial_global_reveals_and_languages(setup, actors):
    access, _, owner = setup
    p = player(actors)
    access.create_entity(owner, visible())
    with failure("not_found"):
        access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a")
    access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="presence")
    assert access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a") == {"id": "location/port", "type": "location", "lang": "en"}
    access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="field", field_path="name")
    partial = access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a", lang="fr")
    assert partial["name"] == {"text": "Public name", "content_lang": "en"}
    assert "tags" not in partial and "FIELD_SECRET" not in str(partial)
    global_reveal = access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")
    assert access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")["id"] == global_reveal["id"]
    full = access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a")
    assert full["tags"] == ["public"] and "body" not in full
    assert not {"revision", "updated_at", "created_at", "visibility", "field_visibility", "sources"}.intersection(full)
    with failure("forbidden"):
        access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a", bilingual=True)
    assert access.get_entity(owner, "universe/coast", "location/port", bilingual=True)["name"] == {"en": "Public name", "fr": None}
    access.create_entity(owner, EntityCreate(id="npc/hidden", universe_id="universe/coast", type="npc", name={"en": "ENTITY_SECRET"}))
    with failure("validation_error"):
        access.reveal(owner, "universe/coast", "npc/hidden", "campaign/a", scope="all_fields")
    with failure("not_found"):
        access.get_entity(p, "universe/coast", "npc/hidden", campaign_ref="campaign/a")


def test_campaign_universe_isolation_counts_filters_and_reveal_revocation(setup, actors):
    access, _, owner = setup
    p = player(actors)
    for slug in ("one", "two", "hidden"):
        access.create_entity(owner, visible(slug))
    for slug in ("one", "two"):
        access.reveal(owner, "universe/coast", "location/"+slug, "campaign/a", scope="all_fields")
    page = access.list_entities(p, "universe/coast", campaign_ref="campaign/a", limit=1, offset=1)
    assert page["total"] == 2 and page["items"][0]["id"] == "location/two"
    assert access.list_entities(p, "universe/coast", campaign_ref="campaign/a", offset=9)["items"] == []
    assert access.list_entities(p, "universe/coast", campaign_ref="campaign/a", tags=["public"])["total"] == 2
    assert access.list_entities(p, "universe/coast", campaign_ref="campaign/a", tags=["secret"])["total"] == 0
    assert access.list_entities(player(actors, "b"), "universe/coast", campaign_ref="campaign/b")["total"] == 0
    with failure("not_found"):
        access.list_entities(p, "universe/island", campaign_ref="campaign/a")
    with failure("not_found"):
        access.list_entities(p, "universe/coast", campaign_ref="campaign/b")
    with failure("not_found"):
        access.list_entities(p, "universe/coast")
    reveals = access.list_revelations(owner, "universe/coast", campaign_ref="campaign/a")["items"]
    presence = next(value for value in reveals if value["resource_id"] == "location/one" and value["scope"] == "presence")
    access.revoke_revelation(owner, "universe/coast", presence["id"], campaign_ref="campaign/a")
    assert access.list_entities(p, "universe/coast", campaign_ref="campaign/a")["total"] == 1
    for limit, offset in ((0, 0), (201, 0), (1, -1), (True, 0)):
        with failure("validation_error"):
            access.list_entities(p, "universe/coast", campaign_ref="campaign/a", limit=limit, offset=offset)
    with failure("validation_error"):
        access.list_entities(p, "universe/coast", campaign_ref="campaign/a", lang="de")


def test_parent_field_visibility_sources_and_hidden_tags(setup, actors):
    access, _, owner = setup
    p = player(actors)
    fields = {"name": "players", "data": "gm", "data.role": "players", "data.appearance": "gm", "tags": "gm"}
    sources = [dict(ref="public-source", license="CC", attribution="Visible attribution", field_path="name"),
               dict(ref="PROVENANCE_SECRET", license="CC", attribution="Secret attribution", field_path="body")]
    access.create_entity(owner, visible("mara", type="npc", field_visibility=fields, sources=sources,
                                        data={"role": {"en": "Public role"}, "appearance": {"en": "NESTED_SECRET"}}, tags=["SECRET_TAG"]))
    access.reveal(owner, "universe/coast", "npc/mara", "campaign/a", scope="all_fields")
    result = access.get_entity(p, "universe/coast", "npc/mara", campaign_ref="campaign/a")
    assert "data" not in result and len(result["sources"]) == 1
    assert "SECRET" not in str(result)
    assert access.list_entities(p, "universe/coast", campaign_ref="campaign/a", tags=["SECRET_TAG"])["total"] == 0
    with failure("validation_error"):
        access.reveal(owner, "universe/coast", "npc/mara", "campaign/a", scope="field", field_path="data.role")
    fields["data"] = "players"
    access.update_entity(owner, "universe/coast", "npc/mara", EntityPatch(expected_revision=1, field_visibility=fields))
    result = access.get_entity(p, "universe/coast", "npc/mara", campaign_ref="campaign/a")
    assert result["data"] == {"role": {"text": "Public role", "content_lang": "en"}}
    fields["data.role"] = "gm"
    access.update_entity(owner, "universe/coast", "npc/mara", EntityPatch(expected_revision=2, field_visibility=fields))
    assert "data" not in access.get_entity(p, "universe/coast", "npc/mara", campaign_ref="campaign/a")


def test_relations_require_both_visible_endpoints_and_own_revelation(setup, actors):
    access, _, owner = setup
    p = player(actors)
    for slug in ("parent", "child"):
        access.create_entity(owner, visible(slug))
    access.create_relation(owner, RelationCreate(id="relation/edge", universe_id="universe/coast", source_id="location/parent",
                                               target_id="location/child", kind="contains", visibility="players",
                                               field_visibility={"source_id": "players", "target_id": "players", "kind": "players"}))
    access.reveal(owner, "universe/coast", "location/parent", "campaign/a", scope="all_fields")
    access.reveal(owner, "universe/coast", "relation/edge", "campaign/a", scope="all_fields")
    assert access.list_relations(p, "universe/coast", campaign_ref="campaign/a")["total"] == 0
    with failure("not_found"):
        access.get_relation(p, "universe/coast", "relation/edge", campaign_ref="campaign/a")
    access.reveal(owner, "universe/coast", "location/child", "campaign/a", scope="presence")
    assert access.list_relations(p, "universe/coast", campaign_ref="campaign/a")["items"][0]["target_id"] == "location/child"
    access.update_entity(owner, "universe/coast", "location/child", EntityPatch(expected_revision=1, visibility="gm"))
    assert access.list_relations(p, "universe/coast", campaign_ref="campaign/a")["total"] == 0


def test_gm_and_service_grants_current_membership_and_machine_ownership(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible())
    gm = actors("user/co-gm")
    admin = actors("user/admin", roles=["admin"], campaigns={})
    with failure("not_found"):
        access.get_entity(admin, "universe/coast", "location/port")
    with failure("forbidden"):
        access.list_revelations(gm, "universe/coast", campaign_ref="campaign/a")
    access.grant_gm(owner, "universe/coast", gm.sub, can_edit=False)
    assert access.get_entity(gm, "universe/coast", "location/port", campaign_ref="campaign/a")["body"]["text"] == "FIELD_SECRET"
    with failure("forbidden"):
        access.update_entity(gm, "universe/coast", "location/port", EntityPatch(expected_revision=1, tags=[]), campaign_ref="campaign/a")
    access.grant_gm(owner, "universe/coast", gm.sub, can_edit=True)
    access.update_entity(gm, "universe/coast", "location/port", EntityPatch(expected_revision=1, tags=["gm"]), campaign_ref="campaign/a")
    membership.denied.add((gm.sub, "campaign/a"))
    with failure("forbidden"):
        access.update_entity(gm, "universe/coast", "location/port", EntityPatch(expected_revision=2, tags=[]), campaign_ref="campaign/a")
    assert access.get_entity(owner, "universe/coast", "location/port")["tags"] == ["gm"]
    membership.denied.clear()
    machine = actors("service/gm-agents")
    with failure("not_found"):
        access.get_entity(machine, "universe/coast", "location/port", campaign_ref="campaign/a")
    access.grant_service(owner, "universe/coast", machine.sub, "campaign/a", ["read"])
    assert access.get_entity(machine, "universe/coast", "location/port", campaign_ref="campaign/a")["body"]["text"] == "FIELD_SECRET"
    with failure("not_found"):
        access.update_entity(machine, "universe/coast", "location/port", EntityPatch(expected_revision=2, tags=[]), campaign_ref="campaign/a")
    access.grant_service(owner, "universe/coast", machine.sub, "campaign/a", ["read", "write", "reveal"])
    access.update_entity(machine, "universe/coast", "location/port", EntityPatch(expected_revision=2, tags=["machine"]), campaign_ref="campaign/a")
    with failure("not_found"):
        access.grant_gm(machine, "universe/coast", "user/player")
    with failure("forbidden"):
        access.create_universe(machine, UniverseCreate(id="universe/no", owner_sub="user/owner", edition_id="example", name={"en": "x"}))
    access.revoke_service(owner, "universe/coast", machine.sub, "campaign/a")
    with failure("not_found"):
        access.get_entity(machine, "universe/coast", "location/port", campaign_ref="campaign/a")
    access.revoke_gm(owner, "universe/coast", gm.sub)
    with failure("not_found"):
        access.get_entity(gm, "universe/coast", "location/port", campaign_ref="campaign/a")


def test_unverified_actors_scopes_expiration_and_fail_closed_mutations(setup, actors, monkeypatch):
    access, membership, owner = setup
    access.create_entity(owner, visible())
    for forged in (None, {"sub": "user/owner", "scope": ["codex:read"]}, object.__new__(VerifiedActor)):
        with failure("unauthorized"):
            access.get_entity(forged, "universe/coast", "location/port")
    with pytest.raises(TypeError):
        VerifiedActor({"sub": "user/owner"})
    with pytest.raises(TypeError):
        owner.sub = "user/forged"
    with pytest.raises(TypeError):
        owner.campaigns["campaign/c"] = "gm"
    with failure("forbidden"):
        access.get_entity(actors(scopes=[]), "universe/coast", "location/port")
    with failure("forbidden"):
        access.update_entity(actors(scopes=["codex:read"]), "universe/coast", "location/port", EntityPatch(expected_revision=1, tags=[]))
    membership.denied.add((owner.sub, None))
    with failure("forbidden"):
        access.update_entity(owner, "universe/coast", "location/port", EntityPatch(expected_revision=1, tags=[]))
    membership.denied.clear()
    membership.unavailable = True
    with failure("service_unavailable"):
        access.update_entity(owner, "universe/coast", "location/port", EntityPatch(expected_revision=1, tags=[]))
    assert access.get_entity(owner, "universe/coast", "location/port")["revision"] == 1
    assert access.get_entity(owner, "universe/coast", "location/port")["tags"] == ["public"]
    monkeypatch.setattr("rpg_codex.core.actor.time", lambda: time.time() + 500)
    with failure("unauthorized"):
        access.get_entity(owner, "universe/coast", "location/port")


def test_delete_cleanup_unlink_and_player_cannot_mutate(setup, actors):
    access, _, owner = setup
    p = player(actors)
    access.create_entity(owner, visible())
    access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")
    with failure("forbidden"):
        access.update_entity(p, "universe/coast", "location/port", EntityPatch(expected_revision=1, tags=[]), campaign_ref="campaign/a")
    with failure("forbidden"):
        access.list_revelations(p, "universe/coast", campaign_ref="campaign/a")
    access.delete_entity(owner, "universe/coast", "location/port", 1)
    assert access.list_revelations(owner, "universe/coast", campaign_ref="campaign/a")["total"] == 0
    access.create_entity(owner, visible("next"))
    access.reveal(owner, "universe/coast", "location/next", "campaign/a", scope="all_fields")
    access.grant_service(owner, "universe/coast", "service/gm-agents", "campaign/a", ["read"])
    access.unlink_campaign(owner, "universe/coast", "campaign/a")
    assert access.list_service_grants(owner, "universe/coast")["items"] == []
    with failure("not_found"):
        access.list_entities(p, "universe/coast", campaign_ref="campaign/a")
    assert access.list_campaigns(owner, "universe/coast")["total"] == 1


def test_hub_membership_adapter_echo_schema_status_and_transport():
    seen = []
    def response(request):
        seen.append(request)
        return httpx.Response(200, json={"subject": "user/a", "campaign_ref": "campaign/a", "active": True, "role": "gm"})
    checker = HubMembership("https://hub.test", lambda: "server-token", transport=httpx.MockTransport(response))
    assert checker.check("user/a", "campaign/a")["role"] == "gm"
    assert seen[0].url.path == "/api/v1/identity/check"
    assert seen[0].headers["Authorization"] == "Bearer server-token"
    assert "server-token" not in str(seen[0].url)
    for result in (httpx.Response(500, text="SECRET"), httpx.Response(200, json={"active": True}),
                   httpx.Response(200, json={"subject": "user/other", "campaign_ref": "campaign/a", "active": True, "role": "gm"}),
                   httpx.Response(200, json={"subject": "user/a", "campaign_ref": "campaign/a", "active": "true", "role": "gm"})):
        checker = HubMembership("https://hub.test", lambda: "server-token", transport=httpx.MockTransport(lambda request: result))
        with failure("service_unavailable"):
            checker.check("user/a", "campaign/a")
    for origin in ("http://hub.test", "https://user:secret@hub.test", "https://hub.test/private", "https://hub.test?q=token"):
        with pytest.raises(ValueError):
            HubMembership(origin, lambda: "x")



def test_reveal_shape_stale_delete_rollback_and_global_scope_removal(setup, actors):
    access, _, owner = setup
    p = player(actors)
    access.create_entity(owner, visible())
    for params in ({"scope": "field"}, {"scope": "all_fields", "field_path": "name"},
                   {"scope": "field", "field_path": "unknown"}, {"scope": "field", "field_path": "body"},
                   {"scope": "other"}):
        with failure("validation_error"):
            access.reveal(owner, "universe/coast", "location/port", "campaign/a", **params)
    assert access.list_revelations(owner, "universe/coast", campaign_ref="campaign/a")["total"] == 0
    explicit = access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="field", field_path="name")
    global_scope = access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")
    with failure("conflict"):
        access.delete_entity(owner, "universe/coast", "location/port", 9)
    assert access.list_revelations(owner, "universe/coast", campaign_ref="campaign/a")["total"] == 3
    access.revoke_revelation(owner, "universe/coast", global_scope["id"], campaign_ref="campaign/a")
    result = access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a")
    assert "name" in result and "tags" not in result
    access.revoke_revelation(owner, "universe/coast", explicit["id"], campaign_ref="campaign/a")
    assert access.get_entity(p, "universe/coast", "location/port", campaign_ref="campaign/a") == {
        "id": "location/port", "type": "location", "lang": "en"}
