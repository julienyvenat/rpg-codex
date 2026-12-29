"""Personnages prêts à jouer d'un scénario (YVE-120 R-5) : `data.pregens`."""
from uuid import uuid4

import httpx
from pydantic import ValidationError
import pytest
from sqlmodel import Session

from rpg_codex.config import Settings
from rpg_codex.core.rules import RulesProvider, UnavailableRules
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.archive import read_zip
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, ScenarioData, UniverseCreate, UniversePatch
from rpg_codex.domain.search import IndexWorker
from rpg_codex.core.embeddings import DeterministicEmbeddings
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup  # noqa: F401
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401
from tests.test_scenarios import story_entity

ASSET = "media:asset/" + str(uuid4())


def rules_pregen(id="mara", **over):
    return {"id": id, "name": {"fr": "Mara", "en": "Mara"}, "summary": {"en": None, "fr": "Guide du port"}, "class_ref": "class/fighter",
            "species_ref": "species/dwarf", "background_ref": "background/soldier", "portrait_prompt": "A stern dwarf guide",
            "portrait_asset": ASSET, **over}


def text_pregen(id="vagabond", **over):
    return {"id": id, "name": {"en": None, "fr": "Le vagabond"}, "text_sheet": {"en": None, "fr": "Force : bonne. Lame courte."}, **over}


def scenario(*pregens, **over):
    return story_entity("scenario", "light", {"premise": {"en": "A lighthouse goes dark"}, "pregens": list(pregens)}, **over)


def test_pregen_schema_constraints():
    data = ScenarioData.model_validate({"pregens": [rules_pregen(), text_pregen(), rules_pregen("both", text_sheet={"en": "x"}),
                                                    rules_pregen("long", name={"fr": "x" * 120}, summary={"fr": "y" * 2000})]})
    assert [p.id for p in data.pregens] == ["mara", "vagabond", "both", "long"] and ScenarioData.model_validate({}).pregens == []
    for bad in ([rules_pregen(), rules_pregen()],  # id en double
                [rules_pregen(class_ref=None)],  # les trois références ou aucune
                [{"id": "x", "name": {"fr": "X"}}],  # ni références ni fiche texte
                [rules_pregen(id="Bad Id")], [rules_pregen(class_ref="rules:class/fighter")], [rules_pregen(species_ref="class/elf")],
                [rules_pregen(portrait_asset="media:asset/nope")], [rules_pregen(portrait_asset="asset/" + str(uuid4()))],
                [rules_pregen(portrait_prompt="x" * 601)], [text_pregen(text_sheet={"fr": "x" * 20001})],
                [rules_pregen(name={"fr": "x" * 121})], [rules_pregen(name={"en": "ok", "fr": "x" * 121})],
                [rules_pregen(summary={"en": "x" * 2001})],
                [rules_pregen(extra=1)], [rules_pregen(f"p{i}") for i in range(7)]):
        with pytest.raises(ValidationError):
            ScenarioData.model_validate({"pregens": bad})
    entity = EntityCreate.model_validate(scenario(text_pregen()).model_dump() | {"field_visibility": {
        "data.pregens": "players", "data.pregens.name": "players", "data.pregens.class_ref": "players", "data.pregens.portrait_asset": "gm"}})
    assert entity.data["pregens"] == [text_pregen()]  # champs absents retirés (clean_data)


def test_create_and_update_check_rules_refs(setup):
    access, _, owner = setup
    rules = access.rules
    created = access.create_entity(owner, scenario(rules_pregen(), text_pregen()))
    assert created["data"]["pregens"][0]["class_ref"] == "class/fighter" and created["data"]["pregens"][1]["text_sheet"]["fr"] == "Force : bonne. Lame courte."
    assert sorted(c["check"] for c in rules.calls) == ["background/soldier", "class/fighter", "species/dwarf"]
    assert all(c["edition_id"] == "dnd5e-srd-5.2.1" for c in rules.calls)
    rules.calls.clear()
    access.update_entity(owner, "universe/coast", "scenario/light", EntityPatch(expected_revision=1, data={"pregens": [
        rules_pregen(), rules_pregen("ana", class_ref="class/wizard")]}))
    assert [c["check"] for c in rules.calls] == ["class/wizard"]  # seules les nouvelles références sont confirmées
    with failure("validation_error"):
        access.update_entity(owner, "universe/coast", "scenario/light", EntityPatch(expected_revision=2, data={"pregens": [
            rules_pregen(class_ref="class/missing")]}))
    rules.unavailable = True
    with failure("service_unavailable"):
        access.create_entity(owner, story_entity("scenario", "other", {"pregens": [rules_pregen(species_ref="species/elf")]}))
    access.create_entity(owner, story_entity("scenario", "text", {"pregens": [text_pregen()]}))  # fiche texte : rules non consulté
    with pytest.raises(ValidationError):
        story_entity("scenario", "bad", {"pregens": [text_pregen(), text_pregen()]})
    with failure("conflict"):  # une édition changée rendrait les références des prêts-à-jouer invalides
        access.update_universe(owner, "universe/coast", UniversePatch(expected_revision=1, edition_id="other-edition"))
    access.update_universe(owner, "universe/island", UniversePatch(expected_revision=1, edition_id="other-edition"))
    rules.unavailable = False
    with failure("validation_error"):  # option absente de l'édition de l'univers
        access.create_entity(owner, story_entity("scenario", "isle", {"pregens": [rules_pregen()]}, universe_id="universe/island"))


def sf_pregen(id="nadia", **over):
    """Prêt-à-jouer Starfinder 2e (YVE-505, YVE-506) : ascendance (et héritage au besoin) au lieu de l'espèce."""
    return {"id": id, "name": {"en": "Nadia", "fr": "Nadia"}, "class_ref": "class/operative", "ancestry_ref": "ancestry/human",
            "heritage_ref": "heritage/urbanite-human", "background_ref": "background/bounty-hunter", **over}


def test_starfinder_pregens_name_an_ancestry_instead_of_a_species(setup):
    data = ScenarioData.model_validate({"pregens": [sf_pregen(), sf_pregen("sans-heritage", heritage_ref=None)]})
    assert data.pregens[0].ancestry_ref == "ancestry/human" and data.pregens[1].heritage_ref is None
    for bad in ([sf_pregen(species_ref="species/dwarf")],  # espèce ou ascendance, pas les deux
                [sf_pregen(ancestry_ref=None)],  # héritage sans ascendance
                [sf_pregen(ancestry_ref="species/human")], [sf_pregen(heritage_ref="ancestry/human")],
                [rules_pregen(heritage_ref="heritage/urbanite-human")]):  # héritage avec une espèce
        with pytest.raises(ValidationError):
            ScenarioData.model_validate({"pregens": bad})
    access, _, owner = setup
    access.create_entity(owner, story_entity("scenario", "kepler", {"pregens": [sf_pregen()]}))
    assert sorted(c["check"] for c in access.rules.calls) == ["ancestry/human", "background/bounty-hunter", "class/operative",
                                                              "heritage/urbanite-human"]


def test_unconfigured_rules_refuses_rules_pregens_but_not_text_ones(engine, actors):
    migrate(engine)
    access = AccessService(Repository(engine), Membership(), UnavailableRules())
    owner = actors()
    access.create_universe(owner, UniverseCreate(id="universe/coast", owner_sub=owner.sub, edition_id="homebrew-x", name={"fr": "Côte"}))
    access.create_entity(owner, scenario(text_pregen()))
    with failure("service_unavailable"):
        access.create_entity(owner, story_entity("scenario", "rules", {"pregens": [rules_pregen()]}))


def test_field_visibility_projects_pregens_to_players(setup, actors):
    access, _, owner = setup
    access.create_entity(owner, scenario(rules_pregen(), text_pregen(), visibility="players", field_visibility={
        "name": "players", "data": "players", "data.pregens": "players", "data.pregens.id": "players", "data.pregens.name": "players",
        "data.pregens.summary": "players", "data.pregens.class_ref": "players"}))
    access.reveal(owner, "universe/coast", "scenario/light", "campaign/a", scope="all_fields")
    seen = access.get_entity(player(actors), "universe/coast", "scenario/light", campaign_ref="campaign/a")
    pregens = seen["data"]["pregens"]
    assert [p["id"] for p in pregens] == ["mara", "vagabond"] and pregens[0]["class_ref"] == "class/fighter"
    assert "portrait_asset" not in pregens[0] and "text_sheet" not in pregens[1] and "premise" not in seen["data"]
    with pytest.raises(ValidationError):
        scenario(field_visibility={"data.pregens.unknown": "players"})


def test_search_indexes_pregen_texts_not_refs_or_assets(setup):
    access, _, owner = setup
    provider = DeterministicEmbeddings(development=True, dimensions=16)
    access.embeddings = provider
    access.create_entity(owner, scenario(rules_pregen(summary={"en": "Lighthouse keeper"}), text_pregen(text_sheet={"en": "Quarterstaff wanderer"})))
    IndexWorker(access.repository, provider).run()
    assert access.search(owner, "universe/coast", "quarterstaff")["total"] == 1
    assert access.search(owner, "universe/coast", "keeper")["total"] == 1
    assert access.search(owner, "universe/coast", "fighter")["total"] == 0
    assert access.search(owner, "universe/coast", ASSET.split("/")[1][:8])["total"] == 0


def test_archive_roundtrip_keeps_pregens(setup, tmp_path):
    access, _, owner = setup
    access.create_entity(owner, scenario(rules_pregen(), text_pregen()))
    exported = access.export_archive(owner, "universe/coast")
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.import_archive(owner, "universe/coast", exported, dry_run=False)
    again = restored.get_entity(owner, "universe/coast", "scenario/light", bilingual=True)
    assert again["data"]["pregens"] == [rules_pregen(), text_pregen()]
    assert sorted(read_zip(exported)[0], key=lambda r: r["path"]) == sorted(read_zip(restored.export_archive(owner, "universe/coast"))[0], key=lambda r: r["path"])
    target.dispose()


def test_mcp_create_and_update_accept_pregens(http):
    client, token, access, membership, owner = http
    created = call(client, 'create_entity', {'universe_id': 'universe/coast', 'entity': scenario(rules_pregen()).model_dump()})
    assert not created.get('isError') and created['structuredContent']['data']['pregens'][0]['portrait_asset'] == ASSET
    changed = call(client, 'update_entity', {'universe_id': 'universe/coast', 'entity_id': 'scenario/light', 'patch': {
        'expected_revision': 1, 'data': {'pregens': [rules_pregen(), text_pregen()]}}})
    assert changed['structuredContent']['revision'] == 2 and len(changed['structuredContent']['data']['pregens']) == 2
    bad = call(client, 'update_entity', {'universe_id': 'universe/coast', 'entity_id': 'scenario/light', 'patch': {
        'expected_revision': 2, 'data': {'pregens': [rules_pregen(portrait_asset='https://evil')]}}})
    assert bad['structuredContent']['error']['code'] == 'validation_error'
    rest = client.get('/api/v1/universes/coast/entities/scenario/light').json()
    assert [p['id'] for p in rest['data']['pregens']] == ['mara', 'vagabond']


def test_http_rules_provider_check_ref():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        ref = request.url.path.split("/entities/", 1)[1]
        if ref.endswith("missing"):
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"data": {"id": ref, "type": ref.split("/")[0]}, "lang": "en", "license": "CC-BY-4.0", "attribution": "SRD"})

    rules = RulesProvider("https://rules.example", transport=httpx.MockTransport(handler))
    assert rules.check_ref("dnd5e-srd-5.2.1", "class/fighter") is True
    assert rules.check_ref("dnd5e-srd-5.2.1", "monster/goblin", types=("monster",)) is True  # rencontre (tables aléatoires)
    assert seen == ["/api/v1/editions/dnd5e-srd-5.2.1/entities/class/fighter", "/api/v1/editions/dnd5e-srd-5.2.1/entities/monster/goblin"]
    for edition, ref, code in (("dnd5e-srd-5.2.1", "class/missing", "validation_error"), ("dnd5e-srd-5.2.1", "monster/goblin", "validation_error"),
                               ("../x", "class/fighter", "validation_error"), ("dnd5e-srd-5.2.1", "class/../../x", "validation_error")):
        with pytest.raises(DomainError, match=code):
            rules.check_ref(edition, ref)
    liar = RulesProvider("https://rules.example", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "data": {"id": "class/other", "type": "class"}, "lang": "en", "license": "x", "attribution": "y"})))
    with pytest.raises(DomainError, match="validation_error"):  # recherche par nom résolue vers une autre entité
        liar.check_ref("dnd5e-srd-5.2.1", "class/fighter")
    broken = RulesProvider("https://rules.example", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "data": ["not", "an", "entity"], "lang": "en", "license": "x", "attribution": "y"})))
    with pytest.raises(DomainError, match="service_unavailable"):
        broken.check_ref("dnd5e-srd-5.2.1", "class/fighter")
