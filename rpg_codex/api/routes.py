"""REST adapts only the verified shared access facade."""
import asyncio
import json
from urllib.parse import urlencode
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from pydantic import Field, ValidationError

from rpg_codex.demo import package
from rpg_codex.domain.archive import MAX_BYTES
from rpg_codex.domain.authoring import validation_details
from rpg_codex.domain.house_rules import HouseRuleCreate, HouseRuleDecision, HouseRulePatch
from rpg_codex.domain.music import MusicDecision, MusicMixin, MusicRequestCreate, SongCreate, SongDecision
from rpg_codex.domain.random_tables import RandomTableCreate, RandomTablePatch, RandomTableProposal, RandomTableTry
from rpg_codex.domain.identities import IdentityConfirm, IdentityPatch, IdentityProposal, LinesSubmit, PortraitToken
from rpg_codex.domain.art_direction import ArtDirectionProposal, ArtDirectionSet, StylePrecisionSet
from rpg_codex.domain.restyle import Regenerate
from rpg_codex.domain.visual_effects import EffectOverride, EffectsRequest, EffectsStyle
from rpg_codex.domain import maps3d
from rpg_codex.domain.maps3d import MAX_PACKAGE_BYTES, FallbackMap, Map3DImport, Map3DOptions
from rpg_codex.domain.maps import (AreasUpdate, FoundryImport, KnowledgeSet, MapGenerate, MapImport, MapPatch, PlacesUpdate,
                                   UvttImport, WallsUpdate)
from rpg_codex.domain.preparation import (ImprovisationMark, ImprovisedElementCreate, PreparationSubmit, PreparedCorrection,
                                         PreparedRegenerate, UsageRecord)
from rpg_codex.domain.pending import PendingDecision, UndoRequest
from rpg_codex.domain import live
from rpg_codex.domain.cocreation import HistoryRestore, PresenceUpdate
from rpg_codex.domain.access import AccessService
from rpg_codex.core.actor import VerifiedActor
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.tasks import TaskLaunch, TaskReport
from rpg_codex.domain.schemas import (EditionId, EntityCreate, EntityPatch, EntityType, LocalId, RelationCreate,
                                     RelationKind, RelationPatch, ReorderRequest, StrictModel, UniverseCreate, UniversePatch, GENRE)
from rpg_codex.core.assistant import AssistantChat
from rpg_codex.core.auth import member_token
from .dependencies import access, actor, strict_query
from rpg_codex.domain.models import CampaignUniverse, Revelation, UniverseGMGrant, UniverseServiceGrant
from .schemas import (CampaignLink, CampaignRef, Consent, ConsentView, EntityInput, ErrorEnvelope, GMGrant, ImportReport, Lang,
                      NotesReport, Page, PolicyPage, Readiness, Removal, ResourceView, Reveal, RevelationView, ReviewReport,
                      SearchPage, ScenarioRef, ServiceGrant, ShareRecipientAdd, ShareSet, Slug, UniverseCopyCreate, StartLocation, VersionSelection, BaseUpdateDecision,
                      Withdrawal, WorldEventProposals, WorldEventResolution, WorldEventValidation, WorldLink, WorldNewsSeen, WorldSet)

router = APIRouter(prefix='/api/v1', dependencies=[Depends(strict_query)],
    responses={code: {'model': ErrorEnvelope} for code in (400, 401, 403, 404, 409, 422, 429, 500, 503)})
Actor = Annotated[object, Depends(actor)]
Access = Annotated[object, Depends(access)]
Sharing = Annotated[AccessService, Depends(access)]  # typé : le partage n'entre pas dans mypy-baseline.txt
CoCreation = Annotated[AccessService, Depends(access)]  # typé, de même (partage d'univers, lot 2)
Styles = Annotated[AccessService, Depends(access)]  # typé, de même (direction artistique, lot 1)
Maps3D = Annotated[AccessService, Depends(access)]  # typé, de même (cartes 3D, lot 1)
Member = Annotated[VerifiedActor, Depends(actor)]
Campaign = Annotated[CampaignRef | None, Query()]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]
Revision = Annotated[int, Query(ge=1)]
Types = Annotated[list[EntityType] | None, Query()]
Tags = Annotated[list[str] | None, Query(max_length=100)]
VIEW = {'response_model': ResourceView, 'response_model_exclude_unset': True}
PAGE = {'response_model': Page, 'response_model_exclude_unset': True}


@router.get('/studio-choices')
def studio_choices(who: Actor, service: Access, lang: Lang = 'fr'):
    service._actor(who, 'read')
    if who.token_use != 'user': raise DomainError('forbidden')
    return service.membership.choices(who,lang)


@router.get('/studio-editions')
def studio_editions(who: Actor, service: Access, lang: Lang = 'fr'):
    service._actor(who, 'read')
    return service.rules.editions(lang)


@router.get('/studio-schema')
def studio_schema(who: Actor) -> dict:
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.schemas import DATA_SCHEMAS, Source
    AccessService._actor(who, 'read')
    schemas = {}
    for model in (*DATA_SCHEMAS.values(), Source):
        definition = model.model_json_schema(ref_template='#/components/schemas/{model}')
        schemas.update(definition.pop('$defs', {}))
        schemas[model.__name__] = definition
    return {'schemas': schemas}


def uid(slug):
    return 'universe/' + slug


def match(value, slug):
    if value.universe_id != uid(slug):
        raise DomainError('validation_error')


def entity_input(value):
    """Convert the discriminated transport shape through domain validators."""
    try:
        return EntityCreate.model_validate(value.model_dump(exclude_unset=True))
    except ValidationError as error:
        raise DomainError('validation_error', validation_details(error, prefix='entity')) from None


@router.get('/demo')
def demo(who: Actor) -> dict:
    """Paquet de la démo de recette, lisible par tout utilisateur connecté (contenu synthétique, docs/demo.md)."""
    return package()


@router.get('/universes', **PAGE)
def universes(who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0):
    return service.list_universes(who, campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset)


@router.post('/universes', status_code=201, **VIEW)
def create_universe(value: UniverseCreate, who: Actor, service: Access):
    return service.create_universe(who, value)


@router.get('/universes/{slug}', **VIEW)
def universe(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en', view: Literal['localized', 'bilingual'] = 'localized'):
    return service.get_universe(who, uid(slug), campaign_ref=campaign_ref, lang=lang, bilingual=view == 'bilingual')


@router.get('/universes/{slug}/studio-context')
def studio_context(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.studio_context(who, uid(slug), campaign_ref=campaign_ref)


@router.get('/universes/{slug}/rules-options')
def rules_options(slug: Slug, who: Actor, service: Access, type: Literal['monster', 'equipment', 'magic_item'],
                  campaign_ref: Campaign = None, q: Annotated[str, Query(max_length=200)] = '', lang: Lang = 'en') -> dict:
    return service.rules_options(who, uid(slug), type, campaign_ref=campaign_ref, q=q, lang=lang)


@router.get('/universes/{slug}/preview-player')
def preview_player(slug: Slug, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()], lang: Lang = 'en') -> dict:
    return service.preview_player(who, uid(slug), campaign_ref=campaign_ref, lang=lang)


@router.patch('/universes/{slug}', **VIEW)
def patch_universe(slug: Slug, value: UniversePatch, who: Actor, service: Access, campaign_ref: Campaign = None):
    return service.update_universe(who, uid(slug), value, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/entities', **PAGE)
def entities(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en',
             types: Types = None, tags: Tags = None, limit: Limit = 50, offset: Offset = 0, improvised: bool | None = None):
    return service.list_entities(who, uid(slug), campaign_ref=campaign_ref, lang=lang, types=types, tags=tags, limit=limit, offset=offset,
                                 improvised=improvised)


@router.post('/universes/{slug}/entities', status_code=201, **VIEW)
def create_entity(slug: Slug, value: EntityInput, who: Actor, service: Access, response: Response, campaign_ref: Campaign = None):
    value = entity_input(value)
    match(value, slug)
    return proposed(service.create_entity(who, value, campaign_ref=campaign_ref), response)


def proposed(result, response):
    """Création proposée par un contributeur (PU-17) : 202, l'élément n'existe qu'une fois la proposition acceptée."""
    if 'pending_change' in result:
        response.status_code = 202
    return result


@router.get('/universes/{slug}/entities/{type}/{entity_slug}', **VIEW)
def entity(slug: Slug, type: EntityType, entity_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
           lang: Lang = 'en', view: Literal['localized', 'bilingual'] = 'localized', resolve_rules: bool = False):
    return service.get_entity(who, uid(slug), type + '/' + entity_slug, campaign_ref=campaign_ref, lang=lang,
                              bilingual=view == 'bilingual', resolve_rules=resolve_rules)


@router.patch('/universes/{slug}/entities/{type}/{entity_slug}', **VIEW)
def patch_entity(slug: Slug, type: EntityType, entity_slug: Slug, value: EntityPatch, who: Actor, service: Access, campaign_ref: Campaign = None):
    return service.update_entity(who, uid(slug), type + '/' + entity_slug, value, campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/entities/{type}/{entity_slug}', status_code=204)
def delete_entity(slug: Slug, type: EntityType, entity_slug: Slug, who: Actor, service: Access, expected_revision: Revision, campaign_ref: Campaign = None):
    return deleted(service.delete_entity(who, uid(slug), type + '/' + entity_slug, expected_revision, campaign_ref=campaign_ref))


def deleted(result):
    """Suppression proposée par un contributeur (PU-17) : 202 et la proposition ; sinon 204."""
    if isinstance(result, dict) and 'pending_change' in result:
        return JSONResponse(jsonable_encoder(result), status_code=202)
    return Response(status_code=204)


@router.get('/universes/{slug}/relations', **PAGE)
def relations(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0,
              source_id: LocalId | None = None, target_id: LocalId | None = None, kind: RelationKind | None = None):
    return service.list_relations(who, uid(slug), campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset,
                                  source_id=source_id, target_id=target_id, kind=kind)


@router.post('/universes/{slug}/relations', status_code=201, **VIEW)
def create_relation(slug: Slug, value: RelationCreate, who: Actor, service: Access, response: Response,
                    campaign_ref: Campaign = None):
    match(value, slug)
    return proposed(service.create_relation(who, value, campaign_ref=campaign_ref), response)


@router.get('/universes/{slug}/relations/{relation_slug}', **VIEW)
def relation(slug: Slug, relation_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en'):
    return service.get_relation(who, uid(slug), 'relation/' + relation_slug, campaign_ref=campaign_ref, lang=lang)


@router.patch('/universes/{slug}/relations/{relation_slug}', **VIEW)
def patch_relation(slug: Slug, relation_slug: Slug, value: RelationPatch, who: Actor, service: Access, campaign_ref: Campaign = None):
    return service.update_relation(who, uid(slug), 'relation/' + relation_slug, value, campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/relations/{relation_slug}', status_code=204)
def delete_relation(slug: Slug, relation_slug: Slug, who: Actor, service: Access, expected_revision: Revision, campaign_ref: Campaign = None):
    return deleted(service.delete_relation(who, uid(slug), 'relation/' + relation_slug, expected_revision,
                                           campaign_ref=campaign_ref))


@router.get('/universes/{slug}/gm-grants', response_model=PolicyPage[UniverseGMGrant])
def gm_grants(slug: Slug, who: Actor, service: Access, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0):
    return service.list_gm_grants(who, uid(slug), lang=lang, limit=limit, offset=offset)


@router.post('/universes/{slug}/gm-grants', status_code=201, response_model=UniverseGMGrant)
def grant_gm(slug: Slug, value: GMGrant, who: Actor, service: Access) -> dict:
    return service.grant_gm(who, uid(slug), value.user_sub, can_edit=value.can_edit)


@router.delete('/universes/{slug}/gm-grants/{user_slug}', status_code=204)
def revoke_gm(slug: Slug, user_slug: Slug, who: Actor, service: Access):
    service.revoke_gm(who, uid(slug), 'user/' + user_slug)
    return Response(status_code=204)


@router.get('/universes/{slug}/sharing')
def sharing(slug: Slug, who: Actor, service: Sharing) -> dict:
    """Partage de l'univers et de ses scénarios partagés à part (créateur seul, PU-1, PU-3)."""
    return service.get_sharing(who, uid(slug))


@router.put('/universes/{slug}/sharing')
def set_sharing(slug: Slug, value: ShareSet, who: Actor, service: Sharing) -> dict:
    return service.set_sharing(who, uid(slug), value.level, scenario_id=value.scenario_id, copy_allowed=value.copy_allowed)


@router.post('/universes/{slug}/sharing/recipients', status_code=201)
def add_share_recipient(slug: Slug, value: ShareRecipientAdd, who: Actor, service: Sharing) -> dict:
    return service.add_share_recipient(who, uid(slug), value.user_sub, scenario_id=value.scenario_id)


@router.delete('/universes/{slug}/sharing/recipients/{user_slug}', status_code=204)
def remove_share_recipient(slug: Slug, user_slug: Slug, who: Actor, service: Sharing,
                           scenario_id: Annotated[ScenarioRef | None, Query()] = None):
    service.remove_share_recipient(who, uid(slug), 'user/' + user_slug, scenario_id=scenario_id)
    return Response(status_code=204)


@router.put('/universes/{slug}/withdrawal')
def withdrawal(slug: Slug, value: Withdrawal, who: Member, service: Sharing) -> dict:
    """Retrait par la modération (PU-24) : jeton de l'admin de rpg-hub qui le décide (rôle global `admin`)."""
    return service.withdraw(who, uid(slug), value.withdrawn, scenario_id=value.scenario_id)


@router.get('/library')
def library(who: Member, service: Sharing, genre: Annotated[str | None, Query(pattern=GENRE)] = None, lang: Lang = 'en',
            limit: Limit = 50, offset: Offset = 0) -> dict:
    """Bibliothèque publique (PU-22) : fiche d'aperçu des univers et scénarios `public`, pour tout membre connecté."""
    return service.library(who, genre=genre, lang=lang, limit=limit, offset=offset)


EventHex = Annotated[str, Path(pattern='^[0-9a-f]{32}$')]
CampaignQuery = Annotated[CampaignRef, Query()]


@router.get('/universes/{slug}/worlds')
def worlds(slug: Slug, who: Actor, service: Sharing) -> dict:
    """Mondes partagés de l'univers, leurs campagnes et leurs conflits à trancher (créateur seul, PU-8, PU-11)."""
    return service.list_worlds(who, uid(slug))


@router.put('/universes/{slug}/worlds/{world_slug}')
def set_world(slug: Slug, world_slug: Slug, value: WorldSet, who: Actor, service: Sharing) -> dict:
    return service.set_world(who, uid(slug), 'world/' + world_slug, value.name)


@router.post('/universes/{slug}/worlds/{world_slug}/campaigns', status_code=201)
def link_world_campaign(slug: Slug, world_slug: Slug, value: WorldLink, who: Actor, service: Sharing) -> dict:
    return service.link_world_campaign(who, uid(slug), 'world/' + world_slug, value.campaign_ref)


@router.delete('/universes/{slug}/worlds/{world_slug}/campaigns/{campaign_slug}', status_code=204)
def unlink_world_campaign(slug: Slug, world_slug: Slug, campaign_slug: Slug, who: Actor, service: Sharing):
    service.unlink_world_campaign(who, uid(slug), 'world/' + world_slug, 'campaign/' + campaign_slug)
    return Response(status_code=204)


@router.get('/universes/{slug}/world-events')
def world_conflicts(slug: Slug, who: Actor, service: Sharing) -> dict:
    """Événements officiels, en conflit ou rejetés de tous les mondes de l'univers (créateur seul)."""
    return service.world_conflicts(who, uid(slug))


@router.post('/universes/{slug}/world-events/{event_hex}/resolve')
def resolve_world_event(slug: Slug, event_hex: EventHex, value: WorldEventResolution, who: Actor, service: Sharing) -> dict:
    """Le créateur tranche un conflit : officiel (réécrit au besoin) ou rejeté (PU-11)."""
    return service.resolve_world_event(who, uid(slug), 'event/' + event_hex, value.decision,
                                       **value.model_dump(exclude={'decision'}))


@router.get('/universes/{slug}/world')
def world_events(slug: Slug, who: Actor, service: Sharing, campaign_ref: CampaignQuery) -> dict:
    """Monde de la campagne pour son MJ : ses événements et la chronique officielle des autres campagnes."""
    return service.world_events(who, uid(slug), campaign_ref=campaign_ref)


@router.post('/universes/{slug}/world/events', status_code=201)
def propose_world_events(slug: Slug, value: WorldEventProposals, who: Actor, service: Sharing, campaign_ref: CampaignQuery) -> dict:
    """Événements marquants proposés par le MJ IA ou le MJ ; rien ne sort de la campagne avant validation (PU-9)."""
    return service.propose_world_events(who, uid(slug), campaign_ref=campaign_ref,
                                        proposals=[item.model_dump() for item in value.proposals])


@router.post('/universes/{slug}/world/events/{event_hex}/validate')
def validate_world_event(slug: Slug, event_hex: EventHex, value: WorldEventValidation, who: Actor, service: Sharing,
                         campaign_ref: CampaignQuery) -> dict:
    """Le MJ humain de la campagne rend l'événement officiel ou l'écarte (PU-9, PU-12)."""
    return service.validate_world_event(who, uid(slug), 'event/' + event_hex, campaign_ref=campaign_ref,
                                        **value.model_dump())


@router.get('/universes/{slug}/world/news')
def world_news(slug: Slug, who: Actor, service: Sharing, campaign_ref: CampaignQuery) -> dict:
    """Nouvelles du monde que le MJ de la campagne n'a pas encore vues, avec la rumeur pour ses joueurs (PU-10)."""
    return service.world_news(who, uid(slug), campaign_ref=campaign_ref)


@router.post('/universes/{slug}/world/news/seen')
def mark_world_news_seen(slug: Slug, value: WorldNewsSeen, who: Actor, service: Sharing, campaign_ref: CampaignQuery) -> dict:
    return service.mark_world_news_seen(who, uid(slug), campaign_ref=campaign_ref, upto_seq=value.upto_seq)


@router.post('/universes/{slug}/copies', status_code=201)
def copy_universe(slug: Slug, value: UniverseCopyCreate, who: Actor, service: Sharing) -> dict:
    """Copie à soi d'un univers reçu, si son créateur l'autorise (PU-14)."""
    return service.copy_universe(who, uid(slug), value.id)


@router.get('/universes/{slug}/copy-updates')
def copy_updates(slug: Slug, who: Actor, service: Sharing, lang: Lang = 'en') -> dict:
    """Améliorations de l'univers copié proposées à la copie (PU-15)."""
    return service.copy_updates(who, uid(slug), lang=lang)


@router.post('/universes/{slug}/copy-updates')
def decide_copy_updates(slug: Slug, value: BaseUpdateDecision, who: Actor, service: Sharing) -> dict:
    """Accepte ou refuse des améliorations pour la copie ; jamais imposées (PU-15)."""
    return service.decide_copy_updates(who, uid(slug), resource_ids=value.resource_ids, decision=value.decision)


@router.get('/universes/{slug}/campaigns', response_model=PolicyPage[CampaignUniverse])
def campaigns(slug: Slug, who: Actor, service: Access, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0):
    return service.list_campaigns(who, uid(slug), lang=lang, limit=limit, offset=offset)


@router.post('/universes/{slug}/campaigns', status_code=201, response_model=CampaignUniverse)
def link_campaign(slug: Slug, value: CampaignLink, who: Actor, service: Access) -> dict:
    return service.link_campaign(who, uid(slug), value.campaign_ref, version_from=value.version_from)


@router.delete('/universes/{slug}/campaigns/{campaign_slug}', status_code=204)
def unlink_campaign(slug: Slug, campaign_slug: Slug, who: Actor, service: Access):
    service.unlink_campaign(who, uid(slug), 'campaign/' + campaign_slug)
    return Response(status_code=204)


@router.get('/universes/{slug}/versions')
def versions(slug: Slug, who: Actor, service: Access, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0) -> dict:
    """Versions de campagne de l'univers (créateur seul) avec leurs écarts à la base."""
    return service.list_versions(who, uid(slug), lang=lang, limit=limit, offset=offset)


@router.get('/universes/{slug}/version')
def version(slug: Slug, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()], lang: Lang = 'en') -> dict:
    return service.get_version(who, uid(slug), campaign_ref=campaign_ref, lang=lang)


@router.get('/universes/{slug}/version/changes')
def version_changes(slug: Slug, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()], lang: Lang = 'en') -> dict:
    """Ce que la campagne a changé par rapport à la base (MC-14)."""
    return service.version_changes(who, uid(slug), campaign_ref=campaign_ref, lang=lang)


@router.post('/universes/{slug}/version/promote')
def promote(slug: Slug, value: VersionSelection, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()]) -> dict:
    """Remonte des changements de la campagne dans l'univers de base (créateur seul, MC-14)."""
    return service.promote(who, uid(slug), campaign_ref=campaign_ref, resource_ids=value.resource_ids)


@router.get('/universes/{slug}/version/base-updates')
def base_updates(slug: Slug, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()], lang: Lang = 'en') -> dict:
    """Modifications de la base proposées à la campagne (MC-15)."""
    return service.base_updates(who, uid(slug), campaign_ref=campaign_ref, lang=lang)


@router.post('/universes/{slug}/version/base-updates')
def decide_base_updates(slug: Slug, value: BaseUpdateDecision, who: Actor, service: Access,
                        campaign_ref: Annotated[CampaignRef, Query()]) -> dict:
    """Accepte ou refuse des modifications de la base pour la campagne ; jamais imposées (MC-15)."""
    return service.decide_base_updates(who, uid(slug), campaign_ref=campaign_ref, resource_ids=value.resource_ids,
                                       decision=value.decision)


@router.get('/universes/{slug}/service-grants', response_model=PolicyPage[UniverseServiceGrant])
def service_grants(slug: Slug, who: Actor, service: Access, lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0):
    return service.list_service_grants(who, uid(slug), lang=lang, limit=limit, offset=offset)


@router.post('/universes/{slug}/service-grants', status_code=201, response_model=UniverseServiceGrant)
def grant_service(slug: Slug, value: ServiceGrant, who: Actor, service: Access) -> dict:
    return service.grant_service(who, uid(slug), value.service_sub, value.campaign_ref, value.operations)


@router.delete('/universes/{slug}/service-grants/{grant_slug}', status_code=204)
def revoke_service(slug: Slug, grant_slug: Slug, who: Actor, service: Access):
    service.revoke_service_id(who, uid(slug), 'service-grant/' + grant_slug)
    return Response(status_code=204)


@router.get('/universes/{slug}/house-rules')
def house_rules(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                status: Literal['proposed', 'validated', 'rejected', 'superseded', 'withdrawn'] | None = None,
                lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0) -> dict:
    return service.list_house_rules(who, uid(slug), campaign_ref=campaign_ref, status=status, lang=lang, limit=limit, offset=offset)


@router.get('/universes/{slug}/house-rules/context')
def house_rules_context(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Règles maison validées, prêtes pour `context.house_rules` de rpg-rules (lot 8)."""
    return service.house_rules_context(who, uid(slug), campaign_ref=campaign_ref)


@router.post('/universes/{slug}/house-rules', status_code=201)
def propose_house_rule(slug: Slug, value: HouseRuleCreate, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.propose_house_rule(who, uid(slug), value, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/house-rules/{rule_slug}')
def house_rule(slug: Slug, rule_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.get_house_rule(who, uid(slug), 'house-rule/' + rule_slug, campaign_ref=campaign_ref)


@router.patch('/universes/{slug}/house-rules/{rule_slug}')
def update_house_rule(slug: Slug, rule_slug: Slug, patch: HouseRulePatch, who: Actor, service: Access,
                      campaign_ref: Campaign = None) -> dict:
    return service.update_house_rule(who, uid(slug), 'house-rule/' + rule_slug, patch, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/house-rules/{rule_slug}/decision')
def decide_house_rule(slug: Slug, rule_slug: Slug, decision: HouseRuleDecision, who: Actor, service: Access) -> dict:
    """Valider, refuser ou retirer : le MJ de l'univers (propriétaire) seul."""
    return service.decide_house_rule(who, uid(slug), 'house-rule/' + rule_slug, decision)


# ---------- Tables aléatoires (CDC Tables aléatoires, lot 0) : voir docs/random-tables.md ; vue MJ seule ----------
@router.get('/universes/{slug}/random-tables')
def random_tables(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                  category: Literal['encounter', 'loot', 'name', 'rumor', 'event', 'other'] | None = None,
                  status: Literal['proposed', 'corrected'] | None = None,
                  lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0) -> dict:
    return service.list_random_tables(who, uid(slug), campaign_ref=campaign_ref, category=category, status=status, lang=lang,
                                      limit=limit, offset=offset)


@router.post('/universes/{slug}/random-tables', status_code=201)
def create_random_table(slug: Slug, value: RandomTableCreate, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.create_random_table(who, uid(slug), value, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/base-random-tables')
def base_random_tables(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    return service.base_random_tables(who, uid(slug), campaign_ref=campaign_ref, lang=lang)


@router.post('/universes/{slug}/random-tables/{table_slug}/try')
def try_random_table(slug: Slug, table_slug: Slug, who: Actor, service: Access, value: RandomTableTry | None = None,
                     campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    value = value or RandomTableTry()
    return service.try_random_table(who, uid(slug), 'random-table/' + table_slug, campaign_ref=campaign_ref, party=value.party,
                                    difficulty=value.difficulty, seed=value.seed, lang=lang)


@router.post('/universes/{slug}/random-tables/propose', status_code=202)
def request_random_table_proposal(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """L'IA propose les tables de l'univers à partir du lore (lot 1, TA-2) : tâche `random_tables` de la liste de tâches."""
    return service.request_random_table_proposal(who, uid(slug), campaign_ref=campaign_ref)


@router.post('/universes/{slug}/random-tables/proposed')
def store_proposed_random_tables(slug: Slug, proposal: RandomTableProposal, who: Actor, service: Access) -> dict:
    """Tables proposées par l'architecte de rpg-gm-agents (scope codex:prepare) ; une table corrigée n'est jamais réécrite."""
    return service.store_proposed_random_tables(who, uid(slug), proposal)


@router.get('/universes/{slug}/random-tables/{table_slug}')
def random_table(slug: Slug, table_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.get_random_table(who, uid(slug), 'random-table/' + table_slug, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/random-tables/{table_slug}/rules-context')
def random_table_rules_context(slug: Slug, table_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """La table et ses tables liées, prêtes pour `action.table` / `action.tables` de l'action `roll_table` de rpg-rules."""
    return service.random_table_rules_context(who, uid(slug), 'random-table/' + table_slug, campaign_ref=campaign_ref)


@router.patch('/universes/{slug}/random-tables/{table_slug}')
def update_random_table(slug: Slug, table_slug: Slug, patch: RandomTablePatch, who: Actor, service: Access,
                        campaign_ref: Campaign = None) -> dict:
    return service.update_random_table(who, uid(slug), 'random-table/' + table_slug, patch, campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/random-tables/{table_slug}', status_code=204)
def delete_random_table(slug: Slug, table_slug: Slug, expected_revision: Revision, who: Actor, service: Access,
                        campaign_ref: Campaign = None):
    service.delete_random_table(who, uid(slug), 'random-table/' + table_slug, expected_revision=expected_revision,
                                campaign_ref=campaign_ref)
    return Response(status_code=204)


# ---------- Préparation du scénario en amont (lot 0) : voir docs/preparation.md ----------
Owner = Annotated[LocalId, Query()]
ElementKindQuery = Literal['narration', 'image', 'music', 'npc_line', 'waiting_text', 'loot', 'merchant']


@router.get('/preparation/queue')
def preparation_queue(who: Actor, service: Access, limit: Limit = 20, offset: Offset = 0) -> dict:
    """File des scènes et univers à préparer ; agent de préparation seulement (service, scope codex:prepare)."""
    return service.preparation_queue(who, limit=limit, offset=offset)


@router.get('/universes/{slug}/preparation/material')
def preparation_material(slug: Slug, owner_id: Owner, who: Actor, service: Access) -> dict:
    return service.preparation_material(who, uid(slug), owner_id)


@router.post('/universes/{slug}/preparation/elements')
def store_prepared_elements(slug: Slug, owner_id: Owner, submit: PreparationSubmit, who: Actor, service: Access) -> dict:
    return service.store_prepared_elements(who, uid(slug), owner_id, submit)


@router.get('/universes/{slug}/preparation/progress')
def preparation_progress(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                         scenario_id: Annotated[LocalId | None, Query()] = None) -> dict:
    return service.preparation_progress(who, uid(slug), scenario_id=scenario_id, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/prepared')
def prepared_elements(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                      owner_id: Annotated[LocalId | None, Query()] = None, kind: ElementKindQuery | None = None,
                      status: Literal['in_progress', 'ready', 'error', 'corrected'] | None = None,
                      improvised: bool | None = None, limit: Limit = 50, offset: Offset = 0) -> dict:
    return service.list_prepared_elements(who, uid(slug), campaign_ref=campaign_ref, owner_id=owner_id, kind=kind, status=status,
                                          improvised=improvised, limit=limit, offset=offset)


@router.post('/universes/{slug}/prepared', status_code=201)
def add_improvised_element(slug: Slug, value: ImprovisedElementCreate, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Élément inventé en partie (MJ humain ou IA), réintégré dans l'univers et marqué « improvisé »."""
    return service.add_improvised_element(who, uid(slug), value, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/prepared/{element_slug}')
def prepared_element(slug: Slug, element_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.get_prepared_element(who, uid(slug), 'prepared/' + element_slug, campaign_ref=campaign_ref)


@router.patch('/universes/{slug}/prepared/{element_slug}')
def correct_prepared_element(slug: Slug, element_slug: Slug, patch: PreparedCorrection, who: Actor, service: Access,
                             campaign_ref: Campaign = None) -> dict:
    """Correction à la main : l'élément ne sera plus jamais regénéré automatiquement."""
    return service.correct_prepared_element(who, uid(slug), 'prepared/' + element_slug, patch, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/prepared/{element_slug}/regenerate')
def regenerate_prepared_element(slug: Slug, element_slug: Slug, request: PreparedRegenerate, who: Actor, service: Access,
                                campaign_ref: Campaign = None) -> dict:
    return service.regenerate_prepared_element(who, uid(slug), 'prepared/' + element_slug, request, campaign_ref=campaign_ref)


# ---------- Studio : écoute et remplacement des médias préparés (lot 3, voir docs/preparation.md) ----------
MAX_REPLACEMENT_BYTES = 8 * 1024 * 1024  # borne des imports de rpg-media
MIME_ALIASES = {'audio/x-wav': 'audio/wav', 'audio/wave': 'audio/wav', 'audio/vnd.wave': 'audio/wav', 'audio/mp3': 'audio/mpeg',
                'image/jpg': 'image/jpeg'}
MEDIA_BODY = {'requestBody': {'required': True, 'content': {mime: {'schema': {'type': 'string', 'format': 'binary'}}
                                                            for mime in ('image/png', 'image/jpeg', 'audio/wav', 'audio/mpeg')}}}


def prepared_media(request):
    media = getattr(request.app.state, 'prepared_media', None)
    if media is None:
        raise DomainError('service_unavailable')  # CODEX_MEDIA_ORIGIN non configuré : le Studio montre les textes seuls
    return media


@router.get('/universes/{slug}/prepared/{element_slug}/media/{index}')
def prepared_media_file(slug: Slug, element_slug: Slug, index: Annotated[int, Path(ge=0, le=63)], request: Request,
                        who: Actor, service: Access, campaign_ref: Campaign = None):
    """Fichier d'un élément préparé (voix, image, ambiance), relayé depuis rpg-media après contrôle de la vue MJ complète."""
    element = service.get_prepared_element(who, uid(slug), 'prepared/' + element_slug, campaign_ref=campaign_ref)
    assets = (element.get('media') or {}).get('assets') or []
    if not isinstance(assets, list) or index >= len(assets):
        raise DomainError('not_found')
    if music_service(service).rejected_music(uid(slug), assets[index]):
        raise DomainError('not_found')  # morceau rejeté par le créateur : jamais joué (Musique générée, MG-5)
    content, mime = prepared_media(request).file(assets[index], uid(slug))
    return Response(content, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                                       'Content-Disposition': 'inline'})


# ---------- Bibliothèque musicale de l'univers (CDC Musique générée en local, lot 2 ; docs/music.md) ----------
TrackSlug = Annotated[str, Path(pattern=r'^[0-9a-f]{12}$')]
Music = Annotated[MusicMixin, Depends(access)]


def music_service(service) -> MusicMixin:
    return service


@router.get('/universes/{slug}/music')
def universe_music(slug: Slug, who: Actor, service: Music, campaign_ref: Campaign = None,
                   scene_id: Annotated[str | None, Query(max_length=200)] = None, include_rejected: bool = False) -> dict:
    """Morceaux de l'univers (gardés, à écouter ; rejetés sur demande) et demandes en attente ou en échec. Vue MJ."""
    return service.list_universe_music(who, uid(slug), campaign_ref=campaign_ref, scene_id=scene_id,
                                       include_rejected=include_rejected)


@router.post('/universes/{slug}/music/requests', status_code=202)
def request_universe_music(slug: Slug, value: MusicRequestCreate, who: Actor, service: Music,
                           campaign_ref: Campaign = None) -> dict:
    """Nouvelle demande, ou « une autre version » (même description, autre graine) : le codex soumet le job à rpg-media."""
    return service.request_universe_music(who, uid(slug), value, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/music/{track}/decision')
def decide_universe_music(slug: Slug, track: TrackSlug, decision: MusicDecision, who: Actor, service: Music,
                          campaign_ref: Campaign = None) -> dict:
    """Garder, rejeter ou remettre « à écouter » : un humain du Studio seulement (MG-5)."""
    return service.decide_universe_music(who, uid(slug), 'music/' + track, decision, campaign_ref=campaign_ref)


# Chansons du monde du jeu (lot 5) : le créateur demande, la préparation écrit les paroles, le créateur les valide.
SongSlug = Annotated[str, Path(pattern=r'^[0-9a-f]{12}$')]


@router.post('/universes/{slug}/songs', status_code=202)
def request_universe_song(slug: Slug, value: SongCreate, who: Actor, service: Music, campaign_ref: Campaign = None) -> dict:
    """Une chanson attend ses paroles, écrites par la préparation depuis le lore (MG-12, MG-13)."""
    return service.request_universe_song(who, uid(slug), value, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/songs/{song}/decision')
def decide_universe_song(slug: Slug, song: SongSlug, decision: SongDecision, who: Actor, service: Music,
                         campaign_ref: Campaign = None) -> dict:
    """Valider les paroles (puis générer), redemander une écriture ou abandonner : un humain du Studio seulement."""
    return service.decide_universe_song(who, uid(slug), 'song/' + song, decision, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/music/{track}/file')
def universe_music_file(slug: Slug, track: TrackSlug, request: Request, who: Actor, service: Music,
                        campaign_ref: Campaign = None):
    """Fichier d'un morceau, relayé depuis rpg-media après contrôle de la vue MJ ; un rejeté, au Studio seulement."""
    ref = service.universe_music_asset(who, uid(slug), 'music/' + track, campaign_ref=campaign_ref)
    content, mime = prepared_media(request).file(ref, uid(slug))
    return Response(content, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                                       'Content-Disposition': 'inline'})


@router.post('/universes/{slug}/prepared/{element_slug}/media', openapi_extra=MEDIA_BODY)
async def replace_prepared_media(slug: Slug, element_slug: Slug, expected_revision: Revision, request: Request, who: Actor,
                                 service: Access, campaign_ref: Campaign = None) -> dict:
    """Le créateur remplace le fichier d'un élément (PS-5) : l'élément devient « corrigé à la main » (PS-6)."""
    import hashlib
    from uuid import NAMESPACE_URL, uuid5
    media = prepared_media(request)
    mime = request.headers.get('Content-Type', '').split(';')[0].strip().lower()
    mime = MIME_ALIASES.get(mime, mime)  # noms donnés par certains navigateurs
    ident = 'prepared/' + element_slug
    element, kind = await run_in_threadpool(service.prepared_media_target, who, uid(slug), ident, expected_revision, mime,
                                            campaign_ref=campaign_ref)
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > MAX_REPLACEMENT_BYTES:
            raise DomainError('validation_error')
    if not payload:
        raise DomainError('validation_error')
    # Même fichier, même révision : même asset dans media (un envoi rejoué ne crée pas de doublon).
    operation = uuid5(NAMESPACE_URL, f'codex-prepared/{uid(slug)}/{ident}/{expected_revision}/'
                                     + hashlib.sha256(payload).hexdigest())
    ref = await run_in_threadpool(media.upload, uid(slug), kind, bytes(payload), mime,
                                  f"{element['kind']} · {element['key']}", str(operation))
    patch = PreparedCorrection(expected_revision=expected_revision, media={'assets': [ref], 'replaced': True}, origin='creator')
    return await run_in_threadpool(service.correct_prepared_element, who, uid(slug), ident, patch, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/improvisations')
def improvisations(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                   session_ref: Annotated[str | None, Query(max_length=200)] = None, limit: Limit = 50, offset: Offset = 0) -> dict:
    return service.list_improvisations(who, uid(slug), campaign_ref=campaign_ref, session_ref=session_ref, limit=limit, offset=offset)


@router.post('/universes/{slug}/improvisations', status_code=201)
def mark_improvised(slug: Slug, mark: ImprovisationMark, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.mark_improvised(who, uid(slug), mark, campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/improvisations/{entity_type}/{entity_slug}', status_code=204)
def unmark_improvised(slug: Slug, entity_type: EntityType, entity_slug: Slug, who: Actor, service: Access,
                      campaign_ref: Campaign = None):
    service.unmark_improvised(who, uid(slug), entity_type + '/' + entity_slug, campaign_ref=campaign_ref)
    return Response(status_code=204)


@router.get('/universes/{slug}/scenario-usage')
def scenario_usage(slug: Slug, scenario_id: Owner, campaign_ref: Annotated[CampaignRef, Query()], who: Actor, service: Access,
                   lang: Lang = 'en') -> dict:
    return service.scenario_usage(who, uid(slug), scenario_id, campaign_ref=campaign_ref, lang=lang)


@router.get('/universes/{slug}/upcoming')
def upcoming(slug: Slug, scene_id: Owner, campaign_ref: Annotated[CampaignRef, Query()], who: Actor, service: Access,
             depth: Annotated[int, Query(ge=0, le=2)] = 1) -> dict:
    """Ce qui arrive bientôt (CDC Accès rapide aux tables, lot 5) : vue MJ seule, voir docs/preparation.md."""
    return service.upcoming(who, uid(slug), scene_id, campaign_ref=campaign_ref, depth=depth)


@router.post('/universes/{slug}/scenario-usage')
def record_usage(slug: Slug, record: UsageRecord, campaign_ref: Annotated[CampaignRef, Query()], who: Actor, service: Access) -> dict:
    return service.record_usage(who, uid(slug), record, campaign_ref=campaign_ref)


# ---------- Univers par chat : tableau de bord, liste de tâches, avant / après, annulation (lots 3 à 5) ----------
# Voir docs/universe-chat.md.
TaskKind = Literal['npc_portrait', 'npc_voice', 'location_image', 'npc_lines', 'creature_cry', 'random_tables',
                   'art_direction']


@router.get('/universes/{slug}/dashboard')
def universe_dashboard(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.universe_dashboard(who, uid(slug), campaign_ref=campaign_ref)


@router.get('/universes/{slug}/tasks')
def universe_tasks(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                   kind: Literal['npc_portrait', 'npc_voice', 'location_image', 'npc_lines', 'creature_cry',
                                 'art_direction', 'scene_preparation', 'map_3d'] | None = None,
                   state: Literal['todo', 'queued', 'in_progress', 'ready', 'error'] | None = None) -> dict:
    return service.universe_tasks(who, uid(slug), kind=kind, state=state, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/tasks/launch')
def launch_universe_tasks(slug: Slug, who: Actor, service: Access, launch: TaskLaunch | None = None,
                          campaign_ref: Campaign = None) -> dict:
    return service.launch_universe_tasks(who, uid(slug), launch, campaign_ref=campaign_ref)


@router.get('/tasks/queue')
def task_queue(who: Actor, service: Access, kind: TaskKind | None = None, limit: Limit = 20, offset: Offset = 0) -> dict:
    return service.task_queue(who, kind=kind, limit=limit, offset=offset)


@router.get('/universes/{slug}/tasks/material')
def task_material(slug: Slug, kind: Annotated[TaskKind, Query()], target_id: Owner, who: Actor, service: Access) -> dict:
    return service.task_material(who, uid(slug), kind, target_id)


@router.post('/universes/{slug}/tasks/report')
def report_universe_task(slug: Slug, kind: Annotated[TaskKind, Query()], target_id: Owner, report: TaskReport, who: Actor,
                         service: Access) -> dict:
    return service.report_universe_task(who, uid(slug), kind, target_id, report)


# ---------- Identité des PNJ et des types de créatures (CDC Identité des PNJ, lots 2 et 4 ; docs/npc-identity.md) ----------
OwnerKind = Literal['npc', 'monster']
IdentityFacet = Literal['portrait', 'voice', 'cry']
UPLOAD_KINDS = {'portrait': ('scene', ('image/png', 'image/jpeg')), 'voice': ('voice', ('audio/wav', 'audio/mpeg')),
                'cry': ('music', ('audio/wav', 'audio/mpeg'))}


@router.get('/universes/{slug}/identities')
def list_identities(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.list_identities(who, uid(slug), campaign_ref=campaign_ref)


@router.get('/universes/{slug}/identities/{kind}/{name}')
def get_identity(slug: Slug, kind: OwnerKind, name: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Vue MJ complète, ou pour un joueur la seule présence d'un portrait confirmé d'un PNJ révélé (ID-2)."""
    return service.get_identity(who, uid(slug), f'{kind}/{name}', campaign_ref=campaign_ref)


@router.patch('/universes/{slug}/identities/{kind}/{name}')
def update_identity(slug: Slug, kind: OwnerKind, name: Slug, patch: IdentityPatch, who: Actor, service: Access,
                    campaign_ref: Campaign = None) -> dict:
    return service.update_identity(who, uid(slug), f'{kind}/{name}', patch, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/identities/{kind}/{name}/proposals')
def propose_identity(slug: Slug, kind: OwnerKind, name: Slug, proposal: IdentityProposal, who: Actor, service: Access,
                     campaign_ref: Campaign = None) -> dict:
    return service.propose_identity(who, uid(slug), f'{kind}/{name}', proposal, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/identities/{kind}/{name}/confirm')
def confirm_identity(slug: Slug, kind: OwnerKind, name: Slug, confirm: IdentityConfirm, request: Request, who: Actor,
                     service: Access, campaign_ref: Campaign = None) -> dict:
    """Le créateur humain retient un candidat dans le Studio (ID-3) ; il n'existe aucun outil MCP équivalent. Un portrait
    confirmé reçoit son jeton détouré (ID-12) ; PC de calcul éteint, la confirmation reste et le Studio propose de le
    régénérer."""
    view = service.confirm_identity(who, uid(slug), f'{kind}/{name}', confirm, campaign_ref=campaign_ref)
    if confirm.facet == 'portrait':
        try:
            view = cutout_token(slug, kind, name, request, who, service, campaign_ref)
        except DomainError:
            pass
    return view


def cutout_token(slug, kind, name, request, who, service, campaign_ref):
    portrait = service.portrait_token_source(who, uid(slug), f'{kind}/{name}', campaign_ref=campaign_ref)
    made = prepared_media(request).cutout_token(portrait, uid(slug))
    token = PortraitToken(asset_ref=made['asset_ref'], of=portrait, source='cutout', model=made['model'])
    return service.set_portrait_token(who, uid(slug), f'{kind}/{name}', token, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/identities/{kind}/{name}/token')
def regenerate_portrait_token(slug: Slug, kind: OwnerKind, name: Slug, request: Request, who: Actor, service: Access,
                              campaign_ref: Campaign = None) -> dict:
    """Le créateur redemande le jeton détouré du portrait confirmé (ID-12), par exemple après un PC éteint."""
    return cutout_token(slug, kind, name, request, who, service, campaign_ref)


@router.post('/universes/{slug}/identities/{kind}/{name}/token/upload', openapi_extra=MEDIA_BODY)
async def upload_portrait_token(slug: Slug, kind: OwnerKind, name: Slug, request: Request, who: Actor, service: Access,
                                campaign_ref: Campaign = None) -> dict:
    """Le créateur remplace le jeton détouré par son propre fichier (PNG ou JPEG), pour le portrait confirmé (ID-12)."""
    import hashlib
    from uuid import NAMESPACE_URL, uuid5
    media = prepared_media(request)
    mime = request.headers.get('Content-Type', '').split(';')[0].strip().lower()
    mime = MIME_ALIASES.get(mime, mime)
    if mime not in ('image/png', 'image/jpeg'):
        raise DomainError('validation_error')
    portrait = await run_in_threadpool(service.portrait_token_source, who, uid(slug), f'{kind}/{name}',
                                       campaign_ref=campaign_ref)
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > MAX_REPLACEMENT_BYTES:
            raise DomainError('validation_error')
    if not payload:
        raise DomainError('validation_error')
    operation = uuid5(NAMESPACE_URL, f'codex-token/{uid(slug)}/{kind}/{name}/' + hashlib.sha256(payload).hexdigest())
    ref = await run_in_threadpool(media.upload, uid(slug), 'scene', bytes(payload), mime, f'{kind}/{name} · jeton',
                                  str(operation))
    token = PortraitToken(asset_ref=ref, of=portrait, source='upload')
    return await run_in_threadpool(service.set_portrait_token, who, uid(slug), f'{kind}/{name}', token,
                                   campaign_ref=campaign_ref)


@router.put('/universes/{slug}/identities/{kind}/{name}/lines')
def set_identity_lines(slug: Slug, kind: OwnerKind, name: Slug, submit: LinesSubmit, who: Actor, service: Access,
                       campaign_ref: Campaign = None) -> dict:
    return service.set_identity_lines(who, uid(slug), f'{kind}/{name}', submit, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/identities/{kind}/{name}/media/{facet}/{item}')
def identity_media_file(slug: Slug, kind: OwnerKind, name: Slug, facet: Literal['portrait', 'voice', 'cry', 'line', 'animation'],
                        item: Annotated[str, Path(pattern=r'^(?:confirmed|[0-9]{1,6}|[a-z0-9]+(?:[_-][a-z0-9]+)*)$', max_length=60)],
                        request: Request, who: Actor, service: Access, campaign_ref: Campaign = None):
    """Fichier d'un candidat, du choix confirmé, d'une réplique ou de son portrait animé (ID-14), relayé depuis rpg-media
    après contrôle d'accès."""
    ref = service.identity_media(who, uid(slug), f'{kind}/{name}', facet, item, campaign_ref=campaign_ref)
    content, mime = prepared_media(request).file(ref, uid(slug))
    return Response(content, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                                       'Content-Disposition': 'inline'})


@router.post('/universes/{slug}/identities/{kind}/{name}/upload', openapi_extra=MEDIA_BODY)
async def upload_identity_candidate(slug: Slug, kind: OwnerKind, name: Slug, facet: Annotated[IdentityFacet, Query()],
                                    request: Request, who: Actor, service: Access,
                                    title: Annotated[str, Query(min_length=1, max_length=200)] = 'Import du créateur',
                                    transcript: Annotated[str | None, Query(min_length=1, max_length=2000)] = None,
                                    source: Annotated[str, Query(min_length=1, max_length=300)] = 'Import du créateur',
                                    license: Annotated[str, Query(min_length=1, max_length=200)] = 'User-provided',
                                    attribution: Annotated[str | None, Query(min_length=1, max_length=500)] = None,
                                    url: Annotated[str | None, Query(max_length=500, pattern=r'^https://')] = None,
                                    campaign_ref: Campaign = None) -> dict:
    """Le créateur importe son propre fichier (portrait, voix de référence, cri MP3 avec sa source et sa licence) : il
    devient un candidat, à confirmer comme les autres."""
    import hashlib
    from uuid import NAMESPACE_URL, uuid5
    media = prepared_media(request)
    mime = request.headers.get('Content-Type', '').split(';')[0].strip().lower()
    mime = MIME_ALIASES.get(mime, mime)
    media_kind, mimes = UPLOAD_KINDS[facet]
    if mime not in mimes:
        raise DomainError('validation_error')
    candidate = {'asset_ref': 'media:asset/00000000-0000-4000-8000-000000000000', 'title': title}
    if facet == 'voice':
        candidate['transcript'] = transcript
    if facet == 'cry':
        candidate['license'] = {'source': source, 'license': license, 'attribution': attribution or who.sub,
                                **({'url': url} if url else {})}
    try:
        IdentityProposal.model_validate({'facet': facet, 'candidates': [candidate]})
    except ValidationError:
        raise DomainError('validation_error') from None
    # Droit d'écriture vérifié avant l'envoi à rpg-media.
    await run_in_threadpool(service.identity_upload_target, who, uid(slug), f'{kind}/{name}', campaign_ref=campaign_ref)
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > MAX_REPLACEMENT_BYTES:
            raise DomainError('validation_error')
    if not payload:
        raise DomainError('validation_error')
    operation = uuid5(NAMESPACE_URL, f'codex-identity/{uid(slug)}/{kind}/{name}/{facet}/' + hashlib.sha256(payload).hexdigest())
    candidate['asset_ref'] = await run_in_threadpool(media.upload, uid(slug), media_kind, bytes(payload), mime,
                                                     f'{kind}/{name} · {facet}', str(operation))
    proposal = IdentityProposal.model_validate({'facet': facet, 'candidates': [candidate]})
    return await run_in_threadpool(service.propose_identity, who, uid(slug), f'{kind}/{name}', proposal,
                                   campaign_ref=campaign_ref)


@router.get('/universes/{slug}/pending-changes')
def pending_changes(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                    status: Literal['pending', 'accepted', 'rejected', 'superseded'] = 'pending',
                    limit: Limit = 50, offset: Offset = 0) -> dict:
    return service.list_pending_changes(who, uid(slug), status=status, campaign_ref=campaign_ref, limit=limit, offset=offset)


@router.post('/universes/{slug}/pending-changes/{change_slug}/decision')
def decide_pending_change(slug: Slug, change_slug: Slug, decision: PendingDecision, who: Actor, service: Access,
                          campaign_ref: Campaign = None) -> dict:
    """Le créateur garde sa version (`reject`) ou confirme celle de l'IA (`accept`)."""
    return service.decide_pending_change(who, uid(slug), 'pending/' + change_slug, decision, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/conversations')
def conversation_writes(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                        conversation_id: Annotated[str | None, Query(max_length=200)] = None) -> dict:
    return service.list_conversation_writes(who, uid(slug), conversation_id=conversation_id, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/conversations/undo')
def undo_conversation(slug: Slug, request: UndoRequest, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return service.undo_conversation(who, uid(slug), request, campaign_ref=campaign_ref)


# ---- Co-création (partage d'univers, lot 2 : PU-17 à PU-21) ----
@router.get('/universes/{slug}/history')
def history(slug: Slug, who: Actor, service: CoCreation, limit: Limit = 50, offset: Offset = 0,
            resource_id: Annotated[str | None, Query(max_length=200)] = None) -> dict:
    """Historique des modifications de l'univers de base, le plus récent d'abord, avec auteur, avant et après."""
    return service.list_history(who, uid(slug), resource_id=resource_id, limit=limit, offset=offset)


@router.post('/universes/{slug}/history/{seq}/restore')
def restore_history(slug: Slug, seq: Annotated[int, Path(ge=1)], request: HistoryRestore, who: Actor,
                    service: CoCreation) -> dict:
    """Remet l'élément tel qu'il était avant cette modification (créateur ou co-créateur)."""
    return service.restore_history(who, uid(slug), seq, request)


@router.post('/universes/{slug}/presence')
def presence(slug: Slug, update: PresenceUpdate, who: Actor, service: CoCreation) -> dict:
    """Élément ouvert dans le Studio : les autres voient qui modifie quoi (à renvoyer toutes les 15 s)."""
    return service.announce_presence(who, uid(slug), update)


LIVE_KEEPALIVE = 15  # secondes : le flux réautorise le membre et rappelle qu'il vit


@router.get('/universes/{slug}/live')
async def live_stream(slug: Slug, request: Request, who: Member, service: CoCreation):
    """Server-Sent Events : présence et écritures de l'univers de base, en moins d'une seconde (live.py)."""
    universe_id = uid(slug)
    people = await run_in_threadpool(service.live_check, who, universe_id)
    if not live.HUB.room(universe_id, who.sub):
        raise DomainError('rate_limited')

    def frame(event):
        return 'data: ' + json.dumps(event, separators=(',', ':')) + '\n\n'

    async def events():
        loop = asyncio.get_running_loop()
        check = loop.time() + LIVE_KEEPALIVE
        # Abonné seulement une fois le flux parti : un client qui part avant ne laisse aucune place occupée.
        subscriber = live.HUB.subscribe(universe_id, loop, who.sub)
        if subscriber is None:
            return
        try:
            yield 'retry: 3000\n' + frame({'type': 'ready', 'people': people})
            while True:
                event, waited = None, False
                try:
                    event = await asyncio.wait_for(subscriber.queue.get(), max(0.0, check - loop.time()))
                except asyncio.TimeoutError:
                    waited = True
                if waited or loop.time() >= check:
                    # Échéance fixe, même dans un univers actif : un rôle retiré ou un jeton expiré ferme le flux ;
                    # le Studio se reconnecte s'il le peut encore.
                    try:
                        await run_in_threadpool(service.live_check, who, universe_id)
                    except DomainError:
                        return
                    check = loop.time() + LIVE_KEEPALIVE
                    if waited:
                        yield ': keepalive\n\n'
                        continue
                if event is None or await request.is_disconnected():
                    return
                yield frame(event)
        finally:
            live.HUB.unsubscribe(subscriber)
    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@router.post('/universes/{slug}/assistant')
def studio_assistant(slug: Slug, chat: AssistantChat, request: Request, who: Actor, service: Access) -> dict:
    """IA intégrée au Studio avec la clé du membre (lot 7) : créateur et co-créateurs de l'univers de base seulement."""
    assistant = request.app.state.studio_assistant
    if assistant is None:
        raise DomainError('assistant_unavailable')
    if who.token_use != 'user':
        raise DomainError('forbidden')
    context = service.studio_context(who, uid(slug))
    if context['campaign_version'] or not (context['owner'] or context['co_creator']):
        raise DomainError('forbidden')
    return assistant.ask(member_token(request), uid(slug), chat)


@router.get('/universes/{slug}/revelations', response_model=PolicyPage[RevelationView])
def revelations(slug: Slug, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()], lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0):
    return service.list_revelations(who, uid(slug), campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset)


@router.post('/universes/{slug}/revelations', status_code=201, response_model=RevelationView)
def reveal(slug: Slug, value: Reveal, who: Actor, service: Access) -> dict:
    return service.reveal(who, uid(slug), value.resource_id, value.campaign_ref, scope=value.scope, field_path=value.field_path)


@router.delete('/universes/{slug}/revelations/{revelation_slug}', status_code=204)
def revoke_revelation(slug: Slug, revelation_slug: Slug, who: Actor, service: Access, campaign_ref: Annotated[CampaignRef, Query()]):
    service.revoke_revelation(who, uid(slug), 'revelation/' + revelation_slug, campaign_ref=campaign_ref)
    return Response(status_code=204)


@router.get('/universes/{slug}/embedding-consent', response_model=ConsentView)
def consent(slug: Slug, who: Actor, service: Access) -> dict:
    return service.get_embedding_consent(who, uid(slug))


@router.put('/universes/{slug}/embedding-consent', response_model=ConsentView)
def set_consent(slug: Slug, value: Consent, who: Actor, service: Access) -> dict:
    return service.set_embedding_consent(who, uid(slug), value.external_allowed)


@router.get('/universes/{slug}/search', response_model=SearchPage, response_model_exclude_unset=True)
def search(slug: Slug, who: Actor, service: Access, q: Annotated[str, Query(min_length=1, max_length=1000)],
           mode: Literal['text', 'semantic'] = 'text', campaign_ref: Campaign = None, lang: Lang = 'en',
           types: Types = None, tags: Tags = None, limit: Limit = 20, offset: Offset = 0) -> dict:
    return service.search(who, uid(slug), q, mode=mode, campaign_ref=campaign_ref, lang=lang, types=types, tags=tags, limit=limit, offset=offset)


@router.get('/universes/{slug}/export', response_class=Response,
            responses={200: {'content': {'application/zip': {'schema': {'type': 'string', 'format': 'binary'}}}}})
def export(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None):
    return Response(service.export_archive(who, uid(slug), campaign_ref=campaign_ref), media_type='application/zip',
                    headers={'Content-Disposition': f'attachment; filename="{slug}.zip"'})


async def zip_payload(request):
    if request.headers.get('Content-Type', '').split(';')[0] != 'application/zip':
        raise DomainError('validation_error')
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > MAX_BYTES:
            raise DomainError('validation_error')
    return bytes(payload)


ZIP_BODY = {'requestBody': {'required': True, 'content': {'application/zip': {'schema': {'type': 'string', 'format': 'binary'}}}}}


@router.post('/universes/{slug}/import', response_model=ImportReport, openapi_extra=ZIP_BODY)
async def import_archive(slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None,
                         dry_run: bool = True, restore_consent: bool = False,
                         expected: Annotated[str | None, Header(alias='X-Expected-Revisions')] = None):
    payload = await zip_payload(request)
    try:
        revisions = json.loads(expected) if expected is not None else None
        if revisions is not None and not isinstance(revisions, dict):
            raise ValueError()
    except Exception:
        raise DomainError('validation_error') from None
    return await run_in_threadpool(service.import_archive, who, uid(slug), payload, campaign_ref=campaign_ref,
                                  dry_run=dry_run, expected_revisions=revisions, restore_consent=restore_consent)


# « Nouvel univers » : quatre points de départ, une vérification commune et le minimum jouable.
def onboarding(service):
    from rpg_codex.domain.onboarding import OnboardingService
    return OnboardingService(service)


@router.post('/universes/from-example', status_code=201, **VIEW)
def create_from_example(value: UniverseCreate, who: Actor, service: Access):
    return onboarding(service).from_example(who, value)


@router.post('/universes/{slug}/notes-import', response_model=NotesReport, openapi_extra=ZIP_BODY)
async def import_notes(slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'fr'):
    payload = await zip_payload(request)
    return await run_in_threadpool(onboarding(service).import_notes, who, uid(slug), payload, lang=lang, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/readiness', response_model=Readiness)
def readiness(slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    value = onboarding(service).readiness(who, uid(slug), campaign_ref=campaign_ref, lang=lang)
    # « Lancer une partie » ouvre la création de campagne du hub, univers et règles préremplis.
    hub = request.app.state.sso.settings.hub_origin
    edition = next(item['value'] for item in value['items'] if item['key'] == 'rules')
    value['launch_url'] = hub + '/dashboard?' + urlencode({'universe': 'codex:' + uid(slug), 'edition': edition}) if value['ready'] else None
    return value


@router.put('/universes/{slug}/start-location', response_model=Readiness)
def start_location(slug: Slug, value: StartLocation, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    onboarding(service).set_start_location(who, uid(slug), value.location_id, campaign_ref=campaign_ref)
    return readiness(slug, request, who, service, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/review/gm-only', response_model=ReviewReport)
def all_gm_only(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    return onboarding(service).all_gm_only(who, uid(slug), campaign_ref=campaign_ref)


@router.post('/universes/{slug}/review/remove', response_model=ReviewReport)
def remove_entities(slug: Slug, value: Removal, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    if len({item.id for item in value.items}) != len(value.items):
        raise DomainError('validation_error')
    return onboarding(service).remove(who, uid(slug), [item.model_dump() for item in value.items], campaign_ref=campaign_ref)


# Nested routes retain parent/type validation and share the same entity policy.
def nested_routes(parent_type, parent_segment, child_type, child_segment):
    path = f'/universes/{{slug}}/{parent_segment}/{{parent_slug}}/{child_segment}'

    def children(slug: Slug, parent_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
                 lang: Lang = 'en', limit: Limit = 50, offset: Offset = 0):
        return service.list_children(who, uid(slug), parent_type + '/' + parent_slug, child_type,
                                     campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset)

    def create_child(slug: Slug, parent_slug: Slug, value: EntityInput, who: Actor, service: Access, campaign_ref: Campaign = None):
        value = entity_input(value)
        match(value, slug)
        if value.type != child_type or value.data.get(parent_type + '_id') != parent_type + '/' + parent_slug:
            raise DomainError('validation_error')
        return service.create_entity(who, value, campaign_ref=campaign_ref)

    router.add_api_route(path, children, methods=['GET'], name='list_' + child_segment, **PAGE)
    router.add_api_route(path, create_child, methods=['POST'], name='create_' + child_type, status_code=201, **VIEW)


nested_routes('scenario', 'scenarios', 'act', 'acts')
nested_routes('act', 'acts', 'scene', 'scenes')
nested_routes('scene', 'scenes', 'encounter', 'encounters')
nested_routes('scene', 'scenes', 'clue', 'clues')


@router.post('/universes/{slug}/scenes/{scene_slug}/reorder', response_model=list[ResourceView], response_model_exclude_unset=True)
def reorder(slug: Slug, scene_slug: Slug, value: ReorderRequest, who: Actor, service: Access, campaign_ref: Campaign = None):
    if value.parent_id != 'scene/' + scene_slug:
        raise DomainError('validation_error')
    return service.reorder(who, uid(slug), value, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/reorder', response_model=list[ResourceView], response_model_exclude_unset=True)
def reorder_any(slug: Slug, value: ReorderRequest, who: Actor, service: Access, campaign_ref: Campaign = None):
    return service.reorder(who, uid(slug), value, campaign_ref=campaign_ref)


# ---- Cartes d'univers (CDC « Créer un univers par chat », lot 6) et rattachement tardif du système (lot 8) ----
MAP_BODY_BYTES = 24 * 1024 * 1024
PACKAGE_BODY_BYTES = (MAX_PACKAGE_BYTES * 4) // 3 + 64 * 1024  # paquet de carte 3D en base64


async def bounded(request, schema, limit=MAP_BODY_BYTES):
    """Corps JSON borné (image en base64 comprise), validé avec le schéma du domaine."""
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > limit:
            raise DomainError('map_too_large')
    try:
        return schema.model_validate_json(bytes(content))
    except ValidationError:
        raise DomainError('validation_error') from None


def map_id(map_slug):
    return 'map/' + map_slug


# Carte du monde, lot 0 : vue exacte des joueurs de la campagne pour le MJ et la table (télé), image réduite (téléphone).
Projection = Annotated[Literal['players'] | None, Query()]
ImageSize = Annotated[int | None, Query(ge=1)]  # 512, 1024 ou 2048 (contrôlé par le domaine)


class AttachRules(StrictModel):
    edition_id: EditionId
    expected_revision: int = Field(ge=1)


@router.get('/rule-editions')
def rule_editions(who: Actor, service: Access, lang: Lang = 'fr') -> dict:
    """Éditions de règles disponibles, dont « texte seul » pour un système absent de la plateforme (UC-22, UC-23)."""
    return service.rule_editions(who, lang=lang)


@router.post('/universes/{slug}/attach-rules')
def attach_rules(slug: Slug, value: AttachRules, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Rattache un système de règles ajouté depuis à un univers en texte seul (UC-24)."""
    return service.attach_rules_system(who, uid(slug), value.edition_id, value.expected_revision, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/maps')
def list_maps(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en',
              limit: Limit = 50, offset: Offset = 0, projection: Projection = None) -> dict:
    return service.list_maps(who, uid(slug), campaign_ref=campaign_ref, lang=lang, limit=limit, offset=offset,
                             projection=projection)


@router.post('/universes/{slug}/maps/import', status_code=201)
async def import_map(slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    value = await bounded(request, MapImport)
    return await run_in_threadpool(service.import_map, who, uid(slug), value, campaign_ref=campaign_ref, lang=lang)


@router.post('/universes/{slug}/maps/foundry', status_code=201)
async def import_foundry(slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    value = await bounded(request, FoundryImport)
    return await run_in_threadpool(service.import_foundry_scene, who, uid(slug), value, campaign_ref=campaign_ref, lang=lang)


@router.post('/universes/{slug}/maps/uvtt', status_code=201)
async def import_uvtt(slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    """Fichier Universal VTT (Dungeondraft, Dungeon Alchemist) : image, murs, portes et lumières (CDC Murs, lot 0)."""
    value = await bounded(request, UvttImport)
    return await run_in_threadpool(service.import_uvtt, who, uid(slug), value, campaign_ref=campaign_ref, lang=lang)


@router.post('/universes/{slug}/maps/3d', status_code=201)
async def import_map_3d(slug: Slug, request: Request, response: Response, who: Actor, service: Maps3D,
                        campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    """Paquet d'une carte 3D exporté par le kit Blender (CDC Décors et cartes 3D, lot 1) : crée la carte (201) ou remplace
    son contenu (200, avec expected_revision) ; un paquet refusé ne change rien."""
    value = await bounded(request, Map3DImport, PACKAGE_BODY_BYTES)
    view = await run_in_threadpool(service.import_map_3d, who, uid(slug), value, campaign_ref=campaign_ref, lang=lang)
    if view['version'] > 1:
        response.status_code = 200
    return view


@router.post('/universes/{slug}/maps/3d/uploads', status_code=201)
async def request_map_3d_upload(slug: Slug, request: Request, who: Actor, service: Maps3D, campaign_ref: Campaign = None,
                                lang: Lang = 'en') -> dict:
    """Adresse d'envoi à usage unique d'un paquet de carte 3D (YVE-557) : le zip brut y est envoyé sans jeton (PUT), avec
    les réglages donnés ici."""
    value = await bounded(request, Map3DOptions)
    upload = await run_in_threadpool(service.request_map_3d_upload, who, uid(slug), value, campaign_ref=campaign_ref,
                                     lang=lang)
    return upload_address(request, upload)


def upload_address(request, upload):
    """Adresse publique du codex (celle du Studio) suivie du chemin secret."""
    path = upload.pop('upload_path')
    return {'upload_url': request.app.state.sso.settings.ui_origin + path, **upload}


@router.get('/universes/{slug}/maps/3d/uploads/{upload_id}')
def map_3d_upload(slug: Slug, upload_id: Annotated[str, Path(pattern=r'^[0-9a-f]{24}$')], who: Actor, service: Maps3D) -> dict:
    """État d'un envoi : waiting, receiving, expired, done (carte et rapport) ou refused (code et manques)."""
    return service.get_map_3d_upload(who, uid(slug), upload_id)


@router.put('/map-uploads/{secret}', status_code=201)
async def receive_map_3d_upload(secret: Annotated[str, Path(pattern=r'^[A-Za-z0-9_-]{43}$')], request: Request,
                                response: Response, service: Maps3D) -> dict:
    """Zip brut d'une carte 3D envoyé à une adresse à usage unique, sans jeton : le secret de l'adresse en tient lieu.
    Mêmes vérifications et mêmes réponses que POST /universes/{slug}/maps/3d."""
    upload = service.claim_map_3d_upload(secret)
    content = bytearray()

    async def receive():
        length = request.headers.get('content-length', '')
        if length.isascii() and length.isdigit() and int(length) > maps3d.MAX_PACKAGE_BYTES:
            raise DomainError('map_too_large')  # annoncé trop gros : refusé sans rien lire
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > maps3d.MAX_PACKAGE_BYTES:
                raise DomainError('map_too_large')
    try:
        await asyncio.wait_for(receive(), maps3d.RECEIVE_SECONDS)  # un envoi lent ne garde pas l'adresse indéfiniment
    except (ClientDisconnect, asyncio.TimeoutError) as error:
        service.abort_map_3d_upload(upload, error)
        raise DomainError('bad_request') from error
    except Exception as error:
        service.abort_map_3d_upload(upload, error)
        raise
    view = await run_in_threadpool(service.receive_map_3d_upload, upload, bytes(content))
    if view['version'] > 1:
        response.status_code = 200
    return view


@router.post('/universes/{slug}/maps/generate', status_code=201)
def generate_map(slug: Slug, value: MapGenerate, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    return service.generate_map(who, uid(slug), value, campaign_ref=campaign_ref, lang=lang)


@router.put('/universes/{slug}/fallback-maps/{location_slug}')
def store_fallback_map(slug: Slug, location_slug: Slug, value: FallbackMap, who: Actor, service: Maps3D) -> dict:
    """Carte 2D de secours d'un lieu de scène sans carte (DC-16) ; agent de préparation seulement (scope codex:prepare).
    Ne remplace jamais rien : `skipped` (`location_has_map`, `map_exists`) sans écriture."""
    return service.as_author('ai').store_fallback_map(who, uid(slug), 'location/' + location_slug, value)


@router.get('/universes/{slug}/maps/{map_slug}')
def get_map(slug: Slug, map_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en',
            projection: Projection = None) -> dict:
    return service.get_map(who, uid(slug), map_id(map_slug), campaign_ref=campaign_ref, lang=lang, projection=projection)


@router.get('/universes/{slug}/maps/{map_slug}/image', response_class=Response)
def map_image(slug: Slug, map_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None,
              projection: Projection = None, size: ImageSize = None):
    content, mime, digest = service.map_image(who, uid(slug), map_id(map_slug), campaign_ref=campaign_ref,
                                              projection=projection, size=size)
    return Response(content, media_type=mime, headers={'Cache-Control': 'private, no-store', 'ETag': '"' + digest + '"',
                                                      'X-Content-Type-Options': 'nosniff', 'Vary': 'Authorization, Cookie'})


@router.get('/universes/{slug}/maps/{map_slug}/files/{path:path}', response_class=Response)
def map_file(slug: Slug, map_slug: Slug, path: str, who: Actor, service: Maps3D, campaign_ref: Campaign = None,
             projection: Projection = None):
    """Fichier d'une carte 3D : ambiance, calque, scène ou rendu de contrôle (ces deux derniers et les calques MJ : créateur
    et MJ seulement)."""
    content, mime, digest = service.map_file(who, uid(slug), map_id(map_slug), path, campaign_ref=campaign_ref,
                                             projection=projection)
    headers = {'Cache-Control': 'private, no-store', 'ETag': '"' + digest + '"', 'X-Content-Type-Options': 'nosniff',
               'Vary': 'Authorization, Cookie'}
    if not mime.startswith('image/'):
        headers['Content-Disposition'] = 'attachment; filename="scene.blend"'
    return Response(content, media_type=mime, headers=headers)


@router.patch('/universes/{slug}/maps/{map_slug}')
def update_map(slug: Slug, map_slug: Slug, value: MapPatch, who: Actor, service: Access, campaign_ref: Campaign = None,
               lang: Lang = 'en') -> dict:
    return service.update_map(who, uid(slug), map_id(map_slug), value, campaign_ref=campaign_ref, lang=lang)


@router.put('/universes/{slug}/maps/{map_slug}/places')
def set_map_places(slug: Slug, map_slug: Slug, value: PlacesUpdate, who: Actor, service: Access, campaign_ref: Campaign = None,
                   lang: Lang = 'en') -> dict:
    return service.set_map_places(who, uid(slug), map_id(map_slug), value, campaign_ref=campaign_ref, lang=lang)


@router.put('/universes/{slug}/maps/{map_slug}/areas')
def set_map_areas(slug: Slug, map_slug: Slug, value: AreasUpdate, who: Actor, service: Access, campaign_ref: Campaign = None,
                  lang: Lang = 'en') -> dict:
    """Zones de la carte (terres, régions, carte qu'elles ouvrent, connues au départ), remplacées d'un bloc (Carte du monde, lot 0)."""
    return service.set_map_areas(who, uid(slug), map_id(map_slug), value, campaign_ref=campaign_ref, lang=lang)


@router.put('/universes/{slug}/place-knowledge/{location_slug}')
def set_place_knowledge(slug: Slug, location_slug: Slug, value: KnowledgeSet, who: Actor, service: Access,
                        campaign_ref: Annotated[CampaignRef, Query()]) -> dict:
    """Lieu entendu ou visité par le groupe de la campagne (MJ seul ; Carte du monde, MO-9, MO-13)."""
    return service.set_place_knowledge(who, uid(slug), 'location/' + location_slug, value, campaign_ref=campaign_ref)


@router.put('/universes/{slug}/maps/{map_slug}/walls')
async def set_map_walls(slug: Slug, map_slug: Slug, request: Request, who: Actor, service: Access, campaign_ref: Campaign = None,
                        lang: Lang = 'en') -> dict:
    """Murs, portes, fenêtres et lumières de la carte, remplacés d'un bloc (outil de dessin du Studio, CDC Murs, lot 1)."""
    value = await bounded(request, WallsUpdate)
    return await run_in_threadpool(service.set_map_walls, who, uid(slug), map_id(map_slug), value, campaign_ref=campaign_ref,
                                   lang=lang)


@router.post('/universes/{slug}/maps/{map_slug}/walls/detect')
def detect_map_walls(slug: Slug, map_slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Murs et portes proposés par l'IA (CDC Murs, lot 2) ; rien n'est enregistré avant « Enregistrer les murs »."""
    return service.detect_map_walls(who, uid(slug), map_id(map_slug), campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/maps/{map_slug}', status_code=204)
def delete_map(slug: Slug, map_slug: Slug, expected_revision: Revision, who: Actor, service: Access, campaign_ref: Campaign = None):
    return deleted(service.delete_map(who, uid(slug), map_id(map_slug), expected_revision, campaign_ref=campaign_ref))


# ---------- Effets visuels de combat (CDC Effets visuels de combat, lot 1 ; docs/visual-effects.md) ----------
@router.post('/universes/{slug}/visual-effects/resolve')
def resolve_visual_effects(slug: Slug, value: EffectsRequest, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Effet associé à chaque élément (EV-8) ; lecture seule, droits de lecture de l'univers."""
    return service.resolve_visual_effects(who, uid(slug), value.elements, campaign_ref=campaign_ref)


@router.get('/universes/{slug}/visual-effects')
def visual_effects(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None, lang: Lang = 'en') -> dict:
    """Studio (lot 4) : objets et capacités inventés et éléments modifiés, avec leur effet, et style de l'univers ; vue MJ."""
    return service.list_visual_effects(who, uid(slug), campaign_ref=campaign_ref, lang=lang)


@router.put('/universes/{slug}/visual-effects/associations')
def set_visual_effect(slug: Slug, value: EffectOverride, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Modifier l'effet d'un élément (EV-9), origine `modified`."""
    return service.set_visual_effect(who, uid(slug), value, campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/visual-effects/associations', status_code=204)
def reset_visual_effect(slug: Slug, who: Actor, service: Access, element: Annotated[str, Query(min_length=1, max_length=320)],
                        expected_revision: Annotated[int | None, Query(ge=1)] = None, campaign_ref: Campaign = None):
    """Revenir à l'effet généré."""
    service.reset_visual_effect(who, uid(slug), element, expected_revision=expected_revision, campaign_ref=campaign_ref)
    return Response(status_code=204)


@router.put('/universes/{slug}/visual-effects/style')
def set_visual_effects_style(slug: Slug, value: EffectsStyle, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Partie « effets » de la direction artistique de l'univers (EV-10)."""
    return service.set_visual_effects_style(who, uid(slug), value, campaign_ref=campaign_ref)


# ---------- Direction artistique de l'univers (CDC Direction artistique par univers, lot 0 ; docs/art-direction.md) ----------
@router.get('/universes/{slug}/art-direction')
def art_direction(slug: Slug, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Fiche de l'univers, ou de la version de la campagne ; un joueur ne reçoit que la partie « interface »."""
    return service.get_art_direction(who, uid(slug), campaign_ref=campaign_ref)


@router.get('/universes/{slug}/art-direction/generation')
def art_direction_for_generation(slug: Slug, who: Actor, service: Styles, campaign_ref: Campaign = None,
                                 subject_ref: Annotated[str | None, Query(max_length=300)] = None) -> dict:
    """Partie « images » de la fiche pour rpg-media seulement (lot 1) : style appliqué à chaque génération ; avec
    `subject_ref` (lot 3), la précision de style de l'élément généré."""
    return service.art_direction_for_generation(who, uid(slug), campaign_ref=campaign_ref, subject_ref=subject_ref)


PrecisionType = Annotated[str, Path(pattern=r'^(npc|location|scene)$')]


@router.get('/universes/{slug}/style-precisions/{type}/{element}')
def style_precision(slug: Slug, type: PrecisionType, element: Slug, who: Actor, service: Styles,
                    campaign_ref: Campaign = None) -> dict:
    """Précision de style d'un PNJ, d'un lieu ou d'une scène (lot 3, DAU-12) ; vue MJ seulement, vide sans précision."""
    return service.get_style_precision(who, uid(slug), f'{type}/{element}', campaign_ref=campaign_ref)


@router.put('/universes/{slug}/style-precisions/{type}/{element}')
def set_style_precision(slug: Slug, type: PrecisionType, element: Slug, value: StylePrecisionSet, who: Actor,
                        service: Styles, campaign_ref: Campaign = None) -> dict:
    return service.set_style_precision(who, uid(slug), f'{type}/{element}', value, campaign_ref=campaign_ref)


@router.delete('/universes/{slug}/style-precisions/{type}/{element}', status_code=204)
def delete_style_precision(slug: Slug, type: PrecisionType, element: Slug, who: Actor, service: Styles,
                           expected_revision: Annotated[int | None, Query(ge=1)] = None, campaign_ref: Campaign = None):
    service.delete_style_precision(who, uid(slug), f'{type}/{element}', expected_revision=expected_revision,
                                   campaign_ref=campaign_ref)
    return Response(status_code=204)


@router.put('/universes/{slug}/art-direction')
def set_art_direction(slug: Slug, value: ArtDirectionSet, who: Actor, service: Access, campaign_ref: Campaign = None) -> dict:
    """Fiche remplacée d'un bloc, sauf les effets visuels (`/visual-effects/style`)."""
    return service.set_art_direction(who, uid(slug), value, campaign_ref=campaign_ref)


@router.post('/universes/{slug}/art-direction/proposal')
def propose_art_direction(slug: Slug, value: ArtDirectionProposal, who: Actor, service: Styles) -> dict:
    """Fiche proposée par l'architecte de rpg-gm-agents (scope codex:prepare, lot 2) ; une fiche modifiée est gardée."""
    return service.propose_art_direction(who, uid(slug), value)


@router.get('/universes/{slug}/art-direction/board/{item}')
def art_direction_board_file(slug: Slug, item: Annotated[str, Path(pattern=r'^(npc|place|item|music-[0-7])$')],
                             request: Request, who: Actor, service: Styles, campaign_ref: Campaign = None):
    """Fichier de la planche de référence (lot 2, DAU-9), relayé depuis rpg-media après contrôle de la vue MJ complète."""
    ref = service.art_direction_board_asset(who, uid(slug), item, campaign_ref=campaign_ref)
    content, mime = prepared_media(request).file(ref, uid(slug))
    return Response(content, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                                       'Content-Disposition': 'inline'})


# ---------- Changement de style : choix des images à regénérer (lot 4, DAU-13 à DAU-15) ----------
def art_direction_revisions(request: Request):
    """Révisions de fiche par image, lues auprès de rpg-media ; sans media configuré, inconnues."""
    media = getattr(request.app.state, 'prepared_media', None)
    return media.art_directions if media is not None else None


@router.get('/universes/{slug}/art-direction/images')
def art_direction_images(slug: Slug, request: Request, who: Actor, service: Styles, campaign_ref: Campaign = None) -> dict:
    return service.art_direction_images(who, uid(slug), revisions=art_direction_revisions(request), campaign_ref=campaign_ref)


@router.post('/universes/{slug}/art-direction/regenerate')
def regenerate_art_direction_images(slug: Slug, value: Regenerate, request: Request, who: Actor, service: Styles,
                                    campaign_ref: Campaign = None) -> dict:
    return service.regenerate_art_direction_images(who, uid(slug), value, revisions=art_direction_revisions(request),
                                                   campaign_ref=campaign_ref)


@router.get('/universes/{slug}/art-direction/images/location_image/location/{name}/file')
def art_direction_location_image(slug: Slug, name: Slug, request: Request, who: Actor, service: Styles,
                                 campaign_ref: Campaign = None):
    """Image d'un lieu (résultat de sa tâche), relayée depuis rpg-media après contrôle de la vue MJ complète."""
    ref = service.art_direction_image_asset(who, uid(slug), 'location_image', f'location/{name}', campaign_ref=campaign_ref)
    content, mime = prepared_media(request).file(ref, uid(slug))
    return Response(content, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                                       'Content-Disposition': 'inline'})
