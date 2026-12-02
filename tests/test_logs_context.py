"""Page santé, lot 0 : contexte d'action dans chaque ligne, filtre de secrets, X-Request-ID propagé (SA-7)."""
import asyncio
import io
import json
import logging

import httpx
import httpx2
import pytest

from rpg_codex.core.observability import CONTEXT, NO_REQUEST_ID, JsonFormatter, begin, bind, propagate_request_id, redact
from tests.test_access import actors, engine, setup, visible
from tests.test_rest import http
from tests.test_rules_links import npc, mock_provider

RID = "5f0c3a52-6a43-4c4e-9a43-3c1e1f6b2d10"
SENTINELS = {
    "jwt": "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJTRU5USU5FTCJ9.c2lnbmF0dXJlU0VOVElORUw",
    "anthropic": "sk-ant-api03-SENTINELKEY0123456789",
    "openrouter": "sk-or-v1-SENTINELKEY0123456789",
    "google": "AIzaSENTINELKEY0123456789abcdef",
    "password": "SENTINEL-PASSWORD-42",
    "signature": "SENTINELSIGNATURE42",
    "pem": "MIIEvSENTINELPEMBODY",
}
GM_SECRET = "SENTINEL-GM-SECRET-the-duke-is-the-cultist"


def line(**fields):
    record = logging.LogRecord("rpg.codex", logging.INFO, "x", 1, "x", (), None)
    record.__dict__.update(event="http_request", **fields)
    return JsonFormatter().format(record)


def captured(run):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(handler)
    try:
        run()
    finally:
        logging.getLogger().removeHandler(handler)
    return stream.getvalue()


def test_redact_masks_known_secret_shapes_and_keeps_ordinary_fields():
    text = (f"Bearer {SENTINELS['jwt']} key={SENTINELS['anthropic']} {SENTINELS['openrouter']} {SENTINELS['google']} "
            f"password={SENTINELS['password']} https://bob:{SENTINELS['password']}@hub/x?a=1&sig={SENTINELS['signature']} "
            f"-----BEGIN PRIVATE KEY-----\n{SENTINELS['pem']}\n-----END PRIVATE KEY----- "
            f'{{"token": "{SENTINELS["password"]}"}}')
    masked = redact(text)
    assert not [name for name, value in SENTINELS.items() if value in masked], masked
    assert "password=[redacted]" in masked and "&sig=[redacted]" in masked and "://[redacted]@hub" in masked
    ordinary = '{"route": "/api/v1/universes/{slug}/entities", "tokens_in": 12, "secret_rotated": true}'
    assert redact(ordinary) == ordinary


def test_every_line_carries_action_context_and_is_filtered():
    token = begin(RID)
    try:
        bind(user_id="user/julien", session_id="session/abc", ignored="x")
        own = json.loads(line(route="/x", status=200))
        library = logging.LogRecord("httpx", logging.WARNING, "x", 1, "raw", (), None)
        lib = json.loads(JsonFormatter().format(library))
        leaked = json.loads(line(route="Bearer " + SENTINELS["jwt"]))
    finally:
        CONTEXT.reset(token)
    assert own["request_id"] == lib["request_id"] == RID
    assert own["user_id"] == "user/julien" and own["session_id"] == "session/abc" and "ignored" not in own
    assert lib["event"] == "library_event" and "raw" not in json.dumps(lib)
    assert SENTINELS["jwt"] not in json.dumps(leaked)
    assert "request_id" not in json.loads(line(status=200))


@pytest.mark.parametrize("httpx", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_outgoing_httpx_calls_carry_the_action_request_id(httpx):
    propagate_request_id()
    propagate_request_id()  # idempotent
    seen = []
    transport = httpx.MockTransport(lambda request: seen.append(request.headers.get("x-request-id")) or httpx.Response(204))

    async def async_call():
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("http://rules.invalid/x")

    token = begin(RID)
    try:
        httpx.Client(transport=transport).get("http://hub.invalid/x")
        asyncio.run(async_call())
        httpx.Client(transport=transport).get("http://hub.invalid/x", headers={"X-Request-ID": "explicit"})
        httpx.Client(transport=transport).get("http://third-party.invalid/x", extensions={NO_REQUEST_ID: True})
    finally:
        CONTEXT.reset(token)
    httpx.Client(transport=transport).get("http://hub.invalid/x")
    assert seen == [RID, RID, "explicit", None, None]


def test_external_import_never_sends_our_request_id_to_a_third_party(monkeypatch):
    from rpg_codex.core import external
    propagate_request_id()
    seen = []
    real = httpx.Client

    def client(**kwargs):
        return real(transport=httpx.MockTransport(lambda request: seen.append(request.headers.get("x-request-id"))
                                                  or httpx.Response(200, stream=httpx.ByteStream(b"ok"))), **kwargs)
    monkeypatch.setattr(external, "public_target", lambda url: ("http://203.0.113.7/x", "example.org"))
    monkeypatch.setattr(external.httpx, "Client", client)
    token = begin(RID)
    try:
        external.fetch("https://example.org/x")
    finally:
        CONTEXT.reset(token)
    assert seen == [None]


def test_authenticated_request_logs_user_session_and_no_secret(http):
    client, token, access, membership, owner = http
    access.create_entity(owner, visible("lair"))
    bearer = token()
    gm_only = visible("cult", visibility="gm", field_visibility={}, name={"en": GM_SECRET}, body={"en": GM_SECRET})

    def run():
        created = client.post("/api/v1/universes/coast/entities?password=" + SENTINELS["password"] + "&api_key=" + SENTINELS["anthropic"],
                              headers={"Authorization": "Bearer " + bearer, "X-Request-ID": RID}, json=gm_only.model_dump())
        assert created.status_code in (201, 422), created.text
        if created.status_code == 422:  # unknown query parameters are refused: create without them
            created = client.post("/api/v1/universes/coast/entities", headers={"Authorization": "Bearer " + bearer, "X-Request-ID": RID},
                                  json=gm_only.model_dump())
            assert created.status_code == 201, created.text
        marked = client.post("/api/v1/universes/coast/improvisations?campaign_ref=campaign/a",
                             headers={"X-Request-ID": RID.replace("5f", "6f", 1)},
                             json={"resource_id": "location/lair", "session_ref": "hub:sessions/42", "author_kind": "ai_gm"})
        assert marked.status_code == 201, marked.text
    logs = captured(run)
    assert not [name for name, value in {**SENTINELS, "gm": GM_SECRET, "bearer": bearer}.items() if value in logs], logs
    events = [json.loads(row) for row in logs.splitlines() if row.startswith("{")]
    request = next(e for e in events if e["event"] == "http_request" and e["request_id"] == RID and e["status"] == 201)
    assert request["user_id"] == "user/owner" and request["route"] == "/api/v1/universes/{slug}/entities"
    improvised = next(e for e in events if e["event"] == "http_request" and e["request_id"] == RID.replace("5f", "6f", 1))
    assert improvised["session_id"] == "hub:sessions/42" and improvised["user_id"] == "user/owner"


def test_downstream_call_carries_the_incoming_request_id(http):
    client, token, access, membership, owner = http
    access.rules, seen = mock_provider()
    response = client.post("/api/v1/universes/coast/entities", headers={"X-Request-ID": RID}, json=npc().model_dump())
    assert response.status_code == 201, response.text
    assert seen and all(request.headers["X-Request-ID"] == RID for request in seen)
