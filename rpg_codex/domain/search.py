"""Incremental field indexes and ranking restricted to current authorized text."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
import math
import re
from uuid import uuid4

from sqlalchemy import text
from sqlmodel import Session, select

from rpg_codex.core.embeddings import DisabledEmbeddings, checked_vectors
from .database import current_version, index_job_id
from .models import DocumentSegment, EmbeddingConsent, Entity, IndexJob, UniverseVersion
from .repository import DomainError, Repository, current_version_in_session
from .schemas import DATA_SCHEMAS


def segments(value):
    found = set()

    def add(path, lang, content):
        if not isinstance(content, str) or not content.strip():
            return
        for start in range(0, len(content), 12000):
            found.add((path, lang, content[start:start + 12000]))

    def visit(child, path, lang="und"):
        if isinstance(child, dict):
            if set(child) == {"text", "content_lang"}:
                add(path, child["content_lang"], child["text"])
            elif set(child) == {"en", "fr"}:
                for code, content in child.items():
                    if isinstance(content, str):
                        add(path, code, content)
                    else:
                        visit(content, path, code)
            else:
                for key, content in child.items():
                    # Thèmes sensibles (garde-fous) : identifiants de réglage, jamais du contenu à chercher.
                    if key not in {"id", "ref", "edition_id", "mode", "sources", "portrait_asset", "sensitive_themes",
                                   "proposed_sensitive_themes"} \
                            and not key.endswith("_id") and not key.endswith("_ids") and not key.endswith("_ref"):
                        visit(content, path + "." + key, lang)
        elif isinstance(child, list):
            for content in child:
                visit(content, path, lang)
        else:
            add(path, lang, child)

    for field in ("name", "body", "tags", "data"):
        if field in value:
            visit(value[field], field)
    return sorted(found)


def external_allowed(session, universe_id):
    # Une version de campagne suit le consentement de son univers de base : un retrait vaut aussitôt pour elle.
    version = session.get(UniverseVersion, universe_id) if current_version_in_session(session) >= 9 else None
    consent = session.get(EmbeddingConsent, version.base_id if version is not None else universe_id)
    return consent is not None and consent.external_allowed


class IndexWorker:
    """Trusted operator API; never register these raw operations as HTTP/MCP tools."""
    def __init__(self, repository: Repository, provider=None):
        if current_version(repository.engine) not in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37):
            raise DomainError("schema_not_initialized")
        self.repository, self.provider = repository, provider or DisabledEmbeddings()

    def reindex(self, universe_id=None):
        with self.repository.transaction() as session:
            query = select(Entity).order_by(Entity.universe_id, Entity.id)
            if universe_id is not None:
                self.repository._universe(session, universe_id)
                query = query.where(Entity.universe_id == universe_id)
            resources = list(session.exec(query))
            for resource in resources:
                self.repository._universe(session, resource.universe_id)
                value = session.get(IndexJob, index_job_id(resource.universe_id, resource.id, resource.revision))
                if value is None:
                    value = IndexJob(id=index_job_id(resource.universe_id, resource.id, resource.revision), resource_id=resource.id,
                                     universe_id=resource.universe_id, revision=resource.revision)
                value.state, value.error_code = "queued", None
                session.add(value)
            return len(resources)

    def run(self, *, limit=100, retry_errors=False):
        if type(limit) is not int or not 1 <= limit <= 1000 or type(retry_errors) is not bool:
            raise DomainError("validation_error")
        with Session(self.repository.engine) as session:
            states = ["queued", "error"] if retry_errors else ["queued"]
            candidates = [(value.id, value.universe_id) for value in session.exec(select(IndexJob).where(
                IndexJob.state.in_(states)).order_by(IndexJob.created_at, IndexJob.id).limit(limit))]
        counts = {"done": 0, "stale": 0, "error": 0}
        for candidate_id, universe_id in candidates:
            with self.repository.transaction() as session:
                self.repository._universe(session, universe_id)
                job = session.exec(select(IndexJob).where(IndexJob.id == candidate_id).with_for_update(skip_locked=True)).first()
                if job is None or job.state not in states:
                    continue
                resource = session.get(Entity, {"id": job.resource_id, "universe_id": job.universe_id})
                job.attempts += 1
                job.error_code = None
                if job.operation == "delete":
                    if resource is None:
                        for row in session.exec(select(DocumentSegment).where(
                                DocumentSegment.universe_id == job.universe_id, DocumentSegment.resource_id == job.resource_id)):
                            session.delete(row)
                        job.state = "done"
                    else:
                        job.state = "stale"
                elif resource is None or resource.revision != job.revision:
                    job.state = "stale"
                else:
                    pieces = segments(resource.model_dump())
                    vectors = None
                    job.state = "done"
                    if self.provider.available and pieces:
                        if self.provider.external and not external_allowed(session, universe_id):
                            job.state, job.error_code = "error", "embedding_not_allowed"
                        else:
                            try:
                                vectors = []
                                for start in range(0, len(pieces), 64):
                                    batch = pieces[start:start + 64]
                                    supplied = self.provider.embed([piece[2] for piece in batch])
                                    vectors.extend(checked_vectors(supplied, len(batch), self.provider.dimensions))
                            except Exception:
                                vectors = None
                                job.state, job.error_code = "error", "service_unavailable"
                    for row in session.exec(select(DocumentSegment).where(
                            DocumentSegment.universe_id == universe_id, DocumentSegment.resource_id == resource.id,
                            DocumentSegment.embedding_model == self.provider.model,
                            DocumentSegment.embedding_dimension == self.provider.dimensions)):
                        session.delete(row)
                    session.flush()
                    for index, (path, lang, body) in enumerate(pieces):
                        identity = json.dumps([universe_id, resource.id, path, lang, body, self.provider.model, self.provider.dimensions], ensure_ascii=False)
                        session.add(DocumentSegment(id=sha256(identity.encode()).hexdigest(), universe_id=universe_id,
                            resource_id=resource.id, field_path=path, lang=lang, revision=resource.revision,
                            body_text=body, embedding_model=self.provider.model, embedding_dimension=self.provider.dimensions,
                            embedding=vectors[index] if vectors is not None else None))
                session.add(job)
                counts[job.state] += 1
        return {"processed": sum(counts.values()), **counts}


class SearchService:
    def __init__(self, access, provider=None):
        if current_version(access.repository.engine) not in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37):
            raise DomainError("schema_not_initialized")
        self.access, self.provider = access, provider or DisabledEmbeddings()

    @staticmethod
    def _text_scores(session, documents, q, lang):
        if not documents:
            return {}
        if session.bind.dialect.name == "postgresql":
            ids = [row.id for rows in documents.values() for row in rows]
            config = "english" if lang == "en" else "french"
            result = session.execute(text("""
                WITH visible AS MATERIALIZED (
                    SELECT resource_id, body_text, field_path, lang, id FROM codex_document_segment WHERE id = ANY(:ids)
                ), corpus AS (
                    SELECT resource_id, string_agg(body_text, E'\n' ORDER BY field_path, lang, id) AS body FROM visible GROUP BY resource_id
                ) SELECT resource_id,
                    ts_rank_cd(to_tsvector(CAST(:config AS regconfig), body), plainto_tsquery(CAST(:config AS regconfig), :q)) AS score
                  FROM corpus WHERE to_tsvector(CAST(:config AS regconfig), body) @@ plainto_tsquery(CAST(:config AS regconfig), :q)
            """), {"ids": ids, "config": config, "q": q}).all()
            return {resource_id: float(score) for resource_id, score in result}
        # Global FTS5 BM25 would leak private corpus statistics even after WHERE.
        # Rank a TEMP corpus containing only authorized current documents instead.
        table = "codex_visible_" + uuid4().hex
        session.execute(text(f"CREATE VIRTUAL TABLE temp.{table} USING fts5(resource_id UNINDEXED, body, tokenize='unicode61 remove_diacritics 2')"))
        try:
            rows = [{"id": resource_id, "body": "\n".join(row.body_text for row in values)} for resource_id, values in sorted(documents.items())]
            session.execute(text(f"INSERT INTO temp.{table} (resource_id, body) VALUES (:id, :body)"), rows)
            words = re.findall(r"[^\W_]+", q, re.UNICODE)
            if not words:
                return {}
            match = " AND ".join('"' + word + '"' for word in words)
            result = session.execute(text(f"SELECT resource_id, -bm25({table}) AS score FROM temp.{table} WHERE {table} MATCH :q"), {"q": match}).all()
            return {resource_id: float(score) for resource_id, score in result}
        finally:
            session.execute(text(f"DROP TABLE temp.{table}"))

    def _semantic_scores(self, session, documents, q):
        rows = [row for values in documents.values() for row in values]
        if not rows:
            return {}
        try:
            vector = checked_vectors(self.provider.embed([q]), 1, self.provider.dimensions)[0]
        except Exception:
            raise DomainError("service_unavailable") from None
        if session.bind.dialect.name == "postgresql":
            # Only this MATERIALIZED authorized set reaches cosine distance.
            values = session.execute(text("""
                WITH visible AS MATERIALIZED (
                    SELECT resource_id, embedding FROM codex_document_segment
                    WHERE id = ANY(:ids) AND embedding_model = :model AND embedding_dimension = :dimension AND embedding IS NOT NULL
                ) SELECT resource_id, 1 - (embedding <=> CAST(:vector AS vector)) AS score FROM visible
            """), {"ids": [row.id for row in rows], "model": self.provider.model,
                    "dimension": self.provider.dimensions, "vector": json.dumps(vector)}).all()
        else:
            values = [(row.resource_id, sum(a * b for a, b in zip(row.embedding, vector))) for row in rows]
        scores = {}
        for resource_id, score in values:
            scores[resource_id] = max(scores.get(resource_id, -math.inf), float(score))
        return scores

    def search(self, actor, universe_id, q, *, mode="text", campaign_ref=None, lang="en", types=None, tags=None, limit=20, offset=0):
        self.access._actor(actor, "read")
        self.access._lang(lang)
        if mode not in ("text", "semantic") or not isinstance(q, str) or not q.strip() or len(q) > 500 or "\x00" in q:
            raise DomainError("validation_error")
        if types is not None and (not isinstance(types, list) or any(value not in DATA_SCHEMAS for value in types)):
            raise DomainError("validation_error")
        if tags is not None and (not isinstance(tags, list) or any(not isinstance(value, str) for value in tags)):
            raise DomainError("validation_error")
        # Validate bounds before scoring or contacting an external query provider.
        self.access._page([], limit, offset, lang)
        with self.access.repository.transaction() as session:
            _, visibility = self.access._context(session, actor, universe_id, campaign_ref, "read")
            if mode == "semantic" and (not self.provider.available or self.provider.external and not external_allowed(session, universe_id)):
                raise DomainError("service_unavailable")
            projections, expected, revisions = {}, {}, {}
            for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id)):
                if types and entity.type not in types:
                    continue
                projection = self.access._project_entity(session, entity, visibility, campaign_ref, lang)
                if projection is None or tags and not all(tag in projection.get("tags", []) for tag in tags):
                    continue
                projections[entity.id] = projection
                expected[entity.id] = set(segments(projection))
                revisions[entity.id] = entity.revision
            selected = {}
            indexed = defaultdict(set)
            for row in session.exec(select(DocumentSegment).where(DocumentSegment.universe_id == universe_id).order_by(DocumentSegment.id)):
                key = (row.field_path, row.lang, row.body_text)
                if row.resource_id not in expected or row.revision != revisions[row.resource_id] or key not in expected[row.resource_id]:
                    continue
                if mode == "semantic" and (row.embedding_model != self.provider.model or row.embedding_dimension != self.provider.dimensions or row.embedding is None):
                    continue
                indexed[row.resource_id].add(key)
                # Multiple model generations must not duplicate lexical rank.
                selected.setdefault((row.resource_id, key), row)
            pending = any(keys - indexed[resource_id] for resource_id, keys in expected.items())
            if mode == "semantic" and pending:
                raise DomainError("service_unavailable")
            documents = defaultdict(list)
            for (resource_id, _), row in selected.items():
                documents[resource_id].append(row)
            scores = self._text_scores(session, documents, q, lang) if mode == "text" else self._semantic_scores(session, documents, q)
            results = []
            for resource_id in sorted(scores, key=lambda key: (-scores[key], key)):
                projection = projections[resource_id]
                ordered = sorted(documents[resource_id], key=lambda row: (row.field_path, row.lang, row.body_text))
                excerpt = next((row for row in ordered if any(word.casefold() in row.body_text.casefold() for word in q.split())), ordered[0])
                result = {"id": resource_id, "type": projection["type"], "score": scores[resource_id],
                          "excerpt": {"text": excerpt.body_text[:220], "content_lang": excerpt.lang if excerpt.lang != "und" else lang},
                          "sources": projection.get("sources", [])}
                if "name" in projection:
                    result["name"] = projection["name"]
                results.append(result)
            return {**self.access._page(results, limit, offset, lang), "mode": mode, "index_pending": pending}
