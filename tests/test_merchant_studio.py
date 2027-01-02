"""Marchand préparé par la créatrice au Studio (CDC « Butin, inventaire de groupe et commerce » v1.0, BU-15, YVE-566).

Un marchand créé par la créatrice est un élément préparé de la scène (clé `<n>`), `origin: creator`, corrigé à la main dès
sa création : l'agent de préparation ne l'écrit ni ne le retire jamais (PS-6). MJ seul, jamais une vue joueur. Il se
supprime, il ne se regénère pas.
"""
import pytest
from sqlmodel import select

from rpg_codex.domain.models import PreparedElement
from rpg_codex.domain.preparation import MerchantCreate
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401 - fixtures partagées
from tests.test_merchant import merchant, smith
from tests.test_preparation import U, five, preparer, submit, world
from tests.test_rest import http  # noqa: F401

SLUG = "universe/coast".split("/")[1]
MERCHANTS = f"/api/v1/universes/{SLUG}/prepared/merchants"


def body(**extra):
    return {"owner_id": "scene/dock", **smith(), **extra}


def stored(access, universe_id):
    with access.repository.transaction() as session:
        return sorted((row.key, row.kind) for row in session.exec(select(PreparedElement).where(
            PreparedElement.universe_id == universe_id, PreparedElement.kind == "merchant")))


def test_the_creator_makes_a_merchant_in_a_scene(http):
    client, token, access, membership, owner = http
    world(access, owner)
    made = client.post(MERCHANTS, json=body())
    assert made.status_code == 201, made.text
    row = made.json()
    assert (row["kind"], row["key"], row["owner_id"], row["status"]) == ("merchant", "1", "scene/dock", "ready")
    assert row["origin"] == "creator" and row["corrected"] is True and not row["improvised"]
    assert row["data"]["haggle_dc"] == 15 and row["data"]["buys"] is True and row["data"]["kind"] == "blacksmith"
    assert [item["hidden"] for item in row["data"]["stock"]] == [False, True]
    assert "owner_id" not in row["data"]
    second = client.post(MERCHANTS, json=body(name={"fr": "Colporteur"}, kind="general_store", settlement="village", stock=[]))
    assert second.status_code == 201 and second.json()["key"] == "2" and second.json()["data"]["stock"] == []
    listed = client.get("/api/v1/universes/coast/prepared?kind=merchant&owner_id=scene/dock").json()
    assert [item["key"] for item in listed["items"]] == ["1", "2"]
    # Une clé libérée est réutilisée : le premier numéro libre.
    assert client.delete(f"/api/v1/universes/coast/prepared/{row['id'].split('/')[1]}?expected_revision={row['revision']}"
                         ).status_code == 204
    assert client.post(MERCHANTS, json=body()).json()["key"] == "1"


@pytest.mark.parametrize("change", [
    {"stock": [], "kind": None, "settlement": None},  # ni stock ni de quoi en générer un
    {"stock": [], "kind": "blacksmith", "settlement": None},
    {"haggle_dc": 0}, {"haggle_dc": 41},
    {"stock": [{"name": {"fr": "x"}, "price": {"gp": 1}}] * 101},
    {"stock": [{"quantity": 2}]},  # marchandise sans nom ni référence
    {"name": {}}, {"kind": "bakery"},
    {"owner_id": "npc/mara"},  # pas une scène
    {"owner_id": "universe/coast"},  # le stock de l'univers ne porte pas de marchand
    {"unknown": 1},
])
def test_invalid_merchants_write_nothing(http, change):
    client, token, access, membership, owner = http
    world(access, owner)
    made = client.post(MERCHANTS, json={**body(), **change})
    assert made.status_code in (400, 422) and made.json()["error"]["code"] == "validation_error", made.text
    assert stored(access, U) == []


def test_an_unknown_scene_is_not_found(http):
    client, token, access, membership, owner = http
    world(access, owner)
    assert client.post(MERCHANTS, json=body(owner_id="scene/nowhere")).status_code == 404


def test_only_a_writer_makes_or_deletes_a_merchant_and_a_player_never_sees_it(http, actors):
    client, token, access, membership, owner = http
    world(access, owner)
    row = client.post(MERCHANTS, json=body()).json()
    slug = row["id"].split("/")[1]
    for who, headers in (("player", {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}),
                         ("read-only", {"Authorization": "Bearer " + token(scopes=["codex:read"])}),
                         ("stranger", {"Authorization": "Bearer " + token("user/stranger", campaigns={})})):
        campaign = "?campaign_ref=campaign/a"
        denied = 403 if who != "stranger" else 404  # un inconnu ne sait même pas que l'univers existe
        assert client.post(MERCHANTS + campaign, json=body(), headers=headers).status_code == denied, who
        assert client.delete(f"/api/v1/universes/coast/prepared/{slug}{campaign}&expected_revision=1",
                             headers=headers).status_code == denied, who
        assert client.patch(f"/api/v1/universes/coast/prepared/{slug}{campaign}", headers=headers,
                            json={"expected_revision": 1, "data": smith()}).status_code == denied, who
        assert client.post(MERCHANTS, json=body(), headers=headers).status_code in (403, 404), who
    assert stored(access, U) == [("1", "merchant")]
    player_headers = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    for path in ("/prepared?campaign_ref=campaign/a", "/prepared?kind=merchant&campaign_ref=campaign/a", f"/prepared/{slug}?campaign_ref=campaign/a"):
        denied = client.get("/api/v1/universes/coast" + path, headers=player_headers)
        assert denied.status_code == 403 and "Brann" not in denied.text and "Lame elfique" not in denied.text
    # Et les projections joueur de l'univers ne le contiennent pas non plus (stock caché, difficulté de marchandage).
    for path in ("", "/entities?limit=200", "/entities/scene/dock"):
        seen = client.get("/api/v1/universes/coast" + path + ("&" if "?" in path else "?") + "campaign_ref=campaign/a",
                          headers=player_headers)
        assert "Lame elfique" not in seen.text and "haggle_dc" not in seen.text and "Brann" not in seen.text


def test_the_preparation_agent_never_rewrites_or_retires_it(setup, actors):
    access, _, owner = setup
    world(access, owner)
    made = access.create_merchant(owner, U, MerchantCreate.model_validate(body()))
    agent = preparer(actors)
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five(), merchant("1", {
        "name": {"fr": "Autre"}, "kind": "stable", "settlement": "city"})))
    assert report["skipped_corrected"] == [made["id"]] and made["id"] not in report["written"]
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(0, retire=[{"kind": "merchant", "key": "1"}]))
    assert report["skipped_corrected"] == [made["id"]] and report["retired"] == []
    assert access.get_prepared_element(owner, U, made["id"]) == made


def test_a_merchant_made_with_a_campaign_is_in_its_version_not_in_the_base(setup, actors):
    access, _, owner = setup
    world(access, owner)
    access.link_campaign(owner, U, "campaign/a", version_from="base")
    made = access.create_merchant(owner, U, MerchantCreate.model_validate(body()), campaign_ref="campaign/a")
    assert made["universe_id"] == U and made["corrected"] and made["origin"] == "creator"
    assert stored(access, U) == []
    with access.repository.transaction() as session:
        assert session.exec(select(PreparedElement).where(PreparedElement.kind == "merchant")).all()[0].universe_id != U
    listed = access.list_prepared_elements(owner, U, campaign_ref="campaign/a", kind="merchant")
    assert [(item["id"], item["universe_id"]) for item in listed["items"]] == [(made["id"], U)]
    assert access.list_prepared_elements(owner, U, kind="merchant")["total"] == 0
    assert access.list_prepared_elements(owner, U, campaign_ref="campaign/a", kind="merchant", improvised=False)["total"] == 1
    assert access.list_prepared_elements(owner, U, campaign_ref="campaign/a", kind="merchant", status="corrected")["total"] == 1
    # Corrigé puis supprimé dans la même version.
    fixed = access.correct_prepared_element(owner, U, made["id"], __import__("rpg_codex.domain.preparation", fromlist=["x"]).PreparedCorrection(
        expected_revision=made["revision"], data=smith(haggle_dc=20)), campaign_ref="campaign/a")
    assert fixed["data"]["haggle_dc"] == 20 and fixed["universe_id"] == U
    access.delete_prepared_element(owner, U, made["id"], fixed["revision"], campaign_ref="campaign/a")
    assert access.list_prepared_elements(owner, U, campaign_ref="campaign/a", kind="merchant")["total"] == 0


def test_the_creator_deletes_it_but_cannot_regenerate_it(http):
    client, token, access, membership, owner = http
    world(access, owner)
    row = client.post(MERCHANTS, json=body()).json()
    path = f"/api/v1/universes/coast/prepared/{row['id'].split('/')[1]}"
    regen = client.post(path + "/regenerate", json={"expected_revision": row["revision"]})
    assert regen.status_code in (400, 422) and regen.json()["error"]["code"] == "validation_error"
    assert client.get(path).json()["corrected"] is True  # rien n'a bougé
    assert client.delete(path + "?expected_revision=99").status_code == 409  # révision périmée
    assert client.delete(path).status_code == 422  # révision obligatoire
    assert client.delete(path + f"?expected_revision={row['revision']}").status_code == 204
    assert client.get("/api/v1/universes/coast/prepared?kind=merchant").json()["total"] == 0
    assert client.delete(path + f"?expected_revision={row['revision']}").status_code == 404


def test_only_a_merchant_of_the_creator_can_be_deleted(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    narration = next(row for row in access.list_prepared_elements(owner, U, kind="narration")["items"])
    with failure("validation_error"):
        access.delete_prepared_element(owner, U, narration["id"], narration["revision"])
