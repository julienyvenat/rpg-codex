"""Structured events: allowlisted fields, no input values or exception messages.

Every line carries the context of the current action (`request_id`, `session_id`, `user_id`) and goes through a
secret-pattern filter before being written; outgoing httpx calls carry the action's `X-Request-ID`
(rpg-platform `docs/conventions-inter-services.md`, « Contexte d'une action et propagation »).
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from contextvars import ContextVar
import json
import logging
from logging.config import dictConfig
import re
import threading
from uuid import uuid4

LOGGER = logging.getLogger("rpg.codex")
# One mutable dict per action: values bound in a worker thread or a child task stay visible to the request log.
CONTEXT: ContextVar[dict | None] = ContextVar("codex_log_context", default=None)
CONTEXT_FIELDS = ("request_id", "session_id", "user_id")

_SECRET = re.compile(
    r"(?P<pair>(?i:password|passwd|secret|token|api[_-]?key)\\?\"?\s*[=:]\s*\\?\"?)[^\s\"\\&,;}]+"
    r"|(?i:bearer)\s+[\w.~+/=-]+"
    r"|eyJ[\w-]{4,}\.[\w-]{4,}\.[\w-]*"
    r"|sk-(?:ant-|or-)?[\w-]{8,}"
    r"|AIza[\w-]{20,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|(?P<scheme>://)[^/\s:@\"]+:[^/\s@\"]+@"
    r"|(?P<sig>[?&](?i:sig|signature|x-amz-signature)=)[^&\s\"]+", re.S)
# Words without which no pattern can match: most lines skip the regular expression.
_TRIGGERS = ("passw", "secret", "token", "api_key", "api-key", "apikey", "bearer", "eyj", "sk-", "aiza", "private key", "://", "sig=", "signature=")


def redact(text: str) -> str:
    """Safety net: replace known secret shapes (keys, tokens, passwords, signed URLs) by `[redacted]`."""
    lowered = text.lower()
    if not any(word in lowered for word in _TRIGGERS):
        return text
    def mask(match):
        prefix = match.group("pair") or match.group("scheme") or match.group("sig") or ""
        return prefix + "[redacted]" + ("@" if match.group("scheme") else "")
    return _SECRET.sub(mask, text)


def begin(request_id: str):
    """Open the context of one action (HTTP request, MCP tool); returns the reset token."""
    return CONTEXT.set({"request_id": request_id})


def bind(**fields) -> None:
    """Add `session_id` / `user_id` to the current action, if any."""
    context = CONTEXT.get()
    if context is not None:
        context.update({key: str(value) for key, value in fields.items() if key in CONTEXT_FIELDS and value})


def current_request_id() -> str | None:
    return (CONTEXT.get() or {}).get("request_id")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        event = getattr(record,'event',None) if record.name=='rpg.codex' and getattr(record,'event',None) in ('http_request','mcp_tool','service_error') else 'library_event'
        message = {'http_request': 'HTTP request completed', 'mcp_tool': 'MCP invocation completed',
                   'service_error': 'Service error'}.get(event, 'Library event')
        fields = {"timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                  "level": record.levelname, "service": "rpg-codex", "event": event, "message": message}
        fields.update(CONTEXT.get() or {})
        if record.name == "rpg.codex":
            for key in ("request_id", "method", "route", "status", "duration_ms", "tool", "code", "origin", "cause"):
                if hasattr(record, key):
                    fields[key] = getattr(record, key)
        return redact(json.dumps(fields, ensure_ascii=False))


# Démarrage du processus et identité de l'instance, pour /healthz et /healthz/journaux (page santé, lot 1).
STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
INSTANCE = str(uuid4())


class JournalRing:
    """Les dernières lignes de log, telles qu'écrites (déjà filtrées), numérotées pour la relève du collecteur."""

    def __init__(self, size=5000):
        self.lines, self.seq, self.lock = deque(maxlen=size), 0, threading.Lock()

    def append(self, text: str) -> None:
        with self.lock:
            self.seq += 1
            self.lines.append((self.seq, text))

    def read(self, after: int, limit: int) -> str:
        """Corps JSON de la relève, assemblé sans décoder les lignes : `seq` est collé en tête de chaque objet."""
        with self.lock:
            kept = list(self.lines)
        lines, last = [], after
        for seq, text in kept:
            if seq > after:
                lines.append('{"seq":%d,%s' % (seq, text[1:]))
                last = seq
                if len(lines) == limit:
                    break
        lost = max(0, kept[0][0] - after - 1) if kept else 0
        return '{"instance":%s,"next":%d,"lost":%d,"lines":[%s]}' % (json.dumps(INSTANCE), last, lost, ",".join(lines))


RING = JournalRing()


class JournalHandler(logging.StreamHandler):
    """Écrit la ligne sur la sortie d'erreur, comme avant, et la garde dans l'anneau, sauf les accès à /healthz."""

    def format(self, record):
        text = super().format(record)
        if not (record.name == "rpg.codex" and str(getattr(record, "route", "")).startswith("/healthz")):
            RING.append(text)
        return text


# Set `request.extensions[NO_REQUEST_ID] = True` (or `extensions=` on the call) for a third-party provider.
NO_REQUEST_ID = "rpg_no_request_id"


def propagate_request_id() -> None:
    """Every httpx call (REST clients, and httpx2 used by the MCP client of the SDK) made during an action carries
    its `X-Request-ID`, unless the caller already set one."""
    import importlib

    classes = []
    for name in ("httpx", "httpx2"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        classes += [module.Client, module.AsyncClient]
    for cls in classes:
        send = cls.send
        if getattr(send, "_rpg_codex_request_id", False):
            continue

        def wrapper(self, request, *args, _send=send, **kwargs):
            ident = current_request_id()
            if ident and "x-request-id" not in request.headers and not request.extensions.get(NO_REQUEST_ID):
                request.headers["X-Request-ID"] = ident
            return _send(self, request, *args, **kwargs)
        wrapper._rpg_codex_request_id = True
        cls.send = wrapper


LOG_CONFIG = {
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"json": {"()": JsonFormatter}},
    "handlers": {"stderr": {"()": JournalHandler, "stream": "ext://sys.stderr", "formatter": "json"}},
    "root": {"level": "INFO", "handlers": ["stderr"]},
    "loggers": {name: {"handlers": [], "propagate": True, "level": "INFO"}
                for name in ("rpg.codex", "uvicorn", "uvicorn.error", "uvicorn.access", "mcp", "httpx")},
}


def configure_logging():
    dictConfig(LOG_CONFIG)
    propagate_request_id()
