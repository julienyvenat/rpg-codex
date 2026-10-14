import os

import httpx
from pydantic import ValidationError
import pytest

from rpg_codex.config import Settings
from rpg_codex.core.rules import RulesProvider, apply_overrides
from rpg_codex.core.observability import REQUEST_ID
from rpg_codex.domain.schemas import EntityCreate, EntityPatch
from tests.rules_fixture import RulesFixture
from tests.test_access import actors, engine, failure, player, setup, visible

EDITION = "dnd5e-srd-5.2.1"
BASE = {"ref": "rules:monster/wolf", "edition_id": EDITION}


def npc(slug="wolf-guide", overrides=None, **changes):
    data = {"role": {"en": "Guide"}, "stat_block": {"base": BASE, "overrides": overrides or {}}}
    return visible(slug, type="npc", data=data, **changes)


def mock_provider(change=None, max_bytes=1048576):
    fixture = RulesFixture()
    seen = []

    def respond(request):
        seen.append(request)
        lang = request.url.params["lang"]
        root = "/api/v1/editions/" + EDITION
        if request.url.path == root + "/entity-types":
            body = {"data": [{"key": "monster", "schema": fixture.load(BASE)["schema"]}],
                    "lang": lang, "license": "CC-BY-4.0", "attribution": "Schema legal text"}
        elif request.url.path == root + "/entities/monster/wolf":
            loaded = fixture.load(BASE)
            source = next(value for value in loaded["sources"] if value["lang"] == lang)
            body = {"data": loaded["entities"][lang], "lang": lang,
                    "license": source["license"], "attribution": source["attribution"]}
        else:
            return httpx.Response(404, json={"error": {"code": "not_found"}})
        if change:
            body = change(request, body)
        return httpx.Response(200, json=body)

    provider = RulesProvider("https://rules.test", transport=httpx.MockTransport(respond), max_bytes=max_bytes)
    return provider, seen


def test_actual_http_envelope_schema_overrides_and_legal_text():
    provider, seen = mock_provider()
    request_id = "11111111-1111-4111-8111-111111111111"
    context_token = REQUEST_ID.set(request_id)
    try:
        loaded = provider.load(BASE)
    finally:
        REQUEST_ID.reset(context_token)
    assert all(request.headers["X-Request-ID"] == request_id for request in seen)
    result = apply_overrides(loaded, {"hit_points": 30, "resistances": ["fire"],
                                    "actions": {"en": [{"name": "Howl", "text_md": "Custom howl."}]}}, lang="fr")
    assert result["data"]["hp"] == {"average": 30, "formula": "2d8 + 2"}
    assert result["data"]["damage_resistances"] == ["fire"]
    assert result["data"]["action_counts"]["actions"] == 1
    assert result["localized"]["actions"] == [{"name": "Howl", "text_md": "Custom howl."}]
    assert "hp" not in result["localized"] and "resistances" not in result["localized"]
    assert result["field_content_lang"]["localized.actions"] == "en"
    assert result["sources"][0]["attribution"] == "Original legal text fr"
    assert result["sources"][0]["modifications"] == "Codex overrides: actions, hit_points, resistances"
    assert len(seen) == 3 and all(request.url.params["lang"] in ("en", "fr") for request in seen)
    assert loaded["entities"]["en"]["data"]["hp"]["average"] == 11  # Original snapshot remains unchanged.
    with failure("validation_error"):
        apply_overrides(loaded, {"resistances": ["invented-damage"]})


def test_reference_schema_echo_404_transport_and_limits_are_safe():
    provider, _ = mock_provider()
    with failure("validation_error"):
        provider.load({"ref": "rules:monster/missing", "edition_id": EDITION})
    with failure("validation_error"):
        provider.load({"ref": "rules:spell/fireball", "edition_id": EDITION})
    for modification in (
        lambda request, body: {**body, "attribution": None},
        lambda request, body: {**body, "lang": "de"},
        lambda request, body: {**body, "data": [{"key": "monster", "schema": {"$ref": "https://external.test/secret"}}]} if request.url.path.endswith("entity-types") else body,
        lambda request, body: {**body, "data": {**body["data"], "edition_id": "other"}} if not request.url.path.endswith("entity-types") else body,
        lambda request, body: {**body, "data": {**body["data"], "data": {"invalid": True}}} if not request.url.path.endswith("entity-types") else body,
    ):
        provider, seen = mock_provider(modification)
        with failure("service_unavailable"):
            provider.load(BASE)
        assert all(request.url.host == "rules.test" for request in seen)
    provider, _ = mock_provider(lambda request, body: {**body, "padding": "PRIVATE" * 500}, max_bytes=1024)
    with failure("service_unavailable"):
        provider.load(BASE)
    def timeout(request):
        raise httpx.TimeoutException("SECRET upstream credentials")
    provider = RulesProvider("https://rules.test", transport=httpx.MockTransport(timeout))
    with failure("service_unavailable"):
        provider.load(BASE)
    for origin in ("http://rules.test", "https://user:secret@rules.test", "https://rules.test/path", "https://rules.test?q=x"):
        with pytest.raises(ValueError):
            RulesProvider(origin)
    assert Settings(development=True, rules_origin="http://127.0.0.1:8765").rules_origin
    with pytest.raises(ValueError):
        Settings(rules_origin="http://127.0.0.1:8765")


def test_npc_validated_stats_metadata_offline_narration_and_failed_update_rollback(setup, actors):
    access, _, owner = setup
    fixture = access.rules
    created = access.create_entity(owner, npc(overrides={"hit_points": 30, "resistances": ["fire"]}))
    assert [source["attribution"] for source in created["sources"]] == ["Original legal text en", "Original legal text fr"]
    assert all(source["field_path"] == "data.stat_block.base" for source in created["sources"])
    assert "resolved_rules" not in created  # Only reference/override recipe is persisted.
    resolved = access.get_npc(owner, "universe/coast", "npc/wolf-guide")
    assert resolved["resolved_rules"]["data"]["hp"]["average"] == 30
    assert resolved["resolved_rules"]["sources"][0]["license"] == "CC-BY-4.0"
    fixture.calls.clear()
    fixture.unavailable = True
    updated = access.update_entity(owner, "universe/coast", "npc/wolf-guide", EntityPatch(expected_revision=1,
        name={"en": "Renamed"}, data={**created["data"], "role": {"en": "A storyteller"}}))
    assert updated["revision"] == 2 and fixture.calls == []
    assert updated["sources"] == created["sources"]
    with failure("service_unavailable"):
        access.update_entity(owner, "universe/coast", "npc/wolf-guide", EntityPatch(expected_revision=2,
            data={**created["data"], "stat_block": {"base": BASE, "overrides": {"hit_points": 50}}}))
    assert access.get_entity(owner, "universe/coast", "npc/wolf-guide")["revision"] == 2
    assert access.get_entity(owner, "universe/coast", "npc/wolf-guide")["data"]["stat_block"]["overrides"]["hit_points"] == 30
    with failure("service_unavailable"):
        access.create_entity(owner, npc("later"))
    fixture.unavailable = False
    assert access.create_entity(owner, npc("later"))["id"] == "npc/later"  # Failed write did not reserve its id.


def test_wrong_editions_overrides_and_missing_rules_do_not_mutate(setup, actors):
    access, _, owner = setup
    for override in ({"hit_points": True}, {"hit_points": 0}, {"hit_points": None}, {"unknown": 1},
                     {"actions": {"en": [{"name": "", "text_md": "x"}]}},
                     {"actions": {"en": [], "fr": [{"name": "x", "text_md": "x"}]}},
                     {"resistances": ["fire", "fire"]}):
        with pytest.raises(ValidationError):
            npc(overrides=override)
    with failure("validation_error"):
        access.create_entity(owner, npc(overrides={"resistances": ["invented-damage"]}))
    wrong = npc().model_dump()
    wrong["data"]["stat_block"]["base"]["edition_id"] = "other"
    with failure("validation_error"):
        access.create_entity(owner, EntityCreate.model_validate(wrong))
    missing = npc().model_dump()
    missing["data"]["stat_block"]["base"]["ref"] = "rules:monster/missing"
    with failure("validation_error"):
        access.create_entity(owner, EntityCreate.model_validate(missing))
    assert access.list_entities(owner, "universe/coast", types=["npc"])["total"] == 0


def test_secret_reference_no_upstream_no_metadata_and_visible_overrides_only(setup, actors):
    access, _, owner = setup
    fixture = access.rules
    p = player(actors)
    created = access.create_entity(owner, npc(overrides={"hit_points": 50, "resistances": ["fire"]}))
    access.reveal(owner, "universe/coast", created["id"], "campaign/a", scope="all_fields")
    fixture.calls.clear()
    fixture.unavailable = True
    public_narrative = access.get_npc(p, "universe/coast", created["id"], campaign_ref="campaign/a")
    assert "data" not in public_narrative and "sources" not in public_narrative and "resolved_rules" not in public_narrative
    assert fixture.calls == []
    fields = {"name": "players", "data": "players", "data.stat_block": "players", "data.stat_block.base": "players",
              "data.stat_block.base.ref": "players", "data.stat_block.base.edition_id": "gm", "data.stat_block.overrides": "players",
              "data.stat_block.overrides.hit_points": "players", "data.stat_block.overrides.resistances": "gm"}
    access.update_entity(owner, "universe/coast", created["id"], EntityPatch(expected_revision=1, field_visibility=fields))
    partial_ref = access.get_npc(p, "universe/coast", created["id"], campaign_ref="campaign/a")
    assert fixture.calls == [] and "sources" not in partial_ref and "resolved_rules" not in partial_ref
    fields["data.stat_block.base.edition_id"] = "players"
    access.update_entity(owner, "universe/coast", created["id"], EntityPatch(expected_revision=2, field_visibility=fields))
    fixture.unavailable = False
    public_stat = access.get_npc(p, "universe/coast", created["id"], campaign_ref="campaign/a")
    assert public_stat["resolved_rules"]["data"]["hp"]["average"] == 50
    assert public_stat["resolved_rules"]["data"]["damage_resistances"] == []
    assert public_stat["resolved_rules"]["sources"][0]["modifications"] == "Codex overrides: hit_points"
    assert "resistances" not in public_stat["data"]["stat_block"]["overrides"]
    fixture.calls.clear()
    with failure("forbidden"):
        access.update_entity(p, "universe/coast", created["id"], EntityPatch(expected_revision=3, body={"en": "x"}), campaign_ref="campaign/a")
    assert fixture.calls == []


def test_items_reference_or_homebrew_and_legal_snapshots_cannot_be_forged(setup, actors):
    access, _, owner = setup
    homebrew = access.create_entity(owner, visible("lamp", type="item", data={"category": "gear", "weight_kg": 0.5,
        "value": 2, "value_unit": "gp", "properties": {"en": "Glows softly"}}))
    assert homebrew["data"]["mode"] == "homebrew"
    for type in ("equipment", "magic_item"):
        rule_item = access.create_entity(owner, visible(type, type="item", data={"rules_ref": {"ref": "rules:"+type+"/example", "edition_id": EDITION}}))
        assert rule_item["data"]["mode"] == "rules"
        assert access.get_item(owner, "universe/coast", rule_item["id"])["resolved_rules"]["ref"] == "rules:"+type+"/example"
        updated = access.update_entity(owner, "universe/coast", rule_item["id"], EntityPatch(expected_revision=1,
            sources=[{"ref": "rules:"+type+"/example", "license": "FAKE", "attribution": "FORGED", "field_path": "data.rules_ref"}]))
        assert updated["sources"] == rule_item["sources"]
    with pytest.raises(ValidationError):
        visible("wrong", type="item", data={"mode": "rules"})
    with pytest.raises(ValidationError):
        visible("wrong", type="item", data={"rules_ref": BASE})
    with pytest.raises(ValidationError):
        visible("wrong", type="item", data={"rules_ref": {"ref": "rules:equipment/example", "edition_id": EDITION}, "weight_kg": 1})


@pytest.mark.skipif(not os.environ.get("CODEX_TEST_RULES_URL"), reason="Set CODEX_TEST_RULES_URL for readonly real service validation")
def test_readonly_actual_rules_api_schema_attribution_and_resolution(setup, actors):
    access, _, owner = setup
    provider = RulesProvider(os.environ["CODEX_TEST_RULES_URL"], development=True)
    access.rules = provider
    original = provider.load(BASE)
    created = access.create_entity(owner, npc(overrides={"hit_points": 30, "resistances": ["fire"],
        "actions": {"en": [{"name": "Howl", "text_md": "Custom howl."}], "fr": [{"name": "Hurlement", "text_md": "Hurlement maison."}]}}))
    assert [source["attribution"] for source in created["sources"]] == [source["attribution"] for source in original["sources"]]
    assert all(source["license"] == "CC-BY-4.0" for source in created["sources"])
    resolved = access.get_npc(owner, "universe/coast", created["id"], lang="fr")["resolved_rules"]
    assert resolved["data"]["hp"]["average"] == 30 and resolved["data"]["damage_resistances"] == ["fire"]
    assert resolved["localized"]["actions"] == [{"name": "Hurlement", "text_md": "Hurlement maison."}]
    assert resolved["sources"][0]["attribution"] == original["sources"][1]["attribution"]
    assert resolved["sources"][0]["modifications"] == "Codex overrides: actions, hit_points, resistances"
    for type, slug in (("equipment", "torch"), ("magic_item", "bag-of-holding")):
        reference = {"ref": "rules:"+type+"/"+slug, "edition_id": EDITION}
        actual_item = provider.load(reference)
        created_item = access.create_entity(owner, visible(slug, type="item", data={"rules_ref": reference}))
        item_result = access.get_item(owner, "universe/coast", created_item["id"], lang="fr")["resolved_rules"]
        assert item_result["data"] == actual_item["entities"]["fr"]["data"]
        assert item_result["sources"][0]["attribution"] == actual_item["sources"][1]["attribution"]
    with failure("validation_error"):
        access.update_entity(owner, "universe/coast", created["id"], EntityPatch(expected_revision=1,
            data={"stat_block": {"base": BASE, "overrides": {"resistances": ["not-a-real-damage-type"]}}}))
    assert access.get_entity(owner, "universe/coast", created["id"])["revision"] == 1
