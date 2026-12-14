import json

import httpx
import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from rpg_codex.cli import main
from rpg_codex.config import Settings
from rpg_codex.core.embeddings import DeterministicEmbeddings, DisabledEmbeddings, HttpEmbeddings, from_settings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.models import DocumentSegment, IndexJob
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, ReorderRequest, UniverseCreate
from rpg_codex.domain.database import index_job_id
from rpg_codex.domain.search import IndexWorker
from tests.legacy_seed import same_instants, scratch, transplant
from tests.test_access import Membership, actors, engine, failure, player, setup, visible
from tests.test_scenarios import hierarchy, story_entity


@pytest.fixture
def indexed(setup):
    access, membership, owner = setup
    provider = DeterministicEmbeddings(development=True, dimensions=16)
    access.embeddings = provider
    return access, IndexWorker(access.repository, provider), owner


def test_fts_and_vectors_universe_language_pagination_attribution(indexed, actors):
    access, worker, owner = indexed
    for slug, body in (("one", "Blue river lighthouse"), ("two", "Blue river bridge"), ("other", "Green hillside")):
        access.create_entity(owner, visible(slug, body={"en": body, "fr": "Fleuve bleu"},
            field_visibility={"name": "players", "body": "players", "tags": "players"}, sources=[{
                "ref": "book/example", "license": "CC-BY-4.0", "attribution": "Exact legal text", "field_path": "body"}]))
        access.reveal(owner, "universe/coast", "location/"+slug, "campaign/a", scope="all_fields")
    access.create_entity(owner, visible("foreign", universe="island", body={"en": "Blue river lighthouse"}))
    worker.run()
    p = player(actors)
    page = access.search(p, "universe/coast", "blue river", campaign_ref="campaign/a", limit=1)
    assert page["total"] == 2 and len(page["items"]) == 1 and not page["index_pending"]
    assert page["items"][0]["sources"][0]["attribution"] == "Exact legal text"
    assert "foreign" not in str(page)
    assert access.search(p, "universe/coast", "fleuve", campaign_ref="campaign/a", lang="fr")["total"] == 3
    assert access.search(p, "universe/coast", "blue river", campaign_ref="campaign/a", offset=10)["items"] == []
    assert access.search(p, "universe/coast", "blue river", campaign_ref="campaign/a", types=["npc"])["total"] == 0
    assert access.search(p, "universe/coast", "blue river", campaign_ref="campaign/a", tags=["missing"])["total"] == 0
    semantic = access.search(p, "universe/coast", "blue river", campaign_ref="campaign/a", mode="semantic")
    assert semantic["total"] == 3 and all(isinstance(item["score"], float) for item in semantic["items"])
    assert access.search(player(actors, "b"), "universe/coast", "blue", campaign_ref="campaign/b")["total"] == 0
    if access.repository.engine.dialect.name == "postgresql":
        with access.repository.engine.connect() as connection:
            assert connection.execute(text("SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid='codex_document_segment'::regclass AND attname='embedding'")).scalar() == "vector"


def test_hidden_fields_and_private_corpus_never_change_scores_totals_or_snippets(indexed, actors):
    access, worker, owner = indexed
    p = player(actors)
    access.create_entity(owner, visible("one", body={"en": "NEVER_DISCLOSE secret archive"}))
    access.create_entity(owner, visible("two"))
    for slug in ("one", "two"):
        access.reveal(owner, "universe/coast", "location/"+slug, "campaign/a", scope="all_fields")
    worker.run()
    baseline_text = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")
    baseline_vectors = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a", mode="semantic")
    for index in range(3):
        access.create_entity(owner, EntityCreate(id=f"lore/secret-{index}", universe_id="universe/coast", type="lore",
            name={"en": "Public " * 100}, body={"en": "NEVER_DISCLOSE " * 300}))
    access.update_entity(owner, "universe/coast", "location/one", EntityPatch(expected_revision=1, body={"en": "Public "*500+"NEVER_DISCLOSE"}))
    # Invariants hold immediately, before the new private text is indexed.
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a") == baseline_text
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a", mode="semantic") == baseline_vectors
    worker.run()
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a") == baseline_text
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a", mode="semantic") == baseline_vectors
    assert access.search(p, "universe/coast", "NEVER_DISCLOSE", campaign_ref="campaign/a")["total"] == 0
    assert "NEVER_DISCLOSE" not in str(access.search(p, "universe/coast", "Public", campaign_ref="campaign/a"))


def test_current_revision_jobs_old_ignored_visibility_delete_and_pending(indexed, actors):
    access, worker, owner = indexed
    p = player(actors)
    access.create_entity(owner, visible("one", tags=[]))
    access.reveal(owner, "universe/coast", "location/one", "campaign/a", scope="all_fields")
    pending = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")
    assert pending["items"] == [] and pending["index_pending"]
    access.update_entity(owner, "universe/coast", "location/one", EntityPatch(expected_revision=1, name={"en": "Current name"}))
    result = worker.run()
    assert result["stale"] == 1 and result["done"] == 1
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")["total"] == 0
    assert access.search(p, "universe/coast", "Current", campaign_ref="campaign/a")["total"] == 1
    access.update_entity(owner, "universe/coast", "location/one", EntityPatch(expected_revision=2, visibility="gm"))
    # Pending private jobs do not reveal their presence, before or after indexing.
    hidden = access.search(p, "universe/coast", "Current", campaign_ref="campaign/a")
    assert hidden["total"] == 0 and hidden["index_pending"] is False
    worker.run()
    assert access.search(p, "universe/coast", "Current", campaign_ref="campaign/a")["total"] == 0
    access.update_entity(owner, "universe/coast", "location/one", EntityPatch(expected_revision=3, visibility="players"))
    worker.run()
    assert access.search(p, "universe/coast", "Current", campaign_ref="campaign/a")["total"] == 1
    with failure("conflict"):
        access.update_entity(owner, "universe/coast", "location/one", EntityPatch(expected_revision=1, name={"en": "Failed mutation"}))
    assert access.search(p, "universe/coast", "Current", campaign_ref="campaign/a")["total"] == 1
    access.delete_entity(owner, "universe/coast", "location/one", 4)
    assert access.search(p, "universe/coast", "Current", campaign_ref="campaign/a")["total"] == 0
    worker.run()
    with Session(access.repository.engine) as session:
        assert session.exec(select(DocumentSegment)).all() == []
        assert all(job.state in ("done", "stale") for job in session.exec(select(IndexJob)))


def test_model_dimension_switch_keeps_generations_distinct(indexed, actors):
    access, worker, owner = indexed
    access.create_entity(owner, visible())
    worker.run()
    old_model = access.embeddings
    changed = DeterministicEmbeddings(development=True, model="dev-new-v2", dimensions=8)
    access.embeddings = changed
    with failure("service_unavailable"):
        access.search(owner, "universe/coast", "Public", mode="semantic")
    new_worker = IndexWorker(access.repository, changed)
    assert new_worker.reindex("universe/coast") == 1
    new_worker.run()
    assert access.search(owner, "universe/coast", "Public", mode="semantic")["total"] == 1
    with Session(access.repository.engine) as session:
        assert {(row.embedding_model, row.embedding_dimension) for row in session.exec(select(DocumentSegment))} == {
            (old_model.model, 16), (changed.model, 8)}
    access.embeddings = old_model
    assert access.search(owner, "universe/coast", "Public", mode="semantic")["total"] == 1
    assert access.search(owner, "universe/coast", "Public")["total"] == 1  # No duplicate text rank from generations.


def test_external_opt_in_provider_failures_and_no_silent_semantic_fallback(indexed, actors):
    access, _, owner = indexed
    calls = []
    def response(request):
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, json={"model": "remote-v1", "vectors": [[1, 0, 0, 0] for _ in payload["texts"]]})
    provider = HttpEmbeddings("https://embeddings.test", model="remote-v1", dimensions=4, transport=httpx.MockTransport(response))
    access.embeddings = provider
    worker = IndexWorker(access.repository, provider)
    access.create_entity(owner, visible())
    assert worker.run()["error"] == 1 and calls == []
    assert access.search(owner, "universe/coast", "Public", mode="text")["total"] == 1
    with failure("service_unavailable"):
        access.search(owner, "universe/coast", "Public", mode="semantic")
    assert calls == []
    with failure("not_found"):
        access.set_embedding_consent(player(actors), "universe/coast", True)
    access.set_embedding_consent(owner, "universe/coast", True)
    assert access.get_embedding_consent(owner, "universe/coast")["external_allowed"]
    assert worker.run()["done"] == 1 and calls
    assert access.search(owner, "universe/coast", "Public", mode="semantic")["total"] == 1
    previous_calls = len(calls)
    access.set_embedding_consent(owner, "universe/coast", False)
    with failure("service_unavailable"):
        access.search(owner, "universe/coast", "Public", mode="semantic")
    assert len(calls) == previous_calls
    access.embeddings = DisabledEmbeddings()
    with failure("service_unavailable"):
        access.search(owner, "universe/coast", "Public", mode="semantic")
    assert access.search(owner, "universe/coast", "Public", mode="text")["total"] == 1


def test_reorder_and_upgrade_bootstrap_jobs_preserve_existing_data(engine, actors, tmp_path):
    assert migrate(engine, target_version=3) == 3
    owner = actors()
    seeded, scratch_engine = scratch(tmp_path, Membership())
    seeded.create_universe(owner, UniverseCreate(id="universe/coast", owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "Coast"}))
    hierarchy(seeded, owner)
    before = seeded.get_entity(owner, "universe/coast", "scene/dock", bilingual=True)
    transplant(scratch_engine, engine)
    scratch_engine.dispose()
    assert migrate(engine) == 18
    access = AccessService(Repository(engine), Membership())
    assert same_instants(access.get_entity(owner, "universe/coast", "scene/dock", bilingual=True)) == same_instants(before)
    with Session(engine) as session:
        assert len(session.exec(select(IndexJob)).all()) == 3
    provider = DeterministicEmbeddings(development=True)
    access.embeddings = provider
    worker = IndexWorker(access.repository, provider)
    assert worker.run()["done"] == 3
    access.reorder(owner, "universe/coast", ReorderRequest(parent_id="act/arrival", child_type="scene",
        items=[{"id": "scene/dock", "position": 2, "expected_revision": 1}]))
    with Session(engine) as session:
        assert session.get(IndexJob, index_job_id("universe/coast", "scene/dock", 2)).state == "queued"
    assert worker.run()["done"] == 1
    with failure("unauthorized"):
        access.search({"sub": "user/owner"}, "universe/coast", "Coast")
    for args in ({"mode": "unknown"}, {"limit": 0}, {"offset": -1}, {"lang": "de"}, {"types": ["unknown"]}):
        with failure("validation_error"):
            access.search(owner, "universe/coast", "Coast", **args)


def test_embedding_configuration_transport_validation_and_cli(tmp_path, monkeypatch, capsys):
    with pytest.raises(ValueError):
        Settings(embedding_provider="deterministic")
    with pytest.raises(ValueError):
        DeterministicEmbeddings(development=False)
    assert isinstance(from_settings(Settings()), DisabledEmbeddings)
    with pytest.raises(ValueError):
        Settings(embedding_provider="http", embedding_origin="http://external.test")
    for result in ({"model": "other", "vectors": [[1, 0]]}, {"model": "m", "vectors": [[0, 0]]}, {"model": "m", "vectors": [[1]]}):
        provider = HttpEmbeddings("https://embedding.test", model="m", dimensions=2,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=result)))
        with failure("service_unavailable"):
            provider.embed(["Private text"])
    monkeypatch.setenv("CODEX_DEVELOPMENT", "true")
    monkeypatch.setenv("CODEX_DATABASE_URL", f"sqlite:///{tmp_path / 'cli-search.db'}")
    assert main(["migrate"]) == 0
    assert main(["reindex"]) == 0
    assert main(["index-worker"]) == 0
    assert "processed" in capsys.readouterr().out


def test_pending_only_visible_text_and_provider_error_keeps_text(indexed, actors):
    access, worker, owner = indexed
    p = player(actors)
    access.create_entity(owner, visible("presence"))
    access.reveal(owner, "universe/coast", "location/presence", "campaign/a", scope="presence")
    access.create_entity(owner, EntityCreate(id="lore/private", universe_id="universe/coast", type="lore", name={"en": "Private job"}))
    empty = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")
    assert empty["total"] == 0 and empty["index_pending"] is False
    access.reveal(owner, "universe/coast", "location/presence", "campaign/a", scope="field", field_path="name")
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")["index_pending"]
    failed = HttpEmbeddings("https://embedding.test", model="bad-vectors", dimensions=2,
        transport=httpx.MockTransport(lambda request: httpx.Response(503, text="SECRET exception")))
    access.set_embedding_consent(owner, "universe/coast", True)
    access.embeddings = failed
    failing_worker = IndexWorker(access.repository, failed)
    assert failing_worker.run()["error"] == 2
    text_result = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")
    assert text_result["total"] == 1 and text_result["index_pending"] is False
    with failure("service_unavailable"):
        access.search(p, "universe/coast", "Public", campaign_ref="campaign/a", mode="semantic")
    assert failing_worker.run(retry_errors=True)["error"] == 2
    with Session(access.repository.engine) as session:
        assert all(job.error_code == "service_unavailable" and job.attempts == 2 for job in session.exec(select(IndexJob)))


def test_projection_text_hash_and_obsolete_delete_job_cannot_rank_or_erase_current(indexed, actors):
    access, worker, owner = indexed
    p = player(actors)
    access.create_entity(owner, visible())
    access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")
    worker.run()
    with Session(access.repository.engine) as session:
        # A wrong current-revision field text is still rejected by projection equality.
        session.add(DocumentSegment(id="0"*64, universe_id="universe/coast", resource_id="location/port",
            field_path="name", lang="en", revision=1, body_text="POISONED_SECRET", embedding_model="dev-sha256-v1",
            embedding_dimension=16, embedding=[1]+[0]*15))
        session.add(IndexJob(id="1"*64, universe_id="universe/coast", resource_id="location/port",
            revision=99, operation="delete"))
        session.commit()
    assert access.search(p, "universe/coast", "POISONED_SECRET", campaign_ref="campaign/a")["total"] == 0
    assert worker.run()["stale"] == 1
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")["total"] == 1


def test_private_update_preserves_all_generations_and_visible_change_waits_worker(indexed, actors):
    access, worker, owner = indexed
    p = player(actors)
    access.create_entity(owner, visible())
    access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")
    worker.run()
    first = access.embeddings
    second = DeterministicEmbeddings(development=True, model="dev-second", dimensions=8)
    second_worker = IndexWorker(access.repository, second)
    second_worker.reindex("universe/coast")
    second_worker.run()
    snapshots = {}
    for provider in (first, second):
        access.embeddings = provider
        snapshots[provider.model] = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a", mode="semantic")
    before_text = access.search(p, "universe/coast", "Public", campaign_ref="campaign/a")
    access.update_entity(owner, "universe/coast", "location/port", EntityPatch(expected_revision=1,
        body={"en": "Only the GM knows this new secret"}))
    assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a") == before_text
    for provider in (first, second):
        access.embeddings = provider
        assert access.search(p, "universe/coast", "Public", campaign_ref="campaign/a", mode="semantic") == snapshots[provider.model]
    with Session(access.repository.engine) as session:
        kept = session.exec(select(DocumentSegment).where(DocumentSegment.resource_id == "location/port")).all()
        assert all(row.revision == 2 for row in kept)
        assert {row.embedding_model for row in kept} == {first.model, second.model}
    access.update_entity(owner, "universe/coast", "location/port", EntityPatch(expected_revision=2,
        name={"en": "Changed visible name"}))
    text_pending = access.search(p, "universe/coast", "Changed", campaign_ref="campaign/a")
    assert text_pending["total"] == 0 and text_pending["index_pending"]
    with failure("service_unavailable"):
        access.search(p, "universe/coast", "Changed", campaign_ref="campaign/a", mode="semantic")
    second_worker.run()
    assert access.search(p, "universe/coast", "Changed", campaign_ref="campaign/a")["total"] == 1
