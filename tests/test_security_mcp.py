import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import time
from uuid import UUID
from tests.test_rest import http
from tests.test_access import setup, actors, engine, visible
from tests.test_mcp import call, rpc, HEADERS
from rpg_codex.core.sso import digest
from rpg_codex.domain.schemas import EntityPatch
from rpg_codex.mcp.server import create_mcp


def error(result,code,secret='PRIVATE_INPUT_SECRET',details=False):
    assert result['isError']
    value=result['structuredContent']
    # Write tools of the creator (lot 0) explain a refused write; the secret check below still covers those details.
    assert value['error']['code']==code and (bool(value['error']['details']) if details else value['error']['details']==[])
    assert str(UUID(value['request_id']))==value['request_id']
    assert secret not in json.dumps(result)
    assert json.loads(result['content'][0]['text'])==value


def test_http_cookie_never_grants_mcp_and_context_not_client_controlled(http):
    client,token,access,_,owner=http
    access.create_entity(owner,visible())
    cookie='mcp-security-session'
    with client.app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?,?,?)',(digest(cookie),token(),time.time()+250))
    client.cookies.set(client.app.state.sso.settings.cookie,cookie)
    del client.headers['Authorization']
    args={'universe_id':'universe/coast','location_id':'location/port'}
    error(call(client,'get_location',args),'unauthorized')
    assert call(client,'service_info',{})['structuredContent']['service']=='rpg-codex'
    error(call(client,'get_location',{**args,'ctx':{'headers':{'authorization':'Bearer '+token()}}}),'validation_error',token())
    for auth in ('','Basic invalid','Bearer','Bearer PRIVATE_INPUT_SECRET'):
        response=client.post('/mcp',json={'jsonrpc':'2.0','id':5,'method':'tools/call','params':{'name':'get_location','arguments':args}},headers=HEADERS|{'Authorization':auth})
        assert response.status_code==401
        assert response.headers['WWW-Authenticate']=='Bearer' and response.headers['Cache-Control']=='no-store'
        assert 'PRIVATE_INPUT_SECRET' not in response.text


def test_sdk_validation_unknown_tool_and_history_are_sanitized(http):
    client,_,access,_,owner=http
    access.create_entity(owner,visible(visibility='gm'))
    args={'universe_id':'universe/coast','resource_id':'location/port','campaign_ref':'campaign/a','scope':'presence'}
    error(call(client,'reveal',{**args,'_restoring_history':'PRIVATE_INPUT_SECRET'}),'validation_error')
    error(call(client,'PRIVATE_INPUT_SECRET',{}),'not_found')
    error(call(client,'search_lore',{'universe_id':'universe/coast','q':'PRIVATE_INPUT_SECRET','limit':False}),'validation_error')
    error(call(client,'create_entity',{'universe_id':'universe/coast','entity':{**visible('new').model_dump(),'id':'npc/wrong','body':{'en':'PRIVATE_INPUT_SECRET'}}}),'validation_error',details=True)
    assert access.list_revelations(owner,'universe/coast',campaign_ref='campaign/a')['total']==0
    assert access.list_entities(owner,'universe/coast')['total']==1


def test_mcp_current_hub_and_service_delegation_revoked_without_mutation(http):
    client,token,access,membership,owner=http
    # Écrit par l'IA : une écriture de l'IA sur un élément corrigé à la main serait mise en attente (univers par chat, lot 5).
    access.as_author('ai','seed').create_entity(owner,visible())
    args={'universe_id':'universe/coast','entity_id':'location/port','patch':{'expected_revision':1,'body':{'en':'PRIVATE_INPUT_SECRET'}}}
    membership.unavailable=True
    error(call(client,'update_entity',args),'service_unavailable')
    assert access.get_entity(owner,'universe/coast','location/port')['revision']==1
    membership.unavailable=False
    access.grant_service(owner,'universe/coast','service/gm-agents','campaign/a',['read','write'])
    client.headers['Authorization']='Bearer '+token('service/gm-agents',scopes=['codex:write'])
    result=call(client,'update_entity',{**args,'campaign_ref':'campaign/a'})
    assert not result.get('isError') and result['structuredContent']['revision']==2
    error(call(client,'get_location',{'universe_id':'universe/coast','location_id':'location/port','campaign_ref':'campaign/a'}),'forbidden')
    access.revoke_service(owner,'universe/coast','service/gm-agents','campaign/a')
    args['patch']['expected_revision']=2
    error(call(client,'update_entity',{**args,'campaign_ref':'campaign/a'}),'not_found')
    assert access.get_entity(owner,'universe/coast','location/port')['revision']==2


def test_http_parallel_actors_correlation_and_campaigns_are_separate(http):
    client,token,access,_,owner=http
    access.create_entity(owner,visible(body={'en':'GM_BODY_SECRET'}))
    access.reveal(owner,'universe/coast','location/port','campaign/a',scope='all_fields')
    owner_token=token()
    player_token=token('user/player',campaigns={'campaign/a':'player','campaign/b':'player'})
    def one(index):
        owner_call=index%3==0
        campaign='campaign/a' if index%3 else None
        args={'universe_id':'universe/coast','location_id':'location/port'}
        if campaign:
            args['campaign_ref']=campaign
        request_id=f'00000000-0000-4000-8000-{index:012d}'
        result=rpc(client,'tools/call',{'name':'get_location','arguments':args},headers={'Authorization':'Bearer '+(owner_token if owner_call else player_token),'X-Request-ID':request_id})
        projected=result['structuredContent']['location']
        assert ('revision' in projected)==owner_call
        assert ('GM_BODY_SECRET' in json.dumps(result))==owner_call
        # Error path also retains this invocation's UUID through SDK/threadpool.
        result=rpc(client,'tools/call',{'name':'get_location','arguments':{**args,'location_id':False}},headers={'Authorization':'Bearer '+player_token,'X-Request-ID':request_id})
        error(result,'validation_error')
        assert result['structuredContent']['request_id']==request_id
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one,range(8)))


def test_stdio_reread_permissions_symlink_expiry_and_scopes_each_call(http,tmp_path):
    client,token,access,_,owner=http
    access.create_entity(owner,visible())
    credential=tmp_path/'security-token'
    credential.write_text(token())
    credential.chmod(0o600)
    server=create_mcp(client.app.state.identity.settings,identity=client.app.state.identity,access_provider=lambda:access,token_file=credential)
    async def run():
        args={'universe_id':'universe/coast','location_id':'location/port'}
        good=await server.call_tool('get_location',args)
        assert not good.is_error
        credential.write_text(token(scopes=[]))
        denied=await server.call_tool('get_location',args)
        assert denied.is_error and denied.structured_content['error']['code']=='forbidden'
        credential.write_text(token(lifetime=-1))
        denied=await server.call_tool('get_location',args)
        assert denied.is_error and denied.structured_content['error']['code']=='unauthorized'
        credential.write_text(token())
        credential.chmod(0o644)
        assert (await server.call_tool('get_location',args)).structured_content['error']['code']=='unauthorized'
        credential.chmod(0o600)
        credential.unlink()
        target=tmp_path/'other-token'
        target.write_text(token())
        target.chmod(0o600)
        credential.symlink_to(target)
        assert (await server.call_tool('get_location',args)).structured_content['error']['code']=='unauthorized'
        credential.unlink()
        credential.write_text(token('user/player',campaigns={'campaign/b':'player'}))
        credential.chmod(0o600)
        assert (await server.call_tool('get_location',args)).structured_content['error']['code']=='not_found'
        assert not (await server.call_tool('service_info',{})).is_error
    asyncio.run(run())
