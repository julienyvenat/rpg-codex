"""Démo de recette (CDC « Parcours jusqu'à la première séance et démo de recette », lot 0) : le paquet de démo est
valide pour le codex, cohérent, bilingue, d'environ 30 minutes, synthétique, et servi par `GET /api/v1/demo`."""
import json
from pathlib import Path
import re
import tomllib

import pytest

from rpg_codex.demo import package
from rpg_codex.domain.maps import AreasUpdate, MapImport
from rpg_codex.domain.random_tables import RandomTableCreate
from rpg_codex.domain.schemas import EntityCreate, Localized, UniverseCreate
from tests.test_rest import http  # noqa: F401  (fixture)
from tests.test_access import actors, engine, setup  # noqa: F401  (fixtures de http)

DEMO = package()
ENTITIES = {entity['id']: entity for entity in DEMO['entities']}


def localized_texts(value, path='$'):
    """Tous les textes traduisibles ({fr, en}) du paquet, avec leur chemin."""
    if isinstance(value, dict):
        if set(value) and set(value) <= {'fr', 'en'}:
            yield path, value
            return
        for key, child in value.items():
            yield from localized_texts(child, f'{path}.{key}')
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from localized_texts(child, f'{path}[{index}]')


def test_every_entity_is_accepted_by_the_codex():
    UniverseCreate.model_validate({**{k: DEMO['universe'][k] for k in ('id', 'edition_id', 'name', 'description')},
                                   'owner_sub': 'user/demo'})
    assert len(ENTITIES) == len(DEMO['entities'])
    for entity in DEMO['entities']:
        EntityCreate.model_validate({'universe_id': DEMO['universe']['id'], **entity})


def test_random_tables_are_accepted_by_the_codex():
    """Tables aléatoires, lot 5 : la table de rumeurs du passage `tables-aleatoires`, au format de `POST
    /universes/{slug}/random-tables` ; une ligne porte un thème sensible, pour montrer qu'une ligne refusée n'est jamais
    tirée (TA-9)."""
    tables = DEMO['random_tables']
    assert [(t['id'], t['category']) for t in tables] == [('random-table/rumeurs-du-noroit', 'rumor'),
                                                          ('random-table/routes-du-royaume', 'encounter')]
    for table in tables:
        RandomTableCreate.model_validate(table)
        assert len(table['rows']) >= 3
    themed = [row for table in tables for row in table['rows'] if row.get('themes')]
    assert [row['themes'] for row in themed] == [['spiders-insects']]


def test_maps_are_accepted_by_the_codex():
    """Carte du monde, lot 5 : la mappemonde (carte du monde de la table) et la carte de la baie, au format de `POST
    /universes/{slug}/maps/import`, puis les zones de `PUT …/areas`. La Côte des Brumes, connue de tous, ouvre la baie ;
    le nord reste sous les nuages (zone inconnue, sans lieu). Sur la baie, la ruine du Cairn n'est connue de personne au
    départ (entendue puis découverte pendant la démo) et le repaire des naufrageurs reste au MJ."""
    maps = DEMO['maps']
    assert [(m['id'], m['level']) for m in maps] == [('map/baie-des-brumes', 'region'), ('map/mappemonde', 'world')]
    earlier = set()
    for card in maps:
        MapImport.model_validate({k: v for k, v in card.items() if k != 'areas'})
        AreasUpdate.model_validate({'expected_revision': 1, 'areas': card.get('areas', [])})
        assert card['visibility'] == 'players'
        assert {p['location_id'] for p in card.get('places', [])} <= {i for i, e in ENTITIES.items() if e['type'] == 'location'}
        assert {a['map_id'] for a in card.get('areas', []) if a.get('map_id')} <= earlier  # semées dans l'ordre
        earlier.add(card['id'])
    assert [m['id'] for m in maps if m.get('world')] == ['map/mappemonde']
    areas = {a['id']: a for a in maps[1]['areas']}
    assert areas['cote-des-brumes']['known'] and areas['cote-des-brumes']['map_id'] == 'map/baie-des-brumes'
    assert not areas['nord'].get('known') and not areas['nord'].get('location_id')
    places = {p['location_id']: p for p in maps[0]['places']}
    assert places['location/port-granit']['known'] and not places['location/ruine-du-cairn'].get('known')
    assert ENTITIES['location/ruine-du-cairn']['visibility'] == 'players'  # MJ peut la noter entendue puis visitée
    assert ENTITIES['location/repaire-des-naufrageurs']['visibility'] == 'gm'


def test_references_point_to_earlier_entities_of_the_package():
    """Le codex refuse une référence vers une fiche absente : semé dans l'ordre, le paquet passe sans erreur."""
    scenario = DEMO['scenario']
    assert ENTITIES[scenario]['type'] == 'scenario'
    earlier = set()
    for entity in DEMO['entities']:
        data = entity.get('data', {})
        refs = [data.get(key) for key in ('scenario_id', 'act_id', 'scene_id', 'location_id', 'race_id')]
        refs += data.get('npc_ids', []) + data.get('target_entity_ids', [])
        refs += [issue.get('next_scene_id') for issue in data.get('issues', [])]
        refs += [creature.get('npc_id') for creature in data.get('creatures', [])]
        for ref in filter(None, refs):
            assert ref in earlier, f"{entity['id']} -> {ref}"
        earlier.add(entity['id'])
    assert all(ENTITIES[e['data']['scenario_id']]['id'] == scenario for e in DEMO['entities'] if e['type'] == 'act')


def scenes_in_order():
    acts = sorted((e for e in DEMO['entities'] if e['type'] == 'act'), key=lambda e: e['data']['position'])
    return [scene for act in acts for scene in sorted(
        (e for e in DEMO['entities'] if e['type'] == 'scene' and e['data']['act_id'] == act['id']),
        key=lambda e: e['data']['position'])]


def test_scenes_chain_from_the_first_to_the_last():
    scenes = scenes_in_order()
    for current, following in zip(scenes, scenes[1:]):
        assert following['id'] in [issue['next_scene_id'] for issue in current['data'].get('issues', [])], current['id']
    assert not scenes[-1]['data'].get('issues')


def test_passages_cover_every_scene_and_last_about_thirty_minutes():
    passages = DEMO['passages']
    assert len({p['id'] for p in passages}) == len(passages)
    assert all(re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', p['id']) for p in passages)
    assert all(ENTITIES[p['scene_id']]['type'] == 'scene' for p in passages)
    enabled = [p for p in passages if p['enabled']]
    assert {p['scene_id'] for p in enabled} == {scene['id'] for scene in scenes_in_order()}
    assert 25 <= sum(p['minutes'] for p in enabled) <= 35
    # Au-delà de 45 minutes une fois tout livré, la démo se découpe en chapitres (CDC, risques).
    assert sum(p['minutes'] for p in passages) <= 45
    for passage in passages:
        assert passage['cdc'] and all(name.startswith('JDR 4.0 - ') for name in passage['cdc'])
        assert type(passage['enabled']) is bool and type(passage['minutes']) is int and passage['minutes'] > 0


def test_ready_characters_for_four_players():
    characters = DEMO['characters']
    assert len(characters) == 4 and len({c['id'] for c in characters}) == 4
    for character in characters:
        build = character['build']
        assert set(build) == {'class_ref', 'species_ref', 'background_ref'}
        assert all(re.fullmatch(rf'{kind}/[a-z0-9-]+', build[kind + '_ref']) for kind in ('class', 'species', 'background'))
        assert character['name'] and character['label'] and character['pitch']


def test_every_text_is_in_french_and_english():
    texts = list(localized_texts(DEMO))
    assert len(texts) > 100
    for path, value in texts:
        Localized.model_validate(value)
        assert value.get('fr') and value.get('en'), path


def test_package_is_synthetic():
    """Aucune donnée d'une vraie campagne : ni compte, ni campagne, ni identifiant généré."""
    raw = json.dumps(DEMO, ensure_ascii=False)
    assert not re.search(r'user/|campaign/|service/|[0-9a-f]{8}-[0-9a-f]{4}-', raw)
    assert DEMO['universe']['id'] == 'universe/cote-des-brumes'


def test_package_ships_in_the_wheel():
    pyproject = tomllib.loads((Path(__file__).parents[1] / 'pyproject.toml').read_text())
    assert 'demo/*.json' in pyproject['tool']['setuptools']['package-data']['rpg_codex']


def test_package_returns_a_copy():
    package()['passages'].clear()
    assert package()['passages']


def test_rest_serves_the_package_to_any_signed_in_user(http):
    client, token, *_ = http
    client.headers['Authorization'] = 'Bearer ' + token('user/newcomer', scopes=['codex:read'], campaigns={})
    response = client.get('/api/v1/demo')
    assert response.status_code == 200, response.text
    assert response.json() == DEMO
    del client.headers['Authorization']
    assert client.get('/api/v1/demo').status_code == 401
    client.headers['Authorization'] = 'Bearer ' + token()
    assert client.get('/api/v1/demo?lang=fr').status_code == 422  # paramètre inconnu (strict_query)


@pytest.mark.parametrize('passage', [p['id'] for p in DEMO['passages'] if not p['enabled']])
def test_disabled_passages_wait_for_their_delivery(passage):
    """Un passage désactivé reste décrit (fonctionnalité, CDC) pour être activé à la livraison (PRS-12, PRS-14)."""
    entry = next(p for p in DEMO['passages'] if p['id'] == passage)
    assert entry['feature']['fr'] and entry['cdc']


def test_keeps_the_ids_of_the_former_preprod_demo():
    """La recette Claude de rpg-platform sème encore `recette/phare-des-brumes.json` dans l'univers de préprod : toutes
    ses fiches doivent déjà exister ici (409, aucune fiche parasite), et ses secrets MJ y rester « MJ seul »."""
    former = {'location/quai-des-brumes', 'location/phare-des-brumes', 'location/taverne-du-noroit',
              'npc/yann-le-passeur', 'npc/maelle-la-gardienne', 'npc/corentin-le-contrebandier',
              'scenario/phare-des-brumes', 'act/la-baie', 'scene/le-phare', 'scene/le-quai'}
    assert former <= set(ENTITIES)
    for ident, secret in (('npc/corentin-le-contrebandier', 'Il paie pour que le phare reste éteint'),
                          ('npc/maelle-la-gardienne', 'elle cache la clé de la lanterne')):
        assert secret in ENTITIES[ident]['body']['fr']
        assert 'body' not in ENTITIES[ident].get('field_visibility', {})
