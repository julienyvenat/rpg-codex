"""Sanitized errors shared by business, validation and framework exceptions."""
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from rpg_codex.domain.repository import DomainError

CODES = {400: 'bad_request', 401: 'unauthorized', 403: 'forbidden', 404: 'not_found',
         405: 'bad_request', 409: 'conflict', 422: 'validation_error', 429: 'rate_limited',
         500: 'internal_error', 503: 'service_unavailable'}
STATUS = {value: key for key, value in CODES.items() if key != 405}
STATUS.update(external_source_invalid=422, external_source_too_large=413, external_source_unavailable=503, external_mapping_invalid=422, external_pdf_invalid=422,
              map_image_invalid=422, map_too_large=413, map_generation_pending=503,
              assistant_unavailable=503, member_key_rejected=422, member_rate_limited=429, assistant_busy=429)
MESSAGES = {'bad_request': 'Invalid request', 'unauthorized': 'Authentication required',
            'forbidden': 'Access denied', 'not_found': 'Resource not found', 'conflict': 'Revision or resource conflict',
            'validation_error': 'Invalid input', 'rate_limited': 'Request limit reached',
            'external_source_invalid': 'Unsupported or invalid external source', 'external_source_too_large': 'External source exceeds import limits', 'external_source_unavailable': 'External source unavailable', 'external_mapping_invalid': 'JSON mapping does not match the source', 'external_pdf_invalid': 'PDF text extraction failed',
            'map_image_invalid': 'Map image or Foundry scene is invalid', 'map_too_large': 'Map image exceeds import limits',
            'map_generation_pending': 'Map generation still running; retry the same request',
            'assistant_unavailable': 'Studio assistant unavailable', 'member_key_rejected': 'Your AI provider refused the key or the model',
            'member_rate_limited': 'Your AI provider is rate limiting this key (quota or credit)', 'assistant_busy': 'A previous message is still being processed',
            'internal_error': 'Request failed', 'service_unavailable': 'Service unavailable'}


def response(request, code, *, status=None, headers=None):
    code = code if code in STATUS else 'service_unavailable'
    safe_headers = {key: value for key, value in (headers or {}).items()
                    if key.lower() in ('www-authenticate', 'retry-after')}
    if code == 'unauthorized':
        safe_headers.setdefault('WWW-Authenticate', 'Bearer')
    return JSONResponse({'error': {'code': code, 'message': MESSAGES[code], 'details': []},
                         'request_id': request.state.request_id}, status_code=status or STATUS[code], headers=safe_headers)


def register_errors(app):
    @app.exception_handler(DomainError)
    async def domain(request, exception):
        return response(request, exception.code)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exception):
        return response(request, 'validation_error')

    @app.exception_handler(HTTPException)
    async def http(request, exception):
        return response(request, CODES.get(exception.status_code, 'internal_error'),
                        status=exception.status_code, headers=exception.headers)

    @app.exception_handler(SQLAlchemyError)
    async def database(request, exception):
        return response(request, 'service_unavailable')
