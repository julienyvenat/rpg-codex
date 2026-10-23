"""Authenticated acquisition, editable preview and explicit atomic confirmation."""
import asyncio
from threading import BoundedSemaphore
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from rpg_codex.core import external
from rpg_codex.domain.external_import import Draft, authorize, commit, extract, json_load
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import StrictModel
from .dependencies import access, actor, strict_query

router = APIRouter(prefix='/api/v1/external-import', dependencies=[Depends(strict_query)])
Who = Annotated[object, Depends(actor)]
Access = Annotated[object, Depends(access)]
Format = Literal['text', 'markdown', 'html', 'json', 'pdf']
slots = BoundedSemaphore(2)


class Remote(StrictModel):
    url: str = Field(min_length=1, max_length=2048)
    bearer: str = Field(default='', max_length=4096, repr=False)
    format: Literal['auto', 'text', 'markdown', 'html', 'json', 'pdf'] = 'auto'
    list_path: str = Field(default='', max_length=100)
    name_key: str = Field(default='name', max_length=100)
    body_key: str = Field(default='description', max_length=100)
    type_key: str = Field(default='type', max_length=100)
    mcp_uri: str | None = Field(default=None, min_length=1, max_length=2048)


class Confirmation(StrictModel):
    operation_id: UUID = Field(strict=False)
    draft: Draft


async def read(request, limit):
    try: return await asyncio.wait_for(_read(request, limit), timeout=20)
    except asyncio.TimeoutError: raise DomainError('external_source_unavailable') from None


async def _read(request, limit):
    result = bytearray()
    async for chunk in request.stream():
        if len(result) + len(chunk) > limit: raise DomainError('external_source_too_large')
        result.extend(chunk)
    return bytes(result)


async def parsed(request, schema):
    try: return schema.model_validate(json_load(await read(request, 2 * 1024 * 1024)))
    except ValidationError: raise DomainError('validation_error') from None


def remote_preview(service, who, value, mcp):
    authorize(service, who)
    if mcp:
        result = external.mcp_read(value.url, uri=value.mcp_uri, bearer=value.bearer, authorize=lambda: authorize(service, who))
        if value.mcp_uri is None:
            authorize(service, who)
            return result
        data, mime = result['text'].encode(), result['mime']
        ref = external.source_ref(value.url)
    else:
        data, mime, _, final = external.fetch(value.url, bearer=value.bearer, authorize=lambda: authorize(service, who))
        ref = external.source_ref(final)
    format = value.format
    if format == 'auto':
        format = {'application/json': 'json', 'text/html': 'html', 'application/pdf': 'pdf',
                  'text/plain': 'text', 'text/markdown': 'markdown'}.get(mime)
        if format is None: raise DomainError('external_source_invalid')
    authorize(service, who)
    result = extract(data, format, list_path=value.list_path, name_key=value.name_key,
                     body_key=value.body_key, type_key=value.type_key)
    authorize(service, who)
    return {**result, 'source': ref}


@router.post('/file-preview')
async def file_preview(request: Request, who: Who, service: Access, format: Format,
                       list_path: Annotated[str, Query(max_length=100)] = '',
                       name_key: Annotated[str, Query(max_length=100)] = 'name',
                       body_key: Annotated[str, Query(max_length=100)] = 'description',
                       type_key: Annotated[str, Query(max_length=100)] = 'type'):
    await run_in_threadpool(authorize, service, who)
    if not slots.acquire(blocking=False): raise DomainError('rate_limited')
    try:
        data = await read(request, external.MAX_BYTES)
        await run_in_threadpool(authorize, service, who)
        result = await run_in_threadpool(extract, data, format, list_path=list_path, name_key=name_key,
                                         body_key=body_key, type_key=type_key)
        await run_in_threadpool(authorize, service, who)
        return result
    finally: slots.release()


@router.post('/url-preview')
async def url_preview(request: Request, who: Who, service: Access):
    return await remote(request, who, service, False)


@router.post('/mcp-preview')
async def mcp_preview(request: Request, who: Who, service: Access):
    return await remote(request, who, service, True)


async def remote(request, who, service, mcp):
    await run_in_threadpool(authorize, service, who)
    if not slots.acquire(blocking=False): raise DomainError('rate_limited')
    try:
        value = await parsed(request, Remote)
        return await run_in_threadpool(remote_preview, service, who, value, mcp)
    finally: slots.release()


@router.post('/confirm', status_code=201)
async def confirm(request: Request, who: Who, service: Access):
    await run_in_threadpool(authorize, service, who)
    if not slots.acquire(blocking=False): raise DomainError('rate_limited')
    try:
        value = await parsed(request, Confirmation)
        return await run_in_threadpool(commit, service, who, value.draft, value.operation_id)
    finally: slots.release()
