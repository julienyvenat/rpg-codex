"""Independent external-import probes: no external connections or production data."""
import json
import subprocess
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func
from sqlmodel import Session, select

from rpg_codex.core import external
from rpg_codex.domain import external_import
from rpg_codex.domain.external_import import Draft, commit, extract
from rpg_codex.domain.models import (CampaignUniverse, EmbeddingConsent, Entity, IndexJob,
    Relation, ReservedId, Revelation, Universe, UniverseGMGrant, UniverseServiceGrant)
from rpg_codex.domain.repository import DomainError
from tests.test_access import actors, engine, setup
from tests.test_rest import http

BASE='/api/v1/external-import'


def draft():
    return {'name':'Private imported world','edition_id':'dnd5e-srd-5.2.1','lang':'fr',
        'source':'https://example.org/world','attribution':'Author','license':'CC BY 4.0',
        'entries':[{'name':'Port','body':'PRIVATE_IMPORT_LORE','type':'location'},
                   {'name':'Ada','body':'A private captain.','type':'npc'}]}


def counts(access):
    models=(Universe,Entity,Relation,ReservedId,IndexJob,CampaignUniverse,Revelation,
            UniverseGMGrant,UniverseServiceGrant,EmbeddingConsent)
    with Session(access.repository.engine) as db:
        return {m.__name__:db.exec(select(func.count()).select_from(m)).one() for m in models}


@pytest.mark.parametrize('ip',['127.0.0.1','10.0.0.1','169.254.169.254','::1','fc00::1',
    '::ffff:127.0.0.1','224.0.0.1','ff02::1','64:ff9b::a00:1','2002:7f00:1::'])
def test_non_public_and_transition_dns_answers_rejected(monkeypatch,ip):
    monkeypatch.setattr(external,'resolve',lambda host:[ip])
    with pytest.raises(DomainError):external.public_target('https://source.example/data')


def test_mixed_dns_answer_is_rejected(monkeypatch):
    monkeypatch.setattr(external,'resolve',lambda host:['93.184.216.34','10.0.0.1'])
    with pytest.raises(DomainError):external.public_target('https://source.example/data')


def test_fetch_pins_checked_ip_and_preserves_tls_host_without_ambient_credentials(monkeypatch):
    real=httpx.Client;seen=[];resolved=[]
    monkeypatch.setenv('HTTPS_PROXY','http://127.0.0.1:9')
    def resolve(host):resolved.append(host);return ['93.184.216.34']
    def wire(request):
        seen.append(request)
        assert request.url.host=='93.184.216.34'
        assert request.headers['host']=='source.example'
        assert request.extensions['sni_hostname']=='source.example'
        assert 'authorization' not in request.headers and 'cookie' not in request.headers
        return httpx.Response(200,stream=httpx.ByteStream(b'content'),headers={'content-type':'text/plain'})
    def client(**kwargs):
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return real(**kwargs,transport=httpx.MockTransport(wire))
    monkeypatch.setattr(external,'resolve',resolve);monkeypatch.setattr(external.httpx,'Client',client)
    assert external.fetch('https://source.example/path')[0]==b'content'
    assert resolved==['source.example'] and len(seen)==1


@pytest.mark.parametrize('bearer,method',[('external-only-token','GET'),('','POST')])
def test_redirects_do_not_forward_credentials_or_rpc(monkeypatch,bearer,method):
    real=httpx.Client;calls=[]
    monkeypatch.setattr(external,'resolve',lambda host:['93.184.216.34'])
    def wire(request):
        calls.append(request)
        return httpx.Response(302,headers={'location':'https://attacker.example/collect'})
    monkeypatch.setattr(external.httpx,'Client',lambda **kwargs:real(**kwargs,transport=httpx.MockTransport(wire)))
    with pytest.raises(DomainError):external.fetch('https://source.example/path',bearer=bearer,method=method,value={'method':'resources/read'})
    assert len(calls)==1


def test_redirect_to_private_ip_rejected_before_second_connection(monkeypatch):
    real=httpx.Client;calls=[]
    monkeypatch.setattr(external,'resolve',lambda host:['169.254.169.254'] if host=='169.254.169.254' else ['93.184.216.34'])
    def wire(request):
        calls.append(request)
        return httpx.Response(302,headers={'location':'https://169.254.169.254/latest'})
    monkeypatch.setattr(external.httpx,'Client',lambda **kwargs:real(**kwargs,transport=httpx.MockTransport(wire)))
    with pytest.raises(DomainError):external.fetch('https://source.example/path')
    assert len(calls)==1


def test_dns_timeout_uses_bounded_disposable_process(monkeypatch):
    def stuck(args,**kwargs):
        assert kwargs['timeout']==5 and args[-1]=='source.example'
        raise subprocess.TimeoutExpired(args,5)
    monkeypatch.setattr(external.subprocess,'run',stuck)
    with pytest.raises(DomainError):external.resolve('source.example')


def test_revocation_after_dns_prevents_any_connection(monkeypatch):
    allowed={'value':True};calls=[]
    def resolve(host):allowed['value']=False;return ['93.184.216.34']
    def authorize():
        if not allowed['value']:raise DomainError('forbidden')
    def client(**kwargs):calls.append(kwargs);pytest.fail('Must reject after DNS')
    monkeypatch.setattr(external,'resolve',resolve);monkeypatch.setattr(external.httpx,'Client',client)
    with pytest.raises(DomainError,match='forbidden'):external.fetch('https://source.example',authorize=authorize)
    assert calls==[]


def test_mcp_only_initializes_and_reads_resource_uri_without_executing_server_requests(monkeypatch):
    calls=[]
    def fetch(url,**kwargs):
        value=kwargs['value'];calls.append(value)
        assert kwargs['method']=='POST' and kwargs['redirects']==0
        if value['method']=='initialize':result={'protocolVersion':'2025-06-18'}
        elif value['method']=='notifications/initialized':return b'', 'text/plain',{},url
        else:
            assert value=={'jsonrpc':'2.0','id':2,'method':'resources/read','params':{'uri':'file:///remote/resource'}}
            result={'contents':[{'uri':'file:///remote/resource','mimeType':'text/plain','text':'Imported text'}]}
        packet={'jsonrpc':'2.0','id':value['id'],'result':result}
        return json.dumps(packet).encode(),'application/json',{},url
    monkeypatch.setattr(external,'fetch',fetch)
    assert external.mcp_read('https://source.example/mcp',uri='file:///remote/resource')['text']=='Imported text'
    assert [r['method'] for r in calls]==['initialize','notifications/initialized','resources/read']
    assert not any(r['method']=='tools/call' for r in calls)


def test_malformed_mcp_content_is_controlled(monkeypatch):
    def fetch(url,**kwargs):
        method=kwargs['value']['method']
        if method=='notifications/initialized':return b'','text/plain',{},url
        result={'protocolVersion':'2025-06-18'} if method=='initialize' else {'contents':[None]}
        return json.dumps({'jsonrpc':'2.0','id':kwargs['value']['id'],'result':result}).encode(),'application/json',{},url
    monkeypatch.setattr(external,'fetch',fetch)
    with pytest.raises(DomainError):external.mcp_read('https://source.example/mcp',uri='world')


@pytest.mark.parametrize('item',[{'name':{'fr':123},'description':'text'}, {'name':'Name','description':{'fr':['bad']}}])
def test_malformed_localized_json_is_controlled(http,item):
    client,*_=http
    response=client.post(BASE+'/file-preview?format=json',content=json.dumps([item]).encode())
    assert response.status_code==422
    assert response.headers['cache-control']=='no-store'


def test_revoke_after_download_does_not_start_pdf_parse(http,monkeypatch):
    import rpg_codex.api.external_import as routes
    client,_,_,membership,_=http;calls=[]
    def fetch(url,**kwargs):
        membership.denied.add(('user/owner',None));return b'%PDF-test','application/pdf',{},url
    def parse(*args,**kwargs):calls.append(args);pytest.fail('Revoked owner must not start PDF parser')
    monkeypatch.setattr(external,'fetch',fetch);monkeypatch.setattr(routes,'extract',parse)
    assert client.post(BASE+'/url-preview',json={'url':'https://source.example/world.pdf'}).status_code==403
    assert calls==[]


def test_source_policy_fields_are_private_text_never_authority(http):
    client,_,access,_,_=http;before=counts(access)
    raw=[{'name':'Ada','description':'A captain','type':'npc','owner_sub':'user/attacker',
          'visibility':'players','grants':{'service/attacker':['write']},'embedding_consent':True}]
    preview=client.post(BASE+'/file-preview?format=json',content=json.dumps(raw).encode())
    assert preview.status_code==200
    value=draft();value['entries']=preview.json()['entries']
    made=client.post(BASE+'/confirm',json={'operation_id':str(uuid4()),'draft':value})
    assert made.status_code==201,made.text
    identifier=made.json()['universe_id']
    with Session(access.repository.engine) as db:
        universe=db.get(Universe,identifier);entities=db.exec(select(Entity).where(Entity.universe_id==identifier)).all()
        assert universe.owner_sub=='user/owner' and entities and all(e.visibility=='gm' and e.field_visibility=={} for e in entities)
        assert 'user/attacker' in entities[0].body['fr']
    after=counts(access)
    for model in ('CampaignUniverse','Revelation','UniverseGMGrant','UniverseServiceGrant','EmbeddingConsent'):assert after[model]==before[model]


@pytest.mark.parametrize('field,value',[('owner_sub','user/attacker'),('embedding_consent',True),('service_grants',[]),('restore_consent',True)])
def test_confirm_rejects_injected_authority_fields(http,field,value):
    client,_,access,_,_=http;before=counts(access)
    request=draft();request[field]=value
    assert client.post(BASE+'/confirm',json={'operation_id':str(uuid4()),'draft':request}).status_code==422
    assert counts(access)==before


def test_failure_after_first_entity_rolls_back_universe_ids_and_indexes(http,monkeypatch):
    client,_,access,_,_=http;before=counts(access);original=access.create_entity;calls=[]
    def fail(actor,value,**kwargs):
        calls.append(value.id)
        if len(calls)==2:raise DomainError('validation_error')
        return original(actor,value,**kwargs)
    monkeypatch.setattr(access,'create_entity',fail)
    response=client.post(BASE+'/confirm',json={'operation_id':str(uuid4()),'draft':draft()})
    assert response.status_code==422 and counts(access)==before


def test_revocation_at_final_write_boundary_rolls_back_everything(http,monkeypatch):
    client,_,access,membership,_=http;before=counts(access);original=access.create_entity;calls=[]
    def changed(actor,value,**kwargs):
        result=original(actor,value,**kwargs);calls.append(value.id)
        if len(calls)==2:membership.denied.add(('user/owner',None))
        return result
    monkeypatch.setattr(access,'create_entity',changed)
    assert client.post(BASE+'/confirm',json={'operation_id':str(uuid4()),'draft':draft()}).status_code==403
    assert counts(access)==before


def test_replay_still_requires_active_authority(http):
    client,_,access,membership,_=http
    request={'operation_id':str(uuid4()),'draft':draft()}
    assert client.post(BASE+'/confirm',json=request).status_code==201
    before=counts(access);membership.denied.add(('user/owner',None))
    response=client.post(BASE+'/confirm',json=request)
    assert response.status_code==403 and counts(access)==before


def test_redirects_and_empty_reply_do_not_bypass_total_fetch_deadline(monkeypatch):
    real=httpx.Client;clock={'now':0,'connections':0}
    class Empty(httpx.SyncByteStream):
        def __iter__(self):return iter(())
    def wire(request):
        clock['connections']+=1;clock['now']+=15
        if clock['connections']<3:
            return httpx.Response(302,headers={'location':'https://source.example/next'})
        return httpx.Response(204,stream=Empty())
    monkeypatch.setattr(external,'resolve',lambda host:['93.184.216.34'])
    monkeypatch.setattr(external,'monotonic',lambda:clock['now'])
    monkeypatch.setattr(external.httpx,'Client',lambda **kwargs:real(**kwargs,transport=httpx.MockTransport(wire)))
    with pytest.raises(DomainError):external.fetch('https://source.example/start')
    assert clock['connections']==2
