"""Monde partagé, lot 3 (CDC « Partage d'univers, monde partagé et co-création », PU-5 à PU-12, §13).

Deux campagnes vivent dans le même monde : un événement validé par le MJ de la campagne A arrive, à la séance suivante,
chez le MJ de la campagne B avec la rumeur pour ses joueurs ; deux groupes qui tuent le même PNJ la même semaine font
remonter un conflit au créateur ; un MJ joueur dans une autre campagne n'y voit que la vue joueur.
"""
import pytest

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_rest import http  # noqa: F401

U = "universe/realm"
A, B = "campaign/north", "campaign/south"
W = "world/one"
DRAGON = {"title": "The northern dragon is dead", "summary": "The party of the north slew Vorgath in its lair.",
          "rumor": "Travellers say the great dragon of the north has fallen.", "resource_ids": ["npc/dragon"]}


def entity(owner, access, id, type, data=None, **fields):
    access.create_entity(owner, EntityCreate(id=id, universe_id=U, type=type, name={"en": id, "fr": id},
                                             data=data or {}, **fields))


@pytest.fixture
def world(engine, actors):
    """Univers à deux campagnes de MJ différents (le créateur, un ami qui a reçu l'univers), reliées au même monde ; le MJ IA de chacune est délégué."""
    migrate(engine)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors(campaigns={A: "gm"})
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                 name={"en": "Realm", "fr": "Royaume"}))
    entity(owner, access, "npc/dragon", "npc")
    entity(owner, access, "location/north", "location")
    entity(owner, access, "scenario/hunt", "scenario")  # gitleaks:allow (identifiant de test, pas un secret)
    access.link_campaign(owner, U, A, version_from="base")
    access.set_sharing(owner, U, "people")  # Bob a reçu l'univers et le fait jouer à son groupe (lot 0)
    access.add_share_recipient(owner, U, "user/bob")
    bob = actors("user/bob", campaigns={B: "gm", A: "player"})  # MJ de B, joueur dans A
    access.link_campaign(bob, U, B, version_from="base")
    access.set_world(owner, U, W, "Shared realm")
    for campaign in (A, B):
        access.link_world_campaign(owner, U, W, campaign)
    access.grant_service(owner, U, "service/gm-agents", A, ["read"])  # comme le hub au lancement de la partie
    access.grant_service(bob, U, "service/gm-agents", B, ["read"])
    return access, owner, bob


def ai(actors, campaign):
    return actors("service/gm-agents", campaigns={campaign: "gm"})


def test_event_validated_in_a_reaches_b_at_its_next_session(world, actors):
    access, owner, bob = world
    proposed = access.propose_world_events(ai(actors, A), U, campaign_ref=A, proposals=[
        {**DRAGON, "resource_ids": ["npc/dragon", "scenario/hunt", "npc/unknown"], "origin_key": "ai/fact/dragon-dead"}])
    event = proposed["created"][0]
    assert event["status"] == "proposed" and event["resource_ids"] == ["npc/dragon"]  # jamais un scénario (PU-5)
    # Proposé, il ne sort pas de la campagne A : ni chez B, ni chez le créateur (PU-12).
    assert access.world_news(bob, U, campaign_ref=B)["items"] == []
    assert access.world_conflicts(owner, U)["items"] == []
    assert [e["id"] for e in access.world_events(bob, U, campaign_ref=B)["items"]] == []
    # Même proposition reçue deux fois (même entrée de mémoire) : rien de nouveau.
    again = access.propose_world_events(ai(actors, A), U, campaign_ref=A, proposals=[{**DRAGON, "origin_key": "ai/fact/dragon-dead"}])
    assert again == {"created": [], "skipped": ["ai/fact/dragon-dead"]}
    # Le MJ IA propose, seul le MJ humain valide (PU-9).
    with failure("forbidden"):
        access.validate_world_event(ai(actors, A), U, event["id"], campaign_ref=A, decision="official")
    official = access.validate_world_event(owner, U, event["id"], campaign_ref=A, decision="official",
                                           rumor="Bards sing that the dragon of the north is no more.")
    assert official["status"] == "official" and official["seq"] == 1

    # Séance suivante de B : son MJ IA lit la nouvelle, puis la marque comme vue.
    news = access.world_news(ai(actors, B), U, campaign_ref=B)
    assert news["upto_seq"] == 1 and len(news["items"]) == 1
    item = news["items"][0]
    assert item["rumor"] == "Bards sing that the dragon of the north is no more." and item["origin"] == "other"
    assert item["summary"] == DRAGON["summary"] and item["resource_ids"] == ["npc/dragon"]
    assert "origin_campaign_ref" not in item  # la campagne d'origine reste à elle
    access.mark_world_news_seen(ai(actors, B), U, campaign_ref=B, upto_seq=news["upto_seq"])
    assert access.world_news(bob, U, campaign_ref=B)["items"] == []
    # La chronique du monde garde l'événement, pour les deux MJ ; A ne reçoit pas sa propre nouvelle.
    assert [e["status"] for e in access.world_events(bob, U, campaign_ref=B)["items"]] == ["official"]
    assert access.world_news(owner, U, campaign_ref=A)["items"] == []


def test_conflict_goes_up_to_the_creator(world, actors):
    access, owner, bob = world
    first = access.propose_world_events(owner, U, campaign_ref=A, proposals=[DRAGON])["created"][0]
    second = access.propose_world_events(bob, U, campaign_ref=B, proposals=[
        {**DRAGON, "title": "The southern party killed the dragon"}])["created"][0]
    access.validate_world_event(owner, U, first["id"], campaign_ref=A, decision="official")
    # B valide sans avoir vu la nouvelle de A : même PNJ tué la même semaine.
    clash = access.validate_world_event(bob, U, second["id"], campaign_ref=B, decision="official")
    assert clash["status"] == "conflict" and clash["seq"] is None
    assert access.world_news(owner, U, campaign_ref=A)["items"] == []  # rien ne part avant que le créateur tranche
    report = access.world_conflicts(owner, U)
    assert report["conflicts"] == 1
    listed = next(e for e in report["items"] if e["id"] == second["id"])
    assert listed["origin_campaign_ref"] == B and listed["conflict_with"] == [first["id"]]
    assert access.list_worlds(owner, U)["items"] == [{"world_id": W, "name": "Shared realm", "campaigns": [A, B], "conflicts": 1}]
    with failure("not_found"):
        access.resolve_world_event(bob, U, second["id"], "official")  # seul le créateur tranche
    resolved = access.resolve_world_event(owner, U, second["id"], "official",
                                          summary="Wounded by the north, the dragon was finished by the south.")
    assert resolved["status"] == "official" and resolved["seq"] == 2
    assert [e["summary"] for e in access.world_news(owner, U, campaign_ref=A)["items"]] == [
        "Wounded by the north, the dragon was finished by the south."]
    # Une nouvelle déjà vue n'est plus un conflit : B a vu la mort du dragon avant de valider la suite.
    access.mark_world_news_seen(bob, U, campaign_ref=B, upto_seq=2)
    later = access.propose_world_events(bob, U, campaign_ref=B, proposals=[{**DRAGON, "title": "Dragon hoard found"}])
    assert access.validate_world_event(bob, U, later["created"][0]["id"], campaign_ref=B,
                                       decision="official")["status"] == "official"


def test_gm_who_plays_in_another_campaign_only_gets_the_player_view(world, actors):
    access, owner, bob = world
    access.propose_world_events(owner, U, campaign_ref=A, proposals=[{**DRAGON, "summary": "Secret: the king paid us."}])
    # Bob est MJ de B mais joueur dans A : rien du monde partagé de A, ni ses propositions, ni ses nouvelles.
    for call in (lambda: access.world_events(bob, U, campaign_ref=A), lambda: access.world_news(bob, U, campaign_ref=A),
                 lambda: access.propose_world_events(bob, U, campaign_ref=A, proposals=[DRAGON])):
        with failure("not_found"):
            call()
    for hidden in ("npc/dragon", "scenario/hunt"):  # vue joueur : ni scénario ni élément MJ non révélé (PU-6)
        with failure("not_found"):
            access.get_entity(bob, U, hidden, campaign_ref=A)
    # Le créateur lui-même ne lit pas les propositions d'une campagne dont il n'est pas MJ (PU-12).
    with failure("not_found"):
        access.world_events(owner, U, campaign_ref=B)
    # Un joueur de B : rien non plus.
    player = actors("user/pat", campaigns={B: "player"})
    with failure("not_found"):
        access.world_news(player, U, campaign_ref=B)


def test_dismissed_and_unlinked_proposals_never_leave_the_campaign(world, actors):
    access, owner, bob = world
    event = access.propose_world_events(owner, U, campaign_ref=A, proposals=[DRAGON])["created"][0]
    dismissed = access.validate_world_event(owner, U, event["id"], campaign_ref=A, decision="dismissed")
    assert dismissed["status"] == "dismissed"
    with failure("conflict"):
        access.validate_world_event(owner, U, event["id"], campaign_ref=A, decision="official")
    assert access.world_conflicts(owner, U)["items"] == []
    pending = access.propose_world_events(bob, U, campaign_ref=B, proposals=[DRAGON])["created"][0]
    access.unlink_world_campaign(owner, U, W, B)
    with failure("not_found"):
        access.world_news(bob, U, campaign_ref=B)
    access.link_world_campaign(owner, U, W, B)
    assert [e for e in access.world_events(bob, U, campaign_ref=B)["items"] if e["id"] == pending["id"]] == []


def test_settings_stay_with_the_creator(world, actors):
    access, owner, bob = world
    with failure("not_found"):
        access.set_world(bob, U, "world/mine", "Mine")
    with failure("not_found"):
        access.link_world_campaign(bob, U, W, B)
    with failure("not_found"):
        access.list_worlds(bob, U)
    access.set_world(owner, U, "world/two", "Other")
    with failure("conflict"):
        access.link_world_campaign(owner, U, "world/two", A)  # une campagne vit dans un seul monde
    with failure("not_found"):
        access.link_world_campaign(owner, U, W, "campaign/unknown")
    # Le MJ IA délégué en lecture seule (le hub ne lui accorde que `read`) propose avec le scope codex:write de son jeton.
    access.grant_service(bob, U, "service/gm-agents", B, ["read"])
    assert access.propose_world_events(ai(actors, B), U, campaign_ref=B, proposals=[DRAGON])["created"]
    reader = actors("service/gm-agents", campaigns={B: "gm"}, scopes=["codex:read"])
    with failure("forbidden"):
        access.propose_world_events(reader, U, campaign_ref=B, proposals=[DRAGON])
    assert access.world_news(reader, U, campaign_ref=B)["items"] == []
    access.revoke_service(bob, U, "service/gm-agents", B)
    with failure("not_found"):
        access.world_news(ai(actors, B), U, campaign_ref=B)  # sans délégation pour la campagne : rien


def test_rest_and_mcp_round_trip(http):
    """Créateur (REST), MJ IA de la campagne A (MCP), MJ humain de A puis de B (REST)."""
    from tests.test_mcp import call
    from tests.test_access import visible
    client, token, access, membership, owner = http
    access.create_entity(owner, visible("dragon", type="npc"))
    assert client.put("/api/v1/universes/coast/worlds/one", json={"name": "Shared coast"}).status_code == 200
    for ref in ("campaign/a", "campaign/b"):
        assert client.post("/api/v1/universes/coast/worlds/one/campaigns", json={"campaign_ref": ref}).status_code == 201
    access.grant_service(owner, "universe/coast", "service/gm-agents", "campaign/a", ["read"])
    gm_a = "Bearer " + client.headers["Authorization"].split()[1]
    client.headers["Authorization"] = "Bearer " + token("service/gm-agents", campaigns={"campaign/a": "gm"})
    assert call(client, "get_world_news", {"universe_id": "universe/coast", "campaign_ref": "campaign/a"})[
        "structuredContent"]["items"] == []
    proposed = call(client, "propose_world_events", {"universe_id": "universe/coast", "campaign_ref": "campaign/a",
                                                     "proposals": [{**DRAGON, "origin_key": "ai/fact/dragon"}]})
    event_id = proposed["structuredContent"]["created"][0]["id"]
    client.headers["Authorization"] = gm_a
    hex_id = event_id.removeprefix("event/")
    r = client.post(f"/api/v1/universes/coast/world/events/{hex_id}/validate?campaign_ref=campaign/a",
                    json={"decision": "official", "title": "Dragon slain"})
    assert r.status_code == 200 and r.json()["status"] == "official", r.text
    news = client.get("/api/v1/universes/coast/world/news?campaign_ref=campaign/b").json()
    assert [item["title"] for item in news["items"]] == ["Dragon slain"]
    assert client.post("/api/v1/universes/coast/world/news/seen?campaign_ref=campaign/b",
                       json={"upto_seq": news["upto_seq"]}).json()["seen_seq"] == 1
    assert client.get("/api/v1/universes/coast/worlds").json()["items"][0]["campaigns"] == ["campaign/a", "campaign/b"]
    assert client.get("/api/v1/universes/coast/world-events").json()["conflicts"] == 0
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/b": "player"})
    assert client.get("/api/v1/universes/coast/world/news?campaign_ref=campaign/b").status_code == 404
    assert client.get("/api/v1/universes/coast/worlds").status_code == 404


def test_a_pending_conflict_of_another_campaign_never_shows(world, actors):
    """Revue : un événement en conflit n'est pas publié ; la validation d'une autre campagne ne doit pas le trahir."""
    access, owner, bob = world
    first = access.propose_world_events(owner, U, campaign_ref=A, proposals=[DRAGON])["created"][0]
    second = access.propose_world_events(bob, U, campaign_ref=B, proposals=[DRAGON])["created"][0]
    access.validate_world_event(owner, U, first["id"], campaign_ref=A, decision="official")
    assert access.validate_world_event(bob, U, second["id"], campaign_ref=B, decision="official")["status"] == "conflict"
    later = access.propose_world_events(owner, U, campaign_ref=A, proposals=[{**DRAGON, "title": "Hoard"}])["created"][0]
    assert access.validate_world_event(owner, U, later["id"], campaign_ref=A, decision="official")["status"] == "official"


def test_current_gm_role_is_checked_even_for_reading(world, actors):
    """Revue : le hub retire au créateur son rôle de MJ de A ; son jeton encore valide ne lit plus les propositions."""
    access, owner, bob = world
    access.propose_world_events(owner, U, campaign_ref=A, proposals=[DRAGON])
    access.membership.denied.add((owner.sub, A))
    with failure("forbidden"):
        access.world_events(owner, U, campaign_ref=A)


def test_the_ai_gm_writes_with_the_single_scope_its_tool_asks_for(world, actors):
    """gm-agents demande au hub un jeton par outil, avec le seul scope de l'outil (`codex:write` pour proposer et marquer
    les nouvelles vues, `codex:read` pour les lire), comme pour toute autre écriture du codex."""
    access, owner, bob = world
    writer = actors("service/gm-agents", campaigns={A: "gm"}, scopes=["codex:write"])
    event = access.propose_world_events(writer, U, campaign_ref=A, proposals=[DRAGON])["created"][0]
    access.validate_world_event(owner, U, event["id"], campaign_ref=A, decision="official")
    reader = actors("service/gm-agents", campaigns={B: "gm"}, scopes=["codex:read"])
    news = access.world_news(reader, U, campaign_ref=B)
    assert [item["id"] for item in news["items"]] == [event["id"]]
    marker = actors("service/gm-agents", campaigns={B: "gm"}, scopes=["codex:write"])
    assert access.mark_world_news_seen(marker, U, campaign_ref=B, upto_seq=news["upto_seq"])["seen_seq"] == news["upto_seq"]
    assert access.world_news(reader, U, campaign_ref=B)["items"] == []
    with failure("forbidden"):  # lire reste réservé au scope de lecture
        access.world_news(marker, U, campaign_ref=B)
    with failure("forbidden"):  # marquer reste une écriture
        access.mark_world_news_seen(reader, U, campaign_ref=B, upto_seq=news["upto_seq"])
    other = access.propose_world_events(marker, U, campaign_ref=B, proposals=[DRAGON])["created"][0]
    with failure("forbidden"):  # le MJ IA propose, seul un MJ humain valide, quel que soit le scope
        access.validate_world_event(marker, U, other["id"], campaign_ref=B, decision="official")
