"""Règles maison par univers (moteur de règles, lot 8, RM-26).

Acceptation : une règle maison n'est transmise à rpg-rules que validée par le MJ de l'univers, et seulement pour cet
univers. L'exécution (remplacement de la recette de base) est testée dans rpg-rules (tests/test_translations.py).
"""
import httpx
import pytest

from rpg_codex.core.rules import RulesProvider
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.house_rules import HouseRuleCreate, HouseRuleDecision, HouseRulePatch
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.schemas import UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_rest import http  # noqa: F401

POISON = {"stacking": {"mode": "longest_duration"},
          "effects": [{"brick": "effect.roll_mode", "mode": "disadvantage", "scope": "self", "applies_to": ["attack_roll"]}]}


def rule(rule_id="house-rule/mild-poison", target="condition/poisoned", mode="replace", recipe=POISON):
    return HouseRuleCreate(id=rule_id, target=target, mode=mode, recipe=recipe,
                           title={"en": "Mild poison", "fr": "Poison léger"}, text={"fr": "Le poison ne gêne que les attaques."})


def decision(kind, revision, note=None):
    return HouseRuleDecision(decision=kind, expected_revision=revision, note=note)


@pytest.fixture
def world(engine, actors):  # noqa: F811
    migrate(engine)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors()
    for slug in ("grim", "bright"):
        access.create_universe(owner, UniverseCreate(id="universe/" + slug, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                     name={"en": slug}))
    access.link_campaign(owner, "universe/grim", "campaign/a")
    return access, owner


def fails(code, fn, *args, **kwargs):
    with pytest.raises(DomainError) as error:
        fn(*args, **kwargs)
    assert error.value.code == code


def test_house_rule_reaches_rules_only_when_validated_and_only_for_its_universe(world, actors):  # noqa: F811
    access, owner = world
    proposed = access.propose_house_rule(owner, "universe/grim", rule())
    assert proposed["status"] == "proposed" and proposed["author_sub"] == owner.sub and proposed["revision"] == 1
    assert access.house_rules_context(owner, "universe/grim")["house_rules"] == []  # proposée : jamais transmise

    validated = access.decide_house_rule(owner, "universe/grim", "house-rule/mild-poison", decision("validate", 1, "OK pour Grim"))
    assert validated["status"] == "validated" and validated["validator_sub"] == owner.sub and validated["revision"] == 2
    assert [e["action"] for e in validated["history"]] == ["proposed", "validated"] and validated["history"][-1]["note"] == "OK pour Grim"
    context = access.house_rules_context(owner, "universe/grim")
    [sent] = context["house_rules"]
    assert sent == {"id": "house-rule/mild-poison", "universe": "universe/grim", "target": "condition/poisoned", "mode": "replace",
                    "recipe": POISON, "status": "validated", "validator": owner.sub, "validated_at": sent["validated_at"],
                    "revision": 2, "title": {"en": "Mild poison", "fr": "Poison léger"},
                    "text": {"en": "Le poison ne gêne que les attaques.", "fr": "Le poison ne gêne que les attaques."}}
    assert sent["validated_at"].endswith("Z") and context["edition_id"] == "dnd5e-srd-5.2.1"
    assert access.house_rules_context(owner, "universe/grim") == context  # même contenu, même empreinte
    assert access.house_rules_context(owner, "universe/bright")["house_rules"] == []  # l'autre univers garde la base


def test_only_the_universe_gm_validates(world, actors):  # noqa: F811
    access, owner = world
    editor = actors("user/editor", campaigns={"campaign/a": "gm"})
    access.grant_gm(owner, "universe/grim", "user/editor", can_edit=True)
    proposed = access.propose_house_rule(editor, "universe/grim", rule(), campaign_ref="campaign/a")
    assert proposed["author_sub"] == "user/editor"
    fails("not_found", access.decide_house_rule, editor, "universe/grim", "house-rule/mild-poison", decision("validate", 1))
    gm_agents = actors("service/gm-agents", campaigns={"campaign/a": "gm"})
    fails("not_found", access.decide_house_rule, gm_agents, "universe/grim", "house-rule/mild-poison", decision("validate", 1))
    player = actors("user/player", campaigns={"campaign/a": "player"})
    fails("forbidden", access.list_house_rules, player, "universe/grim", campaign_ref="campaign/a")
    fails("forbidden", access.propose_house_rule, player, "universe/grim", rule("house-rule/x"), campaign_ref="campaign/a")
    fails("not_found", access.house_rules_context, actors("user/stranger", campaigns={}), "universe/grim")
    # Le MJ délégué lit le contexte (pour une partie de sa campagne) ; seul le propriétaire décide.
    access.decide_house_rule(owner, "universe/grim", "house-rule/mild-poison", decision("validate", 1))
    assert len(access.house_rules_context(editor, "universe/grim", campaign_ref="campaign/a")["house_rules"]) == 1


def test_edit_requires_a_new_validation_and_supersede_withdraw(world):
    access, owner = world
    access.propose_house_rule(owner, "universe/grim", rule())
    access.decide_house_rule(owner, "universe/grim", "house-rule/mild-poison", decision("validate", 1))
    # Toute modification remet la règle à « proposée » : elle cesse de s'appliquer.
    edited = access.update_house_rule(owner, "universe/grim", "house-rule/mild-poison",
                                      HouseRulePatch(expected_revision=2, recipe={**POISON, "gm_notes": {"en": "x", "fr": "x"}}))
    assert edited["status"] == "proposed" and edited["validator_sub"] is None
    assert access.house_rules_context(owner, "universe/grim")["house_rules"] == []
    fails("conflict", access.update_house_rule, owner, "universe/grim", "house-rule/mild-poison", HouseRulePatch(expected_revision=2))
    access.decide_house_rule(owner, "universe/grim", "house-rule/mild-poison", decision("validate", 3))
    # Une seconde règle validée sur la même cible remplace la première (une seule règle par cible côté rpg-rules).
    access.propose_house_rule(owner, "universe/grim", rule("house-rule/harsh-poison"))
    access.decide_house_rule(owner, "universe/grim", "house-rule/harsh-poison", decision("validate", 1))
    statuses = {r["id"]: r["status"] for r in access.list_house_rules(owner, "universe/grim")["items"]}
    assert statuses == {"house-rule/harsh-poison": "validated", "house-rule/mild-poison": "superseded"}
    access.decide_house_rule(owner, "universe/grim", "house-rule/harsh-poison", decision("withdraw", 2, "Retour au SRD"))
    assert access.house_rules_context(owner, "universe/grim")["house_rules"] == []
    fails("conflict", access.decide_house_rule, owner, "universe/grim", "house-rule/harsh-poison", decision("validate", 3))
    access.propose_house_rule(owner, "universe/grim", rule("house-rule/rejected"))
    assert access.decide_house_rule(owner, "universe/grim", "house-rule/rejected", decision("reject", 1))["status"] == "rejected"


def test_input_checks(world):
    access, owner = world
    access.propose_house_rule(owner, "universe/grim", rule())
    fails("conflict", access.propose_house_rule, owner, "universe/grim", rule())
    fails("validation_error", access.propose_house_rule, owner, "universe/grim", rule("house-rule/empty", recipe={}))
    fails("validation_error", access.propose_house_rule, owner, "universe/grim", rule("house-rule/big", recipe={"x": "y" * 70000}))
    with pytest.raises(ValueError):
        rule(target="Condition/Poisoned")
    with pytest.raises(ValueError):
        rule(mode="override")
    fails("not_found", access.get_house_rule, owner, "universe/grim", "house-rule/missing")
    fails("validation_error", access.get_house_rule, owner, "universe/grim", "npc/x")


def test_validation_asks_rules_for_a_dry_run(world):
    access, owner = world
    seen = []

    def handler(request):
        body = __import__("json").loads(request.content)
        seen.append((request.url.path, body["context"]["house_rules"][0]["target"]))
        return httpx.Response(422 if body["context"]["house_rules"][0]["target"] == "condition/doomed" else 200, json={})
    access.rules = RulesProvider("http://localhost:8765", development=True, transport=httpx.MockTransport(handler))
    access.propose_house_rule(owner, "universe/grim", rule())
    checked = access.decide_house_rule(owner, "universe/grim", "house-rule/mild-poison", decision("validate", 1))
    assert checked["history"][-1]["rules_checked"] is True
    assert seen == [("/api/v1/editions/dnd5e-srd-5.2.1/resolve", "condition/poisoned")]
    access.propose_house_rule(owner, "universe/grim", rule("house-rule/doom", target="condition/doomed", mode="add"))
    fails("validation_error", access.decide_house_rule, owner, "universe/grim", "house-rule/doom", decision("validate", 1))
    assert access.get_house_rule(owner, "universe/grim", "house-rule/doom")["status"] == "proposed"


def test_system_parameter_house_rule(world):
    """Seuil de couverture des zones réglé par univers (CDC Zones d'effet, ZE-7) : cible `parameter/<slug>`, mode `replace`."""
    access, owner = world
    access.propose_house_rule(owner, "universe/grim", rule("house-rule/generous-zones", target="parameter/zones-coverage-threshold",
                                                           recipe={"value": 0.25}))
    access.decide_house_rule(owner, "universe/grim", "house-rule/generous-zones", decision("validate", 1))
    [sent] = access.house_rules_context(owner, "universe/grim")["house_rules"]
    assert sent["target"] == "parameter/zones-coverage-threshold" and sent["mode"] == "replace" and sent["recipe"] == {"value": 0.25}
    with pytest.raises(ValueError):
        rule(target="parameter/Zones")


def test_rest_and_mcp_agree(http):  # noqa: F811
    """Le MJ propose et valide en REST ; un client MCP lit le même contexte prêt pour rpg-rules."""
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    body = {"id": "house-rule/mild-poison", "target": "condition/poisoned", "mode": "replace", "recipe": POISON,
            "title": {"fr": "Poison léger"}}
    created = client.post("/api/v1/universes/coast/house-rules", json=body)
    assert created.status_code == 201 and created.json()["status"] == "proposed"
    assert client.post("/api/v1/universes/coast/house-rules", json={**body, "mode": "override"}).status_code == 422
    decided = client.post("/api/v1/universes/coast/house-rules/mild-poison/decision", json={"decision": "validate", "expected_revision": 1})
    assert decided.status_code == 200 and decided.json()["status"] == "validated"
    rest = client.get("/api/v1/universes/coast/house-rules/context").json()
    assert [r["id"] for r in rest["house_rules"]] == ["house-rule/mild-poison"] and rest["house_rules"][0]["title"] == {"en": "Poison léger", "fr": "Poison léger"}
    mcp = call(client, "get_house_rules_context", {"universe_id": "universe/coast"})
    assert not mcp.get("isError") and mcp["structuredContent"] == rest
    listed = call(client, "list_house_rules", {"universe_id": "universe/coast", "status": "validated"})["structuredContent"]
    assert listed["total"] == 1 and listed["items"][0]["validator_sub"] == owner.sub
    # Un MJ délégué ne peut pas décider, ni en REST ni en MCP.
    client.headers["Authorization"] = "Bearer " + token("user/helper", campaigns={"campaign/a": "gm"})
    assert client.post("/api/v1/universes/coast/house-rules/mild-poison/decision",
                       json={"decision": "withdraw", "expected_revision": 2}).status_code == 404
    denied = call(client, "decide_house_rule", {"universe_id": "universe/coast", "rule_id": "house-rule/mild-poison",
                                                "decision": {"decision": "withdraw", "expected_revision": 2}})
    assert denied["isError"]
