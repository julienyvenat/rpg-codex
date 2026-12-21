"""Jeton détouré d'un portrait confirmé (CDC Identité visuelle et sonore des PNJ v1.2, ID-12).

À la confirmation d'un portrait, le codex demande à rpg-media sa version sans fond (rembg sur le PC de calcul local) et
la range à côté du choix confirmé ; le créateur peut la régénérer ou la remplacer par son propre fichier. Elle est
relayée comme le portrait : un joueur ne l'obtient que pour un PNJ révélé.
"""
from __future__ import annotations

import pytest

from rpg_codex.domain.repository import DomainError
from tests.test_access import actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_npc_identity import portraits, studio  # noqa: F401 - fixture partagée
from tests.test_rest import http  # noqa: F401
from tests.test_preparation import world
from tests.test_preparation_studio import FakeMedia

U = "universe/coast"
BASE = "/api/v1/universes/coast/identities/npc/mara"


class CutoutMedia(FakeMedia):
    """FakeMedia et la route du jeton de rpg-media : PC éteint (`down`) ou jeton rendu."""

    def __init__(self):
        super().__init__()
        self.tokens, self.down = [], False

    def cutout_token(self, ref, universe_id):
        self.tokens.append((ref, universe_id))
        if self.down:
            raise DomainError("token_unavailable")
        made = "media:asset/" + "0" * 8 + ref[-28:]
        self.files[made] = (b"\x89PNGtoken", "image/png")
        return {"asset_ref": made, "model": "isnet-general-use"}


@pytest.fixture
def cutout(studio):
    client, token, access, owner, _ = studio
    media = client.app.state.prepared_media = CutoutMedia()
    world(access, owner)
    agent = {"Authorization": "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})}
    proposal = portraits(2).model_dump(mode="json", exclude_none=True)
    proposed = client.post(BASE + "/proposals", json=proposal, headers=agent)
    assert proposed.status_code == 200, proposed.text
    return client, token, access, owner, media, proposal, proposed.json()["revision"]


def confirm(client, revision, candidate="1"):
    return client.post(BASE + "/confirm", json={"expected_revision": revision, "facet": "portrait", "candidate_id": candidate})


def test_confirmed_portrait_gets_a_cutout_token_relayed_like_the_portrait(cutout):
    client, token, access, owner, media, proposal, revision = cutout
    confirmed = confirm(client, revision)
    assert confirmed.status_code == 200, confirmed.text
    portrait = proposal["candidates"][0]["asset_ref"]
    assert media.tokens == [(portrait, U)]
    made = confirmed.json()["portrait"]["token"]
    assert made["of"] == portrait and made["source"] == "cutout" and made["model"] == "isnet-general-use"
    assert confirmed.json()["effective"]["portrait"]["token"] == made
    assert client.get(BASE + "/media/portrait/token").content == b"\x89PNGtoken"
    player = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    assert client.get(BASE + "/media/portrait/token?campaign_ref=campaign/a", headers=player).status_code == 404
    access.reveal(owner, U, "npc/mara", "campaign/a", scope="presence")
    assert client.get(BASE + "/media/portrait/token?campaign_ref=campaign/a", headers=player).content == b"\x89PNGtoken"


def test_pc_off_keeps_the_confirmation_then_the_creator_regenerates(cutout):
    client, token, access, owner, media, proposal, revision = cutout
    media.down = True
    confirmed = confirm(client, revision)
    assert confirmed.status_code == 200 and confirmed.json()["portrait"]["status"] == "confirmed"
    assert confirmed.json()["portrait"]["token"] is None
    assert client.get(BASE + "/media/portrait/token").status_code == 404
    failed = client.post(BASE + "/token")
    assert failed.status_code == 503 and "token_unavailable" in failed.text
    media.down = False
    regenerated = client.post(BASE + "/token")
    assert regenerated.status_code == 200 and regenerated.json()["portrait"]["token"]["source"] == "cutout"


def test_the_creator_replaces_the_token_and_a_new_portrait_drops_it(cutout):
    client, token, access, owner, media, proposal, revision = cutout
    revision = confirm(client, revision).json()["revision"]
    replaced = client.post(BASE + "/token/upload", content=b"\x89PNGmine", headers={"Content-Type": "image/png"})
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["portrait"]["token"]["source"] == "upload" and media.uploads[-1][1:3] == ("scene", "image/png")
    assert client.get(BASE + "/media/portrait/token").content == b"\x89PNGmine"
    assert client.post(BASE + "/token/upload", content=b"GIF89a", headers={"Content-Type": "image/gif"}).status_code == 422
    # Un nouveau portrait confirmé : l'ancien jeton ne lui correspond plus, un nouveau est fait.
    agent = {"Authorization": "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})}
    again = client.post(BASE + "/proposals", json=portraits(1).model_dump(mode="json", exclude_none=True), headers=agent).json()
    newer = confirm(client, again["revision"], again["portrait"]["candidates"][0]["id"]).json()
    assert newer["portrait"]["token"]["of"] == newer["portrait"]["confirmed"]["asset_ref"] != proposal["candidates"][0]["asset_ref"]


def test_only_a_human_writer_touches_the_token(cutout):
    client, token, access, owner, media, proposal, revision = cutout
    agent = {"Authorization": "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})}
    assert client.post(BASE + "/token").status_code == 404  # rien de confirmé
    confirm(client, revision)
    player = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    calls = len(media.tokens)
    for headers, query in ((agent, ""), (player, "?campaign_ref=campaign/a")):
        assert client.post(BASE + "/token" + query, headers=headers).status_code == 403
        assert client.post(BASE + "/token/upload" + query, content=b"\x89PNG",
                           headers=headers | {"Content-Type": "image/png"}).status_code == 403
    # La passerelle Claude (jeton limité à l'univers) ne touche pas non plus au jeton.
    gateway = {"Authorization": "Bearer " + token(universe=U)}
    assert client.post(BASE + "/token", headers=gateway).status_code == 403
    assert len(media.tokens) == calls and len(media.uploads) == 0


def test_prepared_media_asks_rpg_media_for_the_token_of_a_portrait_of_this_universe():
    import httpx
    from rpg_codex.core.media import PreparedMedia
    ident = "5f2b2c1e-6a0b-4c55-9a41-0d3c8f1e2a77"
    made = "media:asset/7d4c1f0a-2b3e-4f56-8a9b-1c2d3e4f5a6b"
    seen, state = [], {"universe": "codex:" + U, "status": 201}

    def handler(request):
        seen.append((request.method, request.url.path, request.headers["authorization"]))
        if request.method == "GET":
            return httpx.Response(200, json={"universe_ref": state["universe"]})
        if state["status"] == 503:
            return httpx.Response(503, json={"error": {"details": [{"code": "cutout_unavailable"}]}})
        return httpx.Response(state["status"], json={"asset_ref": made, "model": "isnet-general-use"})

    media = PreparedMedia("https://media.test", lambda: "TOKEN", transport=httpx.MockTransport(handler))
    assert media.cutout_token("media:asset/" + ident, U) == {"asset_ref": made, "model": "isnet-general-use"}
    assert seen[-1] == ("POST", f"/api/v1/preparation-assets/{ident}/token", "Bearer TOKEN")
    state["status"] = 503
    with pytest.raises(DomainError, match="token_unavailable"):
        media.cutout_token("media:asset/" + ident, U)
    # Une référence vers le portrait d'un autre univers ne part jamais en détourage.
    state.update(universe="codex:universe/other", status=201)
    calls = len(seen)
    with pytest.raises(DomainError, match="not_found"):
        media.cutout_token("media:asset/" + ident, U)
    assert [method for method, *_ in seen[calls:]] == ["GET"]


def test_the_token_follows_the_markdown_archive_and_a_forged_one_is_refused(setup, actors, tmp_path):
    from rpg_codex.config import Settings
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.database import make_engine, migrate
    from rpg_codex.domain.identities import IdentityConfirm, PortraitToken
    from rpg_codex.domain.repository import Repository
    from tests.rules_fixture import RulesFixture
    from tests.test_access import Membership, failure
    from tests.test_preparation import preparer
    access, _, owner = setup
    world(access, owner)
    revision = access.propose_identity(preparer(actors), U, "npc/mara", portraits(1))["revision"]
    view = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="portrait",
                                                                          candidate_id="1"))
    portrait = view["portrait"]["confirmed"]["asset_ref"]
    made = "media:asset/" + "1" * 8 + portrait[-28:]
    with failure("conflict"):  # jeton d'un autre portrait
        access.set_portrait_token(owner, U, "npc/mara", PortraitToken(asset_ref=made, of=made, source="cutout"))
    access.set_portrait_token(owner, U, "npc/mara", PortraitToken(asset_ref=made, of=portrait, source="cutout"))
    exported = access.export_archive(owner, U)
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.import_archive(owner, U, exported, dry_run=False)
    assert restored.get_identity(owner, U, "npc/mara")["portrait"]["token"] == {"asset_ref": made, "of": portrait,
                                                                                 "source": "cutout"}
    target.dispose()
    # Une archive dont le jeton ne correspond pas au portrait confirmé est refusée.
    from rpg_codex.domain.archive import ArchiveService, read_zip
    record = [r for r in read_zip(exported)[0] if r["path"] == "identities/npc/mara.md"][0]
    ArchiveService._validate_identity(record["resource"])
    record["resource"]["portrait"]["token"]["of"] = made
    with failure("validation_error"):
        ArchiveService._validate_identity(record["resource"])
