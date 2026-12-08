"""Cause des réponses 5xx dans les journaux (YVE-282) : en préprod, un import de portrait a répondu 503 sans aucune trace
de ce qui l'avait refusé. Chaque 5xx laisse un événement `service_error` (WARNING) : le code, l'endroit du code qui l'a
levé et le type de l'exception d'origine. Jamais un message d'exception ni une valeur reçue (secrets, URL signées)."""
import json
import logging

import httpx
import pytest

from rpg_codex.core.media import PreparedMedia
from rpg_codex.core.observability import JsonFormatter
from tests.test_access import actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_preparation_studio import png, prepared, slug_of, studio  # noqa: F401
from tests.test_rest import http  # noqa: F401

SECRET = "media-token-ne-doit-jamais-apparaitre"


def service_errors(caplog):
    return [record for record in caplog.records if getattr(record, "event", None) == "service_error"]


def test_a_503_without_media_origin_says_where_it_was_refused(studio, actors, caplog):
    client, _, access, owner, _ = studio
    _, elements = prepared(access, actors, owner)
    client.app.state.prepared_media = None  # CODEX_MEDIA_ORIGIN absent, comme en préprod le 05/12
    caplog.set_level(logging.INFO, logger="rpg.codex")
    response = client.get(f"/api/v1/universes/coast/prepared/{slug_of(elements['narration'])}/media/0")
    assert response.status_code == 503
    [record] = service_errors(caplog)
    assert record.levelno == logging.WARNING
    assert record.code == "service_unavailable" and record.status == 503
    assert record.origin == "rpg_codex.api.routes:prepared_media" and record.cause is None
    assert record.request_id == response.json()["request_id"]
    line = json.loads(JsonFormatter().format(record))
    assert line["event"] == "service_error" and line["level"] == "WARNING"
    assert {line[key] for key in ("code", "origin", "status")} == {"service_unavailable", "rpg_codex.api.routes:prepared_media", 503}


def test_an_unreachable_media_is_logged_with_the_original_exception_type_and_no_secret(studio, actors, caplog):
    client, _, access, owner, _ = studio
    _, elements = prepared(access, actors, owner)

    def refuse(request):
        raise httpx.ConnectError(f"connexion refusée vers {request.url} avec {SECRET}")
    client.app.state.prepared_media = PreparedMedia("https://media.example.test", lambda: SECRET,
                                                    transport=httpx.MockTransport(refuse))
    caplog.set_level(logging.INFO, logger="rpg.codex")
    image = elements["image"]
    response = client.post(f"/api/v1/universes/coast/prepared/{slug_of(image)}/media?expected_revision={image['revision']}",
                           content=png(), headers={"Content-Type": "image/png"})
    assert response.status_code == 503
    [record] = service_errors(caplog)
    assert record.origin == "rpg_codex.core.media:upload" and record.cause == "ConnectError"
    line = JsonFormatter().format(record)
    assert json.loads(line)["cause"] == "ConnectError"
    assert SECRET not in line and "media.example.test" not in line


def test_a_refused_service_token_keeps_its_own_origin_and_cause(studio, actors, caplog):
    """Jeton du codex refusé par le hub (droit media:prepare manquant) : `_headers` lève, `upload` ré-emballe."""
    client, _, access, owner, _ = studio
    _, elements = prepared(access, actors, owner)

    def refused():
        raise PermissionError(SECRET)
    client.app.state.prepared_media = PreparedMedia("https://media.example.test", refused,
                                                    transport=httpx.MockTransport(lambda request: httpx.Response(201)))
    caplog.set_level(logging.INFO, logger="rpg.codex")
    image = elements["image"]
    response = client.post(f"/api/v1/universes/coast/prepared/{slug_of(image)}/media?expected_revision={image['revision']}",
                           content=png(), headers={"Content-Type": "image/png"})
    assert response.status_code == 503
    [record] = service_errors(caplog)
    assert (record.origin, record.cause) == ("rpg_codex.core.media:_headers", "PermissionError")
    assert SECRET not in JsonFormatter().format(record)


def test_an_unexpected_500_is_logged_too(studio, actors, caplog):
    client, _, access, owner, media = studio
    _, elements = prepared(access, actors, owner)

    def broken(ref, universe_id):
        raise RuntimeError(SECRET)
    media.file = broken
    caplog.set_level(logging.INFO, logger="rpg.codex")
    client_raising = type(client)(client.app, raise_server_exceptions=False, headers=client.headers)
    response = client_raising.get(f"/api/v1/universes/coast/prepared/{slug_of(elements['narration'])}/media/0")
    assert response.status_code == 500
    [record] = service_errors(caplog)
    assert (record.code, record.origin, record.cause) == ("internal_error", "rpg_codex.api.routes:prepared_media_file", "RuntimeError")
    assert SECRET not in JsonFormatter().format(record)


@pytest.mark.parametrize("status", [404, 409, 422])
def test_client_errors_stay_quiet(studio, actors, caplog, status):
    client, _, access, owner, media = studio
    _, elements = prepared(access, actors, owner)
    caplog.set_level(logging.INFO, logger="rpg.codex")
    url = {404: f"/api/v1/universes/coast/prepared/{slug_of(elements['narration'])}/media/1",
           409: f"/api/v1/universes/coast/prepared/{slug_of(elements['image'])}/media?expected_revision=999",
           422: f"/api/v1/universes/coast/prepared/{slug_of(elements['image'])}/media?expected_revision=0"}[status]
    response = client.get(url) if status == 404 else client.post(url, content=png() if status == 409 else b"",
                                                                  headers={"Content-Type": "image/png"})
    assert response.status_code < 500
    assert service_errors(caplog) == []
