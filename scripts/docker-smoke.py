"""Smoke isolé : python3 scripts/docker-smoke.py [image]. Aucun proxy utilisé."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
import tempfile
import urllib.request
from uuid import uuid4


def docker(*args):
    return subprocess.check_output(
        ['sg', 'docker', '-c', shlex.join(['docker', *args])], text=True).strip()


name = 'codex-smoke-' + uuid4().hex[:12]
volume = name + '-data'
image = sys.argv[1] if len(sys.argv) > 1 else 'rpg-codex:local'
created = False
volume_created = False
credential_dir = tempfile.TemporaryDirectory(prefix='codex-smoke-credential-')
credential = Path(credential_dir.name) / 'membership.jwt'
credential.write_text('synthetic-smoke-token')
credential.chmod(0o600)
try:
    # Only this synthetic temporary file changes owner, never a real credential.
    uid = docker('run', '--rm', '--entrypoint', 'id', image, '-u')
    assert int(uid) > 0
    docker('run', '--rm', '--user', '0:0', '--entrypoint', 'python',
           '-v', str(credential) + ':/credential', image, '-c',
           'import os; os.chown("/credential", ' + uid + ', -1)')
    docker('volume', 'create', volume)
    volume_created = True
    docker('run', '-d', '--name', name, '--read-only', '--cap-drop=ALL',
           '--security-opt=no-new-privileges:true', '--tmpfs', '/tmp:mode=1777,size=128m',
           '-p', '127.0.0.1::8000', '-v', volume + ':/var/lib/rpg-codex',
           '-v', str(credential) + ':/run/codex-membership.jwt:ro',
           '-e', 'CODEX_DEVELOPMENT=true', '-e',
           'CODEX_DATABASE_URL=sqlite:////var/lib/rpg-codex/domain.db', image)
    created = True
    port = docker('port', name, '8000/tcp').rsplit(':', 1)[1]
    base = 'http://127.0.0.1:' + port

    def healthy():
        for _ in range(60):
            try:
                with urllib.request.urlopen(base + '/healthz', timeout=2) as response:
                    assert response.status == 200
                    return
            except OSError:
                time.sleep(0.5)
        raise AssertionError('Health timeout')

    healthy()
    docker('exec', name, 'python', '-c', '''
import os, stat
from pathlib import Path
from importlib.resources import files
assert os.getuid() != 0
from rpg_codex.core.membership import private_token
assert private_token(Path('/run/codex-membership.jwt')) == 'synthetic-smoke-token'
try:
    Path('/run/codex-membership.jwt').write_text('changed')
except OSError:
    pass
else:
    raise AssertionError('Credential mount is writable')
root = Path('/var/lib/rpg-codex')
assert not (root/'domain.db').exists(), 'Implicit business database creation'
sso = (root/'sso.sqlite').stat()
assert stat.S_IMODE(sso.st_mode) == 0o600
assert sso.st_uid == os.getuid()
for asset in ('index.html', 'studio.css', 'studio.js'):
    assert files('rpg_codex').joinpath('studio', asset).is_file()
(root/'smoke-marker').write_text('persisted')
''')
    for asset in ('studio.css', 'studio.js'):
        with urllib.request.urlopen(base + '/studio/assets/' + asset) as response:
            assert response.status == 200 and len(response.read()) > 100
    # Only this explicit command may initialize the business schema.
    assert 'version: 5' in docker('exec', name, 'rpg-codex', 'migrate')
    docker('restart', name)
    port = docker('port', name, '8000/tcp').rsplit(':', 1)[1]
    base = 'http://127.0.0.1:' + port
    healthy()
    docker('exec', name, 'python', '-c', '''
from pathlib import Path
root = Path('/var/lib/rpg-codex')
assert (root/'smoke-marker').read_text() == 'persisted'
assert (root/'domain.db').is_file()
''')
    assert 'version: 5' in docker('exec', name, 'rpg-codex', 'db-status')
    # Exercise Docker's configured healthcheck too, without waiting its interval.
    check = json.loads(docker('inspect', '--format', '{{json .Config.Healthcheck.Test}}', name))
    assert check[0] == 'CMD'
    docker('exec', name, *check[1:])
    print('PASS health / non-root / private credential RO / assets / no implicit migration / explicit migration / restart')
finally:
    if created:
        docker('rm', '-f', name)
    if volume_created:
        docker('volume', 'rm', volume)
    credential_dir.cleanup()
