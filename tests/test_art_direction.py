"""Fiche « direction artistique » d'un univers (CDC « Direction artistique par univers », lot 0)."""
import pytest

from rpg_codex.domain.art_direction import ArtDirectionSet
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
          "interface": {"accent": "#8fd8ff", "title_font": "Cormorant SC"},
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
    assert seen == {"universe_id": COAST, "interface": GOTHIC["interface"]}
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
    assert migrate(engine) == 31 == current_version(engine) and migrate(engine) == 31
    assert {"status", "images", "sound", "voice", "interface", "gm_notes"} <= {
        column["name"] for column in inspect(engine).get_columns("codex_art_direction")}
    with engine.connect() as connection:
        effects, revision, status = connection.execute(text("SELECT effects, revision, status FROM codex_art_direction")).one()
    effects = json.loads(effects) if isinstance(effects, str) else effects  # texte avec SQLite, objet avec PostgreSQL
    assert (effects, revision, status) == ({"render": "smoky"}, 4, None)
