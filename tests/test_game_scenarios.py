import pytest
from pydantic import ValidationError
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup, player, failure
from tests.test_scenarios import creature, hierarchy, story_entity

def test_targeted_issue_revelation(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=1, visibility="players", field_visibility={"data":"players", "data.issues":"players", "data.issues.text":"players", "data.issues.id":"players"}, data={"act_id":"act/arrival", "position":0, "issues":[{"id":"leave", "text":{"en":"Leave safely"}}]}))
    access.reveal(owner, "universe/coast", "scene/dock", "campaign/a", scope="field", field_path="data.issues.text")
    result = access.get_entity(player(actors), "universe/coast", "scene/dock", campaign_ref="campaign/a")
    assert result.get("data", {}).get("issues") == [{"text":{"text":"Leave safely", "content_lang":"en"}}], result


def test_self_loop_and_reference_types(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    access.create_entity(owner, story_entity("scene", "echo", {"act_id":"act/arrival", "position":5, "issues":[{"id":"repeat", "text":{"fr":"Recommencer"}, "next_scene_id":"scene/echo"}]}))
    assert access.get_entity(owner, "universe/coast", "scene/echo", lang="fr")["data"]["issues"][0]["next_scene_id"] == "scene/echo"
    for field, value in (("location_id", "scene/dock"), ("npc_ids", ["scenario/light"]), ("issues", [{"id":"bad", "text":{"en":"x"}, "next_scene_id":"act/arrival"}])):
        with failure("validation_error"):
            access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=1, data={"act_id":"act/arrival", "position":0, field:value}))
    assert access.get_entity(owner, "universe/coast", "scene/dock")["revision"] == 1
    access.create_entity(owner, story_entity("scene", "foreign", {"act_id":"act/arrival", "position":10}))
    with pytest.raises(ValidationError):
        story_entity("scene", "dupe", {"act_id":"act/arrival", "position":2, "issues":[{"id":"same", "text":{"en":"x"}}, {"id":"same", "text":{"en":"y"}}]})


def test_children_hidden_total_and_optional_encounter(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    access.update_entity(owner, "universe/coast", "scene/dock", EntityPatch(expected_revision=1, visibility="players"))
    access.reveal(owner, "universe/coast", "scene/dock", "campaign/a", scope="presence")
    access.create_entity(owner, story_entity("encounter", "secret", {"scene_id":"scene/dock", "position":0, "creatures":[creature(200)]}))
    access.create_entity(owner, story_entity("encounter", "seen", {"scene_id":"scene/dock", "position":1, "creatures":[creature(1)]}, visibility="players"))
    access.reveal(owner, "universe/coast", "encounter/seen", "campaign/a", scope="presence")
    result=access.list_children(player(actors), "universe/coast", "scene/dock", "encounter", campaign_ref="campaign/a", limit=1)
    assert result["total"] == 1 and result["items"] == [{"id":"encounter/seen", "type":"encounter", "lang":"en"}]
    assert access.list_children(player(actors), "universe/coast", "scene/dock", "clue", campaign_ref="campaign/a")["total"] == 0


def test_targeted_clue_revoke_and_campaign_isolation(setup, actors):
    access, _, owner = setup
    hierarchy(access, owner)
    access.create_entity(owner, story_entity("clue", "trail", {"scene_id":"scene/dock", "position":0, "text":{"fr":"Des traces dans la neige"}, "discovery":{"fr":"SECRET_MJ"}}, visibility="players", field_visibility={"data":"players", "data.text":"players", "data.discovery":"players"}))
    reveal=access.reveal(owner, "universe/coast", "clue/trail", "campaign/a", scope="field", field_path="data.text")
    result=access.get_entity(player(actors), "universe/coast", "clue/trail", campaign_ref="campaign/a", lang="fr")
    assert result["data"] == {"text":{"text":"Des traces dans la neige", "content_lang":"fr"}}
    with failure("not_found"):
        access.get_entity(player(actors, "b"), "universe/coast", "clue/trail", campaign_ref="campaign/b")
    access.revoke_revelation(owner, "universe/coast", reveal["id"], campaign_ref="campaign/a")
    result=access.get_entity(player(actors), "universe/coast", "clue/trail", campaign_ref="campaign/a", lang="fr")
    assert result == {"id":"clue/trail", "type":"clue", "lang":"fr"}
