from __future__ import annotations

import asyncio
import hmac
import os
import threading
from contextlib import asynccontextmanager
from time import monotonic
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response
from starlette.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route

from rpg_codex.mcp.server import create_mcp


def create_app(settings=None, *, identity_transport=None, sso_settings=None, sso_transport=None,
               access_service=None, membership=None, membership_transport=None) -> FastAPI:
    from rpg_codex.config import Settings
    from rpg_codex.core.auth import IdentityVerifier
    from rpg_codex.core.observability import configure_logging, LOGGER, CONTEXT, STARTED_AT, begin
    configure_logging()
    settings = settings or Settings.from_env()
    identity = IdentityVerifier(settings, transport=identity_transport)
    from rpg_codex.core.sso import SSOSettings
    from rpg_codex.core.runtime import DomainRuntime
    sso_settings = sso_settings or SSOSettings.from_env('codex', settings)
    runtime = DomainRuntime(settings, hub_origin=sso_settings.hub_origin, access_service=access_service,
                            membership=membership, membership_transport=membership_transport)
    mcp = create_mcp(settings, transport='http', identity=identity, access_provider=runtime.get,
                     public_origin=sso_settings.ui_origin)
    allowed_hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*"]
    allowed_hosts.extend(h.strip() for h in os.environ.get("CODEX_ALLOWED_HOSTS", "").split(",") if h.strip())
    mcp_app = mcp.streamable_http_app(json_response=True, stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed_hosts,
            allowed_origins=["http://localhost:*", "http://127.0.0.1:*"]))

    async def attach_rules():
        """Univers en texte seul rattachés dès que rpg-rules publie leur système (SR-9) : au démarrage, puis à intervalle."""
        from starlette.concurrency import run_in_threadpool
        while True:
            try:
                await run_in_threadpool(lambda: runtime.get().attach_arrived_rules())
            except Exception as error:  # règles ou base injoignables : nouvel essai au prochain passage
                LOGGER.warning('Rules attachment failed', extra={'code': getattr(error, 'code', type(error).__name__)})
            await asyncio.sleep(settings.rules_attach_seconds)

    @asynccontextmanager
    async def lifespan(app):
        attaching = asyncio.create_task(attach_rules()) if settings.rules_origin and settings.rules_attach_seconds else None
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                yield
        finally:
            if attaching is not None:
                attaching.cancel()
                await asyncio.gather(attaching, return_exceptions=True)
            runtime.close()

    app = FastAPI(title="rpg-codex", version="0.1.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    app.state.mcp = mcp
    app.state.identity = identity
    app.state.access_service = access_service
    app.state.runtime = runtime
    app.state.engine = runtime.engine
    app.state.prepared_media = None
    if settings.media_origin and settings.hub_secret_file:
        # Studio : lecture et remplacement des médias préparés, avec le jeton de service media:prepare du codex.
        from rpg_codex.core.media import PreparedMedia
        from rpg_codex.core.service_token import ServiceTokenProvider
        app.state.prepared_media = PreparedMedia(settings.media_origin, ServiceTokenProvider(
            sso_settings.hub_origin, settings.hub_secret_file, audience='rpg-media', scopes=['media:read', 'media:prepare']),
            development=settings.development)

    # Studio : IA intégrée avec la clé du membre, relayée à rpg-gm-agents au nom du membre (lot 7).
    from rpg_codex.core.assistant import StudioAssistant
    app.state.studio_assistant = (StudioAssistant(settings.gm_agents_origin, development=settings.development)
                                  if settings.gm_agents_origin else None)

    @app.middleware('http')
    async def correlated(request, call_next):
        try:
            ident = str(UUID(request.headers.get('X-Request-ID', '')))
        except ValueError:
            ident = str(uuid4())
        request.state.request_id = ident
        context_token = begin(ident)
        try:
            try:
                if request.url.path == '/mcp' and 'authorization' in request.headers:
                    from starlette.concurrency import run_in_threadpool
                    from rpg_codex.api.errors import response as error_response
                    authorization = request.headers.get('authorization', '')
                    scheme, _, bearer = authorization.partition(' ')
                    try:
                        if len(request.headers.getlist('authorization')) != 1 or scheme.lower() != 'bearer' or not bearer:
                            raise ValueError()
                        await run_in_threadpool(identity.actor, bearer)
                    except Exception:
                        response = error_response(request, 'unauthorized')
                    else:
                        response = await call_next(request)
                else:
                    response = await call_next(request)
            except Exception as exception:
                from rpg_codex.api.errors import log_failure
                log_failure(request, 500, 'internal_error', exception)
                response = JSONResponse({'error': {'code': 'internal_error', 'message': 'Request failed', 'details': []},
                                         'request_id': ident}, status_code=500)
            response.headers['X-Request-ID'] = ident
            response.headers['Cache-Control'] = 'no-store'
            # Logged before the context is reset, so the line keeps the action's user_id / session_id.
            LOGGER.info('HTTP request completed', extra={'event': 'http_request', 'request_id': ident,
                        'method': request.method, 'route': getattr(request.scope.get('route'), 'path', 'unmatched'),
                        'status': response.status_code})
        finally:
            CONTEXT.reset(context_token)
        return response

    # Page santé, lot 1 : réglages lus à la création, comme les autres (jeton vide = ni `metrics` ni journaux).
    version = os.environ.get("RPG_VERSION") or None
    sante_token = os.environ.get("RPG_SANTE_TOKEN", "").encode()
    checked = {"at": None, "dependencies": {}}
    check_lock = threading.Lock()

    def sante_allowed(request) -> bool:
        return bool(sante_token) and hmac.compare_digest(request.headers.get("X-Sante-Token", "").encode(), sante_token)

    def dependencies() -> dict:
        """Base seulement (SELECT 1), résultat gardé 10 s ; aucune dépendance sans CODEX_DATABASE_URL."""
        with check_lock:
            if checked["at"] is not None and monotonic() - checked["at"] < 10:
                return checked["dependencies"]
            result, engine = {}, app.state.engine
            if engine is not None:
                from sqlalchemy import text
                start = monotonic()
                try:
                    with engine.connect() as connection:
                        connection.execute(text("SELECT 1"))
                    status = "ok"
                except Exception:  # aucun texte d'exception dans la réponse
                    status = "down"
                result["database"] = {"status": status, "latency_ms": int((monotonic() - start) * 1000)}
            checked.update(at=monotonic(), dependencies=result)
            return result

    @app.get("/healthz", include_in_schema=False)
    def healthz(request: Request):
        found = dependencies()
        body = {"status": "ok" if all(d["status"] == "ok" for d in found.values()) else "degraded",
                "service": "rpg-codex", "version": version, "started_at": STARTED_AT, "dependencies": found}
        if sante_allowed(request):
            body["metrics"] = {}
        return body

    @app.get("/healthz/journaux", include_in_schema=False)
    def healthz_journaux(request: Request):
        from rpg_codex.api.errors import response as error_response
        from rpg_codex.core import observability
        if not sante_allowed(request):
            return error_response(request, "not_found")  # comme une route inconnue
        try:
            after = int(request.query_params.get("after", "0"))
            limit = int(request.query_params.get("limit", "1000"))
        except ValueError:
            return error_response(request, "validation_error")
        if not 1 <= limit <= 5000:
            return error_response(request, "validation_error")
        # Corps déjà sérialisé : ni décodage des lignes ni jsonable_encoder (surcoût de la collecte, CDC < 1 %).
        return Response(content=observability.RING.read(after, limit), media_type="application/json")

    app.router.routes.append(Route("/mcp", endpoint=mcp_app, methods=["GET", "POST", "DELETE"]))
    from rpg_codex.api.errors import register_errors
    from rpg_codex.api.routes import router
    register_errors(app)
    app.include_router(router)
    from rpg_codex.api.external_import import router as external_router
    app.include_router(external_router)
    from rpg_codex.core.sso import SSOSettings, register_sso
    register_sso(app, sso_settings, identity, transport=sso_transport)
    from rpg_codex.api.studio import register_studio
    register_studio(app)
    return app
