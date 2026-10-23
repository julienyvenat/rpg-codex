"""Import contracts: real parsers, REST authority and atomic private creation."""
import json
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from rpg_codex.domain.external_import import extract
from rpg_codex.domain.models import Entity, Universe
from rpg_codex.domain.repository import DomainError
from tests.test_rest import http
from tests.test_access import actors, engine, setup


def draft(entries=None):
    return {'name': 'Mon monde extérieur', 'edition_id': 'dnd5e-srd-5.2.1', 'lang': 'fr',
            'source': 'https://example.org/world', 'attribution': 'Auteur exemple', 'license': 'CC BY 4.0',
            'entries': entries or [{'name': 'Le port', 'body': 'Le port secret du MJ.', 'type': 'location'},
                                    {'name': 'Ada', 'body': 'Une capitaine.', 'type': 'npc'}]}


def test_markdown_html_and_json_preserve_source_without_executing():
    rows = extract(b'# Port\nLe port.\n# Ada\nUne capitaine.', 'markdown')['entries']
    assert [r['name'] for r in rows] == ['Port', 'Ada']
    html = b'<nav>MENU</nav><h1>Port</h1><script>fetch("https://evil")</script><p>Bonjour &amp; bienvenue</p><img src="https://evil">'
    rows = extract(html, 'html')['entries']
    assert rows == [{'name': 'Port', 'body': 'Bonjour & bienvenue', 'type': 'lore'}]
    source = {'data': {'items': [{'title': 'Ada', 'description': 'Capitaine', 'type': 'npc', 'secret': 'Conservé'}]}}
    rows = extract(json.dumps(source).encode(), 'json', list_path='data.items', name_key='title')['entries']
    assert rows[0]['type'] == 'npc' and 'Conservé' in rows[0]['body']
    for payload in [b'{"items":[],"items":[1]}', b'{"items": NaN}', b'[1,2]']:
        with pytest.raises(DomainError): extract(payload, 'json')


def test_long_sections_split_without_loss_and_large_sources_refused():
    text = 'a' * 40001
    rows = extract(('# Titre\n' + text).encode(), 'markdown')['entries']
    assert ''.join(row['body'] for row in rows) == text and len(rows) == 3
    with pytest.raises(DomainError): extract(b'x' * 250001, 'text')
    with pytest.raises(DomainError): extract(b'[{}]', 'json')


def pdf_bytes(text='Secret du port'):
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    stream = ('BT /F1 12 Tf 50 700 Td (' + text + ') Tj ET').encode()
    objects.append(b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream')
    result, offsets = b'%PDF-1.4\n', [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(result)); result += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
    start = len(result)
    result += b'xref\n0 6\n0000000000 65535 f \n' + b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    return result + b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n' + str(start).encode() + b'\n%%EOF\n'


def test_pdf_is_extracted_in_bounded_child_process():
    result = extract(pdf_bytes(), 'pdf')
    assert result['entries'][0]['body'] == 'Secret du port'
    assert 'Extraction texte' in result['warnings'][0]
    for payload in [b'not a PDF', b'%PDF-1.4\ncorrupt']:
        with pytest.raises(DomainError): extract(payload, 'pdf')


def test_rest_preview_then_private_atomic_creation_and_stable_retry(http):
    client, token, access, membership, owner = http
    before = client.get('/api/v1/universes').json()['total']
    preview = client.post('/api/v1/external-import/file-preview?format=markdown', content=b'# Port\nSecret MJ', headers={'Content-Type': 'application/octet-stream'})
    assert preview.status_code == 200, preview.text
    assert client.get('/api/v1/universes').json()['total'] == before
    value = {'operation_id': str(uuid4()), 'draft': draft(preview.json()['entries'])}
    created = client.post('/api/v1/external-import/confirm', json=value)
    assert created.status_code == 201, created.text
    slug = created.json()['universe_id'].split('/')[1]
    assert client.get('/api/v1/universes').json()['total'] == before + 1
    rows = client.get('/api/v1/universes/' + slug + '/entities?view=bilingual')
    # Query validation remains strict; use the actual list contract.
    assert rows.status_code == 422
    rows = client.get('/api/v1/universes/' + slug + '/entities').json()['items']
    assert len(rows) == 1 and rows[0]['visibility'] == 'gm' and rows[0]['sources'][0]['attribution'] == 'Auteur exemple'
    replay = client.post('/api/v1/external-import/confirm', json=value)
    assert replay.status_code == 201 and replay.json()['replayed'] is True
    value['draft']['name'] = 'Changed'
    assert client.post('/api/v1/external-import/confirm', json=value).status_code == 409
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    hidden = client.get('/api/v1/universes/' + slug)
    assert hidden.status_code == 404 and 'Secret MJ' not in hidden.text


def test_remote_preview_clears_query_credentials_and_rechecks_membership(http, monkeypatch):
    from rpg_codex.core import external
    client, token, access, membership, owner = http
    seen = []
    def fetch(url, **kwargs):
        seen.append(kwargs)
        return b'<h1>Ada</h1><p>Capitaine</p>', 'text/html', {}, 'https://example.org/wiki?key=secret'
    monkeypatch.setattr(external, 'fetch', fetch)
    result = client.post('/api/v1/external-import/url-preview', json={'url': 'https://example.org/wiki?key=secret', 'bearer': 'external-token'})
    assert result.status_code == 200 and result.json()['source'] == 'https://example.org/wiki'
    assert seen[0]['bearer'] == 'external-token' and callable(seen[0]['authorize']) and 'external-token' not in result.text
    def revoked(*a, **kw):
        membership.denied.add(('user/owner', None))
        return b'Private', 'text/plain', {}, 'https://example.org/wiki'
    monkeypatch.setattr(external, 'fetch', revoked)
    assert client.post('/api/v1/external-import/url-preview', json={'url': 'https://example.org/wiki'}).status_code == 403


def test_pdf_timeout_is_sanitized_and_limited(monkeypatch):
    import subprocess
    from rpg_codex.domain import external_import
    def timeout(*args, **kwargs):
        assert kwargs['timeout'] == 12
        raise subprocess.TimeoutExpired('parser', 12)
    monkeypatch.setattr(external_import.subprocess, 'run', timeout)
    with pytest.raises(DomainError, match='external_pdf_invalid'): extract(b'%PDF-1.4', 'pdf')


def test_real_streamable_mcp_resource_protocol(monkeypatch):
    """Real SDK server + HTTP; only public DNS/TLS routing replaced by loopback."""
    import socket
    import threading
    import time
    import uvicorn
    from mcp.server.mcpserver import MCPServer
    from rpg_codex.core import external
    server_mcp = MCPServer('external-world')
    @server_mcp.resource('world://port', mime_type='application/json')
    def port():
        return json.dumps([{'name': 'Port', 'description': 'A peaceful port', 'type': 'location'}])
    app = server_mcp.streamable_http_app(json_response=True, stateless_http=True)
    sock = socket.socket(); sock.bind(('127.0.0.1', 0)); sock.listen(128)
    port_number = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True); thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline and thread.is_alive()
            time.sleep(.025)
        origin = 'http://127.0.0.1:' + str(port_number)
        monkeypatch.setattr(external, 'public_target', lambda url: (origin + '/mcp', '127.0.0.1:' + str(port_number)))
        listing = external.mcp_read('https://source.example/mcp')
        assert listing['resources'] == [{'uri': 'world://port', 'name': 'port'}]
        result = external.mcp_read('https://source.example/mcp', uri='world://port')
        assert result['mime'] == 'application/json'
        entries = extract(result['text'].encode(), 'json')['entries']
        assert entries[0]['type'] == 'location' and entries[0]['body'] == 'A peaceful port'
    finally:
        server.should_exit = True; thread.join(timeout=8); sock.close()
        assert not thread.is_alive()
