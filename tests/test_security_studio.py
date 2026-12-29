import time
import pytest
from rpg_codex.core.sso import csrf,digest
from tests.test_rest import http
from tests.test_access import setup,actors,engine,visible
from rpg_codex.domain.schemas import EntityPatch


def session(client,token,subject='user/owner',campaigns=None,lifetime=250):
    cookie='independent-studio-cookie'
    with client.app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?,?,?)',(digest(cookie),token(subject,campaigns=campaigns,lifetime=lifetime),time.time()+lifetime))
    client.cookies.set(client.app.state.sso.settings.cookie,cookie)
    del client.headers['Authorization']
    return cookie


def test_private_shell_cookie_scope_expiry_and_headers(http):
    client,token,access,_,owner=http
    for path in ('/studio','/studio/preview/coast?campaign_ref=campaign/a'):
        assert client.get(path,follow_redirects=False).status_code==303 # Bearer alone never opens private Studio.
    cookie=session(client,token)
    response=client.get('/studio')
    assert response.status_code==200
    assert response.headers['Cache-Control']=='no-store'
    assert response.headers['X-Content-Type-Options']=='nosniff'
    csp=response.headers['Content-Security-Policy']
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp and "frame-ancestors 'none'" in csp
    with client.app.state.sso.db() as db:
        db.execute('UPDATE sessions SET expires=? WHERE browser=?',(time.time()-1,digest(cookie)))
    assert client.get('/studio',follow_redirects=False).status_code==303
    assert client.get('/api/v1/universes').status_code==401
    assert client.patch('/api/v1/universes/coast',json={'expected_revision':1,'name':{'en':'EXPIRED_WRITE'}},headers={'Origin':'https://codex.jdr.yvenat.eu','X-CSRF-Token':csrf(cookie)}).status_code==401
    assert access.get_universe(owner,'universe/coast')['revision']==1


def test_cookie_origin_csrf_covers_mutations_used_by_studio(http):
    client,token,access,_,owner=http
    access.create_entity(owner,visible())
    cookie=session(client,token)
    requests=[('post','/api/v1/universes/coast/revelations',{'resource_id':'location/port','campaign_ref':'campaign/a','scope':'presence'}),
              ('post','/api/v1/universes/coast/reorder',{'parent_id':'act/a','child_type':'scene','items':[]}),
              ('patch','/api/v1/universes/coast/entities/location/port',{'expected_revision':1,'body':{'en':'UNSAVED_SECRET'}})]
    for method,path,value in requests:
        for headers in ({},{'Origin':'https://evil.test','X-CSRF-Token':csrf(cookie)},{'Origin':'https://codex.jdr.yvenat.eu','X-CSRF-Token':'invalid'}):
            assert client.request(method,path,json=value,headers=headers).status_code==403
    payload=access.export_archive(owner,'universe/coast')
    assert client.post('/api/v1/universes/coast/import?dry_run=false',content=payload,headers={'Content-Type':'application/zip'}).status_code==403
    assert access.get_entity(owner,'universe/coast','location/port')['revision']==1
    assert access.list_revelations(owner,'universe/coast',campaign_ref='campaign/a')['total']==0


def test_player_permissions_preview_options_bilingual_and_metadata(http):
    client,token,access,membership,owner=http
    access.create_entity(owner,visible())
    access.create_entity(owner,visible('hidden',name={'en':'HIDDEN_OPTION_SECRET'}))
    access.reveal(owner,'universe/coast','location/port','campaign/a',scope='all_fields')
    preview=client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/a').json()
    assert 'HIDDEN_OPTION_SECRET' not in str(preview) and 'FIELD_SECRET' not in str(preview)
    assert client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/b').json()['entities']==[]
    client.headers['Authorization']='Bearer '+token('user/player',campaigns={'campaign/a':'player'})
    assert client.get('/api/v1/universes/coast/entities?campaign_ref=campaign/a').json()['items']==preview['entities']
    assert client.get('/api/v1/universes/coast/studio-context?campaign_ref=campaign/a').json()=={'can_edit':False,'can_reveal':False,'owner':False,'co_creator':False,'full_view':False,'campaign_version':False,'contributor':False,'can_propose':False,'live':False,'sub':'user/player','creator_sub':'user/owner'}
    for path in ('rules-options?type=monster&campaign_ref=campaign/a','preview-player?campaign_ref=campaign/a','?campaign_ref=campaign/a&view=bilingual'):
        url='/api/v1/universes/coast'+('' if path.startswith('?') else '/')+path
        assert client.get(url).status_code==403
    client.headers['Authorization']='Bearer '+token()
    membership.unavailable=True
    assert client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/a').status_code==503


def test_real_browser_xss_private_options_and_no_browser_token():
    from playwright.sync_api import sync_playwright,expect
    from tests.studio_browser_harness import live_fixture,login
    with live_fixture() as fixture,sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        owner_context=browser.new_context(viewport={'width':390,'height':844})
        player_context=browser.new_context(viewport={'width':390,'height':844})
        page=owner_context.new_page()
        foreign=[]
        page.on('request',lambda req:foreign.append(req.url) if not req.url.startswith((fixture.hub_origin,fixture.codex_origin,'blob:')) else None)
        payload='</textarea><img src="https://security-invalid.test/image" onerror="window.securityXss=1"><script>window.securityXss=2</script> [click](javascript:window.securityXss=3) [[https://security-invalid.test/wiki]]'
        try:
            me=login(page,fixture,'reviewadmin')
            headers={'Origin':fixture.codex_origin,'X-CSRF-Token':me['csrf_token']}
            base=fixture.codex_origin+'/api/v1/universes'
            assert owner_context.request.post(base,headers=headers,data={'id':'universe/review-world','owner_sub':me['subject'],'edition_id':'dnd5e-srd-5.2.1','name':{'en':'Security review'}}).status==201
            base+='/review-world'
            assert owner_context.request.post(base+'/campaigns',headers=headers,data={'campaign_ref':fixture.campaign.id}).status==201
            for slug,visibility,name,body,fields in [('public','players','Public security entity',payload,{'name':'players','body':'players'}),('hidden','gm','HIDDEN_OPTION_SECRET','GM_BODY_SECRET',{})]:
                assert owner_context.request.post(base+'/entities',headers=headers,data={'id':'location/'+slug,'universe_id':'universe/review-world','type':'location','name':{'en':name},'body':{'en':body},'visibility':visibility,'field_visibility':fields}).status==201
            assert owner_context.request.post(base+'/revelations',headers=headers,data={'resource_id':'location/public','campaign_ref':fixture.campaign.id,'scope':'all_fields'}).status==201
            page.goto(fixture.codex_origin+'/studio')
            page.get_by_role('button',name='Lieux',exact=True).wait_for()
            page.get_by_role('button',name='Lieux',exact=True).click()
            page.locator('#content').get_by_role('button',name='Public security entity',exact=True).click()
            page.get_by_role('button',name='Modifier la fiche',exact=True).click()
            expect(page.get_by_label('Récit · English',exact=True)).to_have_value(payload)
            assert page.evaluate('window.securityXss') is None
            draft=page.get_by_label('Récit · English',exact=True)
            draft.fill('UNSAVED_DRAFT_SECRET')
            assert owner_context.request.patch(base+'/entities/location/public',headers=headers,data={'expected_revision':1,'body':{'en':'SERVER_UPDATE'}}).status==200
            page.get_by_role('button',name='Enregistrer',exact=True).click()
            expect(page.locator('#status')).to_contain_text('Conflit de révision')
            expect(draft).to_have_value('UNSAVED_DRAFT_SECRET')
            fixture.token_file.unlink()
            page.get_by_role('button',name='Enregistrer',exact=True).click()
            expect(page.locator('#status')).to_contain_text('Service indisponible')
            expect(draft).to_have_value('UNSAVED_DRAFT_SECRET')
            assert owner_context.request.get(base+'/entities/location/public').json()['revision']==2
            fixture.refresh_membership()
            assert owner_context.request.patch(base+'/entities/location/public',headers=headers,data={'expected_revision':2,'body':{'en':payload}}).status==200
            preview_requests=[]
            page.on('request',lambda req:preview_requests.append(req.url) if '/api/v1/universes/' in req.url else None)
            page.goto(fixture.codex_origin+'/studio/preview/review-world?campaign_ref='+fixture.campaign.id)
            expect(page.get_by_role('heading',name='Aperçu joueur · '+fixture.campaign.id)).to_be_visible()
            assert 'HIDDEN_OPTION_SECRET' not in page.content() and 'GM_BODY_SECRET' not in page.content()
            assert page.locator('img').count()==0 and page.evaluate('window.securityXss') is None
            assert preview_requests and all('/preview-player?' in url for url in preview_requests)
            player_page=player_context.new_page()
            player_page.on('request',lambda req:foreign.append(req.url) if not req.url.startswith((fixture.hub_origin,fixture.codex_origin,'blob:')) else None)
            login(player_page,fixture,'reviewplayer')
            player_page.goto(fixture.codex_origin+'/studio')
            player_page.get_by_role('button',name='Lieux',exact=True).wait_for()
            player_page.get_by_role('button',name='Lieux',exact=True).click()
            player_page.locator('#content').get_by_role('button',name='Public security entity',exact=True).click()
            expect(player_page.get_by_text(payload,exact=True)).to_be_visible()
            assert 'HIDDEN_OPTION_SECRET' not in player_page.content() and 'GM_BODY_SECRET' not in player_page.content()
            assert player_page.get_by_role('button',name='Modifier la fiche',exact=True).count()==0
            assert player_page.locator('datalist option, select option').filter(has_text='HIDDEN_OPTION_SECRET').count()==0
            for active in (page,player_page):
                assert active.evaluate('window.securityXss') is None
                assert active.evaluate('localStorage.length')==active.evaluate('sessionStorage.length')==0
                assert 'access_token' not in active.content() and 'eyJ' not in active.url
            assert foreign==[]
            player_page.get_by_role('button',name='Déconnexion',exact=True).click()
            player_page.wait_for_url(fixture.codex_origin+'/auth/manual')
            assert player_context.request.get(fixture.codex_origin+'/auth/me').status==401
            assert player_context.request.get(fixture.codex_origin+'/studio',max_redirects=0).status==303
        finally:
            owner_context.close()
            player_context.close()
            browser.close()
