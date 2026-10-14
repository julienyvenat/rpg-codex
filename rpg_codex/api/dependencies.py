from secrets import compare_digest
from threading import Lock
import re

from fastapi import Depends, HTTPException, Request
from rpg_codex.core.auth import verified_actor
from rpg_codex.core.sso import csrf
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.access import AccessService

LOCK = Lock()


def actor(request: Request, actor=Depends(verified_actor)):
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and 'authorization' not in request.headers:
        sso = request.app.state.sso
        cookie = request.cookies.get(sso.settings.cookie, '')
        if (request.headers.get('Origin') != sso.settings.ui_origin or not cookie
                or not compare_digest(csrf(cookie), request.headers.get('X-CSRF-Token', ''))):
            raise HTTPException(403)
    return actor


def access(request: Request):
    state = request.app.state
    if state.access_service is not None:
        return state.access_service
    if state.engine is None:
        raise DomainError('service_unavailable')
    with LOCK:
        if state.access_service is None:
            try:
                state.access_service = AccessService(Repository(state.engine), state.membership,
                                                    state.rules, state.embeddings)
            except Exception:
                raise DomainError('service_unavailable') from None
    return state.access_service


def strict_query(request: Request):
    route = request.scope['route']
    pending = [route.dependant]
    allowed = set()
    while pending:
        dependency = pending.pop()
        allowed.update(param.alias for param in dependency.query_params)
        pending.extend(dependency.dependencies)
    if any(key not in allowed for key in request.query_params):
        raise DomainError('validation_error')
    if any(len(request.query_params.getlist(key)) > 1 for key in allowed - {'types', 'tags'}):
        raise DomainError('validation_error')
    for key, value in request.query_params.multi_items():
        if key in ('limit', 'offset', 'expected_revision') and not re.fullmatch(r'0|[1-9][0-9]*', value):
            raise DomainError('validation_error')
        if key in ('dry_run', 'restore_consent', 'resolve_rules') and value not in ('true', 'false'):
            raise DomainError('validation_error')
