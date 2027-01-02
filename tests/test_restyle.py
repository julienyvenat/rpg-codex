"""Changement de style : choix des images à regénérer (CDC « Direction artistique par univers », lot 4 : DAU-13 à DAU-15,
§7 Coût et charge GPU)."""
import hashlib
import json

import httpx
import pytest
from sqlmodel import select

from rpg_codex.core.media import MediaMaps, PreparedMedia
from rpg_codex.domain.art_direction import ArtDirectionSet
from rpg_codex.domain.models import NpcIdentity, PreparationRequest, PreparedElement, UniverseMap, UniverseTask
from rpg_codex.domain.preparation import element_id
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.restyle import SECONDS_PER_IMAGE, Regenerate
from tests.test_access import actors, engine, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_art_direction import COAST
from tests.test_maps import png
from tests.test_pregens import rules_pregen, scenario
from tests.test_rest import http  # noqa: F401


def ref(n):
    return f"media:asset/{n:08x}-0000-4000-8000-000000000000"


OLD, NEW = 1, 2  # révisions de fiche avec lesquelles les images ont été faites


class Revisions:
    """rpg-media : révision de fiche par asset (DAU-8)."""
    def __init__(self, used=None):
        self.used, self.calls, self.fail = dict(used or {}), [], False

    def __call__(self, universe_id, refs):
        self.calls.append((universe_id, list(refs)))
        if self.fail:
            raise DomainError("service_unavailable")
        return {value: self.used.get(value) for value in refs}


class MapMedia:
    def __init__(self):
        self.submitted, self.results = [], {}

    def submit_map(self, owner_sub, universe_id, prompt, *, width, height, lang="en", style_id="style/world-map"):
        self.submitted.append((owner_sub, universe_id, prompt, width, height, style_id))
        return "media:job/00000000-0000-4000-8000-%012d" % len(self.submitted)

    def map_result(self, owner_sub, universe_id, job_ref):
        return self.results.get(job_ref)


def write(access, rows):
    with access.repository.transaction() as session:
        for row in rows:
            session.merge(row)  # la tâche d'image d'un lieu existe dès sa création


@pytest.fixture
def universe(setup):  # noqa: F811
    """Un univers et une image de chaque sorte : portrait généré confirmé, portrait importé confirmé, portrait seulement
    candidat, image de lieu, image de scène (et sa carte de rencontre corrigée à la main), cartes générées (une avec murs),
    carte importée, portrait de prêt-à-jouer."""
    access, _, owner = setup
    data = {"act": {"scenario_id": "scenario/light", "position": 0}, "scene": {"act_id": "act/arrival", "position": 0}}
    access.create_entity(owner, scenario(rules_pregen(portrait_asset=ref(99))))
    for slug, type in (("keeper", "npc"), ("sailor", "npc"), ("ghost", "npc"), ("port", "location"), ("arrival", "act"),
                       ("storm", "scene")):
        access.create_entity(owner, visible(slug, type=type, data=data.get(type, {})))
    access.set_art_direction(owner, COAST, ArtDirectionSet())
    access.set_art_direction(owner, COAST, ArtDirectionSet(expected_revision=1))  # révision courante : 2
    generated = lambda n: {"id": "c1", "asset_ref": ref(n), "prompt": "A stern keeper", "seed": 1}
    main, encounter = element_id("scene/storm", "image", "main"), element_id("scene/storm", "image", "encounter/reef")
    image = png(64, 32)
    card = lambda slug, n, **extra: UniverseMap(
        id=f"map/{slug}", universe_id=COAST, name={"en": slug}, source="generated", mime="image/png", width=64, height=32,
        sha256=hashlib.sha256(image).hexdigest(), image=image, origin={"prompt": f"{slug} map", "asset_ref": ref(n)}, **extra)
    done = lambda kind, target: UniverseTask(universe_id=COAST, kind=kind, target_id=target, status="ready",
                                             requested_revision=1, processed_revision=1)
    write(access, [
        *(done(kind, f"npc/{slug}") for slug in ("keeper", "sailor", "ghost") for kind in ("npc_portrait", "npc_voice")),
        NpcIdentity(universe_id=COAST, owner_id="npc/keeper", portrait={"candidates": [], "confirmed": generated(1)}),
        NpcIdentity(universe_id=COAST, owner_id="npc/sailor", portrait={"candidates": [], "confirmed": {
            "id": "c1", "asset_ref": ref(2), "title": "Import du créateur"}}),
        NpcIdentity(universe_id=COAST, owner_id="npc/ghost", portrait={"candidates": [generated(3), {**generated(4), "id": "c2"}]}),
        UniverseTask(universe_id=COAST, kind="location_image", target_id="location/port", status="ready", requested_revision=1,
                     processed_revision=1, result={"assets": [ref(5)], "prompt": "Harbor"}),
        PreparedElement(id=main, universe_id=COAST, owner_id="scene/storm", kind="image", key="main", status="ready",
                        media={"assets": [ref(6)]}, author_sub="service/gm-agents", source_hash="x" * 64),
        PreparedElement(id=encounter, universe_id=COAST, owner_id="scene/storm", kind="image", key="encounter/reef",
                        status="ready", media={"assets": [ref(7)], "replaced": True}, origin="creator", corrected=True,
                        author_sub=owner.sub),
        card("world", 8, level="world", world=True),
        card("cave", 9, walls=[{"c": [0.1, 0.1, 0.9, 0.1]}]),
        UniverseMap(id="map/drawn", universe_id=COAST, name={"en": "drawn"}, source="png", mime="image/png", width=64,
                    height=32, sha256=hashlib.sha256(image).hexdigest(), image=image, origin={"filename": "drawn.png"}),
    ])
    # Tout a été fait avec la révision 1, sauf l'image du lieu, déjà au style courant.
    revisions = Revisions({ref(n): {"revision": OLD, "source": "universe", "precision_revision": None} for n in range(1, 10)})
    revisions.used[ref(5)] = {"revision": NEW, "source": "universe", "precision_revision": None}
    access.media = MapMedia()
    return access, owner, revisions, {"main": main, "encounter": encounter}


def listing(access, owner, revisions, **kw):
    return access.art_direction_images(owner, COAST, revisions=revisions, **kw)


def test_the_studio_lists_the_universe_images_with_their_previous_style_marker(universe):
    access, owner, revisions, ids = universe
    seen = listing(access, owner, revisions)
    items = {item["id"]: item for item in seen["items"]}
    assert seen["revision"] == NEW and seen["revisions_known"] is True
    assert set(items) == {"npc_portrait:npc/keeper", "npc_portrait:npc/sailor", "npc_portrait:npc/ghost",
                          "location_image:location/port", f"scene_image:{ids['main']}", f"scene_image:{ids['encounter']}",
                          "map:map/world", "map:map/cave"}
    # Portraits des prêts-à-jouer (joueurs, lot 5), carte importée : jamais listés ; aucune référence media ne sort.
    assert ref(99) not in str(seen) and "map/drawn" not in str(seen) and "media:asset" not in str(seen)
    assert revisions.calls == [(COAST, sorted(ref(n) for n in range(1, 10) if n != 3))]
    assert items["location_image:location/port"]["previous_style"] is False
    assert all(item["previous_style"] for key, item in items.items() if key != "location_image:location/port")
    assert items["npc_portrait:npc/ghost"]["image"] == "identities/npc/ghost/media/portrait/c2"  # dernier candidat
    assert items["npc_portrait:npc/keeper"]["image"] == "identities/npc/keeper/media/portrait/confirmed"
    assert items["map:map/world"]["image"] == "maps/world/image"
    corrected = {key for key, item in items.items() if item["corrected"]}
    assert corrected == {"npc_portrait:npc/sailor", f"scene_image:{ids['encounter']}", "map:map/cave"}
    assert seen["all_previous"] == {"count": 4, "estimated_seconds": 4 * SECONDS_PER_IMAGE,
                                   "seconds_per_image": SECONDS_PER_IMAGE}


def test_a_changed_precision_marks_the_image_of_its_element(universe):
    from rpg_codex.domain.art_direction import StylePrecisionSet
    access, owner, revisions, _ = universe
    access.set_style_precision(owner, COAST, "location/port", StylePrecisionSet(mode="complete", text={"fr": "Brume rouge"}))
    port = next(item for item in listing(access, owner, revisions)["items"] if item["target_id"] == "location/port")
    assert (port["previous_style"], port["precision_changed"], port["selected_by_all"]) == (False, True, True)
    revisions.used[ref(5)] = {"revision": NEW, "source": "universe", "precision_revision": 1}
    port = next(item for item in listing(access, owner, revisions)["items"] if item["target_id"] == "location/port")
    assert (port["precision_changed"], port["selected_by_all"]) == (False, False)


def test_only_the_checked_images_are_relaunched_through_the_queues(universe):
    access, owner, revisions, ids = universe
    done = access.regenerate_art_direction_images(owner, COAST, Regenerate(
        ids=["npc_portrait:npc/keeper", f"scene_image:{ids['main']}", "map:map/world"]), revisions=revisions)
    assert done["launched"] == ["npc_portrait:npc/keeper", f"scene_image:{ids['main']}", "map:map/world"]
    assert done["skipped"] == []
    with access.repository.transaction() as session:
        tasks = {(row.kind, row.target_id): row for row in session.exec(select(UniverseTask))}
        assert tasks[("npc_portrait", "npc/keeper")].reason == "restyle"
        assert tasks[("npc_portrait", "npc/ghost")].reason != "restyle" != tasks[("location_image", "location/port")].reason
        assert {row.owner_id for row in session.exec(select(PreparationRequest)) if row.reason == "restyle"} == {"scene/storm"}
        main = session.get(PreparedElement, (ids["main"], COAST))
        assert (main.status, main.source_hash) == ("in_progress", None)
        assert session.get(PreparedElement, (ids["encounter"], COAST)).status == "ready"
    assert access.media.submitted == [(owner.sub, COAST, "world map", 64, 32, "style/world-map")]
    # Déjà en cours : une seconde demande ne relance rien.
    again = access.regenerate_art_direction_images(owner, COAST, Regenerate(
        ids=["npc_portrait:npc/keeper", f"scene_image:{ids['main']}", "map:map/world"]), revisions=revisions)
    assert again["launched"] == [] and {item["reason"] for item in again["skipped"]} == {"pending"}
    assert len(access.media.submitted) == 1


def test_regenerate_all_skips_the_images_corrected_by_hand_unless_checked(universe):
    """DAU-15 : une image corrigée à la main ne repart jamais sans sa case, même avec « Tout regénérer »."""
    access, owner, revisions, ids = universe
    done = access.regenerate_art_direction_images(owner, COAST, Regenerate(all_previous=True), revisions=revisions)
    assert sorted(done["launched"]) == sorted(["npc_portrait:npc/keeper", "npc_portrait:npc/ghost",
                                               f"scene_image:{ids['main']}", "map:map/world"])
    with access.repository.transaction() as session:
        tasks = {(row.kind, row.target_id) for row in session.exec(select(UniverseTask)) if row.reason == "restyle"}
        assert ("npc_portrait", "npc/sailor") not in tasks and ("location_image", "location/port") not in tasks
        encounter = session.get(PreparedElement, (ids["encounter"], COAST))
        assert (encounter.corrected, encounter.status) == (True, "ready")
    assert [call[2] for call in access.media.submitted] == ["world map"]  # pas la carte aux murs
    checked = access.regenerate_art_direction_images(owner, COAST, Regenerate(
        ids=[f"scene_image:{ids['encounter']}", "npc_portrait:npc/sailor", "map:map/cave"], all_previous=True),
        revisions=revisions)
    assert sorted(checked["launched"]) == sorted([f"scene_image:{ids['encounter']}", "npc_portrait:npc/sailor", "map:map/cave"])
    with access.repository.transaction() as session:
        encounter = session.get(PreparedElement, (ids["encounter"], COAST))
        assert (encounter.corrected, encounter.status) == (False, "in_progress")


def test_without_media_revisions_nothing_is_marked_nor_relaunched_by_regenerate_all(universe):
    access, owner, revisions, _ = universe
    revisions.fail = True
    seen = listing(access, owner, revisions)
    assert seen["revisions_known"] is False and seen["all_previous"]["count"] == 0
    assert {item["previous_style"] for item in seen["items"]} == {None}
    done = access.regenerate_art_direction_images(owner, COAST, Regenerate(all_previous=True), revisions=revisions)
    assert done["launched"] == []
    assert listing(access, owner, None)["revisions_known"] is False


def test_player_portraits_are_never_regenerated_by_this_screen(universe):
    """Lot 5 : le portrait d'un joueur lui est proposé, jamais remplacé d'ici."""
    access, owner, revisions, _ = universe
    for wrong in ("portrait:character/mara", "pregen:scenario/light", "npc_portrait:character/mara"):
        try:
            done = access.regenerate_art_direction_images(owner, COAST, Regenerate.model_construct(ids=[wrong]),
                                                          revisions=revisions)
        except ValueError:
            continue
        assert done["launched"] == [] and done["skipped"] == [{"id": wrong, "reason": "not_found"}]
    everything = access.regenerate_art_direction_images(owner, COAST, Regenerate(all_previous=True), revisions=revisions)
    assert not any("scenario" in ident or "pregen" in ident for ident in everything["launched"])


def test_a_relaunched_map_gets_its_new_image_when_its_job_is_done(universe):
    access, owner, revisions, _ = universe
    access.regenerate_art_direction_images(owner, COAST, Regenerate(ids=["map:map/world"]), revisions=revisions)
    job = "media:job/00000000-0000-4000-8000-000000000001"
    world = next(item for item in listing(access, owner, revisions)["items"] if item["id"] == "map:map/world")
    assert world["state"] == "queued" and not world["selected_by_all"]
    access.media.results[job] = {"status": "done", "content": png(64, 32, color=(200, 10, 10)), "asset_ref": ref(50),
                                 "provider": "openrouter", "model": "free"}
    revisions.used[ref(50)] = {"revision": NEW, "source": "universe", "precision_revision": None}
    world = next(item for item in listing(access, owner, revisions)["items"] if item["id"] == "map:map/world")
    assert (world["state"], world["previous_style"]) == (None, False)
    with access.repository.transaction() as session:
        card = session.get(UniverseMap, {"id": "map/world", "universe_id": COAST})
        assert card.origin["asset_ref"] == ref(50) and card.origin["job_ref"] == job and card.revision == 2
        assert card.origin["prompt"] == "world map" and card.world is True


def test_a_failed_map_job_keeps_the_old_image(universe):
    access, owner, revisions, _ = universe
    access.regenerate_art_direction_images(owner, COAST, Regenerate(ids=["map:map/world"]), revisions=revisions)
    access.media.results["media:job/00000000-0000-4000-8000-000000000001"] = {"status": "failed"}
    world = next(item for item in listing(access, owner, revisions)["items"] if item["id"] == "map:map/world")
    assert world["state"] == "error"
    with access.repository.transaction() as session:
        assert session.get(UniverseMap, {"id": "map/world", "universe_id": COAST}).origin["asset_ref"] == ref(8)
    assert access.regenerate_art_direction_images(owner, COAST, Regenerate(ids=["map:map/world"]),
                                                  revisions=revisions)["launched"] == ["map:map/world"]


def test_players_strangers_and_campaign_versions_never_see_the_list(universe, actors):  # noqa: F811
    """§7 : un joueur ne voit ni l'écran ni la liste, et ne relance rien."""
    access, owner, revisions, _ = universe
    stranger = actors("user/stranger", campaigns={})
    for who, campaign, code in ((player(actors), "campaign/a", "forbidden"), (stranger, None, "not_found")):
        for call in (lambda: listing(access, who, revisions, campaign_ref=campaign),
                     lambda: access.regenerate_art_direction_images(who, COAST, Regenerate(all_previous=True),
                                                                    revisions=revisions, campaign_ref=campaign),
                     lambda: access.art_direction_image_asset(who, COAST, "location_image", "location/port",
                                                              campaign_ref=campaign)):
            with pytest.raises(DomainError, match=f"^{code}$"):
                call()
    with pytest.raises(DomainError, match="^forbidden$"):
        listing(access, owner, revisions, campaign_ref="campaign/a")
    with access.repository.transaction() as session:
        assert not [row for row in session.exec(select(UniverseTask)) if row.reason == "restyle"]


def test_rest_lists_relaunches_and_relays_the_place_image(http, tmp_path):  # noqa: F811
    client, token, access, membership, owner = http
    access.create_entity(owner, visible("port", type="location"))
    write(access, [UniverseTask(universe_id=COAST, kind="location_image", target_id="location/port", status="ready",
                                requested_revision=1, processed_revision=1, result={"assets": [ref(5)]})])
    served = []

    class Media:
        def art_directions(self, universe_id, refs):
            return {value: {"revision": None, "source": "universe", "precision_revision": None} for value in refs}

        def file(self, value, universe_id):
            served.append((value, universe_id))
            return png(8, 8), "image/png"
    client.app.state.prepared_media = Media()
    seen = client.get("/api/v1/universes/coast/art-direction/images")
    assert seen.status_code == 200, seen.text
    assert [item["id"] for item in seen.json()["items"]] == ["location_image:location/port"]
    file = client.get("/api/v1/universes/coast/art-direction/images/location_image/location/port/file")
    assert file.status_code == 200 and served == [(ref(5), COAST)] and file.headers["cache-control"] == "no-store"
    done = client.post("/api/v1/universes/coast/art-direction/regenerate", json={"ids": ["location_image:location/port"]})
    assert done.status_code == 200 and done.json()["launched"] == ["location_image:location/port"]
    assert client.post("/api/v1/universes/coast/art-direction/regenerate", json={"ids": ["x"]}).status_code == 422
    as_player = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    for path in ("/api/v1/universes/coast/art-direction/images?campaign_ref=campaign/a",
                 "/api/v1/universes/coast/art-direction/images/location_image/location/port/file?campaign_ref=campaign/a"):
        assert client.get(path, headers=as_player).status_code == 403
    assert client.post("/api/v1/universes/coast/art-direction/regenerate?campaign_ref=campaign/a", json={"all_previous": True},
                       headers=as_player).status_code == 403


def test_media_clients_read_revisions_in_one_call_and_submit_maps_without_waiting():
    seen = []
    job, asset = "3f0d7c32-0d36-4a71-8f6a-6a1b6d2f8b10", "9b2f7e1c-4c4d-4f7e-9a38-05b6d6c2f111"

    def handler(request):
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        if request.url.path == "/api/v1/assets/art-directions":
            return httpx.Response(200, json={"items": {
                "asset/" + ref(1).split("/")[1]: {"revision": 3, "source": "universe", "precision_revision": 2},
                "asset/" + ref(2).split("/")[1]: None, "asset/aaaaaaaa-0000-4000-8000-000000000000": {"revision": 1}}})
        if request.url.path == "/api/v1/universe-maps/jobs":
            return httpx.Response(202, json={"id": "job/" + job, "status": "queued"})
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"id": "job/" + job, "status": "done", "asset_ids": ["asset/" + asset],
                                             "provider": "p", "model": "m"})
        if request.url.path.endswith("/file"):
            return httpx.Response(200, content=png(8, 8), headers={"content-type": "image/png"})
        return httpx.Response(404)
    transport = httpx.MockTransport(handler)

    class Token:
        def __call__(self):
            return "service-token"
    prepared = PreparedMedia("https://media.example", Token(), transport=transport)
    assert prepared.art_directions(COAST, [ref(1), ref(2)]) == {
        ref(1): {"revision": 3, "source": "universe", "precision_revision": 2}, ref(2): None}
    assert seen[0][2] == {"universe_ref": "codex:" + COAST, "asset_ids": ["asset/" + ref(1).split("/")[1],
                                                                        "asset/" + ref(2).split("/")[1]]}
    maps = MediaMaps("https://media.example", lambda: "service-token", transport=transport, sleep=lambda _: None)
    assert maps.submit_map("user/owner", COAST, "Isles", width=64, height=32) == "media:job/" + job
    assert [path for _, path, _ in seen][-1] == "/api/v1/universe-maps/jobs"  # aucune attente du job
    result = maps.map_result("user/owner", COAST, "media:job/" + job)
    assert result["status"] == "done" and result["asset_ref"] == "media:asset/" + asset


def test_a_relaunched_confirmed_portrait_waits_for_the_creator_choice_and_is_not_redone_by_regenerate_all(universe):
    """Les nouveaux candidats d'un portrait confirmé attendent le créateur : « Tout regénérer » ne les refait pas en boucle."""
    access, owner, revisions, _ = universe
    with access.repository.transaction() as session:
        row = session.get(NpcIdentity, (COAST, "npc/keeper"))
        row.portrait = {**row.portrait, "candidates": [{"id": "c2", "asset_ref": ref(60), "prompt": "New keeper"}]}
        session.add(row)
    keeper = next(item for item in listing(access, owner, revisions)["items"] if item["id"] == "npc_portrait:npc/keeper")
    assert (keeper["state"], keeper["previous_style"], keeper["selected_by_all"]) == ("to_confirm", True, False)
    done = access.regenerate_art_direction_images(owner, COAST, Regenerate(all_previous=True), revisions=revisions)
    assert "npc_portrait:npc/keeper" not in done["launched"]
    assert access.regenerate_art_direction_images(owner, COAST, Regenerate(ids=["npc_portrait:npc/keeper"]),
                                                  revisions=revisions)["launched"] == ["npc_portrait:npc/keeper"]
