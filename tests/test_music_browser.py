"""Chromium : vue « Musique » du Studio (CDC « Musique générée en local », lot 2 : MG-5, MG-10) : écouter les versions,
en garder une (les autres sont rejetées), revenir sur un rejet, demander une autre version, demande en échec en clair.
Facultatif : ignoré sans Playwright ni Chromium."""
import pytest

pytest.importorskip('playwright.sync_api')

from tests.test_access import actors, engine, setup  # noqa: F401 (fixtures)
from tests.test_maps_browser import open_studio, studio  # noqa: F401 (fixture)
from tests.test_music_library import FakeMedia, always_check, ask  # noqa: F401 (fixture)
from tests.test_preparation import U, world


def test_listen_keep_one_version_and_ask_another(studio):  # noqa: F811
    page, origin, access, owner, errors = studio
    world(access, owner)
    media = FakeMedia()
    access.music_media = media  # les lecteurs ne chargent rien d'avance (preload none) : pas de relais de fichier ici
    asked = access.request_universe_music(owner, U, ask())
    media.finish(asked['job_ref'])
    failed = access.request_universe_music(owner, U, ask('crypte glacée'))
    media.jobs[failed['job_ref']] = {'status': 'failed', 'asset_ids': [], 'error_code': 'loop_not_found'}
    open_studio(page, origin)
    page.get_by_role('button', name='Musique', exact=True).click()
    page.get_by_role('heading', name='Musique de l’univers').wait_for()
    page.get_by_text('aucune boucle sans coupure trouvée : la bibliothèque libre reste la source.').wait_for()
    second = 'chant elfique mélancolique — version 2'
    page.get_by_role('heading', name='À écouter').wait_for()
    player = page.get_by_label('Écouter · ' + second)
    assert player.get_attribute('src').startswith('/api/v1/universes/coast/music/')
    with page.expect_response(lambda r: '/decision' in r.url) as kept:
        page.get_by_role('button', name='Garder · ' + second).click()
    assert kept.value.status == 200 and kept.value.json()['status'] == 'kept'
    page.get_by_text('Morceau gardé : il est dans la bibliothèque de l’univers.').wait_for()
    page.get_by_role('heading', name='Gardé').wait_for()
    page.get_by_role('heading', name='Rejeté').wait_for()
    assert page.get_by_role('button', name='Remettre à écouter · chant elfique mélancolique — version 1').count() == 1
    with page.expect_response(lambda r: r.url.endswith('/music/requests?campaign_ref=campaign/a')
                              or r.url.endswith('/music/requests')) as again:
        page.get_by_role('button', name='Une autre version · ' + second).click()
    assert again.value.status == 202
    assert media.submitted[-1][1]['description'] == 'chant elfique mélancolique'
    page.get_by_text('En attente du PC de calcul').wait_for()
    # Demander un morceau pour une scène.
    page.get_by_label('Ce que la scène demande (ex. chant elfique mélancolique)').fill('taverne joyeuse')
    page.get_by_label('Scène d’origine (facultatif)').select_option('scene/dock')
    with page.expect_response(lambda r: '/music/requests' in r.url) as made:
        page.get_by_role('button', name='Générer 3 versions').click()
    assert made.value.status == 202 and made.value.json()['scene_id'] == 'scene/dock'
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth') <= 390
    assert errors == []

