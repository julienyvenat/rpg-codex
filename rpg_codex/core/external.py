"""Bounded public-network acquisition. No ambient credentials, proxies or tools."""
from __future__ import annotations

import ipaddress
import json
import subprocess
import sys
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from rpg_codex.core.observability import NO_REQUEST_ID
from rpg_codex.domain.repository import DomainError

MAX_BYTES = 8 * 1024 * 1024


def resolve(host):
    # libc DNS has no portable per-call deadline. A disposable subprocess gives
    # even a stuck resolver a hard wall-clock limit without leaking worker threads.
    code = 'import socket,json,sys;print(json.dumps(sorted({r[4][0] for r in socket.getaddrinfo(sys.argv[1],443,type=socket.SOCK_STREAM)})))'
    try:
        result = subprocess.run([sys.executable, '-c', code, host], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5, check=True)
        return json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError):
        raise DomainError('external_source_unavailable') from None


def public_target(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.fragment or parsed.port not in (None, 443) or len(url) > 2048):
            raise ValueError()
        host = parsed.hostname.encode('idna').decode('ascii')
        addresses = resolve(host)
        ips = sorted(set(addresses))
        def blocked(value):
            ip = ipaddress.ip_address(value)
            return (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified
                    or ip.is_loopback or ip.is_link_local
                    or isinstance(ip, ipaddress.IPv6Address) and (ip.sixtofour is not None or ip.teredo is not None
                        or ip in ipaddress.ip_network('64:ff9b::/96') or ip in ipaddress.ip_network('64:ff9b:1::/48')))
        if not ips or any(blocked(ip) for ip in ips):
            raise ValueError()
        ip = ips[0]
        authority = '[' + ip + ']' if ':' in ip else ip
        pinned = urlunsplit(('https', authority, parsed.path or '/', parsed.query, ''))
        return pinned, host
    except (ValueError, UnicodeError, OSError):
        raise DomainError('external_source_invalid') from None


def source_ref(url):
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path, '', ''))[:280]


def fetch(url, *, method='GET', value=None, bearer='', session='', protocol='', redirects=3, authorize=None):
    """Connect to the checked IP; TLS and Host still use the original DNS name."""
    started = monotonic()
    def remaining():
        value = 20 - (monotonic() - started)
        if value <= 0: raise DomainError('external_source_unavailable')
        return value
    try:
        for hop in range(redirects + 1):
            remaining()
            if authorize: authorize()
            pinned, host = public_target(url)
            if authorize: authorize()
            remaining()
            headers = {'Host': host, 'Accept-Encoding': 'identity',
                       'Accept': 'application/json, text/event-stream' if method == 'POST' else '*/*'}
            if bearer:
                if len(bearer) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in bearer):
                    raise DomainError('external_source_invalid')
                headers['Authorization'] = 'Bearer ' + bearer
            if session: headers['Mcp-Session-Id'] = session
            if protocol: headers['MCP-Protocol-Version'] = protocol
            with httpx.Client(trust_env=False, timeout=min(8, remaining()), follow_redirects=False) as client:
                with client.stream(method, pinned, json=value if method == 'POST' else None,
                                   headers=headers, extensions={'sni_hostname': host, NO_REQUEST_ID: True}) as response:
                    remaining()
                    if response.status_code in (301, 302, 303, 307, 308):
                        # Never resend credentials or RPC payloads to a redirect target.
                        if bearer or method != 'GET' or hop == redirects:
                            raise DomainError('external_source_invalid')
                        url = urljoin(url, response.headers.get('location', ''))
                        continue
                    if response.status_code not in (200, 202, 204):
                        raise DomainError('external_source_unavailable')
                    if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                        raise DomainError('external_source_invalid')
                    data = bytearray()
                    for chunk in response.iter_raw():
                        remaining()
                        if len(data) + len(chunk) > MAX_BYTES:
                            raise DomainError('external_source_too_large')
                        data.extend(chunk)
                        if response.headers.get('content-type', '').startswith('text/event-stream') and isinstance(value, dict) and 'id' in value:
                            try: rpc_result(bytes(data), 'text/event-stream', value['id'])
                            except DomainError: pass
                            else: break
                    remaining()
                    return bytes(data), response.headers.get('content-type', '').split(';')[0].lower(), dict(response.headers), url
        raise DomainError('external_source_invalid')
    except httpx.HTTPError:
        raise DomainError('external_source_unavailable') from None


def rpc_result(data, mime, ident):
    try:
        if mime == 'text/event-stream':
            # Bounded buffered SSE, one JSON-RPC reply. Server requests never executed.
            messages = []
            for block in data.decode('utf-8').replace('\r\n', '\n').split('\n\n'):
                text = '\n'.join(line[5:].lstrip(' ') for line in block.splitlines() if line.startswith('data:'))
                if text: messages.append(json.loads(text))
        elif mime == 'application/json': messages = [json.loads(data)]
        else: raise ValueError()
        reply = next(v for v in messages if isinstance(v, dict) and v.get('id') == ident and v.get('jsonrpc') == '2.0')
        if 'error' in reply or not isinstance(reply.get('result'), dict): raise ValueError()
        return reply['result']
    except (ValueError, TypeError, StopIteration, UnicodeError):
        raise DomainError('external_source_invalid') from None


def mcp_read(url, *, uri=None, bearer='', authorize=None):
    initialized = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': '2025-06-18', 'capabilities': {},
        'clientInfo': {'name': 'rpg-codex-import', 'version': '1.0'}}}
    data, mime, headers, _ = fetch(url, method='POST', value=initialized, bearer=bearer, redirects=0, authorize=authorize)
    info = rpc_result(data, mime, 1)
    protocol = info.get('protocolVersion', '')
    session = headers.get('mcp-session-id', '')
    if (protocol not in ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')
            or len(session) > 512 or any(ord(c) < 33 or ord(c) > 126 for c in session)):
        raise DomainError('external_source_invalid')
    fetch(url, method='POST', value={'jsonrpc': '2.0', 'method': 'notifications/initialized'},
          bearer=bearer, session=session, protocol=protocol, redirects=0, authorize=authorize)
    method, params = ('resources/read', {'uri': uri}) if uri else ('resources/list', {})
    data, mime, _, _ = fetch(url, method='POST', value={'jsonrpc': '2.0', 'id': 2, 'method': method, 'params': params},
                            bearer=bearer, session=session, protocol=protocol, redirects=0, authorize=authorize)
    result = rpc_result(data, mime, 2)
    if uri:
        contents = result.get('contents')
        if (not isinstance(contents, list) or len(contents) != 1 or not isinstance(contents[0], dict)
                or contents[0].get('uri') != uri):
            raise DomainError('external_source_invalid')
        resource = contents[0]
        if not isinstance(resource.get('text'), str) or not isinstance(resource.get('mimeType', 'text/plain'), str): raise DomainError('external_source_invalid')
        return {'text': resource['text'], 'mime': resource.get('mimeType', 'text/plain')}
    resources = result.get('resources')
    if not isinstance(resources, list) or len(resources) > 200: raise DomainError('external_source_too_large')
    items = []
    for row in resources:
        if not isinstance(row, dict) or not isinstance(row.get('uri'), str) or len(row['uri']) > 2048:
            raise DomainError('external_source_invalid')
        items.append({'uri': row['uri'], 'name': str(row.get('title') or row.get('name') or row['uri'])[:300]})
    return {'resources': items, 'more': bool(result.get('nextCursor'))}
