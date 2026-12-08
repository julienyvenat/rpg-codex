"""IA intégrée au Studio avec la clé du membre (CDC « Créer un univers par chat », lot 7, UC-1).

Le Studio envoie le message du créateur à `POST /api/v1/universes/{slug}/assistant` ; le codex le relaie à rpg-gm-agents
(`POST /api/v1/studio/assistant`, `CODEX_GM_AGENTS_ORIGIN`) avec le jeton utilisateur du membre (sa session Studio).
gm-agents fait tourner l'IA du membre avec le guide et les outils du profil « créateur d'univers » : ses écritures
reviennent ici par le MCP du codex, avec les validations, les droits et la provenance « ai » habituels.

La clé du membre traverse le codex sans être stockée ni journalisée ; la plateforme n'en fournit aucune.
"""
from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from pydantic import Field, SecretStr, StringConstraints

from rpg_codex.core.observability import current_request_id
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import StrictModel

MAX_RESPONSE_BYTES = 256 * 1024


class ChatMessage(StrictModel):
    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class AssistantChat(StrictModel):
    """Un message du créateur avec l'historique de la conversation (texte seulement, 40 messages au plus)."""
    conversation_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")]
    lang: Literal["fr", "en"] = "fr"
    provider: Literal["openrouter", "openai"]
    model: Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")]
    api_key: SecretStr = Field(min_length=8, max_length=512)
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)


class StudioAssistant:
    def __init__(self, origin, *, development=False, transport=None, timeout=300):
        url = urlsplit(origin)
        try:
            url.port
        except ValueError:
            raise ValueError("Invalid gm-agents origin") from None
        if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ("", "/")
                or url.scheme != "https" and not (development and url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ValueError("Invalid gm-agents origin")
        self.origin, self.transport, self.timeout = origin.rstrip("/"), transport, timeout

    def ask(self, member_token, universe_id, chat: AssistantChat) -> dict:
        body = {"universe_id": universe_id, **chat.model_dump(exclude={"api_key"}),
                "api_key": chat.api_key.get_secret_value()}
        request_id = str(UUID(current_request_id())) if current_request_id() else str(uuid4())
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("POST", self.origin + "/api/v1/studio/assistant", json=body, headers={
                        "Authorization": "Bearer " + member_token, "X-Request-ID": request_id}) as response:
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > MAX_RESPONSE_BYTES:
                            raise DomainError("assistant_unavailable")
                    status = response.status_code
        except DomainError:
            raise
        except Exception:
            raise DomainError("assistant_unavailable") from None
        try:
            data = httpx.Response(200, content=bytes(content)).json()
        except Exception:
            raise DomainError("assistant_unavailable") from None
        if status != 200:
            details = (data.get("error") or {}).get("details") if isinstance(data, dict) else None
            reasons = {d.get("code") for d in details or () if isinstance(d, dict)}
            if status == 422 and "member_key_rejected" in reasons:
                raise DomainError("member_key_rejected")
            if status == 503 and "llm_rate_limited" in reasons:  # quota ou crédit du fournisseur du membre
                raise DomainError("member_rate_limited")
            if status == 429 and "assistant_busy" in reasons:
                raise DomainError("assistant_busy")
            if status == 401:
                raise DomainError("unauthorized")
            raise DomainError("assistant_unavailable")
        return _checked(data)


def _checked(data) -> dict:
    """Réponse de gm-agents bornée et revalidée avant d'être rendue au navigateur."""
    try:
        reply, writes, stopped = data["reply"], data["writes"], data["stopped"]
        if reply is not None and not isinstance(reply, str) or stopped is not None and not isinstance(stopped, str):
            raise ValueError()
        if not isinstance(writes, list) or len(writes) > 1000:
            raise ValueError()
        clean = []
        for write in writes:
            tool, ok, error = write["tool"], write["ok"], write.get("error")
            if not isinstance(tool, str) or type(ok) is not bool or error is not None and not isinstance(error, str):
                raise ValueError()
            clean.append({"tool": tool[:100], "ok": ok, **({"error": error[:100]} if error else {})})
    except (KeyError, TypeError, ValueError):
        raise DomainError("assistant_unavailable") from None
    return {"reply": reply, "writes": clean, "stopped": stopped[:50] if stopped else None}
