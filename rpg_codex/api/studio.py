"""Private Studio shell; business data is obtained only through policy-backed REST."""
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request
from rpg_codex.core.sso import login_redirect
from starlette.responses import FileResponse, RedirectResponse

ASSETS = Path(__file__).resolve().parent.parent / 'studio'
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; media-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'"}


def register_studio(app):
    @app.get('/studio/preview/{slug}', include_in_schema=False)
    def preview_shell(request: Request, slug: str):
        return studio(request)

    @app.get('/studio', include_in_schema=False)
    def studio(request: Request):
        try:
            actor = request.app.state.sso.actor(request.cookies.get(request.app.state.sso.settings.cookie))
        except HTTPException as exc:
            if exc.status_code != 401: raise
            return login_redirect(request)
        try:
            actor.require('codex:read')
        except Exception:
            raise HTTPException(403) from None
        return FileResponse(ASSETS / 'index.html', media_type='text/html', headers=HEADERS)

    @app.get('/studio/assets/{asset}', include_in_schema=False)
    def asset(asset: Literal['studio.js', 'studio.css']):
        return FileResponse(ASSETS / asset, media_type='text/javascript' if asset.endswith('.js') else 'text/css', headers=HEADERS)
