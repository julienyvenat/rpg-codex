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
from rpg_codex.api.schemas import (CampaignRef, EntityInput, Lang, Page, ResourceView, RevelationView, SearchPage,
                                   WorldEventProposal)
from rpg_codex.config import Settings
from rpg_codex.core.auth import IdentityVerifier
from rpg_codex.core.observability import CONTEXT, LOGGER, begin, current_request_id
from rpg_codex.core.runtime import DomainRuntime
from rpg_codex.core.sso import SSOSettings
from rpg_codex.domain.archive import canonical
from rpg_codex.domain.authoring import schema_details, schema_names, validation_details
from rpg_codex.domain.house_rules import HouseRuleCreate, HouseRuleDecision, HouseRuleId
from rpg_codex.domain.music import MusicRequestCreate, SongLyrics
from rpg_codex.domain.random_tables import RandomTableCreate, RandomTablePatch, RandomTableProposal, TableId
from rpg_codex.domain.identities import IdentityPatch, IdentityProposal, LinesSubmit
from rpg_codex.domain.interface_theme import TITLE_FONTS
from rpg_codex.domain.art_direction import ArtDirectionProposal, ArtDirectionSet, ImagesPart, InterfacePart, SoundPart, StyleText, VoicePart
from rpg_codex.domain.visual_effects import MAX_ELEMENTS, Color, EffectElement, EffectOverride, EffectsStyle, Family, Render, Theme
from rpg_codex.domain.pending import UndoRequest
from rpg_codex.domain.preparation import ImprovisationMark, ImprovisedElementCreate, PreparationSubmit, UsageRecord
from rpg_codex.domain.tasks import TaskLaunch, TaskReport
from rpg_codex.domain.maps3d import FallbackMap, Map3DImport, Map3DOptions
from rpg_codex.domain.maps import (AreasUpdate, FoundryImport, KnowledgeSet, MapGenerate, MapId, MapImport, MapPatch,
                                   PlacesUpdate, UvttImport, WallsUpdate)
from rpg_codex.domain.repository import RELATION_TYPES, DomainError, detail
from rpg_codex.domain.schemas import (DATA_SCHEMAS, EditionId, EntityPatch, EntityType, LocalId, Localized,
                                      RelationCreate, RelationPatch, ReorderRequest, RulesSystemName, Source, UniverseCreate,
                                      UniversePatch)

FONTS = ', '.join(TITLE_FONTS)  # polices de titres admises (direction artistique, lot 6)

Limit = Annotated[int, Field(strict=True, ge=1, le=200)]
Offset = Annotated[int, Field(strict=True, ge=0)]
Query = Annotated[str, Field(min_length=1, max_length=1000)]
View = Literal['gm', 'player']  # 'player' : projection joueur de la campagne ; réduit les droits, ne les étend jamais
Tags = list[Annotated[str, Field(min_length=1, max_length=100)]]
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
UPDATE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
REVEAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
DELETE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
# Identifiant de la conversation de l'IA, enregistré dans la provenance des écritures (UC-9).
ConversationId = Annotated[str, Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$')]
Revision = Annotated[int, Field(strict=True, ge=1)]
TaskKind = Literal['npc_portrait', 'npc_voice', 'location_image', 'npc_lines', 'creature_cry', 'random_tables',
                   'art_direction']
IdentityOwner = Annotated[str, Field(pattern=r'^(npc|monster)/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=200)]
# Outils d'écriture du créateur (lot 0) : leurs erreurs de validation et de conflit portent des détails exploitables par
# une IA (chemin, problème, correction). Les autres outils gardent l'enveloppe scellée (details vide).
AUTHORING = frozenset({'get_authoring_schema', 'list_my_universes', 'create_universe', 'get_universe', 'update_universe', 'list_entities',
                       'get_entity', 'create_entity', 'update_entity', 'delete_entity', 'create_relation', 'update_relation',
                       'delete_relation', 'reorder_children', 'get_provenance',
                       # Tableau de bord, avant / après et annulation (lots 3 et 5)
                       'get_universe_dashboard', 'list_pending_changes', 'list_conversation_writes', 'undo_conversation_writes',
                       # Lots 6 et 8 : cartes, lieux placés, système de règles absent puis rattaché.
                       'list_rule_editions', 'attach_rules_system', 'list_maps', 'get_map', 'generate_map', 'import_map',
                       'import_foundry_scene', 'place_locations', 'update_map', 'delete_map',
                       # CDC Murs, portes, vision et éclairage, lot 0 : murs et lumières des cartes, import Universal VTT.
                       'set_map_walls', 'import_universal_vtt',
                       # CDC Carte du monde et voyages, lot 0 : zones des cartes (terres, régions, carte qu'elles ouvrent).
                       'set_map_areas',
                       # CDC Décors et cartes de combat en 3D, lot 1 : paquet exporté par le kit Blender.
                       'import_map_3d',
                       # Même lot, YVE-557 : adresse d'envoi à usage unique du zip (la passerelle borne ses requêtes à 256 Kio).
                       'request_map_3d_upload', 'get_map_3d_upload'})
DETAILED = ('validation_error', 'conflict', 'not_found', 'map_image_invalid', 'map_package_invalid')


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


class RandomTableResult(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    category: str
    origin: str
    status: str
    revision: int


class RandomTablePage(BaseModel):
    model_config = ConfigDict(extra='allow')
    items: list[RandomTableResult]
    total: int


class RandomTableRulesContext(BaseModel):
    universe_id: str
    edition_id: str
    table: dict
    tables: list[dict]


class HouseRulesContext(BaseModel):
    universe_id: str
    edition_id: str
    house_rules: list[dict]
    sha256: str


class AuthoringSchema(BaseModel):
    entity_types: dict[str, str]
    relation_kinds: dict[str, dict[str, list[str]]]
    schemas: dict[str, dict]
    conventions: list[str]


class MyUniverses(BaseModel):
    model_config = ConfigDict(extra='allow')
    items: list[dict]
    total: int
    lang: str


class DeleteResult(BaseModel):
    deleted: str | None
    # Suppression d'un élément corrigé à la main : en attente du choix du créateur (UC-8), rien n'est supprimé.
    pending_change: dict | None = None


class ReorderResult(BaseModel):
    items: list[ResourceView]


class EditionChoice(BaseModel):
    id: str
    name: str
    text_only: bool


class RuleEditions(BaseModel):
    items: list[EditionChoice]
    text_only_edition: str
    lang: str


class AttachResult(BaseModel):
    universe: ResourceView
    previous_rules_system: str | None
    to_link: list[dict]
    # Univers corrigé à la main : le rattachement attend le choix du créateur (UC-8), rien n'est changé.
    pending_change: dict | None = None


class MapUploadView(BaseModel):
    model_config = ConfigDict(extra='allow')
    upload_id: str
    universe_id: str
    state: str
    expires_at: str


class MapView(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    universe_id: str
    source: str
    visibility: str
    world: bool
    width: int
    height: int
    revision: int
    image_url: str
    places: list[dict]


class MapPage(BaseModel):
    items: list[MapView]
    total: int
    limit: int
    offset: int
    lang: str


class ProvenanceResult(BaseModel):
    universe_id: str
    resource_id: str
    provenance: dict | None


AUTHORING_CONVENTIONS = [
    'Ids: `type/slug` (slug = lowercase letters, digits, hyphens), unique in the universe and never reused, even after a delete.',
    'Texts are {"en": ..., "fr": ...}; give both languages when you can, null for a missing one.',
    'Visibility is "gm" by default; set visibility "players" and field_visibility to let a campaign reveal an element.',
    'Create referenced elements first (location before the race that lives there, race before its NPCs, scenario > act > scene).',
    'Every update or delete needs expected_revision from your last read; on `conflict`, read again, merge, retry.',
    'Each call writes one element atomically; a refused call changes nothing. Read error.details to fix and retry.',
    'Pass the same conversation_id on every write of a chat: the creator can then undo the last writes of that conversation.',
    'An element corrected by hand is never overwritten: your update or delete comes back with `pending_change` and waits '
    'for the creator in the Studio (before / after). Do not retry it.',
    'After each step, read get_universe_dashboard and tell the creator its summary and its important gaps.',
    'Rules system: ask it first (list_rule_editions). If it is not on the platform, create the universe with edition_id '
    '"text-only" and name the system in rules_system (e.g. "Starfinder"): the table then refers every action to the GM. '
    'When the system is added later, the codex attaches it as soon as rpg-rules publishes it (attach_rules_system does it by '
    'hand), then link NPCs and items to its rules.',
    'Ask which systems the universe is played with: edition_id is the one its rules references use, editions lists them '
    'all (edition_id included); each campaign picks one of them when it is created and keeps it.',
    'Maps: generate_map (from the discussion), import_map (PNG/JPEG/WebP in base64) or import_foundry_scene (Foundry VTT '
    'scene export + its background image). Place existing locations with fractions x, y in [0, 1] of the image '
    '(0, 0 = top left) via place_locations; world=true marks the world map shown by the table.',
    'World map: one map per universe has level "world" (top-down, everything all players know from the start); region maps '
    '(level "region", oblique painted view) and place maps (level "place"). set_map_areas draws areas on a map (closed '
    'contour, name, location_id of the region it shows, map_id of the more detailed map it opens on click: world → region '
    '→ place, one parent area per map; known=true for lands everyone knows at the start; unknown lands stay hidden and '
    'veiled for players). place_locations accepts known=true for places everyone knows at the start; other places stay '
    'secret until revealed, heard or visited in a campaign.',
    'Walls: import_foundry_scene and import_universal_vtt (Dungeondraft, Dungeon Alchemist) bring walls, doors and lights; '
    'origin.import_report lists what was ignored. set_map_walls replaces walls (wall blocks sight and movement, window '
    'movement only, door open/closed/locked; secret and dc are GM only), lights (bright and dim radii in feet) and/or '
    'difficult_terrain (mud, scree: closed contours, cost from the universe rules), elevation_zones (cliff, platform, '
    'balcony, roof: closed contour + height in metres, 1 cell = 1.5 m) and wall_height (default wall height in metres, 3 '
    'if unset; a wall may carry its own height, e.g. 1 for a palisade).',
]


class OpenResult(BaseModel):
    model_config = ConfigDict(extra='allow')


class SceneResult(BaseModel):
    scene: ResourceView
    encounters: Page
    clues: Page


def structured(value, *, error=False):
    data = canonical(value)
    return CallToolResult(content=[TextContent(type='text', text=json.dumps(data, ensure_ascii=False))],
                          structured_content=data, is_error=error)


def tool_error(code, details=()):
    code = code if code in STATUS else 'internal_error'
    details = list(details) if code in DETAILED else []
    return structured({'error': {'code': code, 'message': MESSAGES[code], 'details': details},
                       'request_id': current_request_id() or str(uuid4())}, error=True)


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
            request_id = current_request_id() or str(uuid4())
        # stdio (or a task outside the HTTP request): each tool invocation opens its own action context.
        token = None if current_request_id() == request_id else begin(request_id)
        status = 'ok'
        try:
            tools = {tool.name: tool for tool in await self.list_tools()}
            if name not in tools:
                status = 'not_found'
                return tool_error(status)
            validator = Draft202012Validator(tools[name].input_schema)
            if not isinstance(arguments, dict) or not validator.is_valid(arguments):
                status = 'validation_error'
                return tool_error(status, self.argument_details(name, validator, arguments) if name in AUTHORING else ())
            result = await super().call_tool(name, arguments, context)
            if isinstance(result, CallToolResult) and result.is_error:
                status = result.structured_content.get('error', {}).get('code', 'internal_error')
            return result
        except DomainError as exception:
            status = exception.code
            return tool_error(status)
        except (ToolError, ValidationError):
            status = 'validation_error'
            if name in AUTHORING and isinstance(arguments, dict):
                return tool_error(status, self.argument_details(name, Draft202012Validator(tools[name].input_schema), arguments))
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
                        'tool': name if self._tool_manager.get_tool(name) is not None else 'unknown',
                        'status': status})
            if token is not None:
                CONTEXT.reset(token)

    def argument_details(self, name, validator, arguments):
        if not isinstance(arguments, dict):
            return [{'path': '', 'issue': 'type', 'message': 'Arguments must be a JSON object.'}]
        details = []
        try:
            self._tool_manager.get_tool(name).fn_metadata.arg_model.model_validate(arguments)
        except ValidationError as error:
            details = validation_details(error, known=schema_names(validator.schema))
        return details or schema_details(validator, arguments)


def create_mcp(settings=None, *, transport='stdio', identity=None, access_provider=None, token_file=None,
               public_origin=None) -> MCPServer:
    if transport not in ('stdio', 'http'):
        raise ValueError('Unsupported MCP transport')
    settings = settings or Settings.from_env()
    public_origin = public_origin or SSOSettings.from_env('codex', settings).ui_origin  # adresses d'envoi des cartes 3D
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

    async def invoke(ctx, operation, view='gm', *, authoring=False, conversation_id=None):
        def execute():
            # SDK wraps exceptions raised by a tool in ToolError. Return domain
            # envelopes here to preserve their precise code through that boundary.
            try:
                who = caller(ctx)
                service = access_provider()
                if view == 'player':
                    service = service.as_player_view()
                if authoring:
                    service = service.as_author('ai', conversation_id)
                return structured(operation(service, who))
            except DomainError as exception:
                return tool_error(exception.code, exception.details if authoring else ())
            except ValidationError as exception:
                return tool_error('validation_error', validation_details(exception) if authoring else ())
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

    @server.tool(description='Noter qu’un lieu location/... est entendu (heard : nom et emplacement approximatif sur les cartes) ou visité (visited : nom et position exacte) par le groupe de la campagne, ou l’oublier (none). Univers de base de la carte ; scope codex:reveal et membership MJ actuel.', annotations=REVEAL)
    async def set_place_knowledge(universe_id: LocalId, location_id: LocalId, campaign_ref: CampaignRef,
                                  state: Literal['heard', 'visited', 'none'], ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.set_place_knowledge(who, universe_id, location_id,
            KnowledgeSet(state=state), campaign_ref=campaign_ref))

    # ---- Monde partagé entre campagnes (CDC « Partage d'univers », lot 3 : PU-9, PU-10) ----
    # Le MJ IA de la campagne (jeton de service délégué) lit les nouvelles du monde en début de séance et propose les
    # événements marquants tirés de la mémoire de campagne ; seul le MJ humain les rend officiels (REST, Studio).

    @server.tool(description='Nouvelles du monde partagé pour la campagne : événements officiels des autres campagnes que son MJ n’a pas encore vus (titre, résumé pour le MJ, rumeur pour les joueurs, éléments touchés). MJ de la campagne seulement ; aucune écriture. not_found : campagne hors d’un monde partagé.', annotations=READ)
    async def get_world_news(universe_id: LocalId, campaign_ref: CampaignRef, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.world_news(who, universe_id, campaign_ref=campaign_ref))

    @server.tool(description='Marquer les nouvelles du monde comme vues par le MJ de la campagne, jusqu’à upto_seq (rendu par get_world_news). Écriture codex:write.', annotations=REVEAL)
    async def mark_world_news_seen(universe_id: LocalId, campaign_ref: CampaignRef,
                                   upto_seq: Annotated[int, Field(ge=0)], ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.mark_world_news_seen(who, universe_id, campaign_ref=campaign_ref,
                                                                                    upto_seq=upto_seq))

    @server.tool(description='Proposer au MJ de la campagne des événements marquants pour le monde partagé (dragon tué, ville détruite, roi renversé) : titre, résumé pour les autres MJ, rumeur pour leurs joueurs, éléments de l’univers touchés, origin_key (entrée de la mémoire) pour ne jamais proposer deux fois. Rien ne sort de la campagne avant la validation de son MJ. Écriture codex:write.', annotations=WRITE)
    async def propose_world_events(universe_id: LocalId, campaign_ref: CampaignRef,
                                   proposals: Annotated[list[WorldEventProposal], Field(min_length=1, max_length=20)],
                                   ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.propose_world_events(
            who, universe_id, campaign_ref=campaign_ref, proposals=[item.model_dump() for item in proposals]))

    # ---- Écriture du codex par l'IA du créateur (CDC « Créer un univers par chat », lot 0) ----
    # Mêmes services et validations que le Studio ; une écriture = un élément, dans une transaction ; version par élément
    # (expected_revision) ; provenance « ai » avec la conversation. Les droits restent ceux du jeton.

    def authoring(ctx, operation, conversation_id=None):
        return invoke(ctx, operation, authoring=True, conversation_id=conversation_id)

    @server.tool(description='Guide des schémas d’écriture : types d’éléments (univers, lieux, PNJ, factions, races, objets, capacités, lore, calendrier, scénarios/actes/scènes/rencontres/indices), schéma JSON de `data` par type, liens possibles et conventions (ids `type/slug`, textes {en, fr}, visibilité gm par défaut, expected_revision). Lecture seule.', annotations=READ)
    async def get_authoring_schema(ctx: Context) -> AuthoringSchema:
        def read(service, who):
            service._actor(who, 'read')
            schemas = {}
            for model in (*DATA_SCHEMAS.values(), Source):
                definition = model.model_json_schema()
                schemas.update(definition.pop('$defs', {}))
                schemas[model.__name__] = definition
            return {'entity_types': {kind: model.__name__ for kind, model in DATA_SCHEMAS.items()},
                    'relation_kinds': {kind: {'source_types': sorted(sources), 'target_types': sorted(targets)}
                                       for kind, (sources, targets) in RELATION_TYPES.items()},
                    'schemas': schemas, 'conventions': AUTHORING_CONVENTIONS}
        return await authoring(ctx, read)

    @server.tool(description='Créer un univers dont l’appelant (jeton utilisateur) devient le créateur. universe_id `universe/slug`, nom {en, fr}, edition_id du système de règles (list_rule_editions) et, s’il se joue avec plusieurs systèmes, editions (edition_id compris ; la campagne en choisit un) ; système absent de la plateforme : edition_id "text-only" et rules_system (ex. "Starfinder"). Provenance « ai » ; conversation_id facultatif.', annotations=WRITE)
    async def create_universe(universe_id: LocalId, name: Localized, edition_id: EditionId, ctx: Context,
                              description: Localized | None = None, rules_system: RulesSystemName | None = None,
                              editions: list[EditionId] | None = None,
                              conversation_id: ConversationId | None = None) -> ResourceView:
        def write(service, who):
            if who.token_use != 'user':
                raise DomainError('forbidden')
            value = UniverseCreate.model_validate({'id': universe_id, 'owner_sub': who.sub, 'edition_id': edition_id,
                                                   'name': name, 'description': description, 'rules_system': rules_system,
                                                   'editions': editions})
            return service.create_universe(who, value)
        return await authoring(ctx, write, conversation_id)

    @server.tool(description='Lister les univers où l’appelant crée : ceux qu’il a créés (role creator) et ceux dont il est co-créateur invité (role co_creator), avec leur révision. Jeton utilisateur ; lecture seule.', annotations=READ)
    async def list_my_universes(ctx: Context, lang: Lang = 'en') -> MyUniverses:
        return await authoring(ctx, lambda service, who: service.my_universes(who, lang=lang))

    @server.tool(description='Lire un univers avec sa révision (à passer en expected_revision). bilingual=true rend les textes {en, fr} tels que stockés, pour les modifier ; aucune écriture.', annotations=READ)
    async def get_universe(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None, lang: Lang = 'en',
                           bilingual: bool = True) -> ResourceView:
        return await authoring(ctx, lambda service, who: service.get_universe(who, universe_id, campaign_ref=campaign_ref,
                                                                             lang=lang, bilingual=bilingual))

    @server.tool(description='Modifier nom, description, edition_id, editions (systèmes compatibles, edition_id compris) ou rules_system (système nommé d’un univers en texte seul) d’un univers. expected_revision obligatoire : refus `conflict` si l’univers a changé depuis la lecture. Provenance « ai ».', annotations=UPDATE)
    async def update_universe(universe_id: LocalId, patch: UniversePatch, ctx: Context, campaign_ref: CampaignRef | None = None,
                              conversation_id: ConversationId | None = None) -> ResourceView:
        return await authoring(ctx, lambda service, who: service.update_universe(who, universe_id, patch, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Lister les éléments d’un univers (filtres types/tags, pagination, ordre par id) avec révision et provenance lisible via get_provenance ; aucune écriture.', annotations=READ)
    async def list_entities(universe_id: LocalId, ctx: Context, types: list[EntityType] | None = None, tags: Tags | None = None,
                            campaign_ref: CampaignRef | None = None, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0) -> Page:
        return await authoring(ctx, lambda service, who: service.list_entities(who, universe_id, campaign_ref=campaign_ref,
            lang=lang, types=types, tags=tags, limit=limit, offset=offset))

    @server.tool(description='Lire un élément quelconque (tous types) avec sa révision. bilingual=true rend les textes {en, fr} tels que stockés, pour préparer un update_entity ; aucune écriture.', annotations=READ)
    async def get_entity(universe_id: LocalId, entity_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                         lang: Lang = 'en', bilingual: bool = True) -> ResourceView:
        return await authoring(ctx, lambda service, who: service.get_entity(who, universe_id, entity_id, campaign_ref=campaign_ref,
                                                                            lang=lang, bilingual=bilingual))

    @server.tool(description='Créer un élément (lieu, PNJ, faction, race, objet, capacité, lore, calendrier, scénario, acte, scène, rencontre, indice) avec le schéma de son type ; mêmes validations que le Studio (id `type/slug` jamais réutilisé, liens vers des éléments existants du bon type, visibilité, édition des règles). Visibilité MJ par défaut. Écriture codex:write, provenance « ai ».', annotations=WRITE)
    async def create_entity(universe_id: LocalId, entity: EntityInput, ctx: Context,
                            campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> ResourceView:
        def write(service, who):
            value = entity_input(entity)
            if value.universe_id != universe_id:
                raise DomainError('validation_error', [detail('entity.universe_id', 'universe_mismatch',
                    'entity.universe_id must equal universe_id.')])
            return service.create_entity(who, value, campaign_ref=campaign_ref)
        return await authoring(ctx, write, conversation_id)

    @server.tool(description='Modifier un élément : patch des champs à changer (data est remplacé en entier et revalidé) avec expected_revision lue juste avant ; refus `conflict` si l’élément a changé entre-temps (relire, fusionner, réessayer). Identité/type/univers immuables. Provenance « ai ».', annotations=UPDATE)
    async def update_entity(universe_id: LocalId, entity_id: LocalId, patch: EntityPatch, ctx: Context,
                            campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> ResourceView:
        return await authoring(ctx, lambda service, who: service.update_entity(who, universe_id, entity_id, patch,
                                                                               campaign_ref=campaign_ref), conversation_id)

    @server.tool(description='Supprimer un élément (expected_revision obligatoire). Refusé tant qu’une relation ou un autre élément le référence : le message indique lequel. Son id n’est jamais réutilisé. Élément corrigé à la main : suppression mise en attente (pending_change).', annotations=DELETE)
    async def delete_entity(universe_id: LocalId, entity_id: LocalId, expected_revision: Revision, ctx: Context,
                            campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> DeleteResult:
        def write(service, who):
            result = service.delete_entity(who, universe_id, entity_id, expected_revision, campaign_ref=campaign_ref)
            return {'deleted': None, **result} if result else {'deleted': entity_id}
        return await authoring(ctx, write, conversation_id)

    @server.tool(description='Créer un lien `relation/slug` entre deux éléments existants du même univers (contains, member_of, located_in, knows, allied_with, opposed_to, related_to). Visibilité MJ par défaut. Provenance « ai ».', annotations=WRITE)
    async def create_relation(universe_id: LocalId, relation: RelationCreate, ctx: Context, campaign_ref: CampaignRef | None = None,
                              conversation_id: ConversationId | None = None) -> ResourceView:
        def write(service, who):
            if relation.universe_id != universe_id:
                raise DomainError('validation_error', [detail('relation.universe_id', 'universe_mismatch',
                    'relation.universe_id must equal universe_id.')])
            return service.create_relation(who, relation, campaign_ref=campaign_ref)
        return await authoring(ctx, write, conversation_id)

    @server.tool(description='Modifier un lien (extrémités, nature, visibilité) avec expected_revision ; refus `conflict` si obsolète. Provenance « ai ».', annotations=UPDATE)
    async def update_relation(universe_id: LocalId, relation_id: LocalId, patch: RelationPatch, ctx: Context,
                              campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> ResourceView:
        return await authoring(ctx, lambda service, who: service.update_relation(who, universe_id, relation_id, patch,
                                                                                 campaign_ref=campaign_ref), conversation_id)

    @server.tool(description='Supprimer un lien (expected_revision obligatoire). Lien corrigé à la main : suppression mise en attente (pending_change).', annotations=DELETE)
    async def delete_relation(universe_id: LocalId, relation_id: LocalId, expected_revision: Revision, ctx: Context,
                              campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> DeleteResult:
        def write(service, who):
            result = service.delete_relation(who, universe_id, relation_id, expected_revision, campaign_ref=campaign_ref)
            return {'deleted': None, **result} if result else {'deleted': relation_id}
        return await authoring(ctx, write, conversation_id)

    @server.tool(description='Réordonner tous les enfants d’un scénario/acte/scène (actes, scènes, rencontres ou indices) : liste complète id + position + expected_revision, appliquée d’un bloc. Provenance « ai ».', annotations=UPDATE)
    async def reorder_children(universe_id: LocalId, request: ReorderRequest, ctx: Context, campaign_ref: CampaignRef | None = None,
                               conversation_id: ConversationId | None = None) -> ReorderResult:
        return await authoring(ctx, lambda service, who: {'items': service.reorder(who, universe_id, request,
                                                                                   campaign_ref=campaign_ref)}, conversation_id)

    @server.tool(description='Provenance d’un univers, élément ou lien : création et dernière écriture (origin ai/manual, auteur, conversation, date). null pour un élément antérieur au suivi. Vue créateur/MJ ; aucune écriture.', annotations=READ)
    async def get_provenance(universe_id: LocalId, resource_id: LocalId, ctx: Context,
                             campaign_ref: CampaignRef | None = None) -> ProvenanceResult:
        return await authoring(ctx, lambda service, who: service.get_provenance(who, universe_id, resource_id, campaign_ref=campaign_ref))

    # ---- Tableau de bord, liste de tâches, avant / après et annulation (univers par chat, lots 3 à 5) ----
    @server.tool(description='Tableau de bord de l’univers : bilan (durée de jeu estimée, complexité, niveau conseillé), manques à combler (code, gravité important/suggestion, élément, message en/fr) et règles de calcul. Calculé par le codex sans IA : même résultat dans le chat et dans le Studio (fingerprint). Vue créateur/MJ ; aucune écriture.', annotations=READ)
    async def get_universe_dashboard(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await authoring(ctx, lambda service, who: service.universe_dashboard(who, universe_id, campaign_ref=campaign_ref))

    @server.tool(description='Liste de tâches de l’univers : portrait et voix de chaque PNJ, image de chaque lieu, préparation de chaque scène, cartes 3D à construire (kind map_3d : cartes encore en 2D, carte refusée, lieu de scène sans carte ; à traiter par l’IA avec le guide et le kit, sans file), avec leur état (todo, queued, in_progress, ready, error). Vue créateur/MJ ; aucune écriture.', annotations=READ)
    async def get_universe_tasks(universe_id: LocalId, ctx: Context,
                                 kind: Literal['npc_portrait', 'npc_voice', 'location_image', 'npc_lines', 'creature_cry',
                                               'art_direction', 'scene_preparation', 'map_3d'] | None = None,
                                 state: Literal['todo', 'queued', 'in_progress', 'ready', 'error'] | None = None,
                                 campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.universe_tasks(who, universe_id, kind=kind, state=state,
                                                                             campaign_ref=campaign_ref))

    @server.tool(description='Lancer la liste de tâches : met en file ce qui est à faire ou en erreur (tout, ou certains types / éléments ; redo_ready refait aussi ce qui est prêt). La préparation des scènes et la génération des portraits, voix et images partent ensuite d’elles-mêmes. Écriture codex:write.', annotations=WRITE)
    async def launch_universe_tasks(universe_id: LocalId, ctx: Context, launch: TaskLaunch | None = None,
                                    campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.launch_universe_tasks(who, universe_id, launch, campaign_ref=campaign_ref))

    @server.tool(description='File des tâches de génération (portraits, voix, images de lieux) à traiter, du plus ancien au plus récent. Agent de génération seulement (jeton de service, scope codex:prepare) ; aucune écriture.', annotations=READ)
    async def get_task_queue(ctx: Context, kind: TaskKind | None = None,
                             limit: Limit = 20, offset: Offset = 0) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.task_queue(who, kind=kind, limit=limit, offset=offset))

    @server.tool(description='Matériau d’une tâche de génération : l’élément visé (PNJ ou lieu, vue MJ complète), son univers et sa race. Scope codex:prepare ; aucune écriture.', annotations=READ)
    async def get_task_material(universe_id: LocalId, kind: TaskKind,
                                target_id: LocalId, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.task_material(who, universe_id, kind, target_id))

    @server.tool(description='Rapporter l’avancement d’une tâche de génération (in_progress, ready avec les références des médias produits, error avec un code) pour la request_revision lue dans la file. Scope codex:prepare.', annotations=UPDATE)
    async def report_universe_task(universe_id: LocalId, kind: TaskKind,
                                   target_id: LocalId, report: TaskReport, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.report_universe_task(who, universe_id, kind, target_id, report))

    @server.tool(description='Modifications de l’IA en attente du créateur (éléments corrigés à la main) : avant / après, conversation, obsolète ou non. Le créateur décide dans le Studio ; aucune écriture.', annotations=READ)
    async def list_pending_changes(universe_id: LocalId, ctx: Context,
                                   status: Literal['pending', 'accepted', 'rejected', 'superseded'] = 'pending',
                                   campaign_ref: CampaignRef | None = None, limit: Limit = 50, offset: Offset = 0) -> OpenResult:
        return await authoring(ctx, lambda service, who: service.list_pending_changes(who, universe_id, status=status,
            campaign_ref=campaign_ref, limit=limit, offset=offset))

    @server.tool(description='Conversations de l’IA sur cet univers et leurs appels d’écriture (du plus récent au plus ancien), annulables ou déjà annulés. Vue créateur/MJ ; aucune écriture.', annotations=READ)
    async def list_conversation_writes(universe_id: LocalId, ctx: Context, conversation_id: ConversationId | None = None,
                                       campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await authoring(ctx, lambda service, who: service.list_conversation_writes(who, universe_id,
            conversation_id=conversation_id, campaign_ref=campaign_ref))

    @server.tool(description='Annuler les derniers appels d’écriture d’une conversation (count, ou "all") quand le créateur le demande : chaque élément revient à son état d’avant, en une transaction. Refus `conflict` si un élément a été modifié depuis par quelqu’un d’autre. Écriture codex:write.', annotations=UPDATE)
    async def undo_conversation_writes(universe_id: LocalId, request: UndoRequest, ctx: Context,
                                       campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await authoring(ctx, lambda service, who: service.undo_conversation(who, universe_id, request, campaign_ref=campaign_ref))

    @server.tool(description='Éditions de règles disponibles sur la plateforme (à demander au créateur dès le début, un seul système par univers). `text_only` marque l’édition « texte seul » pour un système absent (ex. Starfinder) ; aucune écriture.', annotations=READ)
    async def list_rule_editions(ctx: Context, lang: Lang = 'fr') -> RuleEditions:
        return await authoring(ctx, lambda service, who: service.rule_editions(who, lang=lang))

    @server.tool(description='Rattacher à un univers en texte seul le système de règles ajouté depuis à la plateforme (edition_id de list_rule_editions, expected_revision de l’univers). Rend `to_link` : PNJ et objets à relier ensuite aux règles (stat_block / rules_ref). Provenance « ai ».', annotations=UPDATE)
    async def attach_rules_system(universe_id: LocalId, edition_id: EditionId, expected_revision: Revision, ctx: Context,
                                  campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> AttachResult:
        return await authoring(ctx, lambda service, who: service.attach_rules_system(who, universe_id, edition_id, expected_revision,
                                                                                     campaign_ref=campaign_ref), conversation_id)

    @server.tool(description='Lister les cartes d’un univers (source generated/png/foundry, niveau world/region/place, carte du monde, zones, carte parente, lieux placés en fractions x, y de l’image, notes Foundry non placées dans origin ; avec campaign_ref, état de chaque lieu et zone pour le groupe : known/heard/visited/secret) ; view=player sert la projection joueur (réduit les droits, jamais plus) ; aucune écriture.', annotations=READ)
    async def list_maps(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None, lang: Lang = 'en',
                        limit: Limit = 50, offset: Offset = 0, view: View = 'gm') -> MapPage:
        return await invoke(ctx, lambda service, who: service.list_maps(who, universe_id, campaign_ref=campaign_ref, lang=lang,
                                                                        limit=limit, offset=offset), view, authoring=True)

    @server.tool(description='Lire une carte map/... avec sa révision (à passer en expected_revision), son niveau, ses zones et ses lieux placés ; view=player sert la projection joueur de la campagne (lieux secrets et terres inconnues absents, lieux entendus à un emplacement approximatif) ; aucune écriture.', annotations=READ)
    async def get_map(universe_id: LocalId, map_id: MapId, ctx: Context, campaign_ref: CampaignRef | None = None,
                      lang: Lang = 'en', view: View = 'gm') -> MapView:
        return await invoke(ctx, lambda service, who: service.get_map(who, universe_id, map_id, campaign_ref=campaign_ref, lang=lang),
                            view, authoring=True)

    @server.tool(description='Générer la carte d’un univers par rpg-media à partir d’une description (prompt : géographie, régions, côtes, sans texte), puis y placer des lieux existants (places : location_id, x, y en fractions 0–1, origine en haut à gauche). Peut prendre ~30 s ; sur `map_generation_pending`, rappeler à l’identique. Jeton utilisateur ; provenance « ai ».', annotations=WRITE)
    async def generate_map(universe_id: LocalId, map: MapGenerate, ctx: Context, campaign_ref: CampaignRef | None = None,
                           conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.generate_map(who, universe_id, map, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Importer une carte PNG, JPEG ou WebP (image_base64, 16 Mio et 8192 px au plus) et y placer des lieux existants. Provenance « ai ».', annotations=WRITE)
    async def import_map(universe_id: LocalId, map: MapImport, ctx: Context, campaign_ref: CampaignRef | None = None,
                         conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.import_map(who, universe_id, map, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Importer une scène Foundry VTT (JSON « Export Data » de la scène dans `scene`, son image de fond dans image_base64). Les notes de carte dont le texte est le nom d’un lieu placent ce lieu ; les autres restent dans origin.unplaced_notes. Seul outil externe en v1. Provenance « ai ».', annotations=WRITE)
    async def import_foundry_scene(universe_id: LocalId, map: FoundryImport, ctx: Context, campaign_ref: CampaignRef | None = None,
                                   conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.import_foundry_scene(who, universe_id, map, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Enregistrer la carte 2D de secours d’un lieu de scène sans carte (DC-16) : asset_ref = image vue du dessus déjà produite par rpg-media pour cet univers, name facultatif (le nom du lieu par défaut). Crée map/<lieu> (générée, niveau place, visibilité gm, lieu au centre) ; ne remplace jamais rien : lieu déjà placé sur une carte (location_has_map) ou id pris (map_exists) rendent skipped sans écriture. Le paquet 3D de même id la remplace ensuite (import_map_3d avec expected_revision). Agent de préparation seulement (scope codex:prepare).', annotations=WRITE)
    async def store_fallback_map(universe_id: LocalId, location_id: LocalId, map: FallbackMap, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.store_fallback_map(who, universe_id, location_id, map), authoring=True)

    @server.tool(description='Envoyer une carte de combat 3D : package_base64 = archive zip (48 Mio au plus) du dossier écrit par le kit Blender (creator_get_map_3d_kit), carte.json à la racine. L’id et le nom viennent de carte.json. Carte absente : créée (visibility gm par défaut, level, places) ; carte existante, 2D de secours comprise : remplacée avec expected_revision (lieux, zones et visibilité gardés). Le paquet est vérifié avant tout stockage (fichiers listés et présents, sha256, types d’image) : refusé, il rend map_package_invalid avec chaque manque et la carte d’avant reste. Les contrôles de la plateforme (échelle, murs fermés, portes, calques, secrets, droits) sont dans scene3d.report, sans bloquer. La scène n’est jamais ouverte par la plateforme. Provenance « ai ».', annotations=WRITE)
    async def import_map_3d(universe_id: LocalId, map: Map3DImport, ctx: Context, campaign_ref: CampaignRef | None = None,
                            conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.import_map_3d(who, universe_id, map, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Adresse d’envoi à usage unique d’une carte de combat 3D, pour ne jamais passer le paquet en base64 : upload_url (valable une fois, 10 min) où envoyer le zip brut du dossier écrit par le kit Blender, par exemple curl --fail-with-body -X PUT -H "Content-Type: application/zip" --data-binary @carte.zip "<upload_url>", sans autre en-tête ; la réponse est celle de import_map_3d. options : mêmes réglages que import_map_3d (expected_revision pour remplacer une carte existante, visibility, level, places). Mêmes droits que import_map_3d, revérifiés à l’envoi. Relire le résultat avec get_map_3d_upload. Provenance « ai ».', annotations=WRITE)
    async def request_map_3d_upload(universe_id: LocalId, ctx: Context, options: Map3DOptions | None = None,
                                    campaign_ref: CampaignRef | None = None, lang: Lang = 'en',
                                    conversation_id: ConversationId | None = None) -> MapUploadView:
        def request(service, who):
            upload = service.request_map_3d_upload(who, universe_id, options or Map3DOptions(), campaign_ref=campaign_ref,
                                                   lang=lang)
            return {'upload_url': public_origin + upload.pop('upload_path'), **upload}
        return await authoring(ctx, request, conversation_id)

    @server.tool(description='Résultat d’un envoi de carte 3D (upload_id rendu par request_map_3d_upload) : state waiting (rien reçu), receiving, expired (demander une nouvelle adresse), done (map : la carte, son rapport dans map.scene3d.report) ou refused (error : code, dont map_package_invalid, et chaque manque dans details). Seulement pour le membre qui a demandé l’adresse ; aucune écriture.', annotations=READ)
    async def get_map_3d_upload(universe_id: LocalId, upload_id: Annotated[str, Field(pattern=r'^[0-9a-f]{24}$')],
                                ctx: Context) -> MapUploadView:
        return await authoring(ctx, lambda service, who: service.get_map_3d_upload(who, universe_id, upload_id))

    @server.tool(description='Placer, déplacer (places : location_id, x, y en fractions 0–1 de l’image) ou retirer (remove) des lieux sur une carte, d’un bloc, avec expected_revision de la carte. Les autres lieux ne bougent pas. Provenance « ai ».', annotations=UPDATE)
    async def place_locations(universe_id: LocalId, map_id: MapId, update: PlacesUpdate, ctx: Context,
                              campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.set_map_places(who, universe_id, map_id, update,
                                                                                campaign_ref=campaign_ref), conversation_id)

    @server.tool(description='Importer une carte Universal VTT (.dd2vtt, .df2vtt, .uvtt de Dungeondraft ou Dungeon Alchemist : JSON du fichier dans `uvtt`, image incluse, sinon dans image_base64) avec ses murs, portes et lumières. Import tolérant : origin.import_report liste les éléments ignorés et leur raison. Provenance « ai ».', annotations=WRITE)
    async def import_universal_vtt(universe_id: LocalId, map: UvttImport, ctx: Context, campaign_ref: CampaignRef | None = None,
                                   conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.import_uvtt(who, universe_id, map, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Remplacer d’un bloc les murs (walls), les lumières (lights), le terrain difficile (difficult_terrain), les zones d’altitude (elevation_zones) et/ou la hauteur par défaut des murs (wall_height) d’une carte, avec expected_revision ; un champ omis ne change pas. Mur : id, kind wall (bloque vue et passage) / window (passage seulement) / door, c = [x0, y0, x1, y1] en fractions 0–1 de l’image, door open/closed/locked, secret et dc (MJ seul), height facultative en mètres (0 < height ≤ 1000 ; absente = wall_height de la carte, 3 m par défaut). Lumière : id, x, y, bright et dim (rayon extérieur) en pieds, color #rrggbb, on. Terrain difficile (boue, éboulis…) : id, c = contour [x0, y0, x1, y1, x2, y2, …] (3 points au moins) en fractions de l’image ; son coût suit les règles de l’univers. Zone d’altitude (falaise, estrade, balcon, toit) : id, c = contour [x0, y0, x1, y1, x2, y2, …] (3 points au moins), height en mètres (0 < height ≤ 1000 ; 1 case = 1,5 m). wall_height : hauteur par défaut des murs en mètres. Provenance « ai ».', annotations=UPDATE)
    async def set_map_walls(universe_id: LocalId, map_id: MapId, update: WallsUpdate, ctx: Context,
                            campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.set_map_walls(who, universe_id, map_id, update,
                                                                               campaign_ref=campaign_ref), conversation_id)

    @server.tool(description='Remplacer d’un bloc les zones d’une carte (areas), avec expected_revision. Zone : id, c = contour [x0, y0, x1, y1, x2, y2, …] (3 points au moins) en fractions 0–1 de l’image, name {en, fr} facultatif, location_id du lieu (région, royaume) qu’elle représente, map_id de la carte plus détaillée qu’elle ouvre d’un clic (monde → région → lieu ; une seule zone ouvre une carte donnée), known=true pour une terre connue de tous dès le départ. Un joueur ne reçoit pas une zone inconnue et voit l’image voilée hors des terres connues. Provenance « ai ».', annotations=UPDATE)
    async def set_map_areas(universe_id: LocalId, map_id: MapId, update: AreasUpdate, ctx: Context,
                            campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.set_map_areas(who, universe_id, map_id, update,
                                                                               campaign_ref=campaign_ref), conversation_id)

    @server.tool(description='Renommer une carte, changer sa visibilité (gm/players), son niveau (level world/region/place) ou en faire la carte du monde (world=true, une seule par univers), avec expected_revision. Provenance « ai ».', annotations=UPDATE)
    async def update_map(universe_id: LocalId, map_id: MapId, patch: MapPatch, ctx: Context,
                         campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> MapView:
        return await authoring(ctx, lambda service, who: service.update_map(who, universe_id, map_id, patch, campaign_ref=campaign_ref),
                               conversation_id)

    @server.tool(description='Supprimer une carte et ses placements (expected_revision obligatoire) ; les lieux restent. Son id n’est jamais réutilisé.', annotations=DELETE)
    async def delete_map(universe_id: LocalId, map_id: MapId, expected_revision: Revision, ctx: Context,
                         campaign_ref: CampaignRef | None = None, conversation_id: ConversationId | None = None) -> DeleteResult:
        def write(service, who):
            result = service.delete_map(who, universe_id, map_id, expected_revision, campaign_ref=campaign_ref)
            return {'deleted': None, **result} if result else {'deleted': map_id}
        return await authoring(ctx, write, conversation_id)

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

    # ---------- Tables aléatoires (CDC Tables aléatoires, lot 0, docs/random-tables.md) : vue MJ seule ----------
    @server.tool(description='Lister les tables aléatoires d’un univers (rencontres, butin, noms, rumeurs…) : nom, catégorie, lignes, origine ai/gm, statut proposed/corrected. Les tables de base du système sont dans rpg-rules (list_random_tables du moteur). Lecture MJ ou service autorisé, jamais un joueur.', annotations=READ)
    async def list_random_tables(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                                 category: Literal['encounter', 'loot', 'name', 'rumor', 'event', 'other'] | None = None,
                                 status: Literal['proposed', 'corrected'] | None = None,
                                 limit: Limit = 50, offset: Offset = 0) -> RandomTablePage:
        return await invoke(ctx, lambda service, who: service.list_random_tables(who, universe_id, campaign_ref=campaign_ref,
            category=category, status=status, limit=limit, offset=offset))

    @server.tool(description='Lire une table aléatoire de l’univers (random-table/<slug>) avec ses lignes : texte ou référence, poids ou plage de dés, renvoi, niveaux du groupe. Lecture MJ ou service autorisé.', annotations=READ)
    async def get_random_table(universe_id: LocalId, table_id: TableId, ctx: Context,
                               campaign_ref: CampaignRef | None = None) -> RandomTableResult:
        return await invoke(ctx, lambda service, who: service.get_random_table(who, universe_id, table_id, campaign_ref=campaign_ref))

    @server.tool(description='Table de l’univers et tables qu’elle atteint par renvoi, au format action.table / action.tables de l’action roll_table de rpg-rules (resolve_action). Le codex ne tire rien : rpg-rules tire, la table de jeu note le tirage au journal.', annotations=READ)
    async def get_random_table_rules_context(universe_id: LocalId, table_id: TableId, ctx: Context,
                                             campaign_ref: CampaignRef | None = None) -> RandomTableRulesContext:
        return await invoke(ctx, lambda service, who: service.random_table_rules_context(who, universe_id, table_id,
                                                                                         campaign_ref=campaign_ref))

    @server.tool(description='Créer une table aléatoire dans l’univers. Écrite par l’IA (service, passerelle) : origine ai, statut proposed ; par une personne : origine gm, statut corrected. Lignes : poids OU plage du dé de la table, renvoi random-table/<slug> ou rules:random_table/<slug>. personal=true (avec campaign_ref, par une personne) : table personnelle du MJ, visible de lui seul dans cette campagne, jamais partagée ni copiée. Écriture codex:write.', annotations=WRITE)
    async def create_random_table(universe_id: LocalId, table: RandomTableCreate, ctx: Context,
                                  campaign_ref: CampaignRef | None = None) -> RandomTableResult:
        return await invoke(ctx, lambda service, who: service.create_random_table(who, universe_id, table, campaign_ref=campaign_ref))

    @server.tool(description='Modifier une table aléatoire (expected_revision obligatoire) : nom, catégorie, dé (no_dice pour le retirer), lignes. Corrigée par une personne : statut corrected ; par l’IA : proposed.', annotations=UPDATE)
    async def update_random_table(universe_id: LocalId, table_id: TableId, patch: RandomTablePatch, ctx: Context,
                                  campaign_ref: CampaignRef | None = None) -> RandomTableResult:
        return await invoke(ctx, lambda service, who: service.update_random_table(who, universe_id, table_id, patch,
                                                                                  campaign_ref=campaign_ref))

    @server.tool(description='Demander à l’IA de proposer les tables aléatoires de l’univers à partir de son lore (noms, rumeurs, rencontres…) : tâche random_tables de la liste de tâches, traitée par l’architecte de rpg-gm-agents. Les tables corrigées par le créateur ne sont jamais réécrites. Écriture codex:write.', annotations=WRITE)
    async def request_random_table_proposal(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.request_random_table_proposal(who, universe_id,
                                                                                            campaign_ref=campaign_ref))

    @server.tool(description='Enregistrer les tables proposées par l’architecte (origine ai, statut proposed) : nouvelles, ou remplaçant une proposition. Une table corrigée par une personne n’est jamais réécrite (skipped_corrected). Architecte seulement (scope codex:prepare).', annotations=WRITE)
    async def store_proposed_random_tables(universe_id: LocalId, proposal: RandomTableProposal, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.store_proposed_random_tables(who, universe_id, proposal))

    @server.tool(description='Supprimer une table aléatoire de l’univers (expected_revision obligatoire). Une table qui y renvoyait ne se tire plus tant que le renvoi n’est pas corrigé.', annotations=DELETE)
    async def delete_random_table(universe_id: LocalId, table_id: TableId, expected_revision: Revision, ctx: Context,
                                  campaign_ref: CampaignRef | None = None) -> DeleteResult:
        def delete(service, who):
            service.delete_random_table(who, universe_id, table_id, expected_revision=expected_revision, campaign_ref=campaign_ref)
            return {'deleted': table_id}
        return await invoke(ctx, delete)

    # ---------- Bibliothèque musicale de l'univers (Musique générée en local, lot 2, docs/music.md) ----------
    @server.tool(description='Lister la bibliothèque musicale de l’univers : morceaux générés gardés (kept) puis à écouter (to_review), avec description, style, scène d’origine, durée, version, modèle et licence, et les demandes en attente ou en échec. Les rejetés ne sont rendus qu’avec include_rejected. Vue MJ ou agent de préparation (codex:prepare) ; jamais un joueur. Garder ou rejeter se fait dans le Studio, jamais par MCP.', annotations=READ)
    async def list_universe_music(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                                  scene_id: LocalId | None = None, include_rejected: bool = False) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.list_universe_music(
            who, universe_id, campaign_ref=campaign_ref, scene_id=scene_id, include_rejected=include_rejected))

    @server.tool(description='Demander des morceaux instrumentaux sur mesure quand la bibliothèque libre et celle de l’univers n’ont rien qui colle (MG-2) : description de la scène, style de l’univers, scène d’origine. Le codex soumet le job à rpg-media (2 ou 3 versions, dernière priorité, jamais pendant une partie) ; les versions arrivent « à écouter » dans la bibliothèque de l’univers. Agent de préparation seulement (scope codex:prepare). PC de calcul absent : service_unavailable, garder la bibliothèque libre.', annotations=WRITE)
    async def request_universe_music(universe_id: LocalId, request: MusicRequestCreate, ctx: Context) -> OpenResult:
        def run(service, who):
            if not (who.token_use == 'service'):
                raise DomainError('forbidden')  # le créateur demande depuis le Studio
            service._preparer(who)
            return service.request_universe_music(who, universe_id, request)
        return await invoke(ctx, run)

    @server.tool(description='Chansons du monde du jeu (MG-12 à MG-14) qui attendent leurs paroles, de la plus ancienne à la plus récente : description, style, langue (fr/en), scène, consigne du créateur, paroles précédentes refusées et lignes à ne jamais toucher (thèmes retirés du scénario). Agent de préparation seulement (codex:prepare).', annotations=READ)
    async def list_songs_to_write(ctx: Context, limit: Annotated[int, Field(ge=1, le=50)] = 10) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.songs_to_write(who, limit=limit))

    @server.tool(description='Enregistrer les paroles écrites depuis le lore pour une chanson en attente (expected_revision lue dans list_songs_to_write), avec les thèmes sensibles qu’elles touchent (catalogue des garde-fous) ; ou error_code si l’écriture échoue. Des paroles qui touchent une ligne sont refusées (lyrics_touch_a_line). Le créateur les valide ensuite dans le Studio : jamais de chanson générée sans cette validation. Agent de préparation seulement (codex:prepare).', annotations=UPDATE)
    async def store_song_lyrics(universe_id: LocalId, song_id: LocalId, lyrics: SongLyrics, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.store_song_lyrics(who, universe_id, song_id, lyrics))

    # ---------- Préparation du scénario en amont (lot 0, docs/preparation.md) ----------
    @server.tool(description='File de préparation : scènes et univers enregistrés à (re)préparer, du plus ancien au plus récent. Agent de préparation seulement (jeton de service, scope codex:prepare) ; aucune écriture.', annotations=READ)
    async def get_preparation_queue(ctx: Context, limit: Limit = 20, offset: Offset = 0) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.preparation_queue(who, limit=limit, offset=offset))

    @server.tool(description='Matériau de préparation d’une scène (scène, lieu, PNJ présents, acte, scénario, vue MJ complète) ou de l’univers (owner_id = universe_id), avec ses éléments préparés actuels et la révision de la demande. Scope codex:prepare ; aucune écriture.', annotations=READ)
    async def get_preparation_material(universe_id: LocalId, owner_id: LocalId, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.preparation_material(who, universe_id, owner_id))

    @server.tool(description='Enregistrer les éléments préparés d’une scène ou du stock de l’univers et retirer ceux qui ne s’appliquent plus. Un élément corrigé à la main n’est jamais réécrit ni retiré (skipped_corrected). Scope codex:prepare.', annotations=UPDATE)
    async def store_prepared_elements(universe_id: LocalId, owner_id: LocalId, submit: PreparationSubmit, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.store_prepared_elements(who, universe_id, owner_id, submit))

    @server.tool(description='Lister les éléments préparés d’un univers (filtres scène, type, statut in_progress/ready/error/corrected, improvisé). Contenu MJ seul : jamais en vue joueur ; aucune écriture.', annotations=READ)
    async def list_prepared_elements(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                                     owner_id: LocalId | None = None,
                                     kind: Literal['narration', 'image', 'music', 'npc_line', 'waiting_text', 'loot', 'merchant'] | None = None,
                                     status: Literal['in_progress', 'ready', 'error', 'corrected'] | None = None,
                                     improvised: bool | None = None, limit: Limit = 50, offset: Offset = 0) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.list_prepared_elements(who, universe_id, campaign_ref=campaign_ref,
            owner_id=owner_id, kind=kind, status=status, improvised=improvised, limit=limit, offset=offset))

    @server.tool(description='Avancement de la préparation par scène (todo, in_progress, ready, review) et du stock de l’univers, pour un scénario ou tout l’univers. Vue MJ ; aucune écriture.', annotations=READ)
    async def get_preparation_progress(universe_id: LocalId, ctx: Context, scenario_id: LocalId | None = None,
                                       campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.preparation_progress(who, universe_id, scenario_id=scenario_id,
            campaign_ref=campaign_ref))

    @server.tool(description='Réintégrer dans l’univers un élément inventé en partie (texte, réplique, image…), marqué « improvisé » avec la session d’origine et l’auteur (human_gm/ai_gm). Écriture codex:write, campagne obligatoire.', annotations=WRITE)
    async def add_improvised_element(universe_id: LocalId, element: ImprovisedElementCreate, campaign_ref: CampaignRef,
                                     ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.add_improvised_element(who, universe_id, element, campaign_ref=campaign_ref))

    @server.tool(description='Marquer une entité créée en partie (PNJ, lieu, scène…) « improvisé en partie », avec session d’origine et auteur ; la première marque fait foi. Écriture codex:write, campagne obligatoire.', annotations=WRITE)
    async def mark_improvised(universe_id: LocalId, mark: ImprovisationMark, campaign_ref: CampaignRef, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.mark_improvised(who, universe_id, mark, campaign_ref=campaign_ref))

    @server.tool(description='Noter les éléments de l’univers (entités ou éléments préparés) joués dans un scénario de cette campagne. Écriture codex:write ; renvoie le suivi d’usage à jour.', annotations=WRITE)
    async def record_usage(universe_id: LocalId, record: UsageRecord, campaign_ref: CampaignRef, ctx: Context) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.record_usage(who, universe_id, record, campaign_ref=campaign_ref))

    @server.tool(description='Éléments utilisés et inutilisés (PNJ, lieux, scènes, éléments préparés) d’un scénario dans cette campagne, pour les suggestions hors scénario. Vue MJ ; aucune écriture.', annotations=READ)
    async def get_scenario_usage(universe_id: LocalId, scenario_id: LocalId, campaign_ref: CampaignRef, ctx: Context,
                                 lang: Lang = 'en') -> OpenResult:
        return await invoke(ctx, lambda service, who: service.scenario_usage(who, universe_id, scenario_id, campaign_ref=campaign_ref, lang=lang))

    @server.tool(description='Ce qui arrive bientôt pour le groupe (préparation anticipée) : depuis la scène en cours (scene_id), ses suites jusqu’à depth (0 à 2, défaut 1), avec PNJ, rencontres (créatures, carte de combat), éléments préparés prêts ou non, portraits, voix et cris confirmés, et ce que les joueurs de la campagne n’ont pas encore vu (secret). Vue MJ ; aucune écriture.', annotations=READ)
    async def get_upcoming(universe_id: LocalId, scene_id: LocalId, campaign_ref: CampaignRef, ctx: Context,
                           depth: Annotated[int, Field(ge=0, le=2)] = 1) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.upcoming(who, universe_id, scene_id, campaign_ref=campaign_ref, depth=depth))

    # ---- Identité des PNJ et des types de créatures (CDC Identité des PNJ, lots 2 et 4) ----
    # Aucun outil ne confirme : seul le créateur humain retient un portrait, une voix ou un cri, dans le Studio (ID-3).
    @server.tool(description='Bloc identité d’un PNJ (npc/<slug>) ou d’un type de créature (monster/<slug> pour rules:monster/<slug>) : portrait, voix, cri (candidats proposés, choix confirmé par le créateur), répliques fétiches et de scénario, et ce que la table utilisera (effective, hérité du type de créature). Vue MJ complète ; un joueur ne reçoit que has_portrait. Aucune écriture.', annotations=READ)
    async def get_npc_identity(universe_id: LocalId, owner_id: IdentityOwner, ctx: Context,
                               campaign_ref: CampaignRef | None = None, view: View = 'gm') -> OpenResult:
        return await invoke(ctx, lambda service, who: service.get_identity(who, universe_id, owner_id, campaign_ref=campaign_ref), view)

    @server.tool(description='PNJ et types de créatures de l’univers (stat blocks, rencontres) avec l’état de leur portrait, voix et cri (none, proposed, confirmed), et s’ils parlent. Vue MJ ; aucune écriture.', annotations=READ)
    async def list_npc_identities(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.list_identities(who, universe_id, campaign_ref=campaign_ref))

    @server.tool(description='Proposer des candidats (1 à 5) pour le portrait, la voix (extrait de référence + transcription) ou le cri (son de banque avec source et licence) d’un PNJ ou d’un type de créature. Les candidats attendent la confirmation du créateur dans le Studio. Architecte (scope codex:prepare) ou codex:write.', annotations=WRITE)
    async def propose_npc_identity(universe_id: LocalId, owner_id: IdentityOwner, proposal: IdentityProposal, ctx: Context,
                                   campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.propose_identity(who, universe_id, owner_id, proposal,
                                                                               campaign_ref=campaign_ref))

    @server.tool(description='Régler l’identité d’un PNJ ou d’un type de créature à la demande du créateur : parle ou non (speaks), description plus précise d’un volet, volets à relancer (nouvelle génération ; le choix confirmé reste en place jusqu’au remplacement). expected_revision = 0 pour une identité nouvelle. Écriture codex:write.', annotations=UPDATE)
    async def update_npc_identity(universe_id: LocalId, owner_id: IdentityOwner, patch: IdentityPatch, ctx: Context,
                                  campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.update_identity(who, universe_id, owner_id, patch,
                                                                              campaign_ref=campaign_ref), authoring=True)

    @server.tool(description='Écrire ou retirer des répliques fétiches d’un PNJ (greeting, farewell, threat, refusal, bargain, fear, thanks, anger, rumor, dont_know ou clé libre) : texte, et audio enregistré avec la voix confirmée (asset_ref + voice_asset_ref). Contenu MJ seul. Architecte (scope codex:prepare) ou codex:write.', annotations=UPDATE)
    async def set_npc_lines(universe_id: LocalId, owner_id: IdentityOwner, submit: LinesSubmit, ctx: Context,
                            campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.set_identity_lines(who, universe_id, owner_id, submit,
                                                                                 campaign_ref=campaign_ref))

    @server.tool(description='Effet visuel associé à chaque élément d’une action de combat (sort, action de monstre, état, arme, objet ou capacité inventés : `codex:item/…`, `codex:ability/…`), tel que rpg-rules le décrit dans `events[].element` : famille (projectile, impact, zone_burst, ray, aura, healing, condition) et paramètres (thème, couleur, taille), origine generated. Lecture seule.', annotations=READ)
    async def resolve_visual_effects(universe_id: LocalId, elements: Annotated[list[EffectElement], Field(min_length=1, max_length=MAX_ELEMENTS)],
                                     ctx: Context, campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.resolve_visual_effects(who, universe_id, elements,
                                                                                     campaign_ref=campaign_ref))

    @server.tool(description='Studio des effets visuels de combat (lot 4) : objets et capacités inventés de l’univers et éléments dont l’effet a été modifié, avec leur effet (famille, thème, couleur, taille, rendu) et leur origine generated/modified, puis le style « effets » de la direction artistique de l’univers. Vue MJ ; aucune écriture.', annotations=READ)
    async def list_visual_effects(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None,
                                  lang: Literal['en', 'fr'] = 'en') -> OpenResult:
        return await invoke(ctx, lambda service, who: service.list_visual_effects(who, universe_id, campaign_ref=campaign_ref,
                                                                                  lang=lang))

    @server.tool(description='Modifier l’effet visuel d’un élément (sort, arme, état, capacité, y compris inventés : `codex:item/…`, `codex:ability/…`) pour tout l’univers : origine modified. color vide : couleur du thème dans le style de l’univers. expected_revision : absent pour une première modification, sinon la révision lue. Écriture codex:write.', annotations=UPDATE)
    async def set_visual_effect(universe_id: LocalId, element: EffectElement, effect: Family, theme: Theme,
                                size: Literal['small', 'medium', 'large'], ctx: Context,
                                color: Color | None = None, expected_revision: Annotated[int, Field(ge=1)] | None = None,
                                campaign_ref: CampaignRef | None = None) -> OpenResult:
        value = EffectOverride(element=element, effect=effect, theme=theme, size=size, color=color,
                               expected_revision=expected_revision)
        return await invoke(ctx, lambda service, who: service.set_visual_effect(who, universe_id, value, campaign_ref=campaign_ref))

    @server.tool(description='Revenir à l’effet visuel généré pour un élément (clé `element` renvoyée par list_visual_effects). Écriture codex:write.', annotations=DELETE)
    async def reset_visual_effect(universe_id: LocalId, element: Annotated[str, Field(min_length=1, max_length=320)], ctx: Context,
                                  expected_revision: Annotated[int, Field(ge=1)] | None = None,
                                  campaign_ref: CampaignRef | None = None) -> OpenResult:
        await invoke(ctx, lambda service, who: service.reset_visual_effect(who, universe_id, element, expected_revision=expected_revision,
                                                                           campaign_ref=campaign_ref))
        return {"universe_id": universe_id, "element": element, "origin": "generated"}

    @server.tool(description='Style « effets » de la direction artistique de l’univers : description (ex. « magie glacée et cristalline », « sombre et fumeuse »), rendu auto/default/crystalline/smoky (auto : déduit de la description) et couleur par thème (#rrggbb). expected_revision : absent la première fois, sinon la révision lue. Écriture codex:write.', annotations=UPDATE)
    async def set_visual_effects_style(universe_id: LocalId, ctx: Context, description: Localized | None = None, render: Render = 'auto',
                                       colors: dict[Theme, Color] | None = None,
                                       expected_revision: Annotated[int, Field(ge=1)] | None = None,
                                       campaign_ref: CampaignRef | None = None) -> OpenResult:
        value = EffectsStyle(description=description, render=render, colors=colors or {}, expected_revision=expected_revision)
        return await invoke(ctx, lambda service, who: service.set_visual_effects_style(who, universe_id, value, campaign_ref=campaign_ref))

    @server.tool(description='Fiche « direction artistique » de l’univers (ou de la version de la campagne avec campaign_ref) : images (style, références, palette, à éviter), son (musique, bruitages), voix (ton), interface (accent, police des titres), notes du MJ, style des effets visuels, status none/proposed/modified, révision et theme (accent vérifié et police appliqués par les interfaces des parties). Un joueur ne reçoit que la partie interface et theme. Aucune écriture.', annotations=READ)
    async def get_art_direction(universe_id: LocalId, ctx: Context, campaign_ref: CampaignRef | None = None) -> OpenResult:
        return await invoke(ctx, lambda service, who: service.get_art_direction(who, universe_id, campaign_ref=campaign_ref))

    @server.tool(description='Remplacer la fiche « direction artistique » d’un bloc : une partie absente est vidée, donc relire la fiche avant. Textes en FR et EN ; références : media:asset/… ; couleurs #rrggbb. Interface : accent remplacé par une teinte voisine lisible et distincte des couleurs de sens si besoin (adjusted dans la réponse) ; title_font parmi ' + FONTS + '. proposed=true pour une proposition de l’IA : refusée (conflict) si le créateur a déjà modifié la fiche. expected_revision : absent si la révision lue est vide, sinon la révision lue. Les effets visuels se règlent avec set_visual_effects_style. Écriture codex:write.', annotations=UPDATE)
    async def set_art_direction(universe_id: LocalId, ctx: Context, images: ImagesPart | None = None, sound: SoundPart | None = None,
                                voice: VoicePart | None = None, interface: InterfacePart | None = None,
                                gm_notes: StyleText | None = None, proposed: bool = False,
                                expected_revision: Annotated[int, Field(ge=1)] | None = None,
                                campaign_ref: CampaignRef | None = None) -> OpenResult:
        value = ArtDirectionSet(images=images or ImagesPart(), sound=sound or SoundPart(), voice=voice or VoicePart(),
                                interface=interface or InterfacePart(), gm_notes=gm_notes, proposed=proposed,
                                expected_revision=expected_revision)
        return await invoke(ctx, lambda service, who: service.set_art_direction(who, universe_id, value, campaign_ref=campaign_ref))

    @server.tool(description='Proposer la fiche « direction artistique » tirée du lore (tâche art_direction de la file) : images, son, voix, interface (title_font parmi ' + FONTS + ', sinon celle de la charte ; accent ajusté au besoin, voir adjusted) ; statut proposed, notes du MJ gardées. Refusée (conflict) si le créateur a modifié la fiche. expected_revision : révision lue dans get_task_material. Architecte seulement (scope codex:prepare).', annotations=UPDATE)
    async def propose_art_direction(universe_id: LocalId, ctx: Context, images: ImagesPart | None = None,
                                    sound: SoundPart | None = None, voice: VoicePart | None = None,
                                    interface: InterfacePart | None = None,
                                    expected_revision: Annotated[int, Field(ge=1)] | None = None) -> OpenResult:
        value = ArtDirectionProposal(images=images or ImagesPart(), sound=sound or SoundPart(), voice=voice or VoicePart(),
                                     interface=interface or InterfacePart(), expected_revision=expected_revision)
        return await invoke(ctx, lambda service, who: service.propose_art_direction(who, universe_id, value))

    return server
