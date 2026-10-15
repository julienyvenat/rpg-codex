"""Independent installed-image proof; isolated resources only."""
import json
import shlex
import subprocess
import sys
import time
import urllib.request
from uuid import uuid4


def docker(*args):
    return subprocess.check_output(['sg', 'docker', '-c', shlex.join(['docker', *args])], text=True).strip()


image = sys.argv[1]
name = 'codex-independent-' + uuid4().hex[:12]
volume = name + '-data'
created = False
try:
    docker('volume', 'create', volume)
    docker('run', '-d', '--name', name, '--label', 'traefik.enable=false', '--read-only',
           '--cap-drop=ALL', '--security-opt=no-new-privileges:true', '--tmpfs', '/tmp:mode=1777,size=128m',
           '-v', volume + ':/var/lib/rpg-codex', '-p', '127.0.0.1::8000', image)
    created = True
    def probe_http():
        port = docker('port', name, '8000/tcp').rsplit(':', 1)[1]
        origin = 'http://127.0.0.1:' + port
        deadline = time.monotonic() + 20
        while True:
            try:
                with urllib.request.urlopen(origin+'/healthz', timeout=2) as response:
                    assert json.load(response) == {'status':'ok','service':'rpg-codex'}
                    assert response.headers['Cache-Control'] == 'no-store'
                break
            except OSError:
                if time.monotonic() > deadline: raise
                time.sleep(.2)
        for asset in ('studio.js','studio.css'):
            with urllib.request.urlopen(origin+'/studio/assets/'+asset, timeout=2) as response:
                assert len(response.read()) > 100
                assert "default-src 'none'" in response.headers['Content-Security-Policy']
    probe_http()
    result = docker('exec', name, 'python', '-c', '''
from pathlib import Path
import json,os,time
from uuid import uuid4
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from rpg_codex.config import Settings
from rpg_codex.api.app import create_app
from rpg_codex.domain.database import make_engine,migrate
from rpg_codex.domain.search import IndexWorker
assert os.getuid()>0
root=Path('/var/lib/rpg-codex')
assert not (root/'domain.db').exists()
key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
public=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
public.update(kid='container-review',alg='RS256',use='sig')
jwks=root/'review-jwks.json';jwks.write_text(json.dumps({'keys':[public]}));jwks.chmod(0o600)
settings=Settings(data_dir=root,development=True,database_url='sqlite:///'+str(root/'domain.db'),issuer='urn:rpg:dev:local',jwks_file=jwks)
engine=make_engine(settings)
assert migrate(engine)==5
engine.dispose()
class Membership:
 def check(self,subject,campaign_ref=None):
  return {'subject':subject,'campaign_ref':campaign_ref or '', 'active':True,'role':None}
now=int(time.time())
claims={'iss':settings.issuer,'aud':'rpg-codex','sub':'user/docker-review','iat':now,'nbf':now,'exp':now+120,'jti':str(uuid4()),'token_use':'user','roles':['user'],'campaigns':{},'scope':['codex:read','codex:write','codex:reveal']}
bearer=jwt.encode(claims,key,algorithm='RS256',headers={'kid':'container-review','typ':'at+jwt'})
app=create_app(settings,membership=Membership())
with TestClient(app,base_url='http://localhost') as client:
 client.headers['Authorization']='Bearer '+bearer
 assert client.post('/api/v1/universes',json={'id':'universe/docker-world','owner_sub':'user/docker-review','edition_id':'dnd5e-srd-5.2.1','name':{'en':'Docker world'}}).status_code==201
 path='/api/v1/universes/docker-world'
 assert client.post(path+'/entities',json={'id':'location/harbor','universe_id':'universe/docker-world','type':'location','name':{'en':'Harbor'},'body':{'en':'Container narrative'}}).status_code==201
 assert client.patch(path+'/entities/location/harbor',json={'expected_revision':1,'body':{'en':'Persisted narrative'}}).status_code==200
 assert client.patch(path+'/entities/location/harbor',json={'expected_revision':1,'body':{'en':'stale'}}).status_code==409
 IndexWorker(app.state.runtime.get().repository).run(limit=100)
 assert client.get(path+'/search',params={'q':'Persisted'}).json()['total']==1
 rpc=client.post('/mcp',headers={'Accept':'application/json, text/event-stream','Content-Type':'application/json'},json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'get_location','arguments':{'universe_id':'universe/docker-world','location_id':'location/harbor'}}})
 assert rpc.status_code==200,rpc.status_code
 assert rpc.json()['result']['structuredContent']['location']==client.get(path+'/entities/location/harbor').json()
(root/'review-marker').write_text('persisted')
print('PASS installed image non-root REST CRUD/revision/FTS/MCP')
''')
    assert result.startswith('PASS installed image'), result
    docker('restart', name)
    probe_http()
    result = docker('exec', '-e', 'CODEX_DEVELOPMENT=true', '-e',
                    'CODEX_DATABASE_URL=sqlite:////var/lib/rpg-codex/domain.db', name, 'rpg-codex', 'db-status')
    assert 'version: 5' in result
    docker('exec', name, 'python', '-c', "from pathlib import Path; assert Path('/var/lib/rpg-codex/review-marker').read_text()=='persisted'")
    print('PASS independent Docker health/assets/non-root/REST/MCP/FTS/explicit migration/restart/persistence')
finally:
    if created:
        docker('rm', '-f', name)
    docker('volume', 'rm', volume)
