"""Précisions de style par élément (CDC « Direction artistique par univers », lot 3 : DAU-12, §7 Sécurité et Repli)."""
import pytest

from rpg_codex.domain.art_direction import StylePrecisionSet
from rpg_codex.domain.models import StylePrecision
from rpg_codex.domain.repository import DomainError
from tests.test_access import actors, engine, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_art_direction import COAST, art
from tests.test_rest import http  # noqa: F401

SECRET = "Cicatrice qui trahit le traître"
PRECISION = {"mode": "complete", "text": {"fr": SECRET, "en": "Scar betraying the traitor"}}


def precise(**changes):
    return StylePrecisionSet.model_validate(PRECISION | changes)


@pytest.fixture
def elements(setup):  # noqa: F811
    access, _, owner = setup
    data = {"act": {"scenario_id": "scenario/tale", "position": 0}, "scene": {"act_id": "act/arrival", "position": 0}}
    for slug, type in (("keeper", "npc"), ("sailor", "npc"), ("port", "location"), ("tale", "scenario"), ("arrival", "act"),
                       ("storm", "scene")):
        access.create_entity(owner, visible(slug, type=type, visibility="players", body={"en": "Public"},
                                            data=data.get(type, {})))
    return setup


def test_a_precision_is_added_changed_and_removed_on_npcs_places_and_scenes(elements):
    access, _, owner = elements
    for element in ("npc/keeper", "location/port", "scene/storm"):
        empty = access.get_style_precision(owner, COAST, element)
        assert empty == {"universe_id": COAST, "element_id": element, "mode": None, "text": None, "revision": None}
        saved = access.set_style_precision(owner, COAST, element, precise())
        assert (saved["mode"], saved["text"]["fr"], saved["revision"]) == ("complete", SECRET, 1)
        assert access.get_style_precision(owner, COAST, element) == saved
        with pytest.raises(DomainError, match="^conflict$"):
            access.set_style_precision(owner, COAST, element, precise(mode="replace"))
        changed = access.set_style_precision(owner, COAST, element, precise(mode="replace", expected_revision=1))
        assert (changed["mode"], changed["revision"]) == ("replace", 2)
        with pytest.raises(DomainError, match="^conflict$"):
            access.delete_style_precision(owner, COAST, element, expected_revision=1)
        access.delete_style_precision(owner, COAST, element, expected_revision=2)
        assert access.get_style_precision(owner, COAST, element)["revision"] is None
        with pytest.raises(DomainError, match="^not_found$"):
            access.delete_style_precision(owner, COAST, element)


def test_deleting_an_element_removes_its_precision(elements):
    access, _, owner = elements
    access.set_style_precision(owner, COAST, "npc/sailor", precise())
    access.delete_entity(owner, COAST, "npc/sailor", 1)
    with access.repository.transaction() as session:
        assert session.get(StylePrecision, (COAST, "npc/sailor")) is None


def test_only_npcs_places_and_scenes_that_exist_take_a_precision(elements):
    access, _, owner = elements
    access.create_entity(owner, visible("guild", type="faction"))
    for element in ("npc/missing", "faction/guild", "universe/coast", "npc/../x"):
        with pytest.raises(DomainError, match="^(not_found|validation_error)$"):
            access.set_style_precision(owner, COAST, element, precise())


@pytest.mark.parametrize("wrong", [{"mode": "merge"}, {"text": {"fr": ""}}, {"text": {"fr": "x" * 2001}}, {"text": {}},
                                   {"text": {"fr": "x"}, "gm_notes": "y"}])
def test_invalid_precisions_are_refused(wrong):
    with pytest.raises(ValueError):
        StylePrecisionSet.model_validate(PRECISION | wrong)


def test_players_and_strangers_never_read_nor_write_a_precision(elements, actors):  # noqa: F811
    """§7 : un joueur peut lire un PNJ révélé, jamais sa précision."""
    access, _, owner = elements
    access.set_style_precision(owner, COAST, "npc/keeper", precise())
    access.reveal(owner, COAST, "npc/keeper", "campaign/a", scope="all_fields")
    seen = access.get_entity(player(actors), COAST, "npc/keeper", campaign_ref="campaign/a")
    assert SECRET not in str(seen) and "Scar" not in str(seen)
    for call in (lambda who, **kw: access.get_style_precision(who, COAST, "npc/keeper", **kw),
                 lambda who, **kw: access.set_style_precision(who, COAST, "npc/keeper", precise(expected_revision=1), **kw),
                 lambda who, **kw: access.delete_style_precision(who, COAST, "npc/keeper", **kw)):
        with pytest.raises(DomainError, match="^forbidden$"):
            call(player(actors), campaign_ref="campaign/a")
        with pytest.raises(DomainError, match="^not_found$"):
            call(actors("user/stranger", campaigns={}))
    assert access.get_style_precision(owner, COAST, "npc/keeper")["revision"] == 1


MEDIA_PRECISION = {"element_id": "npc/keeper", "mode": "complete", "revision": 1,
                   "text": {"fr": SECRET, "en": "Scar betraying the traitor"}}


def test_media_reads_the_precision_of_the_generated_subject_only(elements, actors):  # noqa: F811
    access, _, owner = elements
    media = actors("service/media", campaigns={}, scopes=["codex:read"])
    access.set_style_precision(owner, COAST, "npc/keeper", precise())
    plain = access.art_direction_for_generation(media, COAST)
    assert "precision" not in plain  # sans subject_ref : la réponse du lot 1, inchangée
    seen = access.art_direction_for_generation(media, COAST, subject_ref="codex:npc/keeper")
    # Une précision s'applique même quand la fiche est vide.
    assert (seen["status"], seen["revision"], seen["precision"]) == ("none", None, MEDIA_PRECISION)
    assert access.art_direction_for_generation(media, COAST, subject_ref="codex:npc/sailor")["precision"] is None
    # Élément inconnu ou d'un autre type : pas de précision, la fiche reste lue (§7 Repli).
    access.set_art_direction(owner, COAST, art())
    for subject in ("codex:npc/missing", "codex:location/port"):
        seen = access.art_direction_for_generation(media, COAST, subject_ref=subject)
        assert seen["precision"] is None and seen["revision"] == 1
    for wrong in ("codex:faction/guild", "npc/keeper", "codex:npc/../x", "media:npc/keeper"):
        with pytest.raises(DomainError, match="^validation_error$"):
            access.art_direction_for_generation(media, COAST, subject_ref=wrong)
    with pytest.raises(DomainError, match="^not_found$"):
        access.art_direction_for_generation(actors("service/gm-agents", scopes=["codex:read"]), COAST,
                                            subject_ref="codex:npc/keeper")


def test_a_campaign_version_copies_the_precisions_then_keeps_its_own(elements, actors):  # noqa: F811
    """Comme la fiche (DAU-4) : copiées à la création de la version, puis indépendantes."""
    access, _, owner = elements
    gm = actors(campaigns={"campaign/a": "gm", "campaign/b": "gm", "campaign/v": "gm"})
    media = actors("service/media", campaigns={}, scopes=["codex:read"])
    access.set_style_precision(owner, COAST, "npc/keeper", precise())
    access.link_campaign(gm, COAST, "campaign/v", version_from="base")
    copy = access.get_style_precision(gm, COAST, "npc/keeper", campaign_ref="campaign/v")
    assert (copy["universe_id"], copy["revision"], copy["text"]["fr"]) == (COAST, 1, SECRET)
    access.set_style_precision(gm, COAST, "npc/keeper", precise(mode="replace", text={"en": "Neon"}, expected_revision=1),
                               campaign_ref="campaign/v")
    access.set_style_precision(gm, COAST, "npc/sailor", precise(), campaign_ref="campaign/v")
    version = access.art_direction_for_generation(media, COAST, campaign_ref="campaign/v", subject_ref="codex:npc/keeper")
    assert version["precision"] == {"element_id": "npc/keeper", "mode": "replace", "revision": 2,
                                    "text": {"en": "Neon", "fr": None}}
    assert access.art_direction_for_generation(media, COAST, subject_ref="codex:npc/keeper")["precision"] == MEDIA_PRECISION
    assert access.get_style_precision(owner, COAST, "npc/sailor")["revision"] is None
    # Une campagne liée sans version lit celles de l'univers.
    linked = access.art_direction_for_generation(media, COAST, campaign_ref="campaign/a", subject_ref="codex:npc/keeper")
    assert linked["precision"] == MEDIA_PRECISION
    access.unlink_campaign(gm, COAST, "campaign/v")  # la version et ses précisions disparaissent


def test_rest_routes_for_the_creator_and_media(http):  # noqa: F811
    client, token, access, _, owner = http
    access.create_entity(owner, visible("keeper", type="npc", visibility="players"))
    path = "/api/v1/universes/coast/style-precisions/npc/keeper"
    assert client.get(path).json()["revision"] is None
    put = client.put(path, json=PRECISION)
    assert put.status_code == 200 and put.json()["revision"] == 1 and client.get(path).json() == put.json()
    assert client.put(path, json=PRECISION).status_code == 409
    assert client.put(path, json=PRECISION | {"mode": "merge"}).status_code == 422
    assert client.get("/api/v1/universes/coast/style-precisions/faction/keeper").status_code == 422
    assert client.get("/api/v1/universes/coast/style-precisions/npc/missing").status_code == 404
    player = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    seen = client.get(path, params={"campaign_ref": "campaign/a"}, headers=player)
    assert seen.status_code == 403 and SECRET not in seen.text
    media = {"Authorization": "Bearer " + token("service/media", scopes=["codex:read"], campaigns={})}
    generation = client.get("/api/v1/universes/coast/art-direction/generation",
                            params={"subject_ref": "codex:npc/keeper"}, headers=media)
    assert generation.status_code == 200 and generation.json()["precision"]["text"]["fr"] == SECRET
    assert client.get("/api/v1/universes/coast/art-direction/generation",
                      params={"subject_ref": "codex:npc/keeper"}).status_code == 404  # le créateur n'a pas cette lecture
    assert client.delete(path, params={"expected_revision": 2}).status_code == 409
    assert client.delete(path, params={"expected_revision": 1}).status_code == 204
    assert client.get(path).json()["revision"] is None


def test_no_mcp_tool_nor_player_view_carries_a_precision(http):  # noqa: F811
    from tests.test_mcp import call, rpc
    client, token, access, _, owner = http
    access.create_entity(owner, visible("keeper", type="npc", visibility="players"))
    access.set_style_precision(owner, COAST, "npc/keeper", precise())
    access.reveal(owner, COAST, "npc/keeper", "campaign/a", scope="all_fields")
    tools = rpc(client, "tools/list", {})
    assert "precision" not in str(tools).lower()
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    for result in (call(client, "get_npc", {"universe_id": COAST, "npc_id": "npc/keeper", "campaign_ref": "campaign/a"}),
                   client.get("/api/v1/universes/coast/entities/npc/keeper", params={"campaign_ref": "campaign/a"}).json()):
        assert "Public name" in str(result) and SECRET not in str(result) and "Scar" not in str(result)


def test_migration_37_adds_the_precision_table(engine):  # noqa: F811
    from sqlalchemy import inspect
    from rpg_codex.domain.database import current_version, migrate
    assert migrate(engine, target_version=36) == 36
    assert "codex_style_precision" not in inspect(engine).get_table_names()
    assert migrate(engine) == 37 == current_version(engine)
    assert {"universe_id", "element_id", "mode", "text", "revision"} <= {
        column["name"] for column in inspect(engine).get_columns("codex_style_precision")}


def test_a_shared_campaign_never_receives_the_precision_of_a_withheld_scene(engine, actors):  # noqa: F811
    """Partage d'univers : la version d'une campagne qui a reçu l'univers sans ses scénarios n'a ni la scène retenue ni
    sa précision ; celle d'un élément reçu est copiée."""
    from tests.test_sharing import FRIEND, U, _received, realm
    access, owner = realm.__wrapped__(engine, actors)
    access.set_style_precision(owner, U, "scene/vault", precise())
    access.set_style_precision(owner, U, "npc/king", precise(text={"en": "Golden crown"}))
    friend = _received(access, owner, actors)
    assert access.get_style_precision(friend, U, "npc/king", campaign_ref=FRIEND)["text"]["en"] == "Golden crown"
    with pytest.raises(DomainError, match="^not_found$"):
        access.get_style_precision(friend, U, "scene/vault", campaign_ref=FRIEND)
    media = actors("service/media", campaigns={}, scopes=["codex:read"])
    seen = access.art_direction_for_generation(media, U, campaign_ref=FRIEND, subject_ref="codex:scene/vault")
    assert seen["precision"] is None and SECRET not in str(seen)


def test_a_copy_of_a_received_universe_never_takes_the_precision_of_a_withheld_scene(engine, actors):  # noqa: F811
    """Copie à soi d'un univers reçu (PU-14) : la précision d'un élément reçu suit, celle d'une scène retenue jamais."""
    from tests.test_sharing import U, realm
    access, owner = realm.__wrapped__(engine, actors)
    access.set_style_precision(owner, U, "scene/vault", precise())
    access.set_style_precision(owner, U, "npc/king", precise(text={"en": "Golden crown"}))
    friend = actors("user/friend", campaigns={})
    access.set_sharing(owner, U, "people", copy_allowed=True)
    access.add_share_recipient(owner, U, "user/friend")
    access.copy_universe(friend, U, "universe/mine")
    assert access.get_style_precision(friend, "universe/mine", "npc/king")["text"]["en"] == "Golden crown"
    with access.repository.transaction() as session:
        assert session.get(StylePrecision, ("universe/mine", "scene/vault")) is None
