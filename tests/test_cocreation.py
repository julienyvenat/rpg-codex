"""CDC « Partage d'univers, monde partagé et co-création », lot 2 (PU-17 à PU-21) : contributeurs et propositions,
historique et retour en arrière, édition simultanée.

Exigences de test (CDC §13 et §7) : un contributeur ne peut pas modifier directement, et sa proposition validée apparaît ;
l'édition simultanée est visible chez les autres en moins d'une seconde."""
import json
import threading
import time

import httpx
import pytest
from rpg_kit.identity import InvalidIdentity

from rpg_codex.domain import live
from rpg_codex.domain.cocreation import HistoryRestore, PresenceUpdate
from rpg_codex.domain.pending import PendingDecision, UndoRequest
from rpg_codex.domain.schemas import EntityPatch, RelationCreate
from tests.test_access import Membership, actors, engine, failure, setup, visible  # noqa: F401 (fixtures)
from tests.test_rest import http  # noqa: F401 (fixture)

CORA, EVE = "user/cora", "user/eve"
COAST = "universe/coast"


def team(actors, membership):
    """Cora co-crée l'univers, Eve y contribue (rôles courants du hub, noms des jetons)."""
    membership.co_creators = frozenset({(CORA, COAST)})
    membership.contributors = frozenset({(EVE, COAST)})
    return (actors(CORA, campaigns={}, universes={COAST: "co_creator"}, name="Cora"),
            actors(EVE, campaigns={}, universes={COAST: "contributor"}, name="Eve"))


def test_a_contributor_never_writes_directly_and_its_validated_proposal_appears(setup, actors):
    access, membership, owner = setup
    cora, eve = team(actors, membership)
    access.create_entity(owner, visible("port"))
    context = access.studio_context(eve, COAST)
    assert context["contributor"] and context["can_propose"] and context["full_view"] and not context["can_edit"]
    assert not access.studio_context(cora, COAST)["contributor"] and access.studio_context(cora, COAST)["can_edit"]
    assert access.get_entity(eve, COAST, "location/port")["body"]["text"] == "FIELD_SECRET"  # il lit tout l'univers

    # Création et modification : des propositions, rien n'est écrit.
    created = access.create_entity(eve, visible("guild", type="faction", name={"en": "Thieves", "fr": None}))
    assert created["id"] == "faction/guild" and created["pending_change"]["status"] == "pending"
    with failure("not_found"):
        access.get_entity(owner, COAST, "faction/guild")
    changed = access.update_entity(eve, COAST, "location/port", EntityPatch(expected_revision=1, tags=["eve"]))
    assert changed["revision"] == 1 and changed["pending_change"]["status"] == "pending"
    assert access.get_entity(owner, COAST, "location/port")["tags"] == ["public"]
    pending = access.list_pending_changes(eve, COAST)["items"]
    assert [(p["operation"], p["proposed_by"], p["proposed_by_name"], p["name"]["en"]) for p in pending] == [
        ("create", EVE, "Eve", "Thieves"), ("update", EVE, "Eve", "Public name")]

    # Jamais de décision, de réglage, de révélation ni de retour en arrière par un contributeur.
    with failure("forbidden"):
        access.decide_pending_change(eve, COAST, pending[0]["id"], PendingDecision(decision="accept"))
    with failure("not_found"):
        access.reveal(eve, COAST, "location/port", "campaign/a", scope="presence")
    with failure("not_found"):
        access.grant_gm(eve, COAST, "user/other", can_edit=True)
    with failure("forbidden"):  # aucune écriture hors des propositions, ici l'annulation d'une conversation de l'IA
        access.undo_conversation(eve, COAST, UndoRequest(conversation_id="c1"))

    # Le co-créateur valide : la faction apparaît, au nom de Cora, et l'historique garde Eve.
    accepted = access.decide_pending_change(cora, COAST, pending[0]["id"], PendingDecision(decision="accept"))
    assert accepted["status"] == "accepted" and accepted["decided_by"] == CORA
    assert access.get_entity(owner, COAST, "faction/guild")["name"]["text"] == "Thieves"
    entry = access.list_history(owner, COAST, resource_id="faction/guild")["items"][0]
    assert entry["author"] == {"sub": CORA, "name": "Cora"} and entry["proposed_by"] == {"sub": EVE, "name": "Eve"}
    access.decide_pending_change(owner, COAST, pending[1]["id"], PendingDecision(decision="reject"))
    assert access.get_entity(owner, COAST, "location/port")["tags"] == ["public"]

    # Une proposition dépassée (l'id a été pris entre-temps) ne s'accepte plus.
    again = access.create_entity(eve, visible("tower"))["pending_change"]
    access.create_entity(cora, visible("tower"))
    with failure("conflict"):
        access.decide_pending_change(owner, COAST, again["id"], PendingDecision(decision="accept"))

    # Retiré par le créateur : plus rien.
    membership.contributors = frozenset()
    with failure("not_found"):
        access.create_entity(eve, visible("mill"))
    with failure("not_found"):
        access.list_history(eve, COAST)


def test_a_proposal_only_supersedes_its_own_author(setup, actors):
    access, membership, owner = setup
    cora, eve = team(actors, membership)
    membership.contributors = frozenset({(EVE, COAST), ("user/zoe", COAST)})
    zoe = actors("user/zoe", campaigns={}, universes={COAST: "contributor"})
    access.create_entity(owner, visible("port"))
    first = access.update_entity(eve, COAST, "location/port", EntityPatch(expected_revision=1, tags=["a"]))["pending_change"]
    access.update_entity(zoe, COAST, "location/port", EntityPatch(expected_revision=1, tags=["z"]))
    access.update_entity(eve, COAST, "location/port", EntityPatch(expected_revision=1, tags=["b"]))
    statuses = {p["id"]: p["status"] for p in access.list_pending_changes(owner, COAST, status=None)["items"]}
    assert statuses[first["id"]] == "superseded" and sorted(statuses.values()) == ["pending", "pending", "superseded"]


def test_history_names_authors_and_restores_an_element_as_it_was(setup, actors):
    access, membership, owner = setup
    cora, eve = team(actors, membership)
    access.create_entity(cora, visible("port"))
    access.update_entity(cora, COAST, "location/port", EntityPatch(expected_revision=1, name={"en": "Harbour", "fr": None}))
    items = access.list_history(eve, COAST)["items"]  # un contributeur lit l'historique
    assert [(i["operation"], i["author"]["name"], i["resource_id"]) for i in items] == [
        ("update", "Cora", "location/port"), ("create", "Cora", "location/port")]
    assert items[0]["before"]["name"]["en"] == "Public name" and items[0]["after"]["name"]["en"] == "Harbour"
    assert items[0]["revision"] == 2 and items[0]["restorable"]

    # Retour en arrière : la révision lue est exigée ; la restauration est une nouvelle entrée de l'historique.
    with failure("conflict"):
        access.restore_history(owner, COAST, items[0]["seq"], HistoryRestore(expected_revision=1))
    with failure("forbidden"):
        access.restore_history(eve, COAST, items[0]["seq"], HistoryRestore(expected_revision=2))
    restored = access.restore_history(owner, COAST, items[0]["seq"], HistoryRestore(expected_revision=2))
    assert restored["revision"] == 3 and access.get_entity(owner, COAST, "location/port")["name"]["text"] == "Public name"
    latest = access.list_history(owner, COAST, limit=1)["items"][0]
    assert latest["restored_from"] == items[0]["seq"] and latest["author"]["sub"] == owner.sub

    # Une suppression se défait (l'élément revient avec son id) ; une création se défait en supprimant.
    access.delete_entity(cora, COAST, "location/port", 3)
    deleted = access.list_history(owner, COAST, limit=1)["items"][0]
    assert deleted["operation"] == "delete" and deleted["after"] is None
    access.restore_history(cora, COAST, deleted["seq"], HistoryRestore(expected_revision=None))
    assert access.get_entity(owner, COAST, "location/port")["name"]["text"] == "Public name"
    created = access.list_history(owner, COAST, resource_id="location/port")["items"][-1]
    revision = access.get_entity(owner, COAST, "location/port")["revision"]
    access.restore_history(owner, COAST, created["seq"], HistoryRestore(expected_revision=revision))
    with failure("not_found"):
        access.get_entity(owner, COAST, "location/port")
    assert access.list_history(owner, COAST)["total"] == 6

    # Ni un joueur, ni un membre étranger, ni un service ; jamais l'historique d'un autre univers.
    player = actors("user/player", campaigns={"campaign/a": "player"})
    for who in (player, actors("user/stranger", campaigns={}), actors("service/gm-agents", campaigns={"campaign/a": "gm"})):
        with failure("not_found"):
            access.list_history(who, COAST)
    with failure("not_found"):
        access.restore_history(owner, "universe/island", created["seq"], HistoryRestore(expected_revision=None))


def test_campaign_versions_stay_out_of_the_history(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible("port"))
    gm = actors("user/owner", campaigns={"campaign/c": "gm"})
    access.link_campaign(gm, COAST, "campaign/c", version_from="base")
    before = access.list_history(owner, COAST)["total"]
    access.update_entity(gm, COAST, "location/port", EntityPatch(expected_revision=1, tags=["improvised"]),
                         campaign_ref="campaign/c")
    assert access.get_entity(gm, COAST, "location/port", campaign_ref="campaign/c")["tags"] == ["improvised"]
    assert access.list_history(owner, COAST)["total"] == before  # ce qui est improvisé en campagne n'y entre pas


def test_presence_tells_who_edits_what_and_requires_the_full_view(setup, actors):
    access, membership, owner = setup
    cora, eve = team(actors, membership)
    people = access.announce_presence(cora, COAST, PresenceUpdate(resource_id="location/port"))["people"]
    assert people == [{"sub": CORA, "name": "Cora", "resource_id": "location/port"}]
    people = access.announce_presence(eve, COAST, PresenceUpdate(resource_id="location/port"))["people"]
    assert [p["name"] for p in people] == ["Cora", "Eve"]
    assert access.announce_presence(eve, COAST, PresenceUpdate(resource_id="leave"))["people"] == people[:1]
    with failure("validation_error"):
        access.announce_presence(cora, COAST, PresenceUpdate(resource_id="../etc"))
    for who in (actors("user/player", campaigns={"campaign/a": "player"}), actors("user/stranger", campaigns={})):
        with failure("not_found"):
            access.announce_presence(who, COAST, PresenceUpdate(resource_id=None))
    access.announce_presence(cora, COAST, PresenceUpdate(resource_id="leave"))


@pytest.mark.parametrize("claims", [{"universes": {COAST: "owner"}}, {"name": 3}, {"name": "x" * 101}, {"name": "a\nb"},
                                    {"name": ""}])
def test_malformed_role_or_name_claims_invalidate_the_token(actors, claims):
    with pytest.raises(InvalidIdentity):
        actors(CORA, campaigns={}, **claims)


def test_rest_contributor_proposes_with_202_and_cannot_decide_nor_restore(http):
    client, token, access, membership, owner = http
    membership.contributors = frozenset({(EVE, COAST)})
    contributor = {"Authorization": "Bearer " + token(EVE, campaigns={}, universes={COAST: "contributor"}, name="Eve")}
    created = client.post("/api/v1/universes/coast/entities", headers=contributor,
                          json=visible("guild", type="faction").model_dump())
    assert created.status_code == 202, created.text
    change = created.json()["pending_change"]
    assert client.get("/api/v1/universes/coast/entities/faction/guild").status_code == 404
    decision = client.post("/api/v1/universes/coast/pending-changes/" + change["id"].split("/")[1] + "/decision",
                           headers=contributor, json={"decision": "accept"})
    assert decision.status_code == 403
    assert client.post("/api/v1/universes/coast/pending-changes/" + change["id"].split("/")[1] + "/decision",
                       json={"decision": "accept"}).status_code == 200
    assert client.get("/api/v1/universes/coast/entities/faction/guild").status_code == 200
    history = client.get("/api/v1/universes/coast/history", headers=contributor).json()
    seq = history["items"][0]["seq"]
    assert history["items"][0]["proposed_by"]["name"] == "Eve"
    assert client.post(f"/api/v1/universes/coast/history/{seq}/restore", headers=contributor,
                       json={"expected_revision": 1}).status_code == 403
    assert client.post(f"/api/v1/universes/coast/history/{seq}/restore", json={"expected_revision": 1}).status_code == 200
    assert client.get("/api/v1/universes/coast/entities/faction/guild").status_code == 404
    assert client.get("/api/v1/universes/coast/history", params={"unknown": 1}).status_code == 422


@pytest.fixture
def server(http):
    """Le codex servi pour de vrai (uvicorn) : le flux SSE arrive au fil de l'eau, comme dans le Studio."""
    import uvicorn
    client = http[0]
    config = uvicorn.Config(client.app, host="127.0.0.1", port=0, lifespan="off", log_config=None, access_log=False)
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    for _ in range(200):
        if instance.started:
            break
        time.sleep(0.05)
    port = instance.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", http
    instance.should_exit = True
    thread.join(10)


def test_simultaneous_editing_is_seen_by_the_others_in_less_than_a_second(server):
    origin, (client, token, access, membership, owner) = server
    membership.co_creators = frozenset({(CORA, COAST)})
    cora = {"Authorization": "Bearer " + token(CORA, campaigns={}, universes={COAST: "co_creator"}, name="Cora")}
    assert client.post("/api/v1/universes/coast/entities", json=visible("port").model_dump()).status_code == 201
    events, ready = [], threading.Event()

    def listen():
        with httpx.stream("GET", origin + "/api/v1/universes/coast/live", headers=cora, timeout=10) as response:
            assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
            for line in response.iter_lines():
                if line.startswith("data: "):
                    events.append((time.monotonic(), json.loads(line[6:])))
                    ready.set()
                    if len(events) >= 3:
                        return
    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    assert ready.wait(5) and events[0][1]["type"] == "ready"

    # Le créateur ouvre l'élément, puis l'enregistre : Cora voit qui modifie quoi, puis la nouvelle révision.
    sent = time.monotonic()
    assert client.post("/api/v1/universes/coast/presence", json={"resource_id": "location/port"}).status_code == 200
    saved = time.monotonic()
    assert client.patch("/api/v1/universes/coast/entities/location/port",
                        json={"expected_revision": 1, "tags": ["moved"]}).status_code == 200
    listener.join(5)
    assert [event["type"] for _, event in events] == ["ready", "presence", "change"]
    presence, change = events[1], events[2]
    assert presence[1]["people"] == [{"sub": "user/owner", "name": None, "resource_id": "location/port"}]
    assert change[1] == {"type": "change", "seq": change[1]["seq"], "resource_id": "location/port", "resource_kind": "entity",
                         "operation": "update", "revision": 2, "by": {"sub": "user/owner", "name": None}}
    assert presence[0] - sent < 1 and change[0] - saved < 1  # PU-18 : moins d'une seconde
    # PU-21 : Cora, qui avait la révision 1 ouverte, ne l'écrase pas sans voir la version de l'autre.
    stale = client.patch("/api/v1/universes/coast/entities/location/port", headers=cora,
                         json={"expected_revision": 1, "tags": ["mine"]})
    assert stale.status_code == 409
    live.HUB.announce(COAST, "user/owner", None, "leave")


def test_live_stream_refuses_players_and_strangers(http):
    client, token, access, membership, owner = http
    for headers in ({"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})},
                    {"Authorization": "Bearer " + token("user/stranger", campaigns={})}):
        assert client.get("/api/v1/universes/coast/live", headers=headers).status_code == 404


def test_a_removed_member_loses_the_live_stream_even_in_a_busy_universe(server, monkeypatch):
    """La revérification du flux a une échéance fixe : des événements continus ne la repoussent pas."""
    from rpg_codex.api import routes
    monkeypatch.setattr(routes, "LIVE_KEEPALIVE", 0.5)
    origin, (client, token, access, membership, owner) = server
    membership.co_creators = frozenset({(CORA, COAST)})
    cora = {"Authorization": "Bearer " + token(CORA, campaigns={}, universes={COAST: "co_creator"}, name="Cora")}
    closed, opened = threading.Event(), threading.Event()

    def listen():
        with httpx.stream("GET", origin + "/api/v1/universes/coast/live", headers=cora, timeout=10) as response:
            for line in response.iter_lines():
                if line.startswith("data: "):
                    opened.set()
        closed.set()
    threading.Thread(target=listen, daemon=True).start()
    assert opened.wait(5)
    membership.co_creators = frozenset()  # retirée par le créateur
    deadline = time.monotonic() + 5
    while not closed.is_set() and time.monotonic() < deadline:
        client.post("/api/v1/universes/coast/presence", json={"resource_id": "location/port" if int(time.monotonic() * 10) % 2
                                                              else None})
        time.sleep(0.1)
    assert closed.is_set()
    live.HUB.announce(COAST, "user/owner", None, "leave")


def test_one_member_cannot_fill_the_live_slots_of_a_universe():
    import asyncio
    hub, loop = live.LiveHub(), asyncio.new_event_loop()
    try:
        mine = [hub.subscribe("universe/x", loop, "user/a") for _ in range(live.MAX_PER_MEMBER)]
        assert all(mine) and hub.subscribe("universe/x", loop, "user/a") is None and not hub.room("universe/x", "user/a")
        assert hub.room("universe/x", "user/b") and hub.subscribe("universe/x", loop, "user/b") is not None
        hub.unsubscribe(mine[0])
        assert hub.room("universe/x", "user/a")
    finally:
        loop.close()


def test_a_proposed_creation_on_a_reserved_id_is_stale(setup, actors):
    access, membership, owner = setup
    cora, eve = team(actors, membership)
    proposal = access.create_entity(eve, visible("tower"))["pending_change"]
    access.create_entity(cora, visible("tower"))
    access.delete_entity(cora, COAST, "location/tower", 1)  # l'id reste réservé, jamais réutilisé
    assert access.list_pending_changes(owner, COAST)["items"][0]["stale"] is True
    with failure("conflict"):
        access.decide_pending_change(owner, COAST, proposal["id"], PendingDecision(decision="accept"))
