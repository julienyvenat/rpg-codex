"""MCP transports adapt the same sealed-actor policies as REST."""
from __future__ import annotations

import json
import os
from typing import Annotated, Literal
from uuid import UUID, uuid4

from jsonschema import Draft202012Validator
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from rpg_kit.secrets import read_token_file
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from rpg_codex.api.errors import MESSAGES, STATUS
from rpg_codex.api.routes import entity_input
from rpg_codex.api.schemas import CampaignRef, EntityInput, Lang, Page, ResourceView, RevelationView, SearchPage
from rpg_codex.config import Settings
from rpg_codex.core.auth import IdentityVerifier
from rpg_codex.core.observability import LOGGER, REQUEST_ID
from rpg_codex.core.runtime import DomainRuntime
from rpg_codex.core.sso import SSOSettings
from rpg_codex.domain.archive import canonical
from rpg_codex.domain.house_rules import HouseRuleCreate, HouseRuleDecision, HouseRuleId
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import EntityPatch, EntityType, LocalId

Limit = Annotated[int, Field(strict=True, ge=1, le=200)]
Offset = Annotated[int, Field(strict=True, ge=0)]
Query = Annotated[str, Field(min_length=1, max_length=1000)]
View = Literal['gm', 'player']  # 'player' : projection joueur de la campagne ; réduit les droits, ne les étend jamais
Tags = list[Annotated[str, Field(min_length=1, max_length=100)]]
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
UPDATE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
REVEAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


class ServiceInfo(BaseModel):
    service: str
    version: str


class LocationResult(BaseModel):
    location: ResourceView
    relations: Page


class HouseRuleResult(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    target: str
    mode: str
    status: str
    revision: int


class HouseRulePage(BaseModel):
    model_config = ConfigDict(extra='allow')
    items: list[HouseRuleResult]
    total: int


class HouseRulesContext(BaseModel):
    universe_id: str
    edition_id: str
    house_rules: list[dict]
    sha256: str


class SceneResult(BaseModel):
    scene: ResourceView
    encounters: Page
    clues: Page


def structured(value, *, error=False):
    data = canonical(value)
    return CallToolResult(content=[TextContent(type='text', text=json.dumps(data, ensure_ascii=False))],
                          structured_content=data, is_error=error)


def tool_error(code):
    code = code if code in STATUS else 'internal_error'
    return structured({'error': {'code': code, 'message': MESSAGES[code], 'details': []},
                       'request_id': REQUEST_ID.get() or str(uuid4())}, error=True)


class SafeMCPServer(MCPServer):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema['additionalProperties'] = False
        return tools

    async def call_tool(self, name, arguments, context=None):
        headers = {key.lower(): value for key, value in (context.headers or {}).items()} if context is not None else {}
        try:
            request_id = str(UUID(headers.get('x-request-id', '')))
        except (ValueError, TypeError):
            request_id = REQUEST_ID.get() or str(uuid4())
        token = REQUEST_ID.set(request_id)
        status = 'ok'
        try:
            tools = {tool.name: tool for tool in await self.list_tools()}
            if name not in tools:
                status = 'not_found'
                return tool_error(status)
            if not isinstance(arguments, dict) or not Draft202012Validator(tools[name].input_schema).is_valid(arguments):
                status = 'validation_error'
                return tool_error(status)
            result = await super().call_tool(name, arguments, context)
            if isinstance(result, CallToolResult) and result.is_error:
                status = result.structured_content.get('error', {}).get('code', 'internal_error')
            return result
        except DomainError as exception:
            status = exception.code
            return tool_error(status)
        except (ToolError, ValidationError):
            status = 'validation_error'
            return tool_error(status)
        except SQLAlchemyError:
            status = 'service_unavailable'
            return tool_error(status)
        except Exception:
            status = 'internal_error'
            return tool_error(status)
        finally:
            # Never log supplied/unknown tool names or arguments.
            LOGGER.info('MCP invocation completed', extra={'event': 'mcp_tool', 'request_id': request_id,
                        'tool': name if name in ('service_info', 'search_lore', 'get_location', 'get_npc', 'get_ability', 'get_scene',
                                                'list_scenes', 'reveal', 'create_entity', 'update_entity', 'list_house_rules',
                                                'get_house_rules_context', 'propose_house_rule', 'decide_house_rule') else 'unknown',
                        'status': status})
            REQUEST_ID.reset(token)


def create_mcp(settings=None, *, transport='stdio', identity=None, access_provider=None, token_file=None) -> MCPServer:
    if transport not in ('stdio', 'http'):
        raise ValueError('Unsupported MCP transport')
    settings = settings or Settings.from_env()
    identity = identity or IdentityVerifier(settings)
    runtime = None
    if access_provider is None:
        runtime = DomainRuntime(settings, hub_origin=SSOSettings.from_env('codex', settings).hub_origin)
        access_provider = runtime.get
    server = SafeMCPServer('rpg-codex', instructions='Codex partagé : lecture selon campagne/rôle ; mutations avec scopes explicites.')
    server.domain_runtime = runtime

    def caller(ctx):
        try:
            if transport == 'http':
                headers = {key.lower(): value for key, value in (ctx.headers or {}).items()}
                authorization = headers.get('authorization', '')
                scheme, _, value = authorization.partition(' ')
                if scheme.lower() != 'bearer' or not value:
                    raise ValueError()
            else:
                value = read_token_file(token_file or os.environ.get('RPG_TOKEN_FILE'))
            return identity.actor(value)
        except Exception:
            raise DomainError('unauthorized') from None

    async def invoke(ctx, operation, view='gm'):
        def execute():
            # SDK wraps exceptions raised by a tool in ToolError. Return domain
            # envelopes here to preserve their precise code through that boundary.
            try:
                who = caller(ctx)
                service = access_provider()
                if view == 'player':
                    service = service.as_player_view()
                return structured(operation(service, who))
            except DomainError as exception:
                return tool_error(exception.code)
            except ValidationError:
                return tool_error('validation_error')
            except SQLAlchemyError:
                return tool_error('service_unavailable')
            except Exception:
                return tool_error('internal_error')
        return await run_in_threadpool(execute)

    @server.tool(description='Diagnostic public de disponibilité et version. Ne prouve aucun accès à un univers.', annotations=READ)
    def service_info() -> ServiceInfo:
        return structured({'service': 'rpg-codex', 'version': '0.1.0'})

    @server.tool(description='Chercher le lore visible dans un univers/campagne. Modes text/semantic explicites, lang en/fr, filtres et pagination  ; view=player sert la projection joueur (réduit les droits, jamais plus) ; aucune écriture.', annotations=READ)
    async def search_lore(universe_id: LocalId, q: Query, ctx: Context, mode: Literal['text', 'semantic'] = 'text',
                          campaign_ref: CampaignRef | None = None, lang: Lang = 'en', types: list[EntityType] | None = None,
                          tags: Tags | None = None, limit: Limit = 20, offset: Offset = 0, view: View = 'gm') -> SearchPage:
        return await invoke(ctx, lambda service, who: service.search(who, universe_id, q, mode=mode, campaign_ref=campaign_ref,
            lang=lang, types=types, tags=tags, limit=limit, offset=offset), view=view)

    @server.tool(description='Lire un lieu location/... et ses relations visibles. Pagination des liens autorisés, langue en/fr, campagne pour joueurs/IA  ; view=player sert la projection joueur (réduit les droits, jamais plus) ; aucune écriture.', annotations=READ)
    async def get_location(universe_id: LocalId, location_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                           lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0, view: View = 'gm') -> LocationResult:
        def read(service, who):
            if not location_id.startswith('location/'):
                raise DomainError('validation_error')
            with service.repository.transaction():
                location = service.get_entity(who, universe_id, location_id, campaign_ref=campaign_ref, lang=lang)
                # A projected endpoint must remain visible; hidden relation fields never match.
                outgoing = service.list_relations(who, universe_id, campaign_ref=campaign_ref, lang=lang, source_id=location_id, limit=200)
                incoming = service.list_relations(who, universe_id, campaign_ref=campaign_ref, lang=lang, target_id=location_id, limit=200)
                # Fetch every authorized page before the final combined pagination.
                values = {row['id']: row for page in (outgoing, incoming) for row in page['items']}
                for field, page in (('source_id', outgoing), ('target_id', incoming)):
                    for start in range(200, page['total'], 200):
                        extra = service.list_relations(who, universe_id, campaign_ref=campaign_ref, lang=lang, limit=200,
                                                       offset=start, **{field: location_id})
                        values.update({row['id']: row for row in extra['items']})
                return {'location': location, 'relations': service._page([values[key] for key in sorted(values)], limit, offset, lang)}
        return await invoke(ctx, read, view=view)

    @server.tool(description='Lire un PNJ npc/... avec statistiques rules résolues seulement si référence/champs visibles et attribution exacte. Langue/campagne  ; view=player sert la projection joueur (réduit les droits, jamais plus) ; aucune écriture.', annotations=READ)
    async def get_npc(universe_id: LocalId, npc_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                      lang: Lang = 'en', view: View = 'gm') -> ResourceView:
        return await invoke(ctx, lambda service, who: service.get_npc(who, universe_id, npc_id, campaign_ref=campaign_ref, lang=lang), view=view)

    @server.tool(description='Lire une capacité d’univers ability/... (texte descriptif localisé, coût/usages, prérequis) selon visibilité et campagne ; view=player sert la projection joueur (jamais plus que les droits) ; aucun moteur d’effet ; aucune écriture.', annotations=READ)
    async def get_ability(universe_id: LocalId, ability_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                          lang: Lang = 'en', view: View = 'gm') -> ResourceView:
        return await invoke(ctx, lambda service, who: service.get_ability(who, universe_id, ability_id, campaign_ref=campaign_ref, lang=lang), view=view)

    @server.tool(description='Lire une scène scene/... et ses rencontres/indices visibles ordonnés. Pagination indépendante de chaque collection, campagne/langue  ; view=player sert la projection joueur (réduit les droits, jamais plus) ; aucune écriture.', annotations=READ)
    async def get_scene(universe_id: LocalId, scene_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                        lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0, view: View = 'gm') -> SceneResult:
        def read(service, who):
            if not scene_id.startswith('scene/'):
                raise DomainError('validation_error')
            with service.repository.transaction():
                scene = service.get_entity(who, universe_id, scene_id, campaign_ref=campaign_ref, lang=lang)
                return {'scene': scene, **{plural: service.list_children(who, universe_id, scene_id, kind,
                    campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset)
                    for kind, plural in (('encounter', 'encounters'), ('clue', 'clues'))}}
        return await invoke(ctx, read, view=view)

    @server.tool(description='Lister les scènes autorisées d’un scenario/..., act/... optionnel. Ordre acte/scène/id, total filtré, lang en/fr et pagination  ; view=player sert la projection joueur (réduit les droits, jamais plus) ; aucune écriture.', annotations=READ)
    async def list_scenes(universe_id: LocalId, scenario_id: LocalId, ctx: Context, act_id: LocalId | None = None,
                          campaign_ref: CampaignRef | None = None, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0, view: View = 'gm') -> Page:
        return await invoke(ctx, lambda service, who: service.list_scenes(who, universe_id, scenario_id, act_id=act_id,
            campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset), view=view)

    @server.tool(description='Révéler à une campagne la présence, tous champs éligibles ou un champ explicite. Écriture scope codex:reveal et membership MJ actuel ; plafonds de visibilité conservés.', annotations=REVEAL)
    async def reveal(universe_id: LocalId, resource_id: LocalId, campaign_ref: CampaignRef,
                     scope: Literal['presence', 'field', 'all_fields'], ctx: Context,
                     field_path: Annotated[str | None, Field(max_length=300)] = None) -> RevelationView:
        return await invoke(ctx, lambda service, who: service.reveal(who, universe_id, resource_id, campaign_ref,
            scope=scope, field_path=field_path))

    @server.tool(description='Créer une entité avec schéma discriminé complet et univers identique. Écriture codex:write, droits et rules validés ; visibilité MJ par défaut.', annotations=WRITE)
    async def create_entity(universe_id: LocalId, entity: EntityInput, ctx: Context,
                            campaign_ref: CampaignRef | None = None) -> ResourceView:
        def write(service, who):
            value = entity_input(entity)
            if value.universe_id != universe_id:
                raise DomainError('validation_error')
            return service.create_entity(who, value, campaign_ref=campaign_ref)
        return await invoke(ctx, write)

    @server.tool(description='Modifier une entité id/type avec patch typé et expected_revision. Écriture codex:write ; révision obsolète conflict, identité/type/univers immuables.', annotations=UPDATE)
    async def update_entity(universe_id: LocalId, entity_id: LocalId, patch: EntityPatch, ctx: Context,
                            campaign_ref: CampaignRef | None = None) -> ResourceView:
        return await invoke(ctx, lambda service, who: service.update_entity(who, universe_id, entity_id, patch, campaign_ref=campaign_ref))

    @server.tool(description='Lister les règles maison d’un univers (lot 8 du moteur de règles) : cible, mode replace/extend/add, recette en briques, statut et historique. Lecture MJ ou service autorisé ; aucune écriture.', annotations=READ)
    async def list_house_rules(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                               status: Literal['proposed', 'validated', 'rejected', 'superseded', 'withdrawn'] | None = None,
                               limit: Limit = 50, offset: Offset = 0) -> HouseRulePage:
        return await invoke(ctx, lambda service, who: service.list_house_rules(who, universe_id, campaign_ref=campaign_ref,
            status=status, limit=limit, offset=offset))

    @server.tool(description='Règles maison VALIDÉES de l’univers, au format `context.house_rules` de rpg-rules (à joindre à chaque requête de résolution de cet univers). Lecture MJ ou service autorisé ; aucune écriture.', annotations=READ)
    async def get_house_rules_context(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None) -> HouseRulesContext:
        return await invoke(ctx, lambda service, who: service.house_rules_context(who, universe_id, campaign_ref=campaign_ref))

    @server.tool(description='Proposer une règle maison (statut proposed) : elle ne s’applique pas tant que le MJ de l’univers ne l’a pas validée. Écriture codex:write.', annotations=WRITE)
    async def propose_house_rule(universe_id: LocalId, rule: HouseRuleCreate, ctx: Context,
                                 campaign_ref: CampaignRef | None = None) -> HouseRuleResult:
        return await invoke(ctx, lambda service, who: service.propose_house_rule(who, universe_id, rule, campaign_ref=campaign_ref))

    @server.tool(description='Valider, refuser ou retirer une règle maison. Réservé au MJ de l’univers (propriétaire, jeton utilisateur) ; expected_revision obligatoire.', annotations=UPDATE)
    async def decide_house_rule(universe_id: LocalId, rule_id: HouseRuleId, decision: HouseRuleDecision, ctx: Context) -> HouseRuleResult:
        return await invoke(ctx, lambda service, who: service.decide_house_rule(who, universe_id, rule_id, decision))

    return server
