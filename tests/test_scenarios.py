from pydantic import ValidationError
import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.models import Entity, ScenarioPosition
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, ReorderRequest, RelationCreate, UniverseCreate, UniversePatch
from tests.test_access import Membership, actors, engine, failure, player, setup, visible


def story_entity(type, slug, data=None, **overrides):
    fields = dict(id=type+"/"+slug, universe_id="universe/coast", type=type,
                  name={"en": slug}, data=data or {})
    fields.update(overrides)
    return EntityCreate(**fields)


def hierarchy(access, owner):
    access.create_entity(owner, story_entity("scenario", "light", {"premise": {"en": "A lighthouse goes dark"}}))
    access.create_entity(owner, story_entity("act", "arrival", {"scenario_id": "scenario/light", "position": 0, "objective": {"en": "Find a guide"}}))
    access.create_entity(owner, story_entity("scene", "dock", {"act_id": "act/arrival", "position": 0}))


def creature(count=2, npc_id=None):
    result = {"rules_ref": {"ref": "rules:monster/goblin", "edition_id": "dnd5e-srd-5.2.1"}, "count": count}
    if npc_id:
        result["npc_id"] = npc_id
    return result


def test_scenario_hierarchy_constraints_and_scene_without_encounter(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    assert access.list_children(owner, "universe/coast", "scene/dock", "encounter")["total"] == 0
    assert access.list_children(owner, "universe/coast", "scene/dock", "clue")["total"] == 0
    with failure("conflict"):
        access.create_entity(owner, story_entity("scene", "duplicate", {"act_id": "act/arrival", "position": 0}))
    with failure("validation_error"):
        access.create_entity(owner, story_entity("scene", "wrong", {"act_id": "scenario/light", "position": 4}))
    with failure("not_found"):
        access.create_entity(owner, story_entity("scene", "missing", {"act_id": "act/missing", "position": 4}))
    access.create_entity(owner, story_entity("scenario", "island", universe_id="universe/island"))
    with failure("not_found"):
        access.create_entity(owner, story_entity("act", "cross", {"scenario_id": "scenario/island", "position": 0}))
    access.create_entity(owner, story_entity("scene", "tower", {"act_id": "act/arrival", "position": 1,
                           "issues": [{"id": "return", "text": {"en": "Return to port"}, "next_scene_id": "scene/dock"}]}))
    access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=1, data={"act_id": "act/arrival", "position": 0,
                           "issues": [{"id": "go", "text": {"en": "Visit tower"}, "next_scene_id": "scene/tower"}]}))
    # Outcome cycles model replayable game flow, not a hierarchy cycle.
    assert access.get_entity(owner, "universe/coast", "scene/dock")["data"]["issues"][0]["next_scene_id"] == "scene/tower"
    with failure("conflict"):
        access.delete_entity(owner, "universe/coast", "scenario/light", 1)
    with failure("conflict"):
        access.delete_entity(owner, "universe/coast", "scene/tower", 1)
    with failure("validation_error"):
        access.reorder(owner, "universe/coast", ReorderRequest(parent_id="scenario/light", child_type="scene", items=[]))


def test_reorder_complete_set_revisions_and_atomic_rollback(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    access.create_entity(owner, story_entity("scene", "tower", {"act_id": "act/arrival", "position": 1}))
    request = ReorderRequest(parent_id="act/arrival", child_type="scene", items=[
        {"id": "scene/dock", "position": 1, "expected_revision": 1},
        {"id": "scene/tower", "position": 0, "expected_revision": 1}])
    reordered = access.reorder(owner, "universe/coast", request)
    assert [(value["id"], value["data"]["position"], value["revision"]) for value in reordered] == [
        ("scene/tower", 0, 2), ("scene/dock", 1, 2)]
    listing = access.list_children(owner, "universe/coast", "act/arrival", "scene", limit=1)
    assert listing["total"] == 2 and listing["items"][0]["id"] == "scene/tower"
    with failure("conflict"):
        access.reorder(owner, "universe/coast", ReorderRequest(parent_id="act/arrival", child_type="scene", items=[
            {"id": "scene/dock", "position": 0, "expected_revision": 2},
            {"id": "scene/tower", "position": 1, "expected_revision": 1}]))
    assert [(value["id"], value["revision"]) for value in access.list_children(owner, "universe/coast", "act/arrival", "scene")["items"]] == [
        ("scene/tower", 2), ("scene/dock", 2)]
    with failure("validation_error"):
        access.reorder(owner, "universe/coast", ReorderRequest(parent_id="act/arrival", child_type="scene", items=[
            {"id": "scene/dock", "position": 0, "expected_revision": 2}]))
    with pytest.raises(ValidationError):
        ReorderRequest(parent_id="act/arrival", child_type="scene", items=[
            {"id": "scene/dock", "position": 0, "expected_revision": 2},
            {"id": "scene/tower", "position": 0, "expected_revision": 2}])
    with failure("conflict"):
        access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=2, data={"act_id": "act/arrival", "position": 0}))


def test_encounter_rules_edition_counts_clue_targets_and_no_dangling_refs(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    access.create_entity(owner, visible("guide", type="npc"))
    access.create_entity(owner, story_entity("encounter", "guards", {"scene_id": "scene/dock", "position": 0, "creatures": [creature(200, "npc/guide")]}))
    for count in (0, 201, True, 2.0, "2"):
        with pytest.raises(ValidationError):
            story_entity("encounter", "invalid", {"scene_id": "scene/dock", "position": 1, "creatures": [creature(count)]})
    wrong = creature()
    wrong["rules_ref"]["edition_id"] = "dnd-other"
    with failure("validation_error"):
        access.create_entity(owner, story_entity("encounter", "wrong-edition", {"scene_id": "scene/dock", "position": 1, "creatures": [wrong]}))
    wrong = creature()
    wrong["rules_ref"]["ref"] = "rules:spell/fireball"
    with pytest.raises(ValidationError):
        story_entity("encounter", "wrong-type", {"scene_id": "scene/dock", "position": 1, "creatures": [wrong]})
    with failure("validation_error"):
        access.create_entity(owner, story_entity("encounter", "wrong-parent", {"scene_id": "act/arrival", "position": 1, "creatures": [creature()]}))
    with failure("conflict"):
        access.update_universe(owner, "universe/coast", UniversePatch(expected_revision=1, edition_id="other"))
    access.create_entity(owner, story_entity("clue", "sign", {"scene_id": "scene/dock", "position": 0,
                           "text": {"en": "A guild mark"}, "discovery": {"en": "Inspect the crate"}, "target_entity_ids": ["npc/guide"]}))
    with failure("conflict"):
        access.delete_entity(owner, "universe/coast", "npc/guide", 1)
    with failure("not_found"):
        access.create_entity(owner, story_entity("clue", "missing", {"scene_id": "scene/dock", "position": 1, "text": {"en": "x"}, "target_entity_ids": ["npc/missing"]}))
    access.create_entity(owner, visible("foreign", type="npc", universe="island"))
    with failure("not_found"):
        access.update_entity(owner, "universe/coast", "clue/sign", EntityPatch(expected_revision=1, data={
            "scene_id": "scene/dock", "position": 0, "text": {"en": "x"}, "target_entity_ids": ["npc/foreign"]}))
    assert access.get_entity(owner, "universe/coast", "clue/sign")["revision"] == 1


def test_recursive_player_refs_hidden_creature_counts_and_parent_visibility(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    p = player(actors)
    access.create_entity(owner, visible("public", type="npc"))
    access.create_entity(owner, story_entity("npc", "secret", {}))
    access.create_entity(owner, story_entity("scene", "secret", {"act_id": "act/arrival", "position": 1}))
    access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=1, visibility="players",
        field_visibility={"name": "players", "data": "players", "data.act_id": "players", "data.npc_ids": "players",
                          "data.issues": "players", "data.issues.id": "players", "data.issues.text": "players",
                          "data.issues.next_scene_id": "players"}, data={"act_id": "act/arrival", "position": 0,
        "npc_ids": ["npc/public", "npc/secret"], "issues": [{"id": "continue", "text": {"en": "Keep going"}, "next_scene_id": "scene/secret"}]}))
    access.reveal(owner, "universe/coast", "scene/dock", "campaign/a", scope="all_fields")
    access.reveal(owner, "universe/coast", "npc/public", "campaign/a", scope="presence")
    scene = access.get_entity(p, "universe/coast", "scene/dock", campaign_ref="campaign/a")
    assert scene["data"]["npc_ids"] == ["npc/public"] and "act_id" not in scene["data"]
    assert scene["data"]["issues"] == [{"id": "continue", "text": {"text": "Keep going", "content_lang": "en"}}]
    assert "secret" not in str(scene) and "position" not in scene["data"]
    with failure("not_found"):
        access.list_children(p, "universe/coast", "act/arrival", "scene", campaign_ref="campaign/a")
    encounter_visibility = {"name": "players", "data": "players", "data.scene_id": "players", "data.creatures": "players",
        "data.creatures.rules_ref": "players", "data.creatures.rules_ref.ref": "players", "data.creatures.rules_ref.edition_id": "players",
        "data.creatures.count": "players", "data.creatures.npc_id": "players"}
    access.create_entity(owner, story_entity("encounter", "guards", {"scene_id": "scene/dock", "position": 0,
        "creatures": [creature(99, "npc/secret"), creature(2, "npc/public")]}, visibility="players", field_visibility=encounter_visibility))
    access.reveal(owner, "universe/coast", "encounter/guards", "campaign/a", scope="all_fields")
    encounter = access.get_entity(p, "universe/coast", "encounter/guards", campaign_ref="campaign/a")
    assert encounter["data"]["creatures"] == [creature(2, "npc/public")]
    assert "99" not in str(encounter) and "secret" not in str(encounter)
    encounter_visibility["data.creatures.count"] = "gm"
    access.update_entity(owner, "universe/coast", "encounter/guards", EntityPatch(expected_revision=1, field_visibility=encounter_visibility))
    assert "count" not in access.get_entity(p, "universe/coast", "encounter/guards", campaign_ref="campaign/a")["data"]["creatures"][0]
    access.create_entity(owner, story_entity("clue", "sign", {"scene_id": "scene/dock", "position": 0,
        "text": {"en": "A sign"}, "target_entity_ids": ["npc/public", "npc/secret"]}, visibility="players",
        field_visibility={"data": "players", "data.text": "players", "data.target_entity_ids": "players"}))
    access.reveal(owner, "universe/coast", "clue/sign", "campaign/a", scope="all_fields")
    assert access.get_entity(p, "universe/coast", "clue/sign", campaign_ref="campaign/a")["data"]["target_entity_ids"] == ["npc/public"]


def test_real_type_check_upgrade_two_to_three_preserves_graph_and_revelations(engine, actors, tmp_path):
    from tests.legacy_seed import same_instants, scratch, transplant
    assert migrate(engine, target_version=2) == 2
    old_access, scratch_engine = scratch(tmp_path, Membership())
    owner = actors()
    old_access.create_universe(owner, UniverseCreate(id="universe/coast", owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "coast"}))
    old_access.link_campaign(owner, "universe/coast", "campaign/a")
    for slug in ("parent", "child"):
        old_access.create_entity(owner, visible(slug))
    old_access.create_relation(owner, RelationCreate(id="relation/edge", universe_id="universe/coast", source_id="location/parent", target_id="location/child", kind="contains"))
    before = old_access.get_entity(owner, "universe/coast", "location/child", bilingual=True)
    old_access.reveal(owner, "universe/coast", "location/child", "campaign/a", scope="all_fields")
    revelations_before = old_access.list_revelations(owner, "universe/coast", campaign_ref="campaign/a")["items"]
    transplant(scratch_engine, engine)
    scratch_engine.dispose()
    with pytest.raises(IntegrityError):
        with Session(engine) as session:
            session.add(Entity(**story_entity("scenario", "blocked").model_dump()))
            session.commit()
    assert migrate(engine) == 20 and migrate(engine) == 20
    access = AccessService(Repository(engine), Membership())
    assert same_instants(access.get_entity(owner, "universe/coast", "location/child", bilingual=True)) == same_instants(before)
    assert same_instants(access.list_revelations(owner, "universe/coast", campaign_ref="campaign/a")["items"]) == same_instants(revelations_before)
    assert access.list_relations(owner, "universe/coast")["total"] == 1
    hierarchy(access, owner)
    assert access.get_entity(owner, "universe/coast", "scenario/light")["type"] == "scenario"
    # The new storage constraint continues rejecting arbitrary types.
    with pytest.raises(IntegrityError):
        with Session(engine) as session:
            session.add(Entity(id="arbitrary/x", universe_id="universe/coast", type="arbitrary", name={"en": "x"}))
            session.commit()
    # Position uniqueness is also a storage-level constraint, not only a Python check.
    with pytest.raises(IntegrityError):
        with Session(engine) as session:
            session.add(ScenarioPosition(entity_id="location/child", universe_id="universe/coast", parent_id="act/arrival", child_type="scene", position=0))
            session.commit()


def test_partial_nested_revelations_traverse_only_admissible_ancestors(setup, actors):
    access, _, owner = setup
    p = player(actors)
    access.create_entity(owner, visible("village", data={"population": 42, "terrain": {"en": "UNREVEALED_TERRAIN"}},
        field_visibility={"data": "players", "data.population": "players", "data.terrain": "players"}))
    access.reveal(owner, "universe/coast", "location/village", "campaign/a", scope="field", field_path="data.population")
    result = access.get_entity(p, "universe/coast", "location/village", campaign_ref="campaign/a")
    assert result["data"] == {"population": 42} and "UNREVEALED_TERRAIN" not in str(result)
    access.update_entity(owner, "universe/coast", "location/village", EntityPatch(expected_revision=1,
        field_visibility={"data": "gm", "data.population": "players"}))
    assert "data" not in access.get_entity(p, "universe/coast", "location/village", campaign_ref="campaign/a")

    hierarchy(access, owner)
    access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=1, visibility="players",
        field_visibility={"data": "players", "data.issues": "players", "data.issues.id": "players", "data.issues.text": "players"},
        data={"act_id": "act/arrival", "position": 0, "issues": [{"id": "HIDDEN_ID".lower(), "text": {"en": "Public outcome"}}]}))
    access.reveal(owner, "universe/coast", "scene/dock", "campaign/a", scope="field", field_path="data.issues.text")
    issue_result = access.get_entity(p, "universe/coast", "scene/dock", campaign_ref="campaign/a")
    assert issue_result["data"] == {"issues": [{"text": {"text": "Public outcome", "content_lang": "en"}}]}
    assert "hidden_id" not in str(issue_result)

    access.create_entity(owner, visible("guide", type="npc"))
    access.reveal(owner, "universe/coast", "npc/guide", "campaign/a", scope="presence")
    access.create_entity(owner, story_entity("npc", "secret", {}))
    access.create_entity(owner, story_entity("encounter", "partial", {"scene_id": "scene/dock", "position": 0,
        "creatures": [creature(99, "npc/secret"), creature(2, "npc/guide")]}, visibility="players",
        field_visibility={"data": "players", "data.creatures": "players", "data.creatures.count": "players",
                          "data.creatures.rules_ref": "players", "data.creatures.rules_ref.ref": "players", "data.creatures.rules_ref.edition_id": "players"}))
    access.reveal(owner, "universe/coast", "encounter/partial", "campaign/a", scope="field", field_path="data.creatures.count")
    encounter_result = access.get_entity(p, "universe/coast", "encounter/partial", campaign_ref="campaign/a")
    assert encounter_result["data"] == {"creatures": [{"count": 2}]}
    assert "99" not in str(encounter_result) and "rules_ref" not in str(encounter_result)


def test_scenario_declares_sensitive_themes_from_the_shared_list(setup, actors):
    """Garde-fous GF-5 : thèmes sensibles du scénario (même liste que « Mes limites » du hub) et traitement choisi."""
    access, _, owner = setup
    hierarchy(access, owner)
    scenario = access.get_entity(owner, "universe/coast", "scenario/light")
    assert "sensitive_themes" not in scenario["data"]  # absent tant que rien n'est déclaré : données existantes inchangées
    themes = [{"theme": "torture", "treatment": "veil"}, {"theme": "gore"}]
    updated = access.update_entity(owner, "universe/coast", "scenario/light", EntityPatch(
        expected_revision=scenario["revision"], data={"premise": {"en": "A lighthouse goes dark"}, "sensitive_themes": themes}))
    assert updated["data"]["sensitive_themes"] == [{"theme": "torture", "treatment": "veil"},
                                                   {"theme": "gore", "treatment": "normal"}]
    for bad in ([{"theme": "torture"}, {"theme": "torture", "treatment": "removed"}], [{"theme": "unknown"}],
                [{"theme": "gore", "treatment": "hidden"}]):
        with pytest.raises(ValidationError):
            story_entity("scenario", "other", {"sensitive_themes": bad})


def test_scenario_milestones_are_planned_with_unique_ids(setup, actors):
    """XP et montée de niveau, XP-3 : jalons prévus dans le scénario (fin de chapitre, objectif)."""
    access, _, owner = setup
    milestones = [{"id": "fin-chapitre-1", "title": {"fr": "Le Phare des Brumes"}, "kind": "chapter_end"},
                  {"id": "lanterne", "title": {"en": "Find the lantern"}}]
    access.create_entity(owner, story_entity("scenario", "light", {"milestones": milestones}))
    data = access.get_entity(owner, "universe/coast", "scenario/light")["data"]
    assert [(m["id"], m["kind"]) for m in data["milestones"]] == [("fin-chapitre-1", "chapter_end"), ("lanterne", "objective")]
    for wrong in (milestones + milestones[:1], [{"id": "Bad Id", "title": {"en": "x"}}],
                  [{"id": "x", "title": {"en": "x"}, "kind": "roleplay"}]):
        with pytest.raises(ValidationError):
            story_entity("scenario", "wrong", {"milestones": wrong})
