"""Page santé, lot 1 : /healthz enrichi (version, démarrage, dépendances gardées 10 s), `metrics` et journaux relevables
derrière X-Sante-Token (rpg-platform `docs/conventions-inter-services.md`, « Point de santé enrichi et collecte »)."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from rpg_codex.api import app as app_module
from rpg_codex.api.app import create_app
from rpg_codex.config import Settings

TOKEN = "jeton-sante-de-test"
SENTINEL = "SENTINEL-sante-ne-doit-jamais-apparaitre"


class Engine:
    """Moteur factice : compte les contrôles, échoue sur demande (avec un message qui ne doit jamais sortir)."""

    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    def connect(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError(f"connexion refusée password={SENTINEL}")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement):
        assert str(statement) == "SELECT 1"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("RPG_SANTE_TOKEN", TOKEN)
    monkeypatch.setenv("RPG_VERSION", "3f2c9a1")
    settings = Settings(data_dir=tmp_path, development=True, database_url=f"sqlite:///{tmp_path / 'codex.db'}")
    with TestClient(create_app(settings)) as client:
        yield client


# Le curseur de départ se lit avec `limit=5000` (taille de l'anneau) : l'anneau garde aussi les lignes des tests
# précédents, et la limite par défaut s'arrêterait aux 1 000 plus anciennes.
def journal(client, **params):
    response = client.get("/healthz/journaux", params=params, headers={"X-Sante-Token": TOKEN})
    assert response.status_code == 200 and response.headers["content-type"] == "application/json"
    body = json.loads(response.text)
    assert all(type(line["seq"]) is int for line in body["lines"])
    return body


def test_healthz_body_shape_with_version_and_database(client):
    body = client.get("/healthz").json()
    assert set(body) == {"status", "service", "version", "started_at", "dependencies"}
    assert body["status"] == "ok" and body["service"] == "rpg-codex" and body["version"] == "3f2c9a1"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", body["started_at"])
    database = body["dependencies"]["database"]
    assert database["status"] == "ok" and type(database["latency_ms"]) is int and database["latency_ms"] >= 0
    assert set(body["dependencies"]) == {"database"}


@pytest.mark.parametrize("value", [None, ""])
def test_version_is_null_without_env_and_no_database_without_url(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("RPG_VERSION", raising=False)
    else:
        monkeypatch.setenv("RPG_VERSION", value)
    monkeypatch.delenv("CODEX_DATABASE_URL", raising=False)
    with TestClient(create_app()) as client:
        body = client.get("/healthz").json()
    assert body["version"] is None and body["dependencies"] == {} and body["status"] == "ok"


def test_database_down_degrades_without_any_error_text(client):
    client.app.state.engine = Engine(fail=True)
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["dependencies"]["database"]["status"] == "down"
    assert set(body["dependencies"]["database"]) == {"status", "latency_ms"}
    assert type(body["dependencies"]["database"]["latency_ms"]) is int
    assert SENTINEL not in response.text and "connexion" not in response.text and "RuntimeError" not in response.text


def test_dependency_result_is_kept_ten_seconds(client, monkeypatch):
    engine = client.app.state.engine = Engine()
    now = [1000.0]
    monkeypatch.setattr(app_module, "monotonic", lambda: now[0])
    client.get("/healthz")
    client.get("/healthz")
    assert engine.calls == 1
    now[0] += 9.9
    client.get("/healthz")
    assert engine.calls == 1
    now[0] += 0.2
    client.get("/healthz")
    assert engine.calls == 2


@pytest.mark.parametrize("header", [None, "mauvais-jeton", ""])
def test_no_metrics_without_the_right_token(client, header):
    headers = {} if header is None else {"X-Sante-Token": header}
    assert "metrics" not in client.get("/healthz", headers=headers).json()


def test_no_metrics_nor_journal_when_the_server_token_is_empty(monkeypatch):
    monkeypatch.setenv("RPG_SANTE_TOKEN", "")
    with TestClient(create_app()) as client:
        assert "metrics" not in client.get("/healthz", headers={"X-Sante-Token": ""}).json()
        assert client.get("/healthz/journaux", headers={"X-Sante-Token": ""}).status_code == 404


def test_metrics_with_the_right_token_hold_no_key_amount_or_text(client):
    body = client.get("/healthz", headers={"X-Sante-Token": TOKEN}).json()
    # rpg-codex n'a aucune mesure propre au contrat : `{}`.
    assert body["metrics"] == {}
    text = json.dumps(body["metrics"]).lower()
    assert not [word for word in ("cost", "eur", "price", "key", "token", "name", TOKEN) if word in text]


@pytest.mark.parametrize("header", [None, "mauvais-jeton"])
def test_journal_is_a_plain_404_without_the_token(client, header):
    headers = {} if header is None else {"X-Sante-Token": header}
    response = client.get("/healthz/journaux", headers=headers)
    unknown = client.get("/healthz/inconnu", headers=headers)
    assert response.status_code == unknown.status_code == 404
    assert response.json()["error"] == unknown.json()["error"]
    assert "/healthz/journaux" not in client.get("/api/openapi.json").text


def test_journal_returns_the_request_line_with_its_request_id_and_after_works(client):
    start = journal(client, limit=5000)
    assert re.fullmatch(r"[0-9a-f-]{36}", start["instance"])
    response = client.get("/api/v1/universes", headers={"Authorization": f"Bearer {SENTINEL}"},
                          params={"token": SENTINEL})
    page = journal(client, after=start["next"])
    assert page["instance"] == start["instance"] and page["lost"] == 0
    [line] = [line for line in page["lines"] if line.get("event") == "http_request"]
    assert line["request_id"] == response.headers["X-Request-ID"] and line["route"] == "/api/v1/universes"
    assert line["seq"] > start["next"] and page["next"] == page["lines"][-1]["seq"]
    assert [line["seq"] for line in page["lines"]] == sorted(line["seq"] for line in page["lines"])
    assert SENTINEL not in json.dumps(page)
    # Rien de neuf côté service : les accès à /healthz ne comptent pas (seule reste la ligne httpx du client de test,
    # qui tourne dans le même processus).
    again = journal(client, after=page["next"])
    assert again["lost"] == 0 and not [line for line in again["lines"] if line["event"] != "library_event"]
    assert journal(client, after=10**9)["next"] == 10**9


def test_journal_excludes_healthz_lines(client):
    start = journal(client, limit=5000)
    client.get("/healthz")
    client.get("/healthz", headers={"X-Sante-Token": TOKEN})
    page = journal(client, after=start["next"])
    assert not [line for line in page["lines"] if str(line.get("route", "")).startswith("/healthz")]


def test_journal_limit_and_lost_lines(client, monkeypatch):
    from rpg_codex.core import observability
    ring = observability.JournalRing(size=3)
    monkeypatch.setattr(observability, "RING", ring)
    for index in range(5):
        ring.append(json.dumps({"event": "x", "index": index}))
    page = journal(client, after=0, limit=2)
    assert page["lost"] == 2 and [line["seq"] for line in page["lines"]] == [3, 4] and page["next"] == 4
    assert [line["index"] for line in page["lines"]] == [2, 3]
    assert journal(client, after=4)["lost"] == 0


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 5001}, {"limit": "abc"}, {"after": "x"}])
def test_journal_invalid_parameters_are_the_service_422(client, params):
    response = client.get("/healthz/journaux", params=params, headers={"X-Sante-Token": TOKEN})
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_invalid_parameters_without_token_stay_404(client):
    assert client.get("/healthz/journaux", params={"limit": "abc"}).status_code == 404
