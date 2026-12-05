"""Structured events: allowlisted fields, no input values or exception messages."""
from __future__ import annotations

from datetime import datetime, timezone
from contextvars import ContextVar
import json
import logging
from logging.config import dictConfig

LOGGER = logging.getLogger("rpg.codex")
REQUEST_ID = ContextVar("codex_request_id", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record):
        event = getattr(record,'event',None) if record.name=='rpg.codex' and getattr(record,'event',None) in ('http_request','mcp_tool','service_error') else 'library_event'
        message = {'http_request': 'HTTP request completed', 'mcp_tool': 'MCP invocation completed',
                   'service_error': 'Service error'}.get(event, 'Library event')
        fields = {"timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                  "level": record.levelname, "service": "rpg-codex", "event": event, "message": message}
        if record.name == "rpg.codex":
            for key in ("request_id", "method", "route", "status", "duration_ms", "tool", "code", "origin", "cause"):
                if hasattr(record, key):
                    fields[key] = getattr(record, key)
        return json.dumps(fields, ensure_ascii=False)


LOG_CONFIG = {
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"json": {"()": JsonFormatter}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "stream": "ext://sys.stderr", "formatter": "json"}},
    "root": {"level": "INFO", "handlers": ["stderr"]},
    "loggers": {name: {"handlers": [], "propagate": True, "level": "INFO"}
                for name in ("rpg.codex", "uvicorn", "uvicorn.error", "uvicorn.access", "mcp", "httpx")},
}


def configure_logging():
    dictConfig(LOG_CONFIG)
