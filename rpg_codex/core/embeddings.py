"""Server-side embedding adapters. Deterministic vectors are development-only."""
from __future__ import annotations

import hashlib
import json
import math
import re
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .observability import current_request_id

import httpx

from rpg_codex.domain.repository import DomainError


def checked_vectors(vectors, count, dimensions):
    if not isinstance(vectors, list) or len(vectors) != count:
        raise DomainError("service_unavailable")
    result = []
    for vector in vectors:
        if (not isinstance(vector, list) or len(vector) != dimensions or
                any(type(number) not in (int, float) or not math.isfinite(number) for number in vector)):
            raise DomainError("service_unavailable")
        norm = math.sqrt(sum(float(number) ** 2 for number in vector))
        if not norm or not math.isfinite(norm):
            raise DomainError("service_unavailable")
        result.append([float(number) / norm for number in vector])
    return result


class DisabledEmbeddings:
    model = "disabled"
    dimensions = 0
    external = False
    available = False

    def embed(self, texts):
        raise DomainError("service_unavailable")


class DeterministicEmbeddings:
    external = False
    available = True

    def __init__(self, *, development=False, model="dev-sha256-v1", dimensions=16):
        if not development or type(dimensions) is not int or not 2 <= dimensions <= 2048:
            raise ValueError("Deterministic embeddings require explicit development mode")
        self.model, self.dimensions = model, dimensions

    def embed(self, texts):
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            tokens = re.findall(r"[^\W_]+", text.casefold(), re.UNICODE) or ["empty"]
            for token in tokens:
                digest = hashlib.sha256(token.encode()).digest()
                index = int.from_bytes(digest[:4], "big") % self.dimensions
                vector[index] += 1.0 if digest[4] % 2 else -1.0
            if not any(vector):
                vector[0] = 1.0
            vectors.append(vector)
        return checked_vectors(vectors, len(texts), self.dimensions)


class HttpEmbeddings:
    external = True
    available = True

    def __init__(self, origin, *, model, dimensions, development=False, api_key=None, transport=None):
        url = urlsplit(origin)
        try:
            url.port
        except ValueError:
            raise ValueError("Invalid embedding origin") from None
        if (not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment
                or url.scheme != "https" and not (development and url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ValueError("Invalid embedding origin")
        if not isinstance(model, str) or not 1 <= len(model) <= 100 or type(dimensions) is not int or not 2 <= dimensions <= 2048:
            raise ValueError("Invalid embedding model")
        self.origin, self.model, self.dimensions = origin.rstrip("/"), model, dimensions
        self.api_key, self.transport = api_key, transport

    def embed(self, texts):
        if not isinstance(texts, list) or not 1 <= len(texts) <= 64 or any(not isinstance(text, str) or len(text) > 12000 for text in texts):
            raise DomainError("validation_error")
        try:
            headers = {"Authorization": "Bearer " + self.api_key} if self.api_key else {}
            headers["X-Request-ID"] = str(UUID(current_request_id())) if current_request_id() else str(uuid4())
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("POST", self.origin + "/embed", headers=headers,
                                   json={"model": self.model, "texts": texts}) as response:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > 2097152:
                            raise ValueError()
                    result = json.loads(content)
            if result.get("model") != self.model:
                raise ValueError()
            return checked_vectors(result["vectors"], len(texts), self.dimensions)
        except Exception:
            raise DomainError("service_unavailable") from None


def from_settings(settings):
    if settings.embedding_provider == "disabled":
        return DisabledEmbeddings()
    if settings.embedding_provider == "deterministic":
        return DeterministicEmbeddings(development=settings.development, model=settings.embedding_model,
                                       dimensions=settings.embedding_dimensions)
    return HttpEmbeddings(settings.embedding_origin, model=settings.embedding_model,
                          dimensions=settings.embedding_dimensions, development=settings.development,
                          api_key=settings.embedding_api_key)
