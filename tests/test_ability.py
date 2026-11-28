"""Type d'entité `ability` : capacités d'univers hors règles (codex 14)."""
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.archive import read_zip
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate
from rpg_codex.config import Settings
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible
from tests.test_mcp import call, rpc
from tests.test_rest import http
from tests.test_search import indexed

DATA = {"kind": "blessing", "effect": {"fr": "Le porteur voit dans le noir.", "en": "The bearer sees in the dark."},
        "cost": {"en": "One prayer"}, "usage": {"max_uses": 2, "recharge": "long_rest"},
        "prerequisites": [{"en": "Initiated of the Lantern"}]}


def ability(slug="night-sight", **changes):
    return visible(slug, type="ability", data=changes.pop("data", DATA), **changes)


def test_schema_is_strict_and_typed():
    value = ability()
    assert value.id == "ability/night-sight" and value.data["usage"] == {"max_uses": 2, "recharge": "long_rest"}
    assert "mode" not in value.data and "rules_ref" not in value.data
    for bad in ({"unknown": 1}, {"usage": {"max_uses": 0, "recharge": "long_rest"}},
                {"usage": {"max_uses": 1, "recharge": "weekly"}}, {"usage": {"max_uses": 1}},
                {"effect": {}}, {"rules_ref": {"ref": "rules:spell/x", "edition_id": "e"}}):
        with pytest.raises(ValidationError):
            ability(data=bad)
    with pytest.raises(ValidationError):
        EntityCreate(id="item/x", universe_id="universe/coast", type="ability", name={"en": "x"})
    assert ability(data={}).data == {"kind": "other", "prerequisites": []}


def test_migration_6_expands_type_constraint_and_keeps_data(tmp_path):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'm.db'}"))
    assert migrate(engine, target_version=5) == 5
    with engine.begin() as connection:
        sql = connection.execute(text("SELECT sql FROM sqlite_master WHERE name='codex_entity'")).scalar()
    assert "ability" not in sql
    assert migrate(engine) == migrate(engine) == 11
    with engine.begin() as connection:
        sql = connection.execute(text("SELECT sql FROM sqlite_master WHERE name='codex_entity'")).scalar()
    assert "'ability'" in sql


def test_ability_requires_schema_6(tmp_path, actors):
    from tests.legacy_seed import scratch, transplant
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'm5.db'}"))
    migrate(engine, target_version=5)
    from rpg_codex.domain.schemas import UniverseCreate
    owner = actors()
    seeded, scratch_engine = scratch(tmp_path, Membership(), RulesFixture())
    seeded.create_universe(owner, UniverseCreate(id="universe/coast", owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "Coast"}))
    transplant(scratch_engine, engine)
    scratch_engine.dispose()
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    with failure("schema_not_initialized"):
        access.create_entity(owner, ability())
    assert migrate(engine) == 11
    assert access.create_entity(owner, ability())["id"] == "ability/night-sight"


def test_visibility_reveal_search_and_get_ability(indexed, actors):
    access, worker, owner = indexed
    access.create_entity(owner, ability(visibility="players", field_visibility={"data": "players", "data.effect": "players", "data.usage": "players", "data.usage.max_uses": "players", "data.usage.recharge": "players"}, body={"en": "ABILITY_SECRET"}))
    hidden = access.create_entity(owner, ability("gm-only", visibility="gm", field_visibility={}))
    p = player(actors)
    with failure("not_found"):
        access.get_ability(p, "universe/coast", hidden["id"], campaign_ref="campaign/a")
    with failure("not_found"):
        access.get_ability(p, "universe/coast", "ability/night-sight", campaign_ref="campaign/a")
    access.reveal(owner, "universe/coast", "ability/night-sight", "campaign/a", scope="presence")
    partial = access.get_ability(p, "universe/coast", "ability/night-sight", campaign_ref="campaign/a")
    assert "ABILITY_SECRET" not in str(partial) and "usage" not in partial.get("data", {})
    access.reveal(owner, "universe/coast", "ability/night-sight", "campaign/a", scope="all_fields")
    seen = access.get_ability(p, "universe/coast", "ability/night-sight", campaign_ref="campaign/a", lang="fr")
    assert seen["data"]["effect"]["text"] == "Le porteur voit dans le noir."
    assert seen["data"]["usage"]["max_uses"] == 2
    assert "cost" not in seen["data"] and "ABILITY_SECRET" not in str(seen)
    with failure("validation_error"):
        access.get_ability(owner, "universe/coast", "item/night-sight")
    worker.run()
    found = access.search(p, "universe/coast", "dark", campaign_ref="campaign/a", types=["ability"])
    assert found["total"] == 1 and found["items"][0]["id"] == "ability/night-sight"
    assert access.search(p, "universe/coast", "noir", campaign_ref="campaign/a", lang="fr", types=["ability"])["total"] == 1
    assert access.search(p, "universe/coast", "dark", campaign_ref="campaign/a", types=["item"])["total"] == 0
    assert access.search(p, "universe/coast", "dark", campaign_ref="campaign/a", mode="semantic", types=["ability"])["total"] == 1
    assert sorted(row["id"] for row in access.search(owner, "universe/coast", "dark", types=["ability"])["items"]) == ["ability/gm-only", "ability/night-sight"]


def test_relation_related_to_and_archive_roundtrip(setup, tmp_path):
    access, membership, owner = setup
    access.create_entity(owner, ability())
    access.create_entity(owner, visible("lore", type="lore", data={}))
    from rpg_codex.domain.schemas import RelationCreate
    access.create_relation(owner, RelationCreate(id="relation/about", universe_id="universe/coast",
                                                 source_id="lore/lore", target_id="ability/night-sight", kind="related_to"))
    exported = access.export_archive(owner, "universe/coast")
    records, _ = read_zip(exported)
    assert any(r["resource"].get("id") == "ability/night-sight" for r in records)
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'r.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.import_archive(owner, "universe/coast", exported, dry_run=False)
    again, _ = read_zip(restored.export_archive(owner, "universe/coast"))
    key = lambda r: r["path"]
    assert sorted(records, key=key) == sorted(again, key=key)


def test_rest_and_mcp_read_with_service_grant(http):
    client, token, access, membership, owner = http
    access.create_entity(owner, ability(visibility="gm", field_visibility={}))
    access.grant_service(owner, "universe/coast", "service/characters", "campaign/a", ["read"])
    client.headers["Authorization"] = "Bearer " + token("service/characters", scopes=["codex:read"])
    rest = client.get("/api/v1/universes/coast/entities/ability/night-sight?campaign_ref=campaign/a")
    assert rest.status_code == 200, rest.text
    assert rest.json()["data"]["usage"] == {"max_uses": 2, "recharge": "long_rest"}
    tools = {row["name"] for row in rpc(client, "tools/list")["tools"]}
    assert "get_ability" in tools
    mcp = call(client, "get_ability", {"universe_id": "universe/coast", "ability_id": "ability/night-sight", "campaign_ref": "campaign/a"})
    assert not mcp.get("isError") and mcp["structuredContent"] == rest.json()
    bad = call(client, "get_ability", {"universe_id": "universe/coast", "ability_id": "item/night-sight", "campaign_ref": "campaign/a"})
    assert bad["isError"]


def test_migration_5_to_6_populated_sqlite_keeps_relations_positions_and_foreign_keys(tmp_path, actors):
    from sqlalchemy import inspect
    from rpg_codex.domain.schemas import RelationCreate, UniverseCreate
    from tests.test_scenarios import hierarchy
    from tests.legacy_seed import scratch, transplant
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'pop.db'}"))
    assert migrate(engine, target_version=5) == 5
    owner = actors()
    access, scratch_engine = scratch(tmp_path, Membership(), RulesFixture())
    access.create_universe(owner, UniverseCreate(id="universe/coast", owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "Coast"}))
    for slug in ("port", "ward"):
        access.create_entity(owner, visible(slug))
    access.create_relation(owner, RelationCreate(id="relation/in", universe_id="universe/coast", source_id="location/port",
                                                 target_id="location/ward", kind="contains"))
    hierarchy(access, owner)
    transplant(scratch_engine, engine)
    scratch_engine.dispose()
    access = AccessService(Repository(engine), Membership(), RulesFixture())

    def snapshot():
        with engine.connect() as connection:
            return {name: connection.execute(text(f"SELECT * FROM {name} ORDER BY 1, 2")).fetchall()
                    for name in ("codex_entity", "codex_relation", "codex_scenario_position", "codex_universe")}
    before = snapshot()
    assert before["codex_relation"] and before["codex_scenario_position"]
    with pytest.raises(Exception):
        with engine.begin() as connection:  # le CHECK v5 refuse encore `ability`
            connection.execute(text("INSERT INTO codex_entity (id, universe_id, type, name, body, visibility, field_visibility, data, tags, sources, revision, created_at, updated_at)"
                                    " VALUES ('ability/x','universe/coast','ability','{}','{}','gm','{}','{}','[]','[]',1,'2026-01-01','2026-01-01')"))
    assert migrate(engine) == 11
    assert snapshot() == before
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert not [n for n in inspect(connection).get_table_names() if n.startswith("_")]
        for table in ("codex_relation", "codex_scenario_position"):
            assert {row[2] for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list({table})")} >= {"codex_entity"}
    assert migrate(engine) == 11 and snapshot() == before
    assert access.create_entity(owner, ability())["id"] == "ability/night-sight"
    with pytest.raises(Exception):  # les FK enfants sont réellement appliquées après reconstruction
        with engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO codex_relation (id, universe_id, source_id, target_id, kind, visibility, field_visibility, revision, created_at, updated_at)"
                                       " VALUES ('relation/bad','universe/coast','location/none','location/port','contains','gm','{}',1,'2026-01-01','2026-01-01')")
