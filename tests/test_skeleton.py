from fastapi.testclient import TestClient

from rpg_codex.api.app import create_app

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def test_healthz(monkeypatch):
    monkeypatch.delenv("RPG_VERSION", raising=False)
    monkeypatch.delenv("CODEX_DATABASE_URL", raising=False)
    with TestClient(create_app()) as client:
        body = client.get("/healthz").json()
    assert body == {"status": "ok", "service": "rpg-codex", "version": None, "started_at": body["started_at"],
                    "dependencies": {}}


def test_openapi():
    with TestClient(create_app()) as client:
        assert client.get("/api/openapi.json").json()["info"]["title"] == "rpg-codex"


def test_mcp_lists_tools():
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "0"}}}
        assert client.post("/mcp", json=init, headers=MCP_HEADERS).status_code == 200
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=MCP_HEADERS)
        assert "service_info" in [t["name"] for t in r.json()["result"]["tools"]]
