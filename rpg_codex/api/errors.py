"""Sanitized errors shared by business, validation and framework exceptions."""
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from rpg_codex.core.observability import LOGGER
from rpg_codex.domain.repository import DomainError

CODES = {400: 'bad_request', 401: 'unauthorized', 403: 'forbidden', 404: 'not_found',
         405: 'bad_request', 409: 'conflict', 422: 'validation_error', 429: 'rate_limited',
         500: 'internal_error', 503: 'service_unavailable'}
STATUS = {value: key for key, value in CODES.items() if key != 405}
STATUS.update(external_source_invalid=422, external_source_too_large=413, external_source_unavailable=503, external_mapping_invalid=422, external_pdf_invalid=422,
              map_image_invalid=422, map_too_large=413, map_package_invalid=422, map_generation_pending=503,
              wall_detection_unavailable=503, wall_detection_busy=503, token_unavailable=503,
              assistant_unavailable=503, lyrics_touch_a_line=409, member_key_rejected=422, member_rate_limited=429, assistant_busy=429)
MESSAGES = {'bad_request': 'Invalid request', 'unauthorized': 'Authentication required',
            'forbidden': 'Access denied', 'not_found': 'Resource not found', 'conflict': 'Revision or resource conflict',
            'validation_error': 'Invalid input', 'rate_limited': 'Request limit reached',
            'external_source_invalid': 'Unsupported or invalid external source', 'external_source_too_large': 'External source exceeds import limits', 'external_source_unavailable': 'External source unavailable', 'external_mapping_invalid': 'JSON mapping does not match the source', 'external_pdf_invalid': 'PDF text extraction failed',
            'map_image_invalid': 'Map image, Foundry scene or Universal VTT file is invalid', 'map_too_large': 'Map image exceeds import limits',
            'map_package_invalid': '3D map package is incomplete or invalid; the previous map is kept',
            'map_generation_pending': 'Map generation still running; retry the same request',
            'wall_detection_unavailable': 'Wall detection unavailable: the local computing PC is off, missing or needs an update; draw the walls or retry later',
            'token_unavailable': 'Token cutout unavailable: the local computing PC is off, missing or needs an update; retry later or upload your own token',
            'wall_detection_busy': 'Wall detection busy: the local computing PC is generating media; retry in a few minutes',
            'assistant_unavailable': 'Studio assistant unavailable', 'lyrics_touch_a_line': 'These lyrics touch a line of the table safety tools; ask another writing', 'member_key_rejected': 'Your AI provider refused the key or the model',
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


def log_failure(request, status, code, exception):
    """Une réponse 5xx laisse sa cause dans les journaux : l'endroit du code qui l'a levée (module:fonction) et le type de
    l'exception d'origine, jamais leurs messages ni les valeurs reçues."""
    if status < 500:
        return
    while isinstance(exception, DomainError) and isinstance(exception.__cause__ or exception.__context__, DomainError):
        exception = exception.__cause__ or exception.__context__  # DomainError ré-emballée : la plus profonde dit où
    origin, trace = None, exception.__traceback__
    while trace is not None:
        module = trace.tb_frame.f_globals.get('__name__', '')
        if module.startswith('rpg_codex.'):
            origin = f'{module}:{trace.tb_frame.f_code.co_name}'
        trace = trace.tb_next
    # DomainError habille l'échec d'origine (`raise … from None` garde __context__) ; sinon l'exception est la cause.
    cause = (exception.__cause__ or exception.__context__) if isinstance(exception, DomainError) else exception
    LOGGER.warning('Service error', extra={'event': 'service_error', 'request_id': request.state.request_id,
                                           'status': status, 'code': code, 'origin': origin,
                                           'cause': type(cause).__name__ if cause is not None else None})


def register_errors(app):
    @app.exception_handler(DomainError)
    async def domain(request, exception):
        result = response(request, exception.code)
        log_failure(request, result.status_code, exception.code, exception)
        return result

    @app.exception_handler(RequestValidationError)
    async def validation(request, exception):
        return response(request, 'validation_error')

    @app.exception_handler(HTTPException)
    async def http(request, exception):
        return response(request, CODES.get(exception.status_code, 'internal_error'),
                        status=exception.status_code, headers=exception.headers)

    @app.exception_handler(SQLAlchemyError)
    async def database(request, exception):
        log_failure(request, 503, 'service_unavailable', exception)
        return response(request, 'service_unavailable')
