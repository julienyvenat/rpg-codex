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


# ---------- Lot 4 : association modifiable dans le Studio (EV-9) et style de l'univers (EV-10) ----------
from rpg_codex.domain.visual_effects import EffectOverride, EffectsStyle  # noqa: E402

LANCE = {"kind": "ability", "ref": "codex:ability/ice-lance"}


def change(element, effect="aura", theme="necrotic", size="large", color=None, revision=None):
    return EffectOverride.model_validate({"element": element, "effect": effect, "theme": theme, "size": size,
                                          "color": color, "expected_revision": revision})


def resolve(access, actor, elements, **kwargs):
    return access.resolve_visual_effects(actor, "universe/coast", [EffectElement.model_validate(e) for e in elements],
                                         **kwargs)["associations"]


def test_invented_spell_gets_an_effect_that_the_studio_modifies(setup, actors):  # noqa: F811
    """§13 : un sort inventé reçoit un effet automatique, modifiable dans le Studio ; l'origine générée / modifiée est
    conservée, et revenir à l'effet généré efface la modification."""
    access, membership, owner = setup
    invent(access, owner)
    listed = access.list_visual_effects(owner, "universe/coast")
    [lance] = [a for a in listed["associations"] if a["element"] == "codex:ability/ice-lance"]
    assert (lance["effect"], lance["params"]["theme"], lance["origin"], lance["kind"]) == ("projectile", "cold", "generated", "ability")
    assert lance["label"] == "Lance de givre" and lance["revision"] is None

    saved = access.set_visual_effect(owner, "universe/coast", change(LANCE, "ray", "lightning", "large"))
    assert (saved["effect"], saved["params"]["theme"], saved["origin"], saved["revision"]) == ("ray", "lightning", "modified", 1)
    assert saved["params"]["color"] == "#a8b8ff"  # couleur du thème, faute de couleur choisie
    [modified] = resolve(access, owner, [LANCE])
    assert (modified["effect"], modified["params"]["theme"], modified["origin"]) == ("ray", "lightning", "modified")
    # Un sort du SRD aussi, avec une couleur choisie ; la liste du Studio le montre.
    access.set_visual_effect(owner, "universe/coast", change(FIREBALL, color="#123456"))
    [fireball] = resolve(access, owner, [FIREBALL])
    assert (fireball["effect"], fireball["params"]["color"], fireball["origin"]) == ("aura", "#123456", "modified")
    assert {a["element"]: a["origin"] for a in access.list_visual_effects(owner, "universe/coast")["associations"]} == {
        "codex:ability/ice-lance": "modified", "spell/fireball": "modified"}

    with pytest.raises(DomainError, match="^conflict$"):
        access.set_visual_effect(owner, "universe/coast", change(LANCE, revision=None))  # déjà modifiée : révision attendue
    with pytest.raises(DomainError, match="^conflict$"):
        access.set_visual_effect(owner, "universe/coast", change(CURE, revision=1))  # première modification : pas de révision
    assert access.set_visual_effect(owner, "universe/coast", change(LANCE, "impact", revision=1))["revision"] == 2
    access.reset_visual_effect(owner, "universe/coast", "codex:ability/ice-lance")
    [back] = resolve(access, owner, [LANCE])
    assert (back["effect"], back["params"]["theme"], back["origin"]) == ("projectile", "cold", "generated")
    with pytest.raises(DomainError, match="^not_found$"):
        access.reset_visual_effect(owner, "universe/coast", "codex:ability/ice-lance")
    # Une autre univers garde ses propres associations.
    assert access.resolve_visual_effects(owner, "universe/island", [EffectElement.model_validate(FIREBALL)])[
        "associations"][0]["origin"] == "generated"


def test_who_modifies_and_what_players_get(setup, actors):  # noqa: F811
    """Le créateur ou le MJ délégué modifient ; un joueur ne lit ni ne modifie la liste. Une modification sur un élément
    qui lui est caché ne lui parvient pas : il garde l'effet générique, qui ne trahit rien."""
    access, membership, owner = setup
    invent(access, owner, visibility="gm")
    editor = actors("user/editor", campaigns={"campaign/a": "gm"})
    access.grant_gm(owner, "universe/coast", "user/editor", can_edit=True)
    access.set_visual_effect(editor, "universe/coast", change(LANCE), campaign_ref="campaign/a")
    assert resolve(access, owner, [LANCE])[0]["origin"] == "modified"
    with pytest.raises(DomainError, match="^forbidden$"):
        access.list_visual_effects(player(actors), "universe/coast", campaign_ref="campaign/a")
    with pytest.raises(DomainError, match="^forbidden$"):
        access.set_visual_effect(player(actors), "universe/coast", change(FIREBALL), campaign_ref="campaign/a")
    with pytest.raises(DomainError, match="^not_found$"):
        access.set_visual_effect(actors("user/stranger", campaigns={}), "universe/coast", change(FIREBALL))
    [hidden] = resolve(access, player(actors), [LANCE], campaign_ref="campaign/a")
    assert (hidden["effect"], hidden["params"]["theme"], hidden["origin"]) == ("impact", "arcane", "generated")
    access.set_visual_effect(owner, "universe/coast", change(FIREBALL))
    assert resolve(access, player(actors), [FIREBALL], campaign_ref="campaign/a")[0]["effect"] == "aura"


def test_universe_style_adjusts_colours_and_rendering(setup):
    """EV-10 : la partie « effets » de la direction artistique ajuste couleurs et rendu de tous les effets de l'univers ;
    une couleur choisie pour un thème ou pour un élément l'emporte."""
    access, membership, owner = setup
    plain_fire = resolve(access, owner, [FIREBALL])[0]["params"]
    assert plain_fire["style"] == "default" and plain_fire["color"] == "#ff6a1a"
    assert access.list_visual_effects(owner, "universe/coast")["style"] == {
        "description": None, "render": "auto", "applied": "default", "colors": {}, "revision": None}

    icy = access.set_visual_effects_style(owner, "universe/coast", EffectsStyle.model_validate(
        {"description": {"fr": "Magie glacée et cristalline, éclats de givre."}}))
    assert (icy["render"], icy["applied"], icy["revision"]) == ("auto", "crystalline", 1)
    fire = resolve(access, owner, [FIREBALL])[0]["params"]
    assert fire["style"] == "crystalline" and fire["color"] != plain_fire["color"] and fire["theme"] == "fire"
    assert resolve(access, owner, [FIREBALL])[0]["params"] == fire  # déterministe

    smoky = access.set_visual_effects_style(owner, "universe/coast", EffectsStyle.model_validate(
        {"description": {"en": "Dark and smoky sorcery"}, "colors": {"fire": "#aa2200"}, "expected_revision": 1}))
    assert smoky["applied"] == "smoky"
    fire, bolt = (a["params"] for a in resolve(access, owner, [FIREBALL, LIGHTNING_BOLT]))
    assert (fire["style"], fire["color"]) == ("smoky", "#aa2200")  # couleur choisie pour le thème
    assert bolt["style"] == "smoky" and bolt["color"] != "#a8b8ff"  # couleur du thème assombrie
    access.set_visual_effect(owner, "universe/coast", change(FIREBALL, "zone_burst", "fire", color="#ffffff"))
    assert resolve(access, owner, [FIREBALL])[0]["params"] == {"theme": "fire", "color": "#ffffff", "size": "large",
                                                               "style": "smoky"}
    # Le rendu choisi l'emporte sur la description ; « default » garde les couleurs de base.
    plain = access.set_visual_effects_style(owner, "universe/coast", EffectsStyle.model_validate(
        {"description": {"en": "Dark and smoky sorcery"}, "render": "default", "expected_revision": 2}))
    assert plain["applied"] == "default" and resolve(access, owner, [LIGHTNING_BOLT])[0]["params"]["color"] == "#a8b8ff"
    with pytest.raises(DomainError, match="^conflict$"):
        access.set_visual_effects_style(owner, "universe/coast", EffectsStyle.model_validate({"render": "smoky"}))
    with pytest.raises(Exception):
        EffectsStyle.model_validate({"colors": {"fire": "red"}})
    with pytest.raises(Exception):
        EffectsStyle.model_validate({"render": "pixel"})


def test_campaign_version_uses_the_universe_settings(setup, actors):  # noqa: F811
    """Une campagne qui joue sur sa propre version de l'univers garde les effets et le style de l'univers de base."""
    access, membership, owner = setup
    gm = actors(campaigns={"campaign/a": "gm", "campaign/b": "gm", "campaign/v": "gm"})
    access.link_campaign(gm, "universe/coast", "campaign/v", version_from="base")
    access.set_visual_effect(owner, "universe/coast", change(FIREBALL))
    access.set_visual_effects_style(owner, "universe/coast", EffectsStyle.model_validate({"render": "smoky"}))
    [fireball] = resolve(access, gm, [FIREBALL], campaign_ref="campaign/v")
    assert (fireball["effect"], fireball["origin"], fireball["params"]["style"]) == ("aura", "modified", "smoky")


def test_lot4_rest_and_mcp_agree(http):  # noqa: F811
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    path = "/api/v1/universes/coast/visual-effects"
    put = client.put(path + "/associations", json={"element": FIREBALL, "effect": "ray", "theme": "cold", "size": "large"})
    assert put.status_code == 200 and put.json()["origin"] == "modified"
    style = client.put(path + "/style", json={"render": "crystalline", "colors": {"cold": "#c8f4ff"}})
    assert style.status_code == 200 and style.json()["applied"] == "crystalline"
    listed = client.get(path)
    assert listed.status_code == 200 and listed.json()["style"]["revision"] == 1
    mcp = call(client, "list_visual_effects", {"universe_id": "universe/coast"})
    assert not mcp.get("isError") and mcp["structuredContent"] == listed.json()
    resolved = client.post(path + "/resolve", json={"elements": [FIREBALL]}).json()["associations"][0]
    assert (resolved["effect"], resolved["params"]["color"], resolved["params"]["style"]) == ("ray", "#c8f4ff", "crystalline")
    assert client.delete(path + "/associations", params={"element": "spell/fireball"}).status_code == 204
    assert client.delete(path + "/associations", params={"element": "spell/fireball"}).status_code == 404
    done = call(client, "set_visual_effect", {"universe_id": "universe/coast", "element": FIREBALL, "effect": "aura",
                                              "theme": "fire", "size": "large"})
    assert not done.get("isError") and done["structuredContent"]["origin"] == "modified"
    assert not call(client, "reset_visual_effect", {"universe_id": "universe/coast", "element": "spell/fireball"}).get("isError")
    styled = call(client, "set_visual_effects_style", {"universe_id": "universe/coast", "render": "smoky", "expected_revision": 1})
    assert not styled.get("isError") and styled["structuredContent"]["applied"] == "smoky"
    assert client.put(path + "/associations", json={"element": FIREBALL, "effect": "laser", "theme": "fire",
                                                    "size": "large"}).status_code == 422
    assert client.put(path + "/style", json={"colors": {"fire": "url(x)"}}).status_code == 422


def test_migration_16_adds_the_effects_tables(engine):  # noqa: F811
    """Une installation existante (schéma 15) reçoit les deux tables, vides : tout y reste généré, sans style."""
    from sqlalchemy import inspect
    from rpg_codex.domain.database import current_version, migrate
    assert migrate(engine, target_version=15) == 15
    assert not {"codex_visual_effect", "codex_art_direction"} & set(inspect(engine).get_table_names())
    assert migrate(engine) == 19 and current_version(engine) == 19 and migrate(engine) == 19
    assert {"codex_visual_effect", "codex_art_direction"} <= set(inspect(engine).get_table_names())


def test_review_keys_probes_and_concurrent_reset(setup, actors):  # noqa: F811
    """Une clé que les événements n'envoient jamais est refusée ; un joueur ne sonde pas les libellés modifiés ; revenir
    à l'effet généré respecte une modification faite entre-temps."""
    access, membership, owner = setup
    for wrong in ({"kind": "spell", "ref": "rules:spell/fireball"}, {"kind": "condition", "ref": "spell/fireball"},
                  {"kind": "item", "ref": "item/ember"}, {"kind": "action"}):
        with pytest.raises(Exception, match="must match|label"):
            change(wrong)
    blade = {"kind": "action", "label": "Lame du Néant", "delivery": "melee"}
    access.set_visual_effect(owner, "universe/coast", change(blade))
    assert resolve(access, owner, [blade])[0]["origin"] == "modified"
    [probed] = resolve(access, player(actors), [blade], campaign_ref="campaign/a")
    assert (probed["effect"], probed["origin"]) == ("impact", "generated")
    access.set_visual_effect(owner, "universe/coast", change(blade, "ray", revision=1))
    with pytest.raises(DomainError, match="^conflict$"):
        access.reset_visual_effect(owner, "universe/coast", "label:Lame du Néant", expected_revision=1)
    access.reset_visual_effect(owner, "universe/coast", "label:Lame du Néant", expected_revision=2)
