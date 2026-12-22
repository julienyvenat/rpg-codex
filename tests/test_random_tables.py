"""Tables aléatoires d'un univers (CDC « Tables aléatoires », lot 0, §9) : modèle, droits par rôle, contexte de tirage
pour rpg-rules, migration 21, REST et MCP. Un joueur ne lit jamais une table (sécurité §7)."""
import pytest

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.random_tables import RandomTableCreate, RandomTablePatch
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.schemas import UniverseCreate
from rpg_codex.domain.tasks import TaskLaunch, TaskReport
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_rest import http  # noqa: F401

RUMORS = {"id": "random-table/port-rumors", "name": {"fr": "Rumeurs du port", "en": "Harbour rumors"}, "category": "rumor",
          "rows": [{"id": "smugglers", "label": {"fr": "Des contrebandiers au phare"}, "weight": 2},
                   {"id": "ghost", "label": {"fr": "Un navire fantôme"}},
                   {"id": "trinket", "table": "rules:random_table/trinkets", "label": {"fr": "Une babiole"}}]}
SWAMP = {"id": "random-table/swamp", "name": {"fr": "Marais"}, "category": "encounter", "dice": {"count": 1, "faces": 6},
         "rows": [{"id": "frogs", "ref": "rules:monster/giant-frog", "range": [1, 3], "levels": {"min": 1, "max": 4}},
                  {"id": "hag", "ref": "rules:monster/green-hag", "range": [4, 5]},
                  {"id": "rumor", "table": "random-table/port-rumors", "range": [6, 6]}]}


def table(data=RUMORS, **changes):
    return RandomTableCreate.model_validate({**data, **changes})


def fails(code, fn, *args, **kwargs):
    with pytest.raises(DomainError) as error:
        fn(*args, **kwargs)
    assert error.value.code == code


@pytest.fixture
def world(engine, actors):  # noqa: F811
    migrate(engine)
    membership = Membership()
    access = AccessService(Repository(engine), membership, RulesFixture())
    owner = actors()
    for slug in ("grim", "bright"):
        access.create_universe(owner, UniverseCreate(id="universe/" + slug, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                     name={"en": slug}))
    access.link_campaign(owner, "universe/grim", "campaign/a")
    return access, membership, owner


def test_table_model_origin_and_status(world, actors):  # noqa: F811
    access, _, owner = world
    created = access.create_random_table(owner, "universe/grim", table())
    assert {k: created[k] for k in ("id", "category", "origin", "status", "revision", "author_sub")} == {
        "id": "random-table/port-rumors", "category": "rumor", "origin": "gm", "status": "corrected", "revision": 1,
        "author_sub": owner.sub}
    assert created["rows"][0] == {"id": "smugglers", "label": {"fr": "Des contrebandiers au phare"}, "weight": 2}
    assert created["dice"] is None and created["name"] == RUMORS["name"]
    # Proposée par l'IA (service autorisé ou passerelle Claude), corrigée ensuite par le créateur (TA-2).
    access.grant_service(owner, "universe/grim", "service/gm-agents", "campaign/a", ["read", "write"])
    gm_agents = actors("service/gm-agents", campaigns={"campaign/a": "gm"})
    proposed = access.create_random_table(gm_agents, "universe/grim", table(SWAMP), campaign_ref="campaign/a")
    assert (proposed["origin"], proposed["status"]) == ("ai", "proposed")
    gateway = actors("user/owner", campaigns={}, universe="universe/grim")
    names = access.create_random_table(gateway, "universe/grim", table(id="random-table/names", category="name",
                                                                       rows=[{"id": "a", "label": {"fr": "Ragnhild"}}]))
    assert (names["origin"], names["status"]) == ("ai", "proposed")
    corrected = access.update_random_table(owner, "universe/grim", "random-table/swamp",
                                           RandomTablePatch(expected_revision=1, name={"fr": "Marais putride"}))
    assert (corrected["origin"], corrected["status"], corrected["revision"]) == ("ai", "corrected", 2)
    assert corrected["updated_by"] == owner.sub and corrected["rows"] == proposed["rows"]
    again = access.update_random_table(gm_agents, "universe/grim", "random-table/swamp",
                                       RandomTablePatch(expected_revision=2, category="encounter"), campaign_ref="campaign/a")
    assert again["status"] == "proposed"
    fails("conflict", access.update_random_table, owner, "universe/grim", "random-table/swamp", RandomTablePatch(expected_revision=2))
    listed = access.list_random_tables(owner, "universe/grim", category="encounter")
    assert [t["id"] for t in listed["items"]] == ["random-table/swamp"] and listed["total"] == 1
    assert access.list_random_tables(owner, "universe/grim", status="proposed")["total"] == 2
    assert access.list_random_tables(owner, "universe/bright")["total"] == 0  # chaque univers a ses tables


def test_rows_are_checked_like_the_rules_engine(world):
    access, _, owner = world
    bad = [
        [{"id": "a", "label": {"fr": "a"}}, {"id": "a", "label": {"fr": "b"}}],  # id de ligne en double
        [{"id": "a", "label": {"fr": "a"}, "range": [1, 2]}],  # plage sans dé
        [{"id": "a", "label": {"fr": "a"}, "weight": 1000}, {"id": "b", "label": {"fr": "b"}}],  # somme des poids > 1000
        [{"id": "self", "table": "random-table/port-rumors"}],  # renvoi vers elle-même
    ]
    for rows in bad:
        fails("validation_error", access.create_random_table, owner, "universe/grim", table(rows=rows))
    for rows in ([{"id": "a", "label": {"fr": "a"}, "range": [1, 2]}, {"id": "b", "label": {"fr": "b"}, "range": [4, 6]}],
                 [{"id": "a", "label": {"fr": "a"}, "range": [1, 3]}, {"id": "b", "label": {"fr": "b"}, "range": [3, 6]}],
                 [{"id": "a", "label": {"fr": "a"}, "range": [1, 6]}, {"id": "b", "label": {"fr": "b"}, "weight": 1}]):
        fails("validation_error", access.create_random_table, owner, "universe/grim", table(SWAMP, rows=rows))
    for wrong in ({"rows": [{"id": "a"}]}, {"rows": [{"id": "a", "label": {"fr": "a"}, "weight": 1, "range": [1, 1]}]},
                  {"rows": [{"id": "a", "table": "npc/bob"}]}, {"rows": [{"id": "a", "ref": "monster/x"}]},
                  {"category": "weather"}, {"id": "house-rule/x"}, {"dice": {"count": 2, "faces": 6}},
                  {"rows": [{"id": "a", "label": {"fr": "a"}, "levels": {"min": 5, "max": 2}}]}, {"name": {"fr": "x" * 201}}):
        with pytest.raises(ValueError):
            table(**wrong)
    access.create_random_table(owner, "universe/grim", table(rows=[]))  # brouillon vide : rpg-rules préviendra le MJ au tirage
    fails("conflict", access.create_random_table, owner, "universe/grim", table())
    # Passer d'un dé à des poids : retirer le dé et les plages ensemble.
    access.create_random_table(owner, "universe/grim", table(SWAMP))
    fails("validation_error", access.update_random_table, owner, "universe/grim", "random-table/swamp",
          RandomTablePatch(expected_revision=1, no_dice=True))
    weights = access.update_random_table(owner, "universe/grim", "random-table/swamp", RandomTablePatch(
        expected_revision=1, no_dice=True, rows=[{"id": "frogs", "ref": "rules:monster/giant-frog", "weight": 3}]))
    assert weights["dice"] is None and weights["rows"] == [{"id": "frogs", "ref": "rules:monster/giant-frog", "weight": 3}]
    fails("not_found", access.get_random_table, owner, "universe/grim", "random-table/missing")
    fails("validation_error", access.get_random_table, owner, "universe/grim", "npc/x")


def test_rules_context_sends_the_table_and_its_linked_tables(world):
    access, _, owner = world
    access.create_random_table(owner, "universe/grim", table())
    access.create_random_table(owner, "universe/grim", table(SWAMP))
    context = access.random_table_rules_context(owner, "universe/grim", "random-table/swamp")
    assert context["edition_id"] == "dnd5e-srd-5.2.1" and context["universe_id"] == "universe/grim"
    assert context["table"] == {"id": "codex:random-table/swamp", "name": {"fr": "Marais"}, "category": "encounter",
                                "origin": "gm", "status": "corrected", "dice": {"count": 1, "faces": 6},
                                "rows": SWAMP["rows"][:2] + [{"id": "rumor", "table": "codex:random-table/port-rumors", "range": [6, 6]}]}
    [linked] = context["tables"]
    assert linked["id"] == "codex:random-table/port-rumors" and "dice" not in linked
    assert linked["rows"][2]["table"] == "rules:random_table/trinkets"  # table de base : tirée par rpg-rules
    # Une table supprimée laisse un renvoi cassé : rien n'est envoyé à tirer.
    access.delete_random_table(owner, "universe/grim", "random-table/port-rumors", expected_revision=1)
    fails("conflict", access.random_table_rules_context, owner, "universe/grim", "random-table/swamp")
    fails("conflict", access.delete_random_table, owner, "universe/grim", "random-table/swamp", expected_revision=9)


def test_a_player_never_reads_a_table(world, actors):  # noqa: F811
    """Par rôle : créateur, co-créateur, MJ délégué et service autorisé ; joueur et inconnu refusés partout."""
    access, membership, owner = world
    access.create_random_table(owner, "universe/grim", table())
    player = actors("user/player", campaigns={"campaign/a": "player"})
    for call in (lambda: access.list_random_tables(player, "universe/grim", campaign_ref="campaign/a"),
                 lambda: access.get_random_table(player, "universe/grim", "random-table/port-rumors", campaign_ref="campaign/a"),
                 lambda: access.random_table_rules_context(player, "universe/grim", "random-table/port-rumors", campaign_ref="campaign/a"),
                 lambda: access.create_random_table(player, "universe/grim", table(id="random-table/x"), campaign_ref="campaign/a")):
        fails("forbidden", call)
    stranger = actors("user/stranger", campaigns={})
    fails("not_found", access.get_random_table, stranger, "universe/grim", "random-table/port-rumors")
    # MJ délégué : lit pour sa campagne ; écrit seulement avec can_edit.
    helper = actors("user/helper", campaigns={"campaign/a": "gm"})
    access.grant_gm(owner, "universe/grim", "user/helper")
    assert access.get_random_table(helper, "universe/grim", "random-table/port-rumors", campaign_ref="campaign/a")["revision"] == 1
    fails("forbidden", access.create_random_table, helper, "universe/grim", table(id="random-table/h"), campaign_ref="campaign/a")
    access.grant_gm(owner, "universe/grim", "user/helper", can_edit=True)
    assert access.create_random_table(helper, "universe/grim", table(id="random-table/h"), campaign_ref="campaign/a")["origin"] == "gm"
    # Co-créateur invité : mêmes droits que le créateur.
    membership.co_creators = frozenset({("user/cora", "universe/grim")})
    cora = actors("user/cora", campaigns={}, universes={"universe/grim": "co_creator"})
    assert access.update_random_table(cora, "universe/grim", "random-table/h", RandomTablePatch(expected_revision=1))["revision"] == 2
    # Service sans droit d'écriture : lecture seule.
    access.grant_service(owner, "universe/grim", "service/gm-agents", "campaign/a", ["read"])
    gm_agents = actors("service/gm-agents", campaigns={"campaign/a": "gm"})
    assert access.list_random_tables(gm_agents, "universe/grim", campaign_ref="campaign/a")["total"] == 2
    fails("not_found", access.create_random_table, gm_agents, "universe/grim", table(id="random-table/s"), campaign_ref="campaign/a")


def test_migration_21_adds_the_table(engine):  # noqa: F811
    from sqlalchemy import inspect
    assert migrate(engine, target_version=20) == 20
    assert "codex_random_table" not in inspect(engine).get_table_names()
    assert migrate(engine) == 25 and current_version(engine) == 25 and migrate(engine) == 25
    assert "codex_random_table" in inspect(engine).get_table_names()


def test_rest_and_mcp_agree_and_hide_tables_from_players(http):  # noqa: F811
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    created = client.post("/api/v1/universes/coast/random-tables", json=RUMORS)
    assert created.status_code == 201 and created.json()["status"] == "corrected"
    assert client.post("/api/v1/universes/coast/random-tables", json={**RUMORS, "id": "random-table/x", "category": "weather"}).status_code == 422
    rest = client.get("/api/v1/universes/coast/random-tables/port-rumors").json()
    mcp = call(client, "get_random_table", {"universe_id": "universe/coast", "table_id": "random-table/port-rumors"})
    assert not mcp.get("isError") and mcp["structuredContent"] == rest
    context = client.get("/api/v1/universes/coast/random-tables/port-rumors/rules-context").json()
    assert context["table"]["id"] == "codex:random-table/port-rumors" and context["tables"] == []
    assert call(client, "get_random_table_rules_context", {"universe_id": "universe/coast",
                                                           "table_id": "random-table/port-rumors"})["structuredContent"] == context
    listed = call(client, "list_random_tables", {"universe_id": "universe/coast", "category": "rumor"})["structuredContent"]
    assert listed["total"] == 1 and listed["items"][0]["id"] == "random-table/port-rumors"
    patched = client.patch("/api/v1/universes/coast/random-tables/port-rumors", json={"expected_revision": 1, "category": "event"})
    assert patched.status_code == 200 and patched.json()["category"] == "event"
    changed = call(client, "update_random_table", {"universe_id": "universe/coast", "table_id": "random-table/port-rumors",
                                                   "patch": {"expected_revision": 2, "category": "rumor"}})
    assert changed["structuredContent"]["revision"] == 3
    made = call(client, "create_random_table", {"universe_id": "universe/coast", "table": {**RUMORS, "id": "random-table/two"}})
    assert not made.get("isError") and made["structuredContent"]["origin"] == "gm"
    # Joueur de la campagne : ni REST ni MCP.
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    for path in ("", "/port-rumors", "/port-rumors/rules-context"):
        assert client.get("/api/v1/universes/coast/random-tables" + path, params={"campaign_ref": "campaign/a"}).status_code == 403
    denied = call(client, "list_random_tables", {"universe_id": "universe/coast", "campaign_ref": "campaign/a"})
    assert denied["isError"] and denied["structuredContent"]["error"]["code"] == "forbidden"
    client.headers["Authorization"] = "Bearer " + token(owner.sub)
    assert client.delete("/api/v1/universes/coast/random-tables/two", params={"expected_revision": 1}).status_code == 204
    gone = call(client, "delete_random_table", {"universe_id": "universe/coast", "table_id": "random-table/port-rumors",
                                                "expected_revision": 3})
    assert gone["structuredContent"]["deleted"] == "random-table/port-rumors"
    assert client.get("/api/v1/universes/coast/random-tables/port-rumors").status_code == 404


def test_row_themes_reach_the_rules_engine(world):
    """Lot 4 (TA-9) : une ligne porte ses thèmes sensibles (liste de « Mes limites ») ; rpg-rules l'écarte si l'un d'eux
    est sur la ligne d'un joueur."""
    access, _, owner = world
    rows = [{"id": "spiders", "label": {"fr": "Des araignées"}, "themes": ["spiders-insects"]},
            {"id": "frogs", "label": {"fr": "Des grenouilles"}}]
    access.create_random_table(owner, "universe/grim", table(SWAMP, dice=None, rows=rows))
    context = access.random_table_rules_context(owner, "universe/grim", "random-table/swamp")
    assert context["table"]["rows"] == rows
    for themes in (["spiders"], ["gore"] * 15):
        with pytest.raises(ValueError):
            table(rows=[{"id": "a", "label": {"fr": "a"}, "themes": themes}])


# ---------- Lot 1, partie IA (TA-2) : proposition par l'architecte de rpg-gm-agents ----------
from rpg_codex.domain.random_tables import RandomTableProposal  # noqa: E402
from rpg_codex.domain.schemas import EntityCreate  # noqa: E402
from tests.test_preparation import preparer  # noqa: E402

G = "universe/grim"


def proposal(*tables):
    return RandomTableProposal.model_validate({"tables": list(tables)})


def lore(access, owner):
    access.create_entity(owner, EntityCreate(id="npc/ragnhild", universe_id=G, type="npc", name={"fr": "Ragnhild"},
                                             body={"fr": "Jarl du port, " + "très " * 400 + "fière."}))
    access.create_entity(owner, EntityCreate(id="location/port", universe_id=G, type="location", name={"fr": "Port-Givre"},
                                             body={"fr": "Un port nordique pris dans les glaces."}))


def test_the_creator_asks_for_a_proposal_and_the_architect_reads_the_lore(world, actors):
    access, _, owner = world
    lore(access, owner)
    access.create_random_table(owner, G, table())
    task = access.request_random_table_proposal(owner, G)
    assert (task["kind"], task["target_id"], task["status"], task["revision"]) == ("random_tables", G, "queued", 1)
    assert access.request_random_table_proposal(owner, G)["revision"] == 2  # redemander : nouvelle révision
    listed = {(item["kind"], item["target_id"]): item for item in access.universe_tasks(owner, G)["items"]}
    assert listed[("random_tables", G)]["state"] == "queued" and listed[("random_tables", G)]["name"]["en"] == "grim"
    assert access.universe_tasks(owner, G)["totals"]["random_tables"]["queued"] == 1
    # Un joueur ne déclenche rien ; seul ce qui écrit dans l'univers demande une proposition.
    player = actors("user/player", campaigns={"campaign/a": "player"})
    fails("forbidden", access.request_random_table_proposal, player, G, campaign_ref="campaign/a")
    agent = preparer(actors)
    queued = access.task_queue(agent, kind="random_tables")["items"]
    assert [(item["universe_id"], item["target_id"]) for item in queued] == [(G, G)]
    material = access.task_material(agent, G, "random_tables", G)
    assert material["universe"]["id"] == G and material["target"] is None
    assert [entity["id"] for entity in material["lore"]] == ["npc/ragnhild", "location/port"]  # PNJ d'abord (rencontres)
    assert len(material["lore"][0]["body"]["fr"]) <= 600  # extrait borné
    (existing,) = material["random_tables"]
    assert (existing["id"], existing["status"]) == ("random-table/port-rumors", "corrected")
    # La tâche se relance depuis la liste une fois traitée.
    access.report_universe_task(agent, G, "random_tables", G, TaskReport(request_revision=2, status="ready", result={"written": 1}))
    assert access.launch_universe_tasks(owner, G, TaskLaunch(kinds=["random_tables"], redo_ready=True))["launched"] == [
        {"kind": "random_tables", "target_id": G}]


def test_a_new_proposal_never_overwrites_a_corrected_table(world, actors):
    access, _, owner = world
    agent = preparer(actors)
    access.create_random_table(owner, G, table())  # écrite par le créateur : corrigée
    names = {"id": "random-table/nordic-names", "name": {"fr": "Noms nordiques", "en": "Nordic names"}, "category": "name",
             "rows": [{"id": "ragnhild", "label": {"fr": "Ragnhild"}}, {"id": "bjorn", "label": {"fr": "Björn"}}]}
    changed = {**RUMORS, "rows": [{"id": "x", "label": {"fr": "Réécrite par l'IA"}}]}
    stored = access.store_proposed_random_tables(agent, G, proposal(changed, SWAMP, names))
    assert stored == {"written": ["random-table/swamp", "random-table/nordic-names"],
                      "skipped_corrected": ["random-table/port-rumors"]}
    assert access.get_random_table(owner, G, "random-table/port-rumors")["rows"] == table().model_dump(exclude_none=True)["rows"]
    swamp = access.get_random_table(owner, G, "random-table/swamp")
    assert (swamp["origin"], swamp["status"], swamp["revision"], swamp["author_sub"]) == ("ai", "proposed", 1, agent.sub)
    # Relancer remplace une proposition non corrigée…
    again = access.store_proposed_random_tables(agent, G, proposal({**SWAMP, "name": {"fr": "Marais gelé"}}))
    assert again["written"] == ["random-table/swamp"]
    assert access.get_random_table(owner, G, "random-table/swamp")["revision"] == 2
    # … jamais une table corrigée par le créateur.
    access.update_random_table(owner, G, "random-table/swamp", RandomTablePatch(expected_revision=2, name={"fr": "Mon marais"}))
    assert access.store_proposed_random_tables(agent, G, proposal(SWAMP))["skipped_corrected"] == ["random-table/swamp"]
    assert access.get_random_table(owner, G, "random-table/swamp")["name"] == {"fr": "Mon marais"}
    # Une table corrigée est sautée avant tout contrôle : ses lignes proposées ne font pas échouer la proposition.
    stale = {**SWAMP, "rows": [{"id": "x", "ref": "codex:npc/nobody", "weight": 1}]}
    stale.pop("dice", None)
    assert access.store_proposed_random_tables(agent, G, proposal(stale))["skipped_corrected"] == ["random-table/swamp"]
    # Une proposition invalide n'écrit rien ; seul l'agent (scope codex:prepare) enregistre une proposition.
    bad = {**names, "id": "random-table/bad", "rows": [{"id": "a", "label": {"fr": "a"}, "range": [1, 2]}]}
    fails("validation_error", access.store_proposed_random_tables, agent, G, proposal({**names, "id": "random-table/ok"}, bad))
    fails("not_found", access.get_random_table, owner, G, "random-table/ok")
    fails("forbidden", access.store_proposed_random_tables, owner, G, proposal(names))
    fails("forbidden", access.store_proposed_random_tables, actors("service/gm-agents"), G, proposal(names))


def test_migration_22_admits_the_proposal_task(engine, actors):  # noqa: F811
    from sqlalchemy import text
    assert migrate(engine, target_version=21) == 21
    owner = actors()
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    access.create_universe(owner, UniverseCreate(id=G, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "grim"}))
    insert = text("INSERT INTO codex_universe_task (universe_id, kind, target_id, status, requested_revision, processed_revision, "
                  "reason, requested_at, updated_at) VALUES (:u, :k, :t, 'queued', 1, 0, 'created', '2026-12-17', '2026-12-17')")
    with engine.begin() as connection:
        connection.execute(insert, {"u": G, "k": "npc_portrait", "t": "npc/a"})
    fails("schema_not_initialized", access.request_random_table_proposal, owner, G)
    assert migrate(engine) == 25 and current_version(engine) == 25  # contrainte reconstruite, tâches gardées
    with engine.begin() as connection:
        connection.execute(insert, {"u": G, "k": "random_tables", "t": G})
        assert connection.execute(text("SELECT count(*) FROM codex_universe_task")).scalar() == 2


def test_rest_and_mcp_ask_and_store_a_proposal(http):  # noqa: F811
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    asked = client.post("/api/v1/universes/coast/random-tables/propose")
    assert asked.status_code == 202 and asked.json()["kind"] == "random_tables"
    again = call(client, "request_random_table_proposal", {"universe_id": "universe/coast"})
    assert not again.get("isError") and again["structuredContent"]["revision"] == 2
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    assert client.post("/api/v1/universes/coast/random-tables/propose", params={"campaign_ref": "campaign/a"}).status_code == 403
    client.headers["Authorization"] = "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})
    stored = client.post("/api/v1/universes/coast/random-tables/proposed", json={"tables": [RUMORS]})
    assert stored.status_code == 200 and stored.json() == {"written": ["random-table/port-rumors"], "skipped_corrected": []}
    mcp = call(client, "store_proposed_random_tables", {"universe_id": "universe/coast", "proposal": {"tables": [SWAMP]}})
    assert not mcp.get("isError") and mcp["structuredContent"]["written"] == ["random-table/swamp"]
    client.headers["Authorization"] = "Bearer " + token(owner.sub)
    view = client.get("/api/v1/universes/coast/random-tables/port-rumors").json()
    assert (view["origin"], view["status"]) == ("ai", "proposed")


def test_a_proposed_encounter_only_meets_creatures_of_the_universe_or_the_srd(world, actors):
    access, _, owner = world
    lore(access, owner)
    agent = preparer(actors)
    known = {**SWAMP, "id": "random-table/fjord", "rows": [
        {"id": "jarl", "ref": "codex:npc/ragnhild", "weight": 1}, {"id": "frogs", "ref": "rules:monster/giant-frog", "weight": 2},
        {"id": "more", "table": "rules:random_table/trinkets", "weight": 1}]}
    known.pop("dice")
    assert access.store_proposed_random_tables(agent, G, proposal(known))["written"] == ["random-table/fjord"]
    assert {"check": "monster/giant-frog", "edition_id": "dnd5e-srd-5.2.1"} in access.rules.calls
    for row in ({"id": "x", "ref": "codex:npc/nobody", "weight": 1},  # pas de fiche dans l'univers
                {"id": "x", "ref": "codex:location/port", "weight": 1},  # une fiche, mais pas une créature
                {"id": "x", "ref": "rules:monster/missing", "weight": 1},  # absente du SRD
                {"id": "x", "ref": "rules:equipment/rope", "weight": 1},  # pas une créature
                {"id": "x", "label": {"fr": "Un dragon de givre"}, "weight": 1}):  # créature inventée, sans fiche
        fails("validation_error", access.store_proposed_random_tables, agent, G,
              proposal({**known, "id": "random-table/other", "rows": [row]}))
    fails("not_found", access.get_random_table, owner, G, "random-table/other")
    # Hors rencontres, une ligne de texte libre reste permise (rumeurs, noms…).
    assert access.store_proposed_random_tables(agent, G, proposal(RUMORS))["written"] == ["random-table/port-rumors"]
