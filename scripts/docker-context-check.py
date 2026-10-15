"""Vérifie le contexte BuildKit avec des fichiers synthétiques uniquement."""
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory


with TemporaryDirectory(prefix='codex-context-check-') as directory:
    root = Path(directory)
    context = root / 'context'
    context.mkdir()
    (context / '.dockerignore').write_text(Path('.dockerignore').read_text())
    (context / 'Dockerfile').write_text('FROM scratch\nCOPY . /probe\n')
    sensitive = [
        '.env', '.env.private', '.ai/private-note', '.venv/private-note',
        'secrets/private-note', 'credentials/private-note', 'private.jwt',
        'private.pem', 'private.key', 'private.token', 'state.sqlite',
        'state.sqlite-wal', 'state.sqlite-shm', 'state.sqlite3', 'state.db',
        'state.db-wal', 'state.db-shm',
    ]
    names = [prefix + name for prefix in ('', 'rpg_codex/', 'rpg_codex/nested/')
             for name in sensitive]
    for name in names:
        target = context / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text('SYNTHETIC-CONTEXT-CANARY')
    (context / 'public.txt').write_text('public canary')
    output = root / 'output'
    args = ['docker', 'buildx', 'build', '--network=none', '--output',
            f'type=local,dest={output}', str(context)]
    subprocess.run(['sg', 'docker', '-c', shlex.join(args)],
                   check=True, capture_output=True, text=True)
    leaked = [name for name in names if (output / 'probe' / name).exists()]
    assert not leaked, 'Sensitive paths in context: ' + ', '.join(leaked)
    assert (output / 'probe/public.txt').read_text() == 'public canary'
    print(f'PASS BuildKit context: {len(names)} synthetic sensitive paths excluded')
