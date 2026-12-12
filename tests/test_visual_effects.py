"""Effets visuels de combat, lot 1 : association automatique élément → effet (EV-8), y compris pour un sort ou un objet
inventé dans l'univers. Les éléments viennent des événements du moteur de règles (rpg-rules, `events[].element`)."""
import pytest

from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import EntityCreate
from rpg_codex.domain.visual_effects import EffectElement, generate
from tests.test_access import actors, engine, player, setup  # noqa: F401 - fixtures partagées
from tests.test_rest import http  # noqa: F401

FIREBALL = {"kind": "spell", "ref": "spell/fireball", "school": "evocation", "damage_types": ["fire"], "shape": "sphere",
            "delivery": "save", "range": "feet"}
FIRE_BOLT = {"kind": "spell", "ref": "spell/fire-bolt", "school": "evocation", "damage_types": ["fire"], "delivery": "ranged",
             "range": "feet"}
REND = {"kind": "monster_action", "ref": "monster/adult-red-dragon/rend", "damage_types": ["slashing", "fire"],
        "delivery": "melee", "range": "reach"}
CURE = {"kind": "spell", "ref": "spell/cure-wounds", "school": "abjuration", "range": "touch", "healing": True}
LIGHTNING_BOLT = {"kind": "spell", "ref": "spell/lightning-bolt", "school": "evocation", "damage_types": ["lightning"],
                  "shape": "line", "delivery": "save"}
HOLD = {"kind": "spell", "ref": "spell/hold-person", "school": "enchantment", "delivery": "save"}
PRONE = {"kind": "condition", "ref": "condition/prone"}


def effect(element, text=""):
    return generate(EffectElement.model_validate(element), text)


@pytest.mark.parametrize("element, family, theme, size", [
    (FIREBALL, "zone_burst", "fire", "large"),
    (FIRE_BOLT, "projectile", "fire", "medium"),
    (REND, "impact", "slashing", "medium"),
    (CURE, "healing", "healing", "medium"),
    (LIGHTNING_BOLT, "ray", "lightning", "large"),
    (HOLD, "impact", "psychic", "medium"),
    (PRONE, "condition", "physical", "small"),
    ({"kind": "action", "label": "Épée longue", "damage_types": ["slashing"], "delivery": "attack"}, "impact", "slashing", "medium"),
    ({"kind": "spell", "ref": "spell/spirit-guardians", "school": "conjuration", "damage_types": ["radiant"], "shape": "emanation"},
     "aura", "radiant", "large"),
])
def test_generated_from_school_damage_type_and_shape(element, family, theme, size):
    """EV-8 : la famille vient de la forme de zone et du mode d'attaque, le thème du type de dégâts, puis de l'école."""
    generated = effect(element)
    assert generated["effect"] == family and generated["params"]["theme"] == theme and generated["params"]["size"] == size
    assert generated["params"]["color"].startswith("#") and len(generated["params"]["color"]) == 7
    assert generated == effect(element)  # déterministe


def test_invented_elements_get_an_effect_from_their_text():
    """Un sort ou un objet inventé sans données de règles : thème et famille déduits de son nom et de son texte (FR ou EN)."""
    lance = effect({"kind": "ability", "ref": "codex:ability/ice-lance", "label": "Lance de givre"},
                   "Projette une lance de glace qui transperce la cible.")
    assert lance["effect"] == "projectile" and lance["params"]["theme"] == "cold"
    blade = effect({"kind": "item", "ref": "codex:item/ember-blade", "label": "Lame des braises"}, "Une épée enflammée.")
    assert blade["effect"] == "impact" and blade["params"]["theme"] == "fire"
    balm = effect({"kind": "ability", "label": "Baume des fées"}, "Soigne les blessures d'un allié.")
    assert balm["effect"] == "healing" and balm["params"]["theme"] == "healing"
    unknown = effect({"kind": "ability", "label": "Geste étrange"})
    assert unknown["effect"] == "impact" and unknown["params"]["theme"] == "arcane"  # toujours un effet, jamais d'erreur


def test_keywords_match_whole_words_only():
    """Un mot-clé ne compte qu'en début de mot : « besoin » n'est pas un soin, « sacrifice » n'est pas de la glace."""
    lance = effect({"kind": "ability", "label": "Lance de givre"}, "Si besoin, projette une lance de glace.")
    assert lance["effect"] == "projectile" and lance["params"]["theme"] == "cold"
    dagger = effect({"kind": "item", "label": "Dague du sacrifice"}, "Une lame obscure au service du culte.")
    assert dagger["effect"] == "impact" and dagger["params"]["theme"] == "arcane"
    assert effect({"kind": "ability", "label": "Portrait gris"}, "Rien de spécial, une balance.")["effect"] == "impact"
    # « lance » est aussi un verbe, « traître » n'est pas un trait, « divination » n'est pas divin.
    oath = effect({"kind": "ability", "label": "Serment du traître"}, "Le mage lance une divination sur sa victime.")
    assert oath["effect"] == "impact" and oath["params"]["theme"] == "arcane"
    assert effect({"kind": "ability", "label": "Trait divin"})["effect"] == "projectile"
    assert effect({"kind": "ability", "label": "Trait divin"})["params"]["theme"] == "radiant"


def invent(access, owner, universe="coast", visibility="players"):
    access.create_entity(owner, EntityCreate(
        id="ability/ice-lance", universe_id="universe/" + universe, type="ability", name={"fr": "Lance de givre"},
        visibility=visibility, field_visibility={"name": "players", "data": "players", "data.effect": "players"},
        data={"kind": "spell", "effect": {"fr": "Projette une lance de glace qui transperce la cible."}}))


def test_resolve_reads_invented_elements_with_the_reader_view(setup, actors):  # noqa: F811
    """Le codex lit le texte de l'élément inventé avec les droits de l'appelant : une capacité cachée au joueur ne lui
    donne qu'un effet générique, sans erreur qui trahirait son existence."""
    access, membership, owner = setup
    invent(access, owner)
    elements = [EffectElement.model_validate(e) for e in
                (FIREBALL, {"kind": "ability", "ref": "codex:ability/ice-lance"})]
    resolved = access.resolve_visual_effects(owner, "universe/coast", elements)
    assert resolved["universe_id"] == "universe/coast"
    [fireball, lance] = resolved["associations"]
    assert fireball["element"] == "spell/fireball" and fireball["effect"] == "zone_burst" and fireball["origin"] == "generated"
    assert lance["element"] == "codex:ability/ice-lance" and lance["effect"] == "projectile" and lance["params"]["theme"] == "cold"
    unrevealed = access.resolve_visual_effects(player(actors), "universe/coast", elements, campaign_ref="campaign/a")
    assert unrevealed["associations"][1]["params"]["theme"] == "arcane"  # pas encore révélée : effet générique
    access.reveal(owner, "universe/coast", "ability/ice-lance", "campaign/a", scope="all_fields")
    assert access.resolve_visual_effects(player(actors), "universe/coast", elements, campaign_ref="campaign/a") == resolved

    invent(access, owner, universe="island", visibility="gm")
    hidden = access.resolve_visual_effects(player(actors, "b"), "universe/island", elements[1:], campaign_ref="campaign/b")
    assert hidden["associations"][0]["params"]["theme"] == "arcane"
    with pytest.raises(DomainError, match="^not_found$"):
        access.resolve_visual_effects(actors("user/stranger", campaigns={}), "universe/coast", elements)


def test_rest_and_mcp_agree(http):  # noqa: F811
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    body = {"elements": [FIREBALL, {"kind": "action", "label": "Arc court", "damage_types": ["piercing"], "delivery": "attack"}]}
    rest = client.post("/api/v1/universes/coast/visual-effects/resolve", json=body)
    assert rest.status_code == 200
    assert [(a["element"], a["effect"]) for a in rest.json()["associations"]] == [("spell/fireball", "zone_burst"),
                                                                                  ("label:Arc court", "impact")]
    mcp = call(client, "resolve_visual_effects", {"universe_id": "universe/coast", **body})
    assert not mcp.get("isError") and mcp["structuredContent"] == rest.json()
    assert client.post("/api/v1/universes/coast/visual-effects/resolve", json={"elements": [{"kind": "laser"}]}).status_code == 422
    assert client.post("/api/v1/universes/coast/visual-effects/resolve", json={"elements": [FIREBALL] * 51}).status_code == 422
