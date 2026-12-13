"""Ambiance préparée d'une scène (CDC « Pupitre d'ambiance » v1.0, lot 2 : PA-1, PA-2 ; §13, tests par rôle).

La musique préparée d'une scène (`music`, clé `main`) porte le ton de la scène (`data.ambiance`), dans le vocabulaire de
la bibliothèque libre de rpg-media : proposé par l'agent de préparation, modifiable par le MJ (créateur) seulement. La
table le met au lancement de la scène, sauf ambiance verrouillée (rpg-table).
"""
import pytest

from rpg_codex.domain.preparation import PreparedCorrection, element_id
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_preparation import U, element, preparer, submit, world


def music(data):
    return element("music", "main", None, "music", data=data, status="in_progress")


def test_the_preparation_proposes_the_tone_of_a_scene_and_only_the_gm_changes_it(setup, actors):
    """PA-2 : ambiance proposée par l'IA à la préparation, modifiable par le MJ ; un joueur n'y touche jamais."""
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, music(
        {"mood": "brume inquiète", "query": "harbor fog", "query_lang": "en", "ambiance": "mystere"})))
    ident = element_id("scene/dock", "music", "main")
    row = access.get_prepared_element(owner, U, ident)
    assert row["data"] == {"mood": "brume inquiète", "query": "harbor fog", "query_lang": "en", "ambiance": "mystere"}

    with failure("forbidden"):  # tests par rôle : un joueur ne modifie pas l'ambiance préparée
        access.correct_prepared_element(player(actors), U, ident, PreparedCorrection(
            expected_revision=row["revision"], data={**row["data"], "ambiance": "calme"}), campaign_ref="campaign/a")
    corrected = access.correct_prepared_element(owner, U, ident, PreparedCorrection(
        expected_revision=row["revision"], data={**row["data"], "ambiance": "tension"}))
    assert corrected["corrected"] and corrected["data"]["ambiance"] == "tension"
    again = access.store_prepared_elements(agent, U, "scene/dock", submit(0, music({"mood": "calme", "ambiance": "calme"})))
    assert again["skipped_corrected"] == [ident]  # l'IA ne réécrit jamais le choix du MJ (PS-6)
    assert access.get_prepared_element(owner, U, ident)["data"]["ambiance"] == "tension"


@pytest.mark.parametrize("ambiance", ["combat", "exploration", "Mystère", "", 3])
def test_the_tone_of_a_scene_is_a_tone_of_the_library(setup, actors, ambiance):
    """Les modes (narration, exploration, combat) suivent la partie ; une scène ne porte qu'un ton ou la taverne."""
    access, _, owner = setup
    world(access, owner)
    with failure("validation_error"):
        access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, music({"mood": "x", "ambiance": ambiance})))


def test_a_music_without_tone_stays_valid(setup, actors):
    """Les préparations d'avant le lot 2 n'ont pas de ton : elles restent jouables, sans reprise."""
    access, _, owner = setup
    world(access, owner)
    access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, music({"mood": "brume", "query": "fog"})))
    assert "ambiance" not in access.get_prepared_element(owner, U, element_id("scene/dock", "music", "main"))["data"]


def test_changing_the_tone_of_a_sound_bank_music_keeps_its_license(setup, actors):
    """Le Studio renvoie l'origine et la licence d'un son de banque : le crédit CC BY reste affiché à la table."""
    access, _, owner = setup
    world(access, owner)
    credit = {"source": "incompetech", "license": "CC BY 4.0", "attribution": "Kevin MacLeod"}
    access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, element(
        "music", "main", None, "music", data={"mood": "brume", "ambiance": "mystere"}, origin="sound_bank", license=credit)))
    ident = element_id("scene/dock", "music", "main")
    row = access.get_prepared_element(owner, U, ident)
    corrected = access.correct_prepared_element(owner, U, ident, PreparedCorrection(
        expected_revision=row["revision"], data={**row["data"], "ambiance": "repos"}, origin=row["origin"],
        license=row["license"]))
    assert (corrected["origin"], corrected["license"], corrected["data"]["ambiance"]) == ("sound_bank", credit, "repos")
