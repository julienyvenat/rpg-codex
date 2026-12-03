"""Optional real hub + Chromium acceptance, no fabricated browser tokens."""
import os
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

from playwright.sync_api import sync_playwright, expect
from tests.studio_browser_harness import live_fixture, login


def choose_rule(page, ref):
    page.get_by_label('Rechercher par nom', exact=True).fill(ref.rsplit('/', 1)[-1])
    page.get_by_role('button', name='Rechercher', exact=True).click()
    page.get_by_label('Choisir dans les résultats', exact=True).select_option(ref)


def create_entity(page, section, slug, name, fill=None):
    page.get_by_role('button', name=section, exact=True).click()
    page.get_by_role('button', name='Créer · '+section, exact=True).click()
    page.get_by_text('Options avancées · identifiant', exact=True).click()
    page.get_by_label('Identifiant de la fiche', exact=True).fill(slug)
    page.get_by_label('Nom · English', exact=True).fill(name)
    if fill:
        fill()
    with page.expect_response(lambda r: r.request.method=='POST' and '/entities' in r.url) as response:
        page.get_by_role('button', name='Enregistrer', exact=True).click()
    assert response.value.status==201, response.value.request.post_data_json
    page.get_by_role('button', name='Modifier la fiche', exact=True).wait_for()


def nested(page, button, slug, name, fill=None):
    page.get_by_role('button', name=button, exact=True).click()
    page.get_by_text('Options avancées · identifiant', exact=True).click()
    page.get_by_label('Identifiant de la fiche', exact=True).fill(slug)
    page.get_by_label('Nom · English', exact=True).fill(name)
    if fill:
        fill()
    with page.expect_response(lambda r: r.request.method=='POST' and '/entities' in r.url) as response:
        page.get_by_role('button', name='Enregistrer', exact=True).click()
    assert response.value.status==201, response.value.request.post_data_json
    page.get_by_role('button', name='Modifier la fiche', exact=True).wait_for()


def test_real_studio_creation_scenarios_visibility_player_xss_and_archive(tmp_path):
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        page = context.new_page()
        errors = []
        external = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: errors.append(message.text) if message.type=='error' else None)
        page.on('request', lambda request: external.append(request.url) if not request.url.startswith((fixture.hub_origin, fixture.codex_origin, 'blob:')) else None)
        try:
            login(page, fixture, 'reviewadmin')
            page.get_by_role('button', name='Nouvel univers', exact=True).click()
            page.get_by_role('button', name='Partir de zéro', exact=True).click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('review-world')
            page.get_by_label('Nom · English', exact=True).fill('Lantern Coast')
            page.get_by_label('Nom · Français', exact=True).fill('Côte des lanternes')
            page.get_by_label('Description · English', exact=True).fill('EN narrative')
            page.get_by_role('button', name='Créer l’univers', exact=True).click()
            expect(page.get_by_role('heading', name='Vérification des fiches', exact=True)).to_be_visible()
            page.get_by_role('navigation', name='Navigation du Studio').get_by_role('button', name='Univers', exact=True).click()
            page.get_by_role('button', name='Modifier l’univers', exact=True).click()
            expect(page.get_by_label('Nom · Français', exact=True)).to_have_value('Côte des lanternes')
            page.get_by_label('Nom · English', exact=True).fill('Lantern Coast revised')
            page.get_by_role('button', name='Enregistrer', exact=True).click()
            page.get_by_role('button', name='Associer la campagne', exact=True).wait_for()
            page.get_by_label('Campagne à associer', exact=True).select_option(fixture.campaign.id)
            page.get_by_role('button', name='Associer la campagne', exact=True).click()
            expect(page.get_by_role('button', name='Dissocier cette campagne', exact=True)).to_be_visible()
            create_entity(page, 'Lieux', 'port', 'Port', lambda: (
                page.get_by_label('Récit · English', exact=True).fill('A harbor <script>window.xss=1</script> [[https://external.invalid/image]]'),
                page.get_by_label('Visibilité de la ressource', exact=True).select_option('players'),
                page.get_by_label('Nom · joueurs', exact=True).check(),
                page.get_by_label('Récit · joueurs', exact=True).check(),
                page.get_by_label('Tags (séparés par des virgules)', exact=True).fill('harbor, coast')))
            create_entity(page, 'Lieux', 'tavern', 'Tavern')
            page.get_by_role('button', name='Relations', exact=True).click()
            page.get_by_role('button', name='Créer une relation', exact=True).click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de la relation', exact=True).fill('port-tavern')
            page.get_by_label('Origine', exact=True).select_option('location/port')
            page.get_by_label('Destination', exact=True).select_option('location/tavern')
            page.get_by_role('button', name='Enregistrer', exact=True).click()
            expect(page.get_by_role('button', name='Port → Contient → Tavern', exact=True)).to_be_visible()
            create_entity(page, 'Factions', 'keepers', 'Keepers', lambda: page.get_by_label('Raison d’être · Français', exact=True).fill('Protéger la côte'))
            create_entity(page, 'PNJ', 'mara', 'Mara', lambda: page.get_by_label('Rôle · English', exact=True).fill('Guide'))
            create_entity(page, 'Objets', 'key', 'Copper key')
            create_entity(page, 'Lore', 'secret', 'SECRET_GM', lambda: page.get_by_label('Résumé · English', exact=True).fill('SECRET_GM_PROSE'))
            create_entity(page, 'Scénarios', 'light', 'Missing light', lambda: page.get_by_label('Prémisse · English', exact=True).fill('The lighthouse goes dark'))
            nested(page, 'Ajouter · Actes', 'arrival', 'Arrival')
            nested(page, 'Ajouter · Scènes', 'dock', 'Dock', lambda: page.get_by_label('Lieu', exact=True).select_option('location/port'))
            expect(page.get_by_text('Aucun élément visible.', exact=True)).to_have_count(2)
            def clue_fields():
                page.get_by_label('Texte · English', exact=True).fill('PUBLIC_CLUE')
                page.get_by_label('Découverte · Français', exact=True).fill('Une trace dans la cire')
                page.get_by_role('button', name='Ajouter · Cibles de l’indice', exact=True).click()
                page.get_by_label('Cibles de l’indice · élément', exact=True).select_option('faction/keepers')
                page.get_by_label('Visibilité de la ressource', exact=True).select_option('players')
                page.get_by_label('Informations · joueurs', exact=True).check()
                page.get_by_label('Informations / Texte · joueurs', exact=True).check()
            nested(page, 'Ajouter · Indices', 'mark', 'Mark', clue_fields)
            page.locator('#campaign').select_option(fixture.campaign.id)
            page.get_by_role('button', name='Révélations', exact=True).click()
            page.get_by_label('Ressource à révéler', exact=True).select_option('location/port')
            page.get_by_label('Portée de la révélation', exact=True).select_option('all_fields')
            page.get_by_role('button', name='Révéler', exact=True).click()
            # Le formulaire est redessiné après chaque révélation : attendre avant de choisir la suivante.
            expect(page.locator('#status')).to_have_text('Révélation enregistrée.')
            page.get_by_label('Ressource à révéler', exact=True).select_option('clue/mark')
            page.get_by_label('Portée de la révélation', exact=True).select_option('field')
            page.get_by_label('Champ à révéler', exact=True).select_option('data.text')
            page.locator('#status').evaluate('node => node.textContent = ""')
            page.get_by_role('button', name='Révéler', exact=True).click()
            expect(page.locator('#status')).to_have_text('Révélation enregistrée.')
            owner_session=context.request.get(fixture.codex_origin+'/auth/me').json()
            headers={'Origin':fixture.codex_origin,'X-CSRF-Token':owner_session['csrf_token']}
            updated=context.request.patch(fixture.codex_origin+'/api/v1/universes/review-world/entities/location/tavern',
                headers=headers,data={'expected_revision':1,'visibility':'players','field_visibility':{'name':'players'},'body':{'en':'SECRET_TAVERN_BODY'}})
            assert updated.status==200
            updated=context.request.patch(fixture.codex_origin+'/api/v1/universes/review-world/relations/port-tavern',
                headers=headers,data={'expected_revision':1,'visibility':'players','field_visibility':{'source_id':'players','target_id':'players','kind':'players'}})
            assert updated.status==200
            for resource in ('location/tavern','relation/port-tavern'):
                revealed=context.request.post(fixture.codex_origin+'/api/v1/universes/review-world/revelations',
                    headers=headers,data={'resource_id':resource,'campaign_ref':fixture.campaign.id,'scope':'all_fields'})
                assert revealed.status==201
            preview_reads=[]
            page.on('response',lambda response:preview_reads.append(response.url) if '/entities/' in response.url else None)
            page.get_by_role('button', name='Prévisualiser joueur', exact=True).click()
            expect(page.get_by_role('heading', name='Aperçu joueur · '+fixture.campaign.id)).to_be_visible()
            expect(page.get_by_text('PUBLIC_CLUE', exact=True)).to_be_visible()
            assert 'SECRET_GM' not in page.locator('body').inner_text()
            assert page.evaluate('window.xss') is None
            page.locator('#content').get_by_role('button',name='Tavern',exact=True).click()
            expect(page.get_by_role('heading',name='Tavern',exact=True).first).to_be_visible()
            assert 'SECRET_TAVERN_BODY' not in page.locator('body').inner_text()
            assert not preview_reads
            page.get_by_role('link',name='Toutes les ressources de l’aperçu',exact=True).click()
            page.get_by_role('link', name='Retour au Studio', exact=True).click()
            page.get_by_role('button', name='Archives', exact=True).click()
            with page.expect_download() as info:
                page.get_by_role('button', name='Exporter l’univers', exact=True).click()
            download = info.value
            archive = tmp_path / 'backup.zip'
            download.save_as(archive)
            page.get_by_label('Archive ZIP à importer', exact=True).set_input_files(archive)
            page.get_by_role('button', name='Analyser sans écrire', exact=True).click()
            expect(page.get_by_role('heading', name='Aperçu sans écriture', exact=True)).to_be_visible()
            changed_archive=tmp_path/'different-backup.zip'
            changed_archive.write_bytes(archive.read_bytes())
            page.get_by_label('Archive ZIP à importer', exact=True).set_input_files(changed_archive)
            expect(page.get_by_role('button', name='Appliquer cet import', exact=True)).to_be_disabled()
            expect(page.get_by_role('heading', name='Aperçu sans écriture', exact=True)).to_have_count(0)
            page.get_by_role('button', name='Analyser sans écrire', exact=True).click()
            expect(page.get_by_role('heading', name='Aperçu sans écriture', exact=True)).to_be_visible()
            page.get_by_role('button', name='Appliquer cet import', exact=True).click()
            expect(page.get_by_role('status')).to_have_text('Import appliqué.')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            assert page.evaluate('Object.keys(localStorage).length+Object.keys(sessionStorage).length') == 0
            player_context = browser.new_context(viewport={'width':390, 'height':844})
            player = player_context.new_page()
            login(player, fixture, 'reviewplayer')

            player.get_by_role('button', name='Lieux', exact=True).click()
            expect(player.get_by_role('button', name='Port', exact=True).last).to_be_visible()
            assert 'SECRET_GM' not in player.locator('body').inner_text()
            assert player.get_by_role('button', name='Créer · Lieux', exact=True).count() == 0
            player_context.close()
            assert not errors, errors
            assert not external, external
        finally:
            context.close()
            browser.close()


def test_real_studio_rules_structured_forms_reorder_conflict_and_offline_draft():
    if not os.environ.get('CODEX_TEST_RULES_URL'):
        pytest.skip('Real rules service required')
    from rpg_codex.core.rules import UnavailableRules
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            me = login(page, fixture, 'reviewadmin')
            headers = {'Origin':fixture.codex_origin, 'X-CSRF-Token':me['csrf_token']}
            def post(path, value):
                result = context.request.post(fixture.codex_origin+'/api/v1'+path, data=value, headers=headers)
                assert result.status in (200,201), result.text()
                return result.json()
            post('/universes', {'id':'universe/forms', 'owner_sub':me['subject'], 'edition_id':'dnd5e-srd-5.2.1','name':{'en':'Form world'}})
            def seed(type, slug, data):
                post('/universes/forms/entities', {'id':type+'/'+slug,'type':type,'universe_id':'universe/forms','name':{'en':slug.title()},'data':data})
            seed('scenario','light',{})
            seed('act','arrival',{'scenario_id':'scenario/light','position':0})
            seed('scene','dock',{'act_id':'act/arrival','position':0})
            seed('scene','tower',{'act_id':'act/arrival','position':1})
            page.goto(fixture.codex_origin+'/studio')
            expect(page.locator('#new-universe')).to_be_enabled()
            def encounter():
                page.get_by_label('Scène parente',exact=True).select_option('scene/dock')
                page.get_by_label('Position',exact=True).fill('0')
                page.get_by_role('button',name='Ajouter · Créatures',exact=True).click()
                choose_rule(page, 'rules:monster/wolf')
                page.get_by_label('Effectif',exact=True).fill('2')
            create_entity(page,'Rencontres','wolves','Wolves',encounter)
            page.get_by_role('button',name='Modifier la fiche',exact=True).click()
            page.get_by_label('Effectif',exact=True).fill('3')
            page.get_by_role('button',name='Enregistrer',exact=True).click()
            page.get_by_role('button',name='Modifier la fiche',exact=True).wait_for()
            assert context.request.get(fixture.codex_origin+'/api/v1/universes/forms/entities/encounter/wolves').json()['data']['creatures'][0]['count']==3
            def npc_fields():
                page.get_by_label('Renseigner · Statistiques',exact=True).check()
                choose_rule(page, 'rules:monster/wolf')
                page.get_by_label('Points de vie',exact=True).fill('30')
                page.get_by_label('Renseigner · Actions',exact=True).check()
                page.get_by_role('button',name='Ajouter · English',exact=True).click()
                page.get_by_label('Nom',exact=True).fill('Bite revised')
                page.get_by_label('Texte de l’action',exact=True).fill('A revised bite.')
            create_entity(page,'PNJ','wolf-guide','Wolf guide',npc_fields)
            page.get_by_role('button',name='Afficher les statistiques rules',exact=True).click()
            expect(page.get_by_role('heading',name='Statistiques rules',exact=True)).to_be_visible()
            expect(page.get_by_text('A revised bite.',exact=True).last).to_be_visible()
            assert 'Points de vie' in page.locator('#content').inner_text()
            assert 'CC-BY-4.0' in page.locator('#content').inner_text()
            original='  Markdown **strong**  '+chr(13)+chr(10)+chr(13)+chr(10)+'Tail  '+chr(13)+chr(10)
            seeded=context.request.patch(fixture.codex_origin+'/api/v1/universes/forms/entities/npc/wolf-guide',data={'expected_revision':1,'body':{'en':original}},headers=headers)
            assert seeded.status==200
            page.get_by_role('button',name='Modifier la fiche',exact=True).click()
            page.get_by_label('Récit · English',exact=True).fill('DRAFT_CONFLICT')
            other=context.new_page()
            other.goto(fixture.codex_origin+'/studio')
            expect(other.locator('#new-universe')).to_be_enabled()
            other.get_by_role('button',name='PNJ',exact=True).click()
            other.locator('#content').get_by_role('button',name='Wolf guide',exact=True).click()
            other.get_by_role('button',name='Modifier la fiche',exact=True).click()
            other.get_by_label('Récit · Français',exact=True).fill('Autre onglet')
            other.get_by_role('button',name='Enregistrer',exact=True).click()
            other.get_by_role('button',name='Modifier la fiche',exact=True).wait_for()
            body=context.request.get(fixture.codex_origin+'/api/v1/universes/forms/entities/npc/wolf-guide?view=bilingual').json()['body']
            assert body=={'en':original,'fr':'Autre onglet'}
            page.get_by_role('button',name='Enregistrer',exact=True).click()
            expect(page.get_by_role('status')).to_contain_text('Conflit de révision')
            expect(page.get_by_label('Récit · English',exact=True)).to_have_value('DRAFT_CONFLICT')
            page.close()
            page=other
            page.get_by_role('button',name='Modifier la fiche',exact=True).click()
            provider=fixture.codex.state.runtime.get().rules
            fixture.codex.state.runtime.get().rules=UnavailableRules()
            try:
                page.get_by_label('Points de vie',exact=True).fill('31')
                page.get_by_label('Récit · English',exact=True).fill('DRAFT_OFFLINE')
                page.get_by_role('button',name='Enregistrer',exact=True).click()
                expect(page.get_by_role('status')).to_contain_text('Service indisponible')
                expect(page.get_by_label('Points de vie',exact=True)).to_have_value('31')
                expect(page.get_by_label('Récit · English',exact=True)).to_have_value('DRAFT_OFFLINE')
                page.get_by_label('Points de vie',exact=True).fill('30')
                page.get_by_role('button',name='Enregistrer',exact=True).click()
                page.get_by_role('button',name='Modifier la fiche',exact=True).wait_for()
                expect(page.get_by_text('DRAFT_OFFLINE',exact=True)).to_be_visible()
            finally:
                fixture.codex.state.runtime.get().rules=provider
            page.get_by_role('button',name='Scènes',exact=True).click()
            page.locator('#content').get_by_role('button',name='Dock',exact=True).click()
            page.get_by_role('button',name='Modifier la fiche',exact=True).click()
            page.get_by_role('button',name='Ajouter · Issues',exact=True).click()
            page.get_by_label('Identifiant',exact=True).fill('go')
            page.get_by_label('Texte · English',exact=True).fill('Go to tower')
            page.get_by_label('Scène suivante',exact=True).select_option('scene/tower')
            page.get_by_role('button',name='Enregistrer',exact=True).click()
            page.get_by_role('button',name='Modifier la fiche',exact=True).wait_for()
            page.get_by_role('button',name='Actes',exact=True).click()
            page.locator('#content').get_by_role('button',name='Arrival',exact=True).click()
            with page.expect_response(lambda r: r.request.method=='POST' and r.url.endswith('/reorder')) as reordered:
                page.get_by_role('button',name='Monter · Tower',exact=True).click()
            assert reordered.value.status==200
            expect(page.locator('#content').get_by_role('button',name='Tower',exact=True)).to_be_visible()
            page.reload()
            expect(page.locator('#new-universe')).to_be_enabled()
            page.get_by_role('button',name='Actes',exact=True).click()
            page.locator('#content').get_by_role('button',name='Arrival',exact=True).click()
            expect(page.locator('#content').get_by_role('button',name='Tower',exact=True)).to_be_visible()
            buttons=page.locator('#content .actions').get_by_role('button').all_text_contents()
            assert buttons.index('Tower')<buttons.index('Dock')
            page.get_by_role('button',name='Modifier la fiche',exact=True).click()
            page.get_by_label('Nom · English',exact=True).fill('DRAFT_EXPIRED')
            cookie=next(c for c in context.cookies() if c['name']=='rpg-codex-dev-session')
            fixture.codex.state.sso.logout(cookie['value'])
            page.get_by_role('button',name='Enregistrer',exact=True).click()
            expect(page.get_by_role('status')).to_contain_text('session a expiré')
            expect(page.get_by_label('Nom · English',exact=True)).to_have_value('DRAFT_EXPIRED')
            page.on('dialog', lambda dialog: dialog.accept())
            page.get_by_role('button',name='Déconnexion',exact=True).click()
            page.wait_for_url(fixture.codex_origin+'/auth/manual')
            assert context.request.get(fixture.codex_origin+'/auth/me').status==401
            assert not errors, errors
        finally:
            context.close()
            browser.close()


def test_real_studio_declares_sensitive_themes_and_an_emptied_declaration_stays_declared(tmp_path):
    """Garde-fous GF-5 : le créateur déclare les thèmes sensibles d'un scénario dans le Studio ; retirer tous les
    thèmes garde une déclaration vide (qui fait foi), au lieu de rendre la main aux propositions de la préparation."""
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 1280, 'height': 900}).new_page()
        try:
            login(page, fixture, 'reviewadmin')
            page.get_by_role('button', name='Nouvel univers', exact=True).click()
            page.get_by_role('button', name='Partir de zéro', exact=True).click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('themes-world')
            page.get_by_label('Nom · English', exact=True).fill('Themes')
            page.get_by_role('button', name='Créer l’univers', exact=True).click()
            expect(page.get_by_role('heading', name='Vérification des fiches', exact=True)).to_be_visible()
            page.get_by_role('navigation', name='Navigation du Studio').get_by_role('button', name='Univers', exact=True).click()
            create_entity(page, 'Scénarios', 'light', 'Missing light')
            label = 'Thèmes sensibles (votre déclaration, fait foi)'
            url = fixture.codex_origin + '/api/v1/universes/themes-world/entities/scenario/light?view=bilingual'

            def save():
                with page.expect_response(lambda r: r.request.method == 'PATCH' and '/entities/' in r.url) as response:
                    page.get_by_role('button', name='Enregistrer', exact=True).click()
                assert response.value.status == 200, response.value.text()
                page.get_by_role('button', name='Modifier la fiche', exact=True).wait_for()
                return page.context.request.get(url).json()['data']

            page.get_by_role('button', name='Modifier la fiche', exact=True).click()
            page.get_by_role('button', name='Ajouter · ' + label, exact=True).click()
            page.get_by_label('Thème', exact=True).select_option('torture')
            page.get_by_label('Traitement', exact=True).select_option('veil')
            assert save()['sensitive_themes'] == [{'theme': 'torture', 'treatment': 'veil'}]
            page.get_by_role('button', name='Modifier la fiche', exact=True).click()
            page.get_by_role('button', name='Retirer cet élément', exact=True).click()
            assert save()['sensitive_themes'] == []
            # Un scénario jamais déclaré reste sans déclaration quand on l'enregistre.
            create_entity(page, 'Scénarios', 'other', 'Other')
            page.get_by_role('button', name='Modifier la fiche', exact=True).click()
            with page.expect_response(lambda r: r.request.method == 'PATCH' and '/entities/' in r.url):
                page.get_by_role('button', name='Enregistrer', exact=True).click()
            other = page.context.request.get(url.replace('/light', '/other')).json()['data']
            assert 'sensitive_themes' not in other
        finally:
            browser.close()
