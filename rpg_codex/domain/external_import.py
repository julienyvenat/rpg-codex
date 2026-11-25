"""External content becomes a reviewable draft, never imported authority."""
from __future__ import annotations

from hashlib import sha256
from html.parser import HTMLParser
import json
import re
import subprocess
import sys
from typing import Literal
from uuid import uuid5, NAMESPACE_URL

from pydantic import Field, ValidationError, model_validator

from .models import Entity, Universe
from .repository import DomainError
from .schemas import EditionId, EntityCreate, LocalId, StrictModel, UniverseCreate

MAX_TEXT = 250000
KINDS = ('location', 'npc', 'faction', 'item', 'ability', 'lore', 'scenario')
Kind = Literal['location', 'npc', 'faction', 'item', 'ability', 'lore', 'scenario']


class Entry(StrictModel):
    name: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=20000)
    type: Kind = 'lore'


class Draft(StrictModel):
    name: str = Field(min_length=1, max_length=300)
    edition_id: EditionId
    lang: Literal['en', 'fr'] = 'fr'
    source: str = Field(min_length=1, max_length=300)
    attribution: str = Field(min_length=1, max_length=1000)
    license: str = Field(min_length=1, max_length=1000)
    entries: list[Entry] = Field(min_length=1, max_length=200)

    @model_validator(mode='after')
    def bounded(self):
        if sum(len(e.body) + len(e.name) for e in self.entries) > MAX_TEXT:
            raise ValueError('Too much text')
        return self


def authorize(access, actor):
    access._actor(actor, 'write')
    if actor.token_use != 'user': raise DomainError('forbidden')
    access._current(actor)
    access._actor(actor, 'write')


class PageText(HTMLParser):
    """Text only; no scripts, styles, embeds, navigation or remote requests."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'footer'): self.hidden += 1
        if not self.hidden:
            if re.fullmatch('h[1-6]', tag): self.parts.append('\n\n# ')
            elif tag in ('p', 'div', 'section', 'article', 'br', 'li', 'tr'): self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'footer'):
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden and (re.fullmatch('h[1-6]', tag) or tag in ('p', 'div', 'section', 'article', 'li', 'tr')):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden: self.parts.append(data)


def sections(text):
    if not text.strip() or len(text) > MAX_TEXT: raise DomainError('external_source_too_large')
    rows, title, lines = [], 'Introduction', []
    def flush():
        body = '\n'.join(lines).strip()
        if body:
            # Split long sections explicitly, preserving all text.
            chunks = [body[i:i + 18000] for i in range(0, len(body), 18000)]
            rows.extend({'name': (title[:270] + (' · ' + str(i + 1) if len(chunks) > 1 else '')), 'body': chunk, 'type': 'lore'}
                        for i, chunk in enumerate(chunks))
    for line in text.splitlines():
        match = re.match(r'^\s*#{1,6}\s+(.+)', line)
        if match:
            flush(); title = match[1].strip(); lines = []
        else: lines.append(line)
    flush()
    if not rows or len(rows) > 200: raise DomainError('external_source_too_large')
    return rows


def json_load(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result: raise ValueError()
            result[key] = value
        return result
    try:
        return json.loads(data, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise DomainError('external_source_invalid') from None


def at(value, path):
    if not path: return value
    for key in path.split('.'):
        if not isinstance(value, dict) or key not in value: raise DomainError('external_mapping_invalid')
        value = value[key]
    return value


def structured(data, *, list_path='', name_key='name', body_key='description', type_key='type'):
    value = json_load(data)
    if list_path: value = at(value, list_path)
    elif isinstance(value, dict):
        for key in ('entries', 'entities', 'items', 'results'):
            if isinstance(value.get(key), list): value = value[key]; break
    if not isinstance(value, list) or not 0 < len(value) <= 200: raise DomainError('external_mapping_invalid')
    rows, warnings = [], []
    def text(v):
        if isinstance(v, str): return v
        if isinstance(v, dict) and set(v).issubset({'en', 'fr', 'text', 'content_lang'}):
            if any(child is not None and not isinstance(child, str) for child in v.values()):
                raise DomainError('external_mapping_invalid')
            return v.get('fr') or v.get('en') or v.get('text') or ''
        return json.dumps(v, ensure_ascii=False, indent=2)
    for i, item in enumerate(value):
        if not isinstance(item, dict): raise DomainError('external_mapping_invalid')
        name = text(at(item, name_key))
        body = text(at(item, body_key)) if body_key in item or '.' in body_key else text(item.get('body', item.get('text', item)))
        kind = item.get(type_key, 'lore')
        if kind not in KINDS:
            kind = 'lore'; warnings.append('Une catégorie non reconnue a été conservée comme Lore.')
        # Unmapped fields remain readable instead of silently losing source data.
        extra = {k: v for k, v in item.items() if k not in (name_key, body_key, type_key, 'body', 'text')}
        for key in (name_key, body_key):
            original = item.get(key)
            if isinstance(original, (dict, list)): extra[key] = original
        if extra: body += '\n\nDonnées complémentaires de la source :\n' + text(extra)
        for row in sections('# ' + name + '\n' + body):
            row['type'] = kind; rows.append(row)
    return rows, list(dict.fromkeys(warnings))


def extract(data, format, *, list_path='', name_key='name', body_key='description', type_key='type'):
    if not data or len(data) > 8 * 1024 * 1024: raise DomainError('external_source_too_large')
    warnings = []
    if format == 'pdf':
        if not data.startswith(b'%PDF-'): raise DomainError('external_source_invalid')
        try:
            result = subprocess.run([sys.executable, '-m', 'rpg_codex.core.pdf_extract'], input=data,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, check=True)
            pages = json.loads(result.stdout)
            rows = []
            for page in pages: rows.extend(sections('# ' + page['name'] + '\n' + page['body']))
        except (subprocess.SubprocessError, ValueError):
            raise DomainError('external_pdf_invalid') from None
        warnings.append('Extraction texte uniquement : vérifiez tableaux et mise en page. Les PDF scannés exigent une reconnaissance de texte préalable.')
    elif format == 'json':
        rows, warnings = structured(data, list_path=list_path, name_key=name_key, body_key=body_key, type_key=type_key)
    else:
        try: text = data.decode('utf-8-sig')
        except UnicodeError: raise DomainError('external_source_invalid') from None
        if format == 'html':
            parser = PageText(); parser.feed(text); text = ''.join(parser.parts)
        elif format not in ('text', 'markdown'): raise DomainError('external_source_invalid')
        rows = sections(text)
    try:
        entries = [Entry.model_validate(row) for row in rows]
        if len(entries) > 200 or sum(len(row.body) + len(row.name) for row in entries) > MAX_TEXT: raise ValueError()
    except (ValidationError, ValueError): raise DomainError('external_source_too_large') from None
    return {'entries': [e.model_dump() for e in entries], 'warnings': warnings + ['Rien n’est enregistré avant votre confirmation. Les fiches seront privées au MJ.']}


def commit(access, actor, draft, operation_id):
    """New private universe, all-or-nothing; retries never recreate or overwrite."""
    authorize(access, actor)
    try: draft = Draft.model_validate(draft.model_dump())
    except ValidationError: raise DomainError('validation_error') from None
    ident = 'universe/import-' + uuid5(NAMESPACE_URL, actor.sub + ':' + str(operation_id)).hex
    # Receipt fingerprint in the description avoids a schema migration. It is
    # private owner metadata, not a policy or an idempotency authorization token.
    digest = sha256(json.dumps(draft.model_dump(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    description = {draft.lang: 'Import externe · ' + draft.source + '\nEmpreinte : ' + digest}
    with access.repository.transaction() as session:
        existing = session.get(Universe, ident)
        if existing is not None:
            if existing.owner_sub != actor.sub or existing.description != {**{'en': None, 'fr': None}, **description}:
                raise DomainError('conflict')
            authorize(access, actor)
            return {'universe_id': ident, 'count': len(draft.entries), 'replayed': True}
        value = UniverseCreate(id=ident, owner_sub=actor.sub, edition_id=draft.edition_id,
                               name={draft.lang: draft.name}, description=description)
        access.create_universe(actor, value)
        for i, entry in enumerate(draft.entries):
            resource = EntityCreate(id=entry.type + '/import-' + str(i + 1), universe_id=ident,
                type=entry.type, name={draft.lang: entry.name}, body={draft.lang: entry.body}, visibility='gm',
                sources=[{'ref': draft.source, 'license': draft.license, 'attribution': draft.attribution,
                          'modifications': 'Import relu par le propriétaire', 'lang': draft.lang}])
            access.create_entity(actor, resource)
        authorize(access, actor)
    return {'universe_id': ident, 'count': len(draft.entries), 'replayed': False}
