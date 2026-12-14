"""Chromium : Studio des effets visuels de combat (CDC « Effets visuels de combat », lot 4, §13 « un sort inventé reçoit un
effet automatique, modifiable dans le Studio »). Facultatif : ignoré sans Playwright ni Chromium."""
import pytest

pytest.importorskip('playwright.sync_api')

from rpg_codex.domain.visual_effects import EffectElement
from tests.test_access import actors, engine, setup  # noqa: F401 (fixtures)
from tests.test_maps_browser import open_studio, studio  # noqa: F401 (fixture)
from tests.test_visual_effects import invent

U = 'universe/coast'
LANCE = EffectElement(kind='ability', ref='codex:ability/ice-lance')


def test_the_creator_changes_an_invented_spell_effect_and_the_universe_style(studio):
    page, origin, access, owner, errors = studio
    invent(access, owner)
    open_studio(page, origin)
    page.wait_for_load_state('networkidle')
    page.get_by_role('button', name='Effets visuels', exact=True).click()
    page.get_by_role('heading', name='Effets visuels de combat').wait_for()
    item = page.locator('li', has_text='Lance de givre')
    assert 'Projectile · Froid' in item.inner_text() and 'Généré' in item.inner_text()

    page.get_by_role('button', name='Modifier l’effet · Lance de givre').click()
    page.get_by_label('Famille d’effet').select_option('ray')
    page.get_by_label('Thème', exact=True).select_option('lightning')
    with page.expect_response(lambda r: r.request.method == 'PUT' and '/visual-effects/associations' in r.url) as saved:
        page.get_by_role('button', name='Enregistrer').click()
    assert saved.value.status == 200
    page.get_by_text('Effet enregistré').wait_for()
    assert 'Rayon · Foudre' in page.locator('li', has_text='Lance de givre').inner_text()
    [resolved] = access.resolve_visual_effects(owner, U, [LANCE])['associations']
    assert (resolved['effect'], resolved['params']['theme'], resolved['origin']) == ('ray', 'lightning', 'modified')

    page.get_by_role('button', name='Modifier le style').click()
    page.get_by_label('Description du style · Français').fill('Magie sombre et fumeuse')
    with page.expect_response(lambda r: r.request.method == 'PUT' and '/visual-effects/style' in r.url) as styled:
        page.get_by_role('button', name='Enregistrer').click()
    assert styled.value.status == 200
    page.get_by_text('Rendu appliqué : Sombre et fumeux').wait_for()
    assert access.resolve_visual_effects(owner, U, [LANCE])['associations'][0]['params']['style'] == 'smoky'

    page.get_by_role('button', name='Modifier l’effet · Lance de givre').click()
    with page.expect_response(lambda r: r.request.method == 'DELETE') as reset:
        page.get_by_role('button', name='Revenir à l’effet généré').click()
    assert reset.value.status == 204
    page.get_by_text('Effet généré rétabli').wait_for()
    assert 'Projectile · Froid' in page.locator('li', has_text='Lance de givre').inner_text()
    assert not errors
