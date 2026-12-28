"""Portrait animé pré-généré (CDC Identité visuelle et sonore des PNJ v1.2, ID-14, lot 6).

Chaque réplique fétiche enregistrée avec la voix du PNJ, quand il a un portrait confirmé, est confiée à rpg-media qui
en fait, la nuit, la vidéo du portrait qui parle. Le codex garde le job, relaie la vidéo comme l'audio de la réplique, et
dit à la table quelles répliques ont une animation pour le portrait actuel (`animated`). Sans rpg-media, sans PC de
calcul, ou si l'animation échoue, la réplique reste lisible avec le portrait fixe.
"""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

import pytest

from rpg_codex.domain.identities import IdentityConfirm, LinesSubmit
from rpg_codex.domain.repository import DomainError
from tests.test_access import actors, engine, player, setup  # noqa: F401 - fixtures partagées
from tests.test_npc_identity import U, asset, portraits, voices
from tests.test_preparation import preparer, world


class AnimationMedia:
    """Le client rpg-media du codex (PreparedMedia) pour les animations : soumission et état des jobs."""

    def __init__(self):
        self.submitted, self.jobs, self.down = [], {}, False

    def submit_animation(self, universe_id, portrait_ref, audio_ref, provider="default"):
        if self.down:
            raise DomainError("service_unavailable")
        self.submitted.append((universe_id, portrait_ref, audio_ref, provider))
        job = "media:job/" + str(uuid5(NAMESPACE_URL, portrait_ref + audio_ref))
        self.jobs.setdefault(job, {"status": "queued", "asset_ids": [], "error_code": None})
        return job

    def music_job(self, job_ref):
        return self.jobs[job_ref]

    def finish(self, job_ref, ok=True):
        made = str(uuid5(NAMESPACE_URL, "video" + job_ref))
        self.jobs[job_ref] = ({"status": "done", "asset_ids": [made], "error_code": None} if ok
                              else {"status": "failed", "asset_ids": [], "error_code": "provider_unavailable"})
        return "media:asset/" + made


def confirmed(access, owner, agent, proposal, facet, candidate):
    revision = access.propose_identity(agent, U, "npc/mara", proposal)["revision"]
    view = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet=facet,
                                                                         candidate_id=candidate))
    return view[facet]["confirmed"]["asset_ref"]


def record(access, agent, voice, **audio):
    return access.set_identity_lines(agent, U, "npc/mara", LinesSubmit.model_validate({"lines": [
        {"key": "greeting", "text": {"fr": "Salut."}, "asset_ref": audio.get("greeting") or asset(), "voice_asset_ref": voice},
        {"key": "farewell", "text": {"fr": "Adieu."}, "asset_ref": audio.get("farewell") or asset(), "voice_asset_ref": voice},
        {"key": "pipe-smoke", "text": {"fr": "Ce tabac…"}}]}))


def lines(access, owner):
    return {line["key"]: line for line in access.get_identity(owner, U, "npc/mara")["lines"]}


@pytest.fixture
def mara(setup, actors):
    access, _, owner = setup
    world(access, owner)
    media = access.music_media = AnimationMedia()
    agent = preparer(actors)
    voice = confirmed(access, owner, agent, voices(), "voice", "1")
    return access, owner, agent, media, voice


def test_recorded_lines_of_a_portrayed_npc_are_animated_at_night(mara):
    access, owner, agent, media, voice = mara
    portrait = confirmed(access, owner, agent, portraits(2), "portrait", "1")
    record(access, agent, voice)
    found = lines(access, owner)
    # Les deux répliques enregistrées, pas celle qui n'a que son texte.
    assert sorted(call[2] for call in media.submitted) == sorted(found[key]["asset_ref"] for key in ("greeting", "farewell"))
    assert {call[1] for call in media.submitted} == {portrait} and {call[0] for call in media.submitted} == {U}
    assert found["greeting"]["animated"] and found["farewell"]["animated"] and not found["pipe-smoke"]["animated"]
    # Vidéo pas encore faite : rien à relayer ; une fois faite, relayée et gardée.
    with pytest.raises(DomainError) as error:
        access.identity_media(owner, U, "npc/mara", "animation", "greeting")
    assert error.value.code == "not_found"
    video = media.finish(found["greeting"]["animation"]["job_ref"])
    assert access.identity_media(owner, U, "npc/mara", "animation", "greeting") == video
    media.jobs.clear()  # gardée dans le codex : rpg-media n'est plus interrogé
    assert access.identity_media(owner, U, "npc/mara", "animation", "greeting") == video
    assert lines(access, owner)["greeting"]["animation"]["asset_ref"] == video
    # Les mêmes répliques réécrites : rien n'est redemandé.
    count = len(media.submitted)
    record(access, agent, voice, greeting=found["greeting"]["asset_ref"], farewell=found["farewell"]["asset_ref"])
    assert len(media.submitted) == count and lines(access, owner)["greeting"]["animation"]["asset_ref"] == video


def test_a_new_portrait_or_a_new_recording_asks_for_a_new_animation(mara):
    access, owner, agent, media, voice = mara
    record(access, agent, voice)  # pas encore de portrait confirmé : rien à animer
    assert media.submitted == [] and not lines(access, owner)["greeting"]["animated"]
    first = confirmed(access, owner, agent, portraits(1), "portrait", "1")
    assert {call[1] for call in media.submitted} == {first} and len(media.submitted) == 2
    second = confirmed(access, owner, agent, portraits(1), "portrait", "2")
    assert [call[1] for call in media.submitted[2:]] == [second, second]
    assert all(line["animation"]["of"] == second for line in lines(access, owner).values() if line["key"] != "pipe-smoke")
    record(access, agent, voice, farewell=lines(access, owner)["farewell"]["asset_ref"])  # greeting réenregistrée
    assert len(media.submitted) == 5 and media.submitted[-1][2] == lines(access, owner)["greeting"]["asset_ref"]


def test_without_media_or_after_a_failure_the_portrait_stays_still(mara):
    access, owner, agent, media, voice = mara
    media.down = True
    confirmed(access, owner, agent, portraits(1), "portrait", "1")
    recorded = record(access, agent, voice)  # les répliques sont enregistrées quand même
    assert [line["status"] for line in recorded["lines"]] == ["ready", "ready", "text_only"]
    assert not any(line["animated"] for line in lines(access, owner).values())
    media.down = False
    record(access, agent, voice)
    job = lines(access, owner)["farewell"]["animation"]["job_ref"]
    media.finish(job, ok=False)  # visage introuvable, serveur d'avant ce lot…
    with pytest.raises(DomainError):
        access.identity_media(owner, U, "npc/mara", "animation", "farewell")
    assert not lines(access, owner)["farewell"]["animated"] and lines(access, owner)["greeting"]["animated"]
    count = len(media.submitted)
    record(access, agent, voice, greeting=lines(access, owner)["greeting"]["asset_ref"],
           farewell=lines(access, owner)["farewell"]["asset_ref"])
    assert len(media.submitted) == count  # même portrait, même audio : l'échec n'est pas redemandé
    record(access, agent, voice, greeting=lines(access, owner)["greeting"]["asset_ref"])  # farewell réenregistrée
    assert len(media.submitted) == count + 1 and media.submitted[-1][2] == lines(access, owner)["farewell"]["asset_ref"]
    access.music_media = None
    with pytest.raises(DomainError):
        access.identity_media(owner, U, "npc/mara", "animation", "greeting")


def test_a_player_never_gets_an_animation(mara, actors):
    access, owner, agent, media, voice = mara
    confirmed(access, owner, agent, portraits(1), "portrait", "1")
    record(access, agent, voice)
    media.finish(lines(access, owner)["greeting"]["animation"]["job_ref"])
    access.reveal(owner, U, "npc/mara", "campaign/a", scope="presence")
    with pytest.raises(DomainError) as error:
        access.identity_media(player(actors), U, "npc/mara", "animation", "greeting", campaign_ref="campaign/a")
    assert error.value.code == "not_found"


def test_animations_follow_the_markdown_archive(mara, tmp_path):
    """ID-8 : l'état des animations fait l'aller-retour de l'archive ; une animation forgée est refusée."""
    import io
    import zipfile
    from rpg_codex.config import Settings
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.database import make_engine, migrate
    from rpg_codex.domain.repository import Repository
    from tests.rules_fixture import RulesFixture
    from tests.test_access import Membership
    access, owner, agent, media, voice = mara
    confirmed(access, owner, agent, portraits(1), "portrait", "1")
    record(access, agent, voice)
    media.finish(lines(access, owner)["greeting"]["animation"]["job_ref"])
    access.identity_media(owner, U, "npc/mara", "animation", "greeting")
    before = lines(access, owner)
    exported = access.export_archive(owner, U)
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.import_archive(owner, U, exported, dry_run=False)
    assert lines(restored, owner) == before
    forged = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(exported)) as source, zipfile.ZipFile(forged, "w") as copy:
        for name in source.namelist():
            data = source.read(name)
            if name.endswith("identities/npc/mara.md"):
                data = data.replace(b"media:job/", b"media:jobs/")
            copy.writestr(name, data)
    with pytest.raises(DomainError):
        restored.import_archive(owner, U, forged.getvalue(), dry_run=True)
    target.dispose()


def test_prepared_media_submits_the_animation_job():
    import httpx
    from rpg_codex.core.media import PreparedMedia
    seen = []

    def media(request):
        seen.append((request.url.path, request.read()))
        if b"0000" in request.content:
            return httpx.Response(422, json={"error": {"code": "reference_not_found"}})
        return httpx.Response(202, json={"id": "job/" + "1" * 8 + "-1111-1111-1111-" + "1" * 12, "status": "queued"})

    client = PreparedMedia("https://media.test", lambda: "token", transport=httpx.MockTransport(media))
    portrait, audio = asset(), asset()
    assert client.submit_animation(U, portrait, audio) == "media:job/" + "1" * 8 + "-1111-1111-1111-" + "1" * 12
    import json
    assert seen[0][0] == "/api/v1/animations" and json.loads(seen[0][1]) == {
        "animation": {"portrait_asset_id": portrait.removeprefix("media:asset/"),
                      "voice_asset_id": audio.removeprefix("media:asset/")},
        "provider": "default", "universe_ref": "codex:" + U}
    with pytest.raises(DomainError) as error:
        client.submit_animation(U, "media:asset/00000000-0000-0000-0000-000000000000", audio)
    assert error.value.code == "validation_error"
    down = PreparedMedia("https://media.test", lambda: "token",
                         transport=httpx.MockTransport(lambda request: httpx.Response(503)))
    with pytest.raises(DomainError) as error:
        down.submit_animation(U, portrait, audio)
    assert error.value.code == "service_unavailable"
