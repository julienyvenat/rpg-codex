from __future__ import annotations

import os
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from fastapi import FastAPI
from starlette.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route

from rpg_codex.mcp.server import create_mcp


def create_app(settings=None, *, identity_transport=None, sso_settings=None, sso_transport=None,
               access_service=None, membership=None, membership_transport=None) -> FastAPI:
    from rpg_codex.config import Settings
    from rpg_codex.core.auth import IdentityVerifier
    from rpg_codex.core.observability import configure_logging, LOGGER, REQUEST_ID
    configure_logging()
    settings = settings or Settings.from_env()
    identity = IdentityVerifier(settings, transport=identity_transport)
    mcp = create_mcp()
    allowed_hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*"]
    allowed_hosts.extend(h.strip() for h in os.environ.get("CODEX_ALLOWED_HOSTS", "").split(",") if h.strip())
    mcp_app = mcp.streamable_http_app(json_response=True, stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed_hosts,
            allowed_origins=["http://localhost:*", "http://127.0.0.1:*"]))

    @asynccontextmanager
    async def lifespan(app):
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                yield
        finally:
            if app.state.engine is not None:
                app.state.engine.dispose()

    app = FastAPI(title="rpg-codex", version="0.1.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    app.state.mcp = mcp
    app.state.identity = identity
    app.state.access_service = access_service
    app.state.engine = None
    from rpg_codex.core.sso import SSOSettings
    sso_settings = sso_settings or SSOSettings.from_env('codex', settings)
    from rpg_codex.core.membership import HubMembership, private_token
    from rpg_codex.core.rules import RulesProvider, UnavailableRules
    from rpg_codex.core.embeddings import from_settings
    app.state.membership = membership or HubMembership(sso_settings.hub_origin,
        lambda: private_token(settings.membership_token_file), development=settings.development, transport=membership_transport)
    app.state.rules = RulesProvider(settings.rules_origin, development=settings.development) if settings.rules_origin else UnavailableRules()
    app.state.embeddings = from_settings(settings)
    if settings.database_url is not None and access_service is None:
        from rpg_codex.domain.database import make_engine
        app.state.engine = make_engine(settings)

    @app.middleware('http')
    async def correlated(request, call_next):
        try:
            ident = str(UUID(request.headers.get('X-Request-ID', '')))
        except ValueError:
            ident = str(uuid4())
        request.state.request_id = ident
        context_token = REQUEST_ID.set(ident)
        try:
            response = await call_next(request)
        except Exception:
            response = JSONResponse({'error': {'code': 'internal_error', 'message': 'Request failed', 'details': []},
                                     'request_id': ident}, status_code=500)
        finally:
            REQUEST_ID.reset(context_token)
        response.headers['X-Request-ID'] = ident
        response.headers['Cache-Control'] = 'no-store'
        LOGGER.info('HTTP request completed', extra={'event': 'http_request', 'request_id': ident,
                    'method': request.method, 'route': getattr(request.scope.get('route'), 'path', 'unmatched'),
                    'status': response.status_code})
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok", "service": "rpg-codex"}

    app.router.routes.append(Route("/mcp", endpoint=mcp_app, methods=["GET", "POST", "DELETE"]))
    from rpg_codex.api.errors import register_errors
    from rpg_codex.api.routes import router
    register_errors(app)
    app.include_router(router)
    from rpg_codex.core.sso import SSOSettings, register_sso
    register_sso(app, sso_settings, identity, transport=sso_transport)
    return app
