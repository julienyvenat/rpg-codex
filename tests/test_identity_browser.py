"""Chromium : Studio de confirmation de l'identité d'un PNJ (CDC Identité des PNJ, lot 2, §13 « confirmation et relance
dans le Studio »). Facultatif : ignoré sans Playwright ni Chromium. rpg-media est simulé au contrat de PreparedMedia."""
import uuid

import pytest

pytest.importorskip('playwright.sync_api')

import tests.test_maps_browser as maps_browser
from rpg_codex.domain.identities import IdentityProposal
from tests.test_access import actors, engine, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps_browser import open_studio, studio  # noqa: F401 (fixture)
from tests.test_preparation import preparer
from tests.test_preparation_studio import FakeMedia, png

U = 'universe/coast'


@pytest.fixture
def media(monkeypatch):
    """Demandée avant `studio` : l'application du Studio relaie alors rpg-media simulé."""
    media = FakeMedia()
    create = maps_browser.create_app

    def with_media(*args, **kwargs):
        app = create(*args, **kwargs)
        app.state.prepared_media = media
        return app

    monkeypatch.setattr(maps_browser, 'create_app', with_media)
    return media


def proposal(facet, media, count, **extra):
    candidates = []
    for n in range(count):
        ref = 'media:asset/' + str(uuid.uuid4())
        media.files[ref] = (png(), 'image/png') if facet == 'portrait' else (b'RIFFfake-wav', 'audio/wav')
        candidates.append({'asset_ref': ref, 'seed': n, **extra})
    return IdentityProposal.model_validate({'facet': facet, 'description': 'Un nain ronchon', 'candidates': candidates})


def test_the_creator_confirms_a_portrait_and_relaunches_a_voice_in_the_studio(media, studio, actors):
    page, origin, access, owner, errors = studio
    access.create_entity(owner, visible('mara', type='npc', name={'en': 'Mara', 'fr': 'Mara'}))
    agent = preparer(actors)
    access.propose_identity(agent, U, 'npc/mara', proposal('portrait', media, 2, prompt='dwarf, grumpy'))
    access.propose_identity(agent, U, 'npc/mara', proposal('voice', media, 2, transcript='Bon, d’accord.'))
    open_studio(page, origin)
    page.wait_for_load_state('networkidle')  # le chargement de l'univers renavigue sinon vers la vue courante
    page.get_by_role('button', name='Identités', exact=True).click()
    page.get_by_role('button', name='Ouvrir l’identité · Mara').click()
    page.get_by_role('heading', name='Identité · Mara').wait_for()
    first = page.get_by_alt_text('Portrait · proposition 1')
    first.wait_for()
    page.wait_for_function("img => img.complete && img.naturalWidth > 0", arg=first.element_handle())
    assert page.get_by_label('Voix · proposition 2', exact=True).count() == 1
    with page.expect_response(lambda r: r.request.method == 'POST' and '/confirm' in r.url) as confirmed:
        page.get_by_role('button', name='Confirmer · Portrait · proposition 2').click()
    assert confirmed.value.status == 200
    page.get_by_text('Portrait confirmé.', exact=True).wait_for()
    page.get_by_alt_text('Portrait confirmé').wait_for()
    identity = access.get_identity(owner, U, 'npc/mara')
    assert identity['portrait']['confirmed']['seed'] == 1 and identity['portrait']['confirmed_by'] == owner.sub
    # PC de calcul éteint à la confirmation : pas de jeton détouré, le créateur le refait ensuite (ID-12).
    page.get_by_text('Pas encore de jeton', exact=False).wait_for()

    def cutout(ref, universe_id):
        made = 'media:asset/' + str(uuid.uuid4())
        media.files[made] = (png(), 'image/png')
        return {'asset_ref': made, 'model': 'isnet-general-use'}

    media.cutout_token = cutout
    page.get_by_role('button', name='Refaire le jeton détouré').click()
    page.get_by_text('Jeton détouré refait.', exact=True).wait_for()
    page.get_by_alt_text('Jeton détouré').wait_for()
    assert access.get_identity(owner, U, 'npc/mara')['portrait']['token']['source'] == 'cutout'
    # Relancer la voix avec une description plus précise : la génération repart, rien n'est perdu.
    page.get_by_label('Description de la voix (MJ seul)').fill('Plus grave, accent rocailleux')
    with page.expect_response(lambda r: r.request.method == 'PATCH' and '/identities/npc/mara' in r.url) as relaunched:
        page.get_by_role('button', name='Relancer · Voix').click()
    assert relaunched.value.status == 200
    page.get_by_text('Nouvelle génération demandée', exact=False).wait_for()
    identity = access.get_identity(owner, U, 'npc/mara')
    assert identity['voice']['description'] == 'Plus grave, accent rocailleux' and len(identity['voice']['candidates']) == 2
    tasks = {(row['kind'], row['target_id']): row for row in access.universe_tasks(owner, U)['items']}
    assert tasks[('npc_voice', 'npc/mara')]['state'] == 'queued'
    assert errors == []
