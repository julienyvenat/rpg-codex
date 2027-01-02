"""Fiche « direction artistique » d'un univers (CDC « Direction artistique par univers », lot 0)."""
import pytest

from rpg_codex.domain.art_direction import ArtDirectionSet
from rpg_codex.domain.interface_theme import theme
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.visual_effects import EffectsStyle
from tests.test_access import actors, engine, player, setup  # noqa: F401 - fixtures partagées
from tests.test_rest import http  # noqa: F401

COAST = "universe/coast"
ASSET = "media:asset/11111111-2222-4333-8444-555555555555"
GOTHIC = {"images": {"style": {"fr": "Gravure sombre, brume.", "en": "Dark engraving, mist."}, "references": [ASSET],
                     "palette": ["#112233", "#AABBCC"], "avoid": {"fr": "Couleurs vives"}},
          "sound": {"music": {"fr": "Orgue et cordes"}, "effects": {"fr": "Bois qui grince"}},
          "voice": {"tone": {"fr": "Grave et lent"}},
          "interface": {"accent": "#a8c8ff", "title_font": "Cormorant SC"},
          "gm_notes": {"fr": "La crypte est sous le phare."}}


def art(**changes):
    return ArtDirectionSet.model_validate(GOTHIC | changes)


def test_sheet_is_empty_then_written_and_protected_by_its_revision(setup):  # noqa: F811
    access, _, owner = setup
    empty = access.get_art_direction(owner, COAST)
    assert (empty["status"], empty["revision"], empty["interface"]) == ("none", None, {"accent": None, "title_font": None})
    assert empty["images"] == {"style": None, "references": [], "palette": [], "avoid": None}
    saved = access.set_art_direction(owner, COAST, art())
    assert (saved["status"], saved["revision"]) == ("modified", 1) and saved == access.get_art_direction(owner, COAST)
    assert saved["images"]["style"] == GOTHIC["images"]["style"] and saved["images"]["references"] == [ASSET]
    with pytest.raises(DomainError, match="^conflict$"):
        access.set_art_direction(owner, COAST, art())
    # La fiche est remplacée d'un bloc : une partie absente est vidée.
    cleared = access.set_art_direction(owner, COAST, ArtDirectionSet(expected_revision=1))
    assert cleared["revision"] == 2 and cleared["sound"] == {"music": None, "effects": None} and cleared["gm_notes"] is None


def test_effects_and_sheet_share_the_row_without_overwriting_each_other(setup):  # noqa: F811
    access, _, owner = setup
    access.set_visual_effects_style(owner, COAST, EffectsStyle.model_validate({"render": "smoky"}))
    before = access.get_art_direction(owner, COAST)
    assert (before["status"], before["revision"], before["effects"]["applied"]) == ("none", 1, "smoky")
    saved = access.set_art_direction(owner, COAST, art(expected_revision=1))
    assert saved["effects"]["applied"] == "smoky" and saved["revision"] == 2
    access.set_visual_effects_style(owner, COAST, EffectsStyle.model_validate({"render": "crystalline", "expected_revision": 2}))
    after = access.get_art_direction(owner, COAST)
    assert after["sound"] == saved["sound"] and after["effects"]["applied"] == "crystalline" and after["revision"] == 3


def test_a_proposal_never_replaces_a_sheet_corrected_by_hand(setup):  # noqa: F811
    access, _, owner = setup
    assert access.set_art_direction(owner, COAST, art(proposed=True))["status"] == "proposed"
    assert access.set_art_direction(owner, COAST, art(proposed=True, expected_revision=1))["status"] == "proposed"
    assert access.set_art_direction(owner, COAST, art(expected_revision=2))["status"] == "modified"
    with pytest.raises(DomainError, match="^conflict$"):
        access.set_art_direction(owner, COAST, art(proposed=True, expected_revision=3))


def test_players_only_read_the_interface(setup, actors):  # noqa: F811
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    seen = access.get_art_direction(player(actors), COAST, campaign_ref="campaign/a")
    assert seen == {"universe_id": COAST, "interface": GOTHIC["interface"], "theme": theme(GOTHIC["interface"])}
    with pytest.raises(DomainError, match="^forbidden$"):
        access.set_art_direction(player(actors), COAST, art(expected_revision=1), campaign_ref="campaign/a")
    with pytest.raises(DomainError, match="^not_found$"):
        access.get_art_direction(actors("user/stranger", campaigns={}), COAST)


def test_a_campaign_version_has_its_own_copy(setup, actors):  # noqa: F811
    """DAU-4 : copie à la création de la version, puis chacun la sienne ; les effets restent ceux de la base."""
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    gm = actors(campaigns={"campaign/a": "gm", "campaign/b": "gm", "campaign/v": "gm"})
    access.link_campaign(gm, COAST, "campaign/v", version_from="base")
    copy = access.get_art_direction(gm, COAST, campaign_ref="campaign/v")
    assert copy["universe_id"] == COAST and copy["revision"] == 1 and copy["images"] == access.get_art_direction(owner, COAST)["images"]
    changed = access.set_art_direction(gm, COAST, art(voice={"tone": {"fr": "Joyeux"}}, expected_revision=1), campaign_ref="campaign/v")
    assert changed["voice"]["tone"]["fr"] == "Joyeux"
    assert access.get_art_direction(owner, COAST)["voice"]["tone"]["fr"] == "Grave et lent"
    access.set_visual_effects_style(owner, COAST, EffectsStyle.model_validate({"render": "smoky", "expected_revision": 1}))
    assert access.get_art_direction(gm, COAST, campaign_ref="campaign/v")["effects"]["applied"] == "smoky"
    access.unlink_campaign(gm, COAST, "campaign/v")  # la fiche de la version part avec elle


@pytest.mark.parametrize("wrong", [
    {"interface": {"accent": "gold"}}, {"interface": {"title_font": "x; } body { color: red"}},
    {"images": {"palette": ["#112233"] * 9}}, {"images": {"references": ["https://example.org/a.png"]}},
    {"gm_notes": {"fr": "x" * 2001}}, {"gm_notes": {"fr": "  "}}, {"effects": {"render": "smoky"}}])
def test_invalid_sheets_are_refused(wrong):
    with pytest.raises(ValueError):
        art(**wrong)


def test_rest_and_mcp_agree(http):  # noqa: F811
    from tests.test_mcp import call
    client, *_ = http
    path = "/api/v1/universes/coast/art-direction"
    put = client.put(path, json=GOTHIC)
    assert put.status_code == 200 and client.get(path).json() == put.json()
    read = call(client, "get_art_direction", {"universe_id": COAST})
    assert not read.get("isError") and read["structuredContent"] == put.json()
    done = call(client, "set_art_direction", {"universe_id": COAST, "voice": {"tone": {"fr": "Vif"}}, "expected_revision": 1})
    assert not done.get("isError") and done["structuredContent"]["voice"]["tone"]["fr"] == "Vif"
    assert client.put(path, json=GOTHIC).status_code == 409
    assert client.put(path, json={"interface": {"accent": "url(x)"}}).status_code == 422


def test_migration_26_keeps_the_effects_style(engine):  # noqa: F811
    import json
    from sqlalchemy import inspect, text
    from rpg_codex.domain.database import current_version, migrate
    assert migrate(engine, target_version=25) == 25
    with engine.begin() as connection:  # table telle que la version 16 l'avait créée
        for name in ("status", "images", "sound", "voice", "interface", "gm_notes"):
            connection.execute(text(f"ALTER TABLE codex_art_direction DROP COLUMN {name}"))
        connection.execute(text("INSERT INTO codex_universe (id, owner_sub, edition_id, rules_system, name, revision, created_at, updated_at) "
                                "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', NULL, '{\"fr\": \"Ancien\"}', 1, "
                                "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"))
        connection.execute(text("INSERT INTO codex_art_direction (universe_id, effects, updated_by, revision, created_at, updated_at) "
                                "VALUES ('universe/old', '{\"render\": \"smoky\"}', 'user/owner', 4, "
                                "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"))
    assert migrate(engine) == 37 == current_version(engine) and migrate(engine) == 37
    assert {"status", "images", "sound", "voice", "interface", "gm_notes"} <= {
        column["name"] for column in inspect(engine).get_columns("codex_art_direction")}
    with engine.connect() as connection:
        effects, revision, status = connection.execute(text("SELECT effects, revision, status FROM codex_art_direction")).one()
    effects = json.loads(effects) if isinstance(effects, str) else effects  # texte avec SQLite, objet avec PostgreSQL
    assert (effects, revision, status) == ({"render": "smoky"}, 4, None)


IMAGES = GOTHIC["images"] | {"avoid": {"fr": "Couleurs vives", "en": None}}
MEDIA_READ = {"universe_id": COAST, "campaign_ref": None, "source": "universe", "status": "modified", "revision": 1,
              "images": IMAGES}


def test_media_reads_only_the_images_part_for_generation(setup, actors):  # noqa: F811
    """Lot 1 (DAU-5) : rpg-media lit la partie « images » et sa révision, jamais les notes du MJ ni le reste."""
    access, _, owner = setup
    media = actors("service/media", campaigns={}, scopes=["codex:read"])
    empty = access.art_direction_for_generation(media, COAST)
    assert (empty["status"], empty["revision"], empty["images"]["style"]) == ("none", None, None)
    access.set_art_direction(owner, COAST, art())
    assert access.art_direction_for_generation(media, COAST) == MEDIA_READ
    # Une campagne liée sans version propre lit la fiche de l'univers.
    assert access.art_direction_for_generation(media, COAST, campaign_ref="campaign/a") == MEDIA_READ | {"campaign_ref": "campaign/a"}


@pytest.mark.parametrize("who", ["user/owner", "service/gm-agents", "service/table"])
def test_only_media_reads_the_sheet_for_generation(setup, actors, who):  # noqa: F811
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    with pytest.raises(DomainError, match="^not_found$"):
        access.art_direction_for_generation(actors(who, scopes=["codex:read"]), COAST)


def test_media_without_read_scope_or_on_unknown_targets_gets_nothing(setup, actors):  # noqa: F811
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    with pytest.raises(DomainError, match="^forbidden$"):
        access.art_direction_for_generation(actors("service/media", campaigns={}, scopes=["codex:write"]), COAST)
    media = actors("service/media", campaigns={}, scopes=["codex:read"])
    for universe, campaign in (("universe/missing", None), (COAST, "campaign/unlinked")):
        with pytest.raises(DomainError, match="^not_found$"):
            access.art_direction_for_generation(media, universe, campaign_ref=campaign)
    with pytest.raises(DomainError, match="^validation_error$"):
        access.art_direction_for_generation(media, COAST, campaign_ref="campaign/../a")


def test_media_reads_the_campaign_version_sheet_or_the_base_one_when_empty(setup, actors):  # noqa: F811
    """DAU-4 : la version de campagne a sa fiche ; créée avant que la base en ait une (remarque du lot 0), elle prend
    celle de la base."""
    access, _, owner = setup
    gm = actors(campaigns={"campaign/a": "gm", "campaign/b": "gm", "campaign/v": "gm"})
    media = actors("service/media", campaigns={}, scopes=["codex:read"])
    access.link_campaign(gm, COAST, "campaign/v", version_from="base")  # version créée sans fiche
    access.set_art_direction(owner, COAST, art())
    seen = access.art_direction_for_generation(media, COAST, campaign_ref="campaign/v")
    assert (seen["source"], seen["images"], seen["revision"]) == ("universe", IMAGES, 1)
    neon = {"style": {"en": "Neon cyberpunk"}, "references": [], "palette": [], "avoid": None}
    access.set_art_direction(gm, COAST, art(images=neon), campaign_ref="campaign/v")
    seen = access.art_direction_for_generation(media, COAST, campaign_ref="campaign/v")
    assert (seen["universe_id"], seen["source"], seen["revision"]) == (COAST, "campaign", 1)
    assert seen["images"]["style"] == {"en": "Neon cyberpunk", "fr": None}
    assert access.art_direction_for_generation(media, COAST)["images"] == IMAGES


def test_media_route_for_generation(http):  # noqa: F811
    client, token, *_ = http
    path = "/api/v1/universes/coast/art-direction"
    assert client.put(path, json=GOTHIC).status_code == 200
    assert client.get(path + "/generation").status_code == 404  # le créateur n'a pas cette lecture
    media = {"Authorization": "Bearer " + token("service/media", scopes=["codex:read"], campaigns={})}
    seen = client.get(path + "/generation", headers=media)
    assert seen.status_code == 200 and seen.json() == MEDIA_READ
    linked = client.get(path + "/generation", params={"campaign_ref": "campaign/a"}, headers=media)
    assert linked.status_code == 200 and linked.json()["campaign_ref"] == "campaign/a"
    assert "gm_notes" not in seen.text and "crypte" not in seen.text


# ---------- Lot 2 : proposition de la fiche par l'IA et planche de référence (DAU-3, DAU-9 à DAU-11) ----------
from tests.test_preparation import preparer  # noqa: E402

BOARD = {"sheet_revision": 1, "applied_revision": 1,
         "npc": {"asset": ASSET, "subject": "Old keeper"},
         "place": {"asset": "media:asset/21111111-2222-4333-8444-555555555555", "subject": "Lighthouse"},
         "item": {"asset": "media:asset/31111111-2222-4333-8444-555555555555", "subject": "Brass lantern"},
         "music": {"assets": ["media:asset/41111111-2222-4333-8444-555555555555"], "description": "Organ"}}


def board_task(access, agent, universe=COAST):
    return next((item for item in access.task_queue(agent, kind="art_direction", limit=50)["items"]
                 if item["universe_id"] == universe), None)


def proposal(**changes):
    from rpg_codex.domain.art_direction import ArtDirectionProposal
    return ArtDirectionProposal.model_validate({key: GOTHIC[key] for key in ("images", "sound", "voice", "interface")} | changes)


def test_a_new_universe_queues_its_art_direction_task(setup, actors):  # noqa: F811
    """DAU-9 : créer un univers met en file la proposition de sa fiche et sa planche ; une version de campagne n'en a pas."""
    access, _, owner = setup
    agent = preparer(actors)
    task = board_task(access, agent)
    assert task is not None and (task["target_id"], task["reason"], task["revision"]) == (COAST, "created", 1)
    listed = access.universe_tasks(owner, COAST, kind="art_direction")["items"]
    assert [(item["target_id"], item["state"]) for item in listed] == [(COAST, "queued")]
    gm = actors(campaigns={"campaign/v": "gm"})
    access.link_campaign(gm, COAST, "campaign/v", version_from="base")
    assert {item["universe_id"] for item in access.task_queue(agent, kind="art_direction", limit=50)["items"]} == {
        COAST, "universe/island"}


def test_material_gives_the_lore_and_the_sheet_without_gm_notes(setup, actors):  # noqa: F811
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    material = access.task_material(preparer(actors), COAST, "art_direction", COAST)
    assert material["universe"]["id"] == COAST and isinstance(material["lore"], list)
    sheet = material["art_direction"]
    assert (sheet["status"], sheet["revision"], sheet["images"]["style"]) == ("modified", 1, GOTHIC["images"]["style"])
    assert sheet["updated_at"].endswith("Z") and material["task"]["requested_at"].endswith("Z")
    assert "gm_notes" not in sheet and "crypte" not in str(material)


def test_the_architect_proposes_a_sheet_and_keeps_the_gm_notes(setup, actors):  # noqa: F811
    """DAU-3 : proposition au statut « proposée » ; les notes du MJ restent celles du créateur ; seul l'agent propose."""
    access, _, owner = setup
    agent = preparer(actors)
    done = access.propose_art_direction(agent, COAST, proposal())
    assert (done["status"], done["revision"], done["images"]["style"]) == ("proposed", 1, GOTHIC["images"]["style"])
    assert "gm_notes" not in done
    again = access.propose_art_direction(agent, COAST, proposal(voice={"tone": {"fr": "Vif"}}, expected_revision=1))
    assert (again["revision"], again["voice"]["tone"]["fr"]) == (2, "Vif")
    with pytest.raises(DomainError, match="^conflict$"):
        access.propose_art_direction(agent, COAST, proposal(expected_revision=1))
    with pytest.raises(DomainError, match="^forbidden$"):
        access.propose_art_direction(owner, COAST, proposal(expected_revision=2))
    # Le créateur ajoute ses notes, puis rend la main à l'IA : une proposition ne les efface pas.
    with_notes = access.set_art_direction(owner, COAST, art(proposed=True, expected_revision=2))
    assert with_notes["gm_notes"]["fr"] == GOTHIC["gm_notes"]["fr"]
    kept = access.propose_art_direction(agent, COAST, proposal(expected_revision=3))
    assert "gm_notes" not in kept and kept["status"] == "proposed"
    assert access.get_art_direction(owner, COAST)["gm_notes"] == with_notes["gm_notes"]


def test_a_proposal_never_replaces_a_sheet_modified_by_the_creator(setup, actors):  # noqa: F811
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    with pytest.raises(DomainError, match="^conflict$"):
        access.propose_art_direction(preparer(actors), COAST, proposal(expected_revision=1))
    assert access.get_art_direction(owner, COAST)["status"] == "modified"


def test_a_proposal_only_targets_a_base_universe(setup, actors):  # noqa: F811
    access, _, _ = setup
    with pytest.raises(DomainError, match="^not_found$"):
        access.propose_art_direction(preparer(actors), "universe/missing", proposal())
    with pytest.raises(ValueError):
        proposal(gm_notes={"fr": "secret"})


def test_an_important_change_by_the_creator_queues_a_new_board(setup, actors):  # noqa: F811
    """DAU-11 : images, son ou interface changés par le créateur : nouvelle planche ; notes du MJ ou voix seules : non."""
    access, _, owner = setup
    agent = preparer(actors)
    first = board_task(access, agent)
    access.report_universe_task(agent, COAST, "art_direction", COAST, _report(first["revision"]))
    assert board_task(access, agent) is None
    saved = access.set_art_direction(owner, COAST, art())
    task = board_task(access, agent)
    assert task is not None and task["reason"] == "modified"
    access.report_universe_task(agent, COAST, "art_direction", COAST, _report(task["revision"]))
    notes = art(gm_notes={"fr": "Autre secret"}, voice={"tone": {"fr": "Joyeux"}}, expected_revision=saved["revision"])
    saved = access.set_art_direction(owner, COAST, notes)
    assert board_task(access, agent) is None
    saved = access.set_art_direction(owner, COAST, art(interface={"accent": "#00ffcc"}, expected_revision=saved["revision"]))
    task = board_task(access, agent)
    assert task["reason"] == "modified"


def test_a_proposal_written_by_the_creators_ai_also_queues_a_new_board(setup, actors):  # noqa: F811
    access, _, owner = setup
    agent = preparer(actors)
    access.report_universe_task(agent, COAST, "art_direction", COAST, _report(board_task(access, agent)["revision"]))
    access.set_art_direction(owner, COAST, art(proposed=True))  # set_art_direction, proposed=true (codex:write)
    assert board_task(access, agent)["reason"] == "modified"


def _report(revision, result=None):
    from rpg_codex.domain.tasks import TaskReport
    return TaskReport(request_revision=revision, status="ready", result=BOARD if result is None else result)


def test_the_board_is_in_the_gm_view_only(setup, actors):  # noqa: F811
    access, _, owner = setup
    agent = preparer(actors)
    access.report_universe_task(agent, COAST, "art_direction", COAST, _report(board_task(access, agent)["revision"]))
    board = access.get_art_direction(owner, COAST)["board"]
    assert (board["state"], board["result"]) == ("ready", BOARD)
    seen = access.get_art_direction(player(actors), COAST, campaign_ref="campaign/a")
    assert "board" not in seen and ASSET not in str(seen)
    assert access.art_direction_board_asset(owner, COAST, "npc") == ASSET
    assert access.art_direction_board_asset(owner, COAST, "music-0") == BOARD["music"]["assets"][0]
    for item in ("music-1", "gm_notes", "sheet_revision"):
        with pytest.raises(DomainError, match="^not_found$"):
            access.art_direction_board_asset(owner, COAST, item)
    with pytest.raises(DomainError, match="^forbidden$"):
        access.art_direction_board_asset(player(actors), COAST, "npc", campaign_ref="campaign/a")


def test_a_board_asset_must_be_a_media_asset(setup, actors):  # noqa: F811
    access, _, owner = setup
    agent = preparer(actors)
    forged = BOARD | {"npc": {"asset": "https://evil.example/a.png"}}
    access.report_universe_task(agent, COAST, "art_direction", COAST, _report(1, forged))
    with pytest.raises(DomainError, match="^not_found$"):
        access.art_direction_board_asset(owner, COAST, "npc")


class BoardMedia:
    """Relais du codex vers rpg-media (contrat de PreparedMedia) : un fichier n'est rendu que pour son univers."""

    def __init__(self):
        self.files = {ASSET: (b"\x89PNGfake", "image/png")}

    def file(self, ref, universe_id):
        if ref not in self.files or universe_id != COAST:
            raise DomainError("not_found")
        return self.files[ref]


def test_board_files_are_relayed_to_the_creator_only(http, actors):  # noqa: F811
    client, token, access, membership, owner = http
    client.app.state.prepared_media = BoardMedia()
    agent = preparer(actors)
    access.report_universe_task(agent, COAST, "art_direction", COAST, _report(board_task(access, agent)["revision"]))
    seen = client.get("/api/v1/universes/coast/art-direction/board/npc")
    assert (seen.status_code, seen.headers["content-type"], seen.content) == (200, "image/png", b"\x89PNGfake")
    assert seen.headers["cache-control"] == "no-store"
    assert client.get("/api/v1/universes/coast/art-direction/board/place").status_code == 404  # pas chez media
    assert client.get("/api/v1/universes/coast/art-direction/board/secret").status_code == 422
    alice = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    refused = client.get("/api/v1/universes/coast/art-direction/board/npc", params={"campaign_ref": "campaign/a"}, headers=alice)
    assert refused.status_code == 403 and b"PNG" not in refused.content


def test_board_rest_and_mcp_routes(http):  # noqa: F811
    from tests.test_mcp import call
    client, token, *_ = http
    agent = {"Authorization": "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})}
    body = {key: GOTHIC[key] for key in ("images", "sound", "voice", "interface")}
    done = client.post("/api/v1/universes/coast/art-direction/proposal", json=body, headers=agent)
    assert done.status_code == 200 and done.json()["status"] == "proposed"
    assert client.post("/api/v1/universes/coast/art-direction/proposal", json=body).status_code == 403
    read = call(client, "get_art_direction", {"universe_id": COAST})
    assert read["structuredContent"]["status"] == "proposed" and "board" in read["structuredContent"]
    # Sans rpg-media configuré, le fichier de la planche n'est pas relayé.
    assert client.get("/api/v1/universes/coast/art-direction/board/npc").status_code in (404, 503)


def test_migration_33_admits_the_art_direction_task(engine, actors):  # noqa: F811
    from sqlalchemy import text
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.database import current_version, migrate
    from rpg_codex.domain.repository import Repository
    from rpg_codex.domain.schemas import UniverseCreate
    from tests.test_access import Membership, RulesFixture
    assert migrate(engine, target_version=32) == 32
    owner = actors()
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    access.create_universe(owner, UniverseCreate(id="universe/old", owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                 name={"en": "old"}))  # avant le schéma 33 : pas de tâche, pas d'erreur
    insert = text("INSERT INTO codex_universe_task (universe_id, kind, target_id, status, requested_revision, processed_revision, "
                  "reason, requested_at, updated_at) VALUES (:u, :k, :t, 'queued', 1, 0, 'created', '2026-12-30', '2026-12-30')")
    with engine.begin() as connection:
        assert connection.execute(text("SELECT count(*) FROM codex_universe_task")).scalar() == 0
        connection.execute(insert, {"u": "universe/old", "k": "npc_portrait", "t": "npc/a"})
    assert migrate(engine) == 37 == current_version(engine)  # contrainte reconstruite, tâches gardées
    with engine.begin() as connection:
        connection.execute(insert, {"u": "universe/old", "k": "art_direction", "t": "universe/old"})
        assert connection.execute(text("SELECT count(*) FROM codex_universe_task")).scalar() == 2


# ---------- Lot 6 : interface de l'univers (DAU-17 à DAU-20) ----------
from rpg_codex.domain.interface_theme import TITLE_FONTS, conform  # noqa: E402

CHARTER = {"accent": None, "accent_strong": None, "accent_soft": None, "on_accent": None, "title_font": None}
SCIFI = {"accent": "#22d3ee", "title_font": "Tektur"}  # cyan de l'architecte factice, trop proche du cyan « bonus »


def test_a_confusing_accent_is_replaced_by_its_neighbour_in_the_sheet(setup):  # noqa: F811
    """DAU-19 : la fiche garde la teinte voisine conforme ; la réponse dit ce qui a été remplacé et pourquoi."""
    access, _, owner = setup
    applied, _ = conform("#22d3ee")
    saved = access.set_art_direction(owner, COAST, art(interface=SCIFI))
    assert saved["interface"] == {"accent": applied, "title_font": "Tektur"}
    assert saved["adjusted"] == {"accent": {"requested": "#22d3ee", "applied": applied, "reasons": ["meaning:bonus"]}}
    assert saved["theme"]["accent"] == applied and saved["theme"]["title_font"] == "Tektur"
    read = access.get_art_direction(owner, COAST)
    assert "adjusted" not in read and read["interface"]["accent"] == applied
    # Une fiche déjà conforme n'est pas retouchée et ne porte pas `adjusted`.
    again = access.set_art_direction(owner, COAST, art(interface=read["interface"], expected_revision=1))
    assert "adjusted" not in again and again["interface"] == read["interface"]


@pytest.mark.parametrize("font", ["Comic Sans MS", "Cinzel Decorative", "tektur", "Orbitron"])
def test_the_creator_only_picks_a_listed_title_font(font):
    """DAU-20 : une police hors de la liste des polices libres est refusée."""
    with pytest.raises(ValueError, match="title_font must be one of"):
        art(interface={"accent": None, "title_font": font})
    for listed in TITLE_FONTS:
        assert art(interface={"accent": None, "title_font": listed}).interface.title_font == listed


def test_an_unlisted_font_proposed_by_the_architect_gives_the_charter(setup, actors):  # noqa: F811
    """La proposition de l'IA n'échoue pas pour une police hors liste : la charte, et la réponse le signale."""
    access, _, owner = setup
    agent = preparer(actors)
    done = access.propose_art_direction(agent, COAST, proposal(interface={"accent": "#1e3a8a", "title_font": "Comic Sans MS"}))
    assert done["interface"]["title_font"] is None and done["theme"]["title_font"] is None
    assert done["adjusted"]["title_font"] == {"requested": "Comic Sans MS", "applied": None, "reasons": ["not_listed"]}
    assert done["adjusted"]["accent"]["reasons"] == ["contrast"] and done["interface"]["accent"] == conform("#1e3a8a")[0]


def test_players_read_the_theme_and_nothing_else_of_the_sheet(setup, actors):  # noqa: F811
    access, _, owner = setup
    assert access.art_direction_theme(player(actors), COAST, campaign_ref="campaign/a") == {
        "universe_id": COAST, "campaign_ref": "campaign/a", "theme": CHARTER}
    access.set_art_direction(owner, COAST, art(interface=SCIFI))
    seen = access.art_direction_theme(player(actors), COAST, campaign_ref="campaign/a")
    assert set(seen) == {"universe_id", "campaign_ref", "theme"} and seen["theme"] == theme(SCIFI)
    assert "crypte" not in str(seen) and "Gravure" not in str(seen)
    with pytest.raises(DomainError, match="^not_found$"):
        access.art_direction_theme(actors("user/stranger", campaigns={}), COAST)
    with pytest.raises(DomainError, match="^not_found$"):
        access.art_direction_theme(player(actors), "universe/island", campaign_ref="campaign/a")


@pytest.mark.parametrize("who", ["service/table", "service/characters"])
def test_the_interfaces_read_the_theme_without_a_grant(setup, actors, who):  # noqa: F811
    access, _, owner = setup
    interface = actors(who, campaigns={}, scopes=["codex:read"])
    assert access.art_direction_theme(interface, COAST)["theme"] == CHARTER
    access.set_art_direction(owner, COAST, art(interface=SCIFI))
    assert access.art_direction_theme(interface, COAST, campaign_ref="campaign/a") == {
        "universe_id": COAST, "campaign_ref": "campaign/a", "theme": theme(SCIFI)}
    for universe, campaign in (("universe/missing", None), (COAST, "campaign/unlinked")):
        with pytest.raises(DomainError, match="^not_found$"):
            access.art_direction_theme(interface, universe, campaign_ref=campaign)
    with pytest.raises(DomainError, match="^forbidden$"):
        access.art_direction_theme(actors(who, campaigns={}, scopes=["codex:write"]), COAST)


@pytest.mark.parametrize("who", ["service/media", "service/gm-agents", "service/hub"])
def test_other_services_need_their_usual_rights_for_the_theme(setup, actors, who):  # noqa: F811
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art(interface=SCIFI))
    with pytest.raises(DomainError, match="^not_found$"):
        access.art_direction_theme(actors(who, campaigns={}, scopes=["codex:read"]), COAST)


def test_the_theme_follows_the_campaign_version(setup, actors):  # noqa: F811
    access, _, owner = setup
    gm = actors(campaigns={"campaign/a": "gm", "campaign/b": "gm", "campaign/v": "gm"})
    table = actors("service/table", campaigns={}, scopes=["codex:read"])
    access.set_art_direction(owner, COAST, art())
    access.link_campaign(gm, COAST, "campaign/v", version_from="base")
    access.set_art_direction(gm, COAST, art(interface={"accent": "#ff9f1c", "title_font": "Grenze Gotisch"}, expected_revision=1),
                             campaign_ref="campaign/v")
    for reader in (table, actors("user/player", campaigns={"campaign/v": "player"})):
        assert access.art_direction_theme(reader, COAST, campaign_ref="campaign/v")["theme"]["title_font"] == "Grenze Gotisch"
    assert access.art_direction_theme(table, COAST, campaign_ref="campaign/a")["theme"]["title_font"] == "Cormorant SC"


def test_the_table_and_the_players_see_the_same_theme_in_a_version_without_its_own_sheet(setup, actors):  # noqa: F811
    """Version créée avant la fiche de base : elle prend celle de la base, pour la table comme pour le hub (jeton joueur)."""
    access, _, owner = setup
    gm = actors(campaigns={"campaign/a": "gm", "campaign/b": "gm", "campaign/v": "gm"})
    access.link_campaign(gm, COAST, "campaign/v", version_from="base")  # version sans fiche
    access.set_art_direction(owner, COAST, art(interface=SCIFI))
    table = actors("service/table", campaigns={}, scopes=["codex:read"])
    seen = {access.art_direction_theme(reader, COAST, campaign_ref="campaign/v")["theme"]["title_font"]
            for reader in (table, actors("user/player", campaigns={"campaign/v": "player"}), gm)}
    # Les vues de la fiche disent la même chose (aperçu du Studio, vue joueur).
    seen |= {access.get_art_direction(reader, COAST, campaign_ref="campaign/v")["theme"]["title_font"]
             for reader in (actors("user/player", campaigns={"campaign/v": "player"}), gm)}
    assert seen == {"Tektur"}


def test_an_invalid_stored_interface_gives_the_charter(setup, actors):  # noqa: F811
    """Fiche écrite avant le lot 6 avec une police hors liste et un accent illisible : police de la charte, accent voisin."""
    from rpg_codex.domain.models import ArtDirection
    access, _, owner = setup
    access.set_art_direction(owner, COAST, art())
    with access.repository.transaction() as session:
        row = session.get(ArtDirection, COAST)
        row.interface = {"accent": "#000000", "title_font": "Comic Sans MS"}
        session.add(row)
    seen = access.art_direction_theme(player(actors), COAST, campaign_ref="campaign/a")["theme"]
    assert seen["title_font"] is None and seen["accent"] == conform("#000000")[0]


def test_theme_route(http):  # noqa: F811
    client, token, *_ = http
    path = "/api/v1/universes/coast/art-direction"
    assert client.put(path, json=GOTHIC | {"interface": SCIFI}).status_code == 200
    table = {"Authorization": "Bearer " + token("service/table", scopes=["codex:read"], campaigns={})}
    seen = client.get(path + "/theme", params={"campaign_ref": "campaign/a"}, headers=table)
    assert seen.status_code == 200 and seen.json() == {"universe_id": COAST, "campaign_ref": "campaign/a", "theme": theme(SCIFI)}
    assert "crypte" not in seen.text and "Gravure" not in seen.text
    assert client.get(path + "/theme").json()["theme"] == theme(SCIFI)  # le créateur le lit aussi
    media = {"Authorization": "Bearer " + token("service/media", scopes=["codex:read"], campaigns={})}
    assert client.get(path + "/theme", headers=media).status_code == 404
    refused = client.put(path, json=GOTHIC | {"interface": {"title_font": "Comic Sans MS"}, "expected_revision": 1})
    assert refused.status_code == 422
