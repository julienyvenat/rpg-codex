"""Tables aléatoires, partie Studio (CDC « Tables aléatoires », lot 1, TA-2, TA-3, TA-4) : tables de base en lecture seule et
tirage d'essai, par rôle. Un joueur ne lit ni ne tire jamais rien."""
import pytest

from rpg_codex.domain.random_tables import Party
from rpg_codex.domain.repository import DomainError
from tests.test_access import actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_random_tables import RUMORS, SWAMP, fails, table, world  # noqa: F401
from tests.test_rest import http  # noqa: F401


def test_base_tables_and_trial_roll_by_role(world, actors):  # noqa: F811
    access, membership, owner = world
    access.create_random_table(owner, "universe/grim", table())
    base = access.base_random_tables(owner, "universe/grim", lang="fr")
    assert [t["id"] for t in base["items"]] == ["random_table/trinkets", "random_table/treasure"]
    assert all(t["origin"] == "rules" for t in base["items"])
    rolled = access.try_random_table(owner, "universe/grim", "random-table/port-rumors", seed=7, lang="fr")
    assert rolled["seed"] == 7 and rolled["result"]["outcome"] == "effects"
    sent = access.rules.calls[-1]
    assert sent["roll_table"] == "dnd5e-srd-5.2.1" and sent["action"]["kind"] == "roll_table" and sent["action"]["seed"] == 7
    assert sent["action"]["table"]["id"] == "codex:random-table/port-rumors" and sent["action"]["tables"] == []
    # Sans graine : une graine est tirée côté serveur, le dé reste celui de rpg-rules.
    assert isinstance(access.try_random_table(owner, "universe/grim", "random-table/port-rumors")["seed"], int)
    # Table vide : le MJ est prévenu, rien n'est tiré.
    access.create_random_table(owner, "universe/grim", table(id="random-table/empty", rows=[]))
    referral = access.try_random_table(owner, "universe/grim", "random-table/empty")["result"]
    assert referral["outcome"] == "gm_referral" and referral["referral"]["reason"] == "table_empty"
    fails("not_found", access.try_random_table, owner, "universe/grim", "random-table/missing")
    # Joueur, co-créateur, MJ délégué.
    player = actors("user/pia", campaigns={"campaign/a": "player"})
    fails("forbidden", access.base_random_tables, player, "universe/grim", campaign_ref="campaign/a")
    fails("forbidden", access.try_random_table, player, "universe/grim", "random-table/port-rumors", campaign_ref="campaign/a")
    gm = actors("user/gm", campaigns={"campaign/a": "gm"})
    fails("forbidden", access.try_random_table, gm, "universe/grim", "random-table/port-rumors", campaign_ref="campaign/a")
    access.grant_gm(owner, "universe/grim", "user/gm")
    assert access.try_random_table(gm, "universe/grim", "random-table/port-rumors", campaign_ref="campaign/a")["seed"] >= 0
    membership.co_creators = frozenset({("user/cora", "universe/grim")})
    cora = actors("user/cora", campaigns={}, universes={"universe/grim": "co_creator"})
    assert access.base_random_tables(cora, "universe/grim")["items"]
    access.rules.unavailable = True
    fails("service_unavailable", access.base_random_tables, owner, "universe/grim")
    fails("service_unavailable", access.try_random_table, owner, "universe/grim", "random-table/port-rumors")


def test_trial_roll_sends_linked_tables_and_party(world):  # noqa: F811
    access, _, owner = world
    access.create_random_table(owner, "universe/grim", table())
    access.create_random_table(owner, "universe/grim", table(SWAMP))
    access.try_random_table(owner, "universe/grim", "random-table/swamp", party=Party(level=5, size=3), difficulty="high", seed=1)
    action = access.rules.calls[-1]["action"]
    assert action["party"] == {"level": 5, "size": 3} and action["difficulty"] == "high"
    assert [t["id"] for t in action["tables"]] == ["codex:random-table/port-rumors"]


def test_rest_routes_hide_base_tables_and_trial_from_players(http):  # noqa: F811
    client, token, access, membership, owner = http
    assert client.post("/api/v1/universes/coast/random-tables", json=RUMORS).status_code == 201
    base = client.get("/api/v1/universes/coast/base-random-tables", params={"lang": "fr"})
    assert base.status_code == 200 and base.json()["items"][0]["id"] == "random_table/trinkets"
    tried = client.post("/api/v1/universes/coast/random-tables/port-rumors/try", json={"seed": 3})
    assert tried.status_code == 200 and tried.json()["seed"] == 3 and tried.json()["result"]["outcome"] == "effects"
    assert client.post("/api/v1/universes/coast/random-tables/port-rumors/try", json={"party": {"level": 21}}).status_code == 422
    assert client.post("/api/v1/universes/coast/random-tables/port-rumors/try", json={"seed": -1}).status_code == 422
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    params = {"campaign_ref": "campaign/a"}
    assert client.get("/api/v1/universes/coast/base-random-tables", params=params).status_code == 403
    assert client.post("/api/v1/universes/coast/random-tables/port-rumors/try", params=params, json={}).status_code == 403


def test_rules_provider_reads_base_tables_and_rolls_through_the_engine():
    import json

    import httpx

    from rpg_codex.core.rules import RulesProvider
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.url.params.get("lang")))
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"tables": [{"id": "random_table/trinkets", "rows": 100}]}, "lang": "fr"})
        body = json.loads(request.content)
        if body["action"]["seed"] == 13:
            return httpx.Response(422, json={})
        assert body["context"]["creatures"] and body["action"]["kind"] == "roll_table"
        return httpx.Response(200, json={"data": {"outcome": "effects", "effects": []}, "lang": "fr"})
    rules = RulesProvider("http://localhost:8765", development=True, transport=httpx.MockTransport(handler))
    assert rules.base_random_tables("dnd5e-srd-5.2.1", "fr")["items"][0]["id"] == "random_table/trinkets"
    assert rules.roll_table("dnd5e-srd-5.2.1", {"kind": "roll_table", "table": "x", "seed": 1}, "fr")["outcome"] == "effects"
    assert seen == [("GET", "/api/v1/editions/dnd5e-srd-5.2.1/resolution/random-tables", "fr"),
                    ("POST", "/api/v1/editions/dnd5e-srd-5.2.1/resolve", "fr")]
    fails("validation_error", rules.roll_table, "dnd5e-srd-5.2.1", {"kind": "roll_table", "table": "x", "seed": 13})
    fails("validation_error", rules.base_random_tables, "../x", "fr")
    down = RulesProvider("http://localhost:8765", development=True, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    fails("service_unavailable", down.base_random_tables, "dnd5e-srd-5.2.1", "fr")
    fails("service_unavailable", down.roll_table, "dnd5e-srd-5.2.1", {"kind": "roll_table", "table": "x"}, "fr")
