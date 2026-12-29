"""HTTP contracts; optional projection fields remain absent when access denies them."""
from datetime import datetime
from typing import Annotated, Any, Generic, Literal, TypeVar, Union

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, StringConstraints, create_model
from rpg_codex.domain.archive import canonical
from rpg_codex.domain.schemas import (DATA_SCHEMAS, EntityType, EntityCreate, LocalId, Localized, SLUG, StrictModel, UserSub)

Slug = Annotated[str, StringConstraints(pattern=rf'^{SLUG}$', max_length=100)]
CampaignRef = Annotated[str, StringConstraints(pattern=rf'^campaign/{SLUG}$', max_length=200)]
Lang = Literal['en', 'fr']
UTCDate = Annotated[datetime, PlainSerializer(canonical, return_type=str, when_used='json')]


class LocalizedText(BaseModel):
    text: str | None
    content_lang: Lang


class ResourceView(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    type: str | None = None
    universe_id: str | None = None
    owner_sub: str | None = None
    creator_sub: str | None = None  # univers : le créateur d'origine, crédité (PU-13)
    copied_from: str | None = None  # copie d'un univers partagé (PU-14)
    edition_id: str | None = None
    rules_system: str | None = None
    editions: list[str] | None = None
    # Fiche de la bibliothèque publique (partage d'univers, PU-22) : genres et illustration de l'univers.
    genre: list[str] | None = None
    cover: str | None = None
    name: Localized | LocalizedText | None = None
    body: Localized | LocalizedText | None = None
    description: Localized | LocalizedText | None = None
    data: dict[str, Any] | None = None
    tags: list[str] | None = None
    sources: list[dict[str, Any]] | None = None
    visibility: Literal['gm', 'players'] | None = None
    field_visibility: dict[str, str] | None = None
    source_id: str | None = None
    target_id: str | None = None
    kind: str | None = None
    revision: int | None = None
    created_at: UTCDate | None = None
    updated_at: UTCDate | None = None
    lang: Lang | None = None
    content_lang: Lang | None = None
    resolved_rules: dict[str, Any] | None = None
    # Écriture de l'IA mise en attente (élément corrigé à la main, univers par chat UC-8) : l'élément reste inchangé.
    pending_change: dict[str, Any] | None = None
    # Univers reçu d'un autre membre (partage d'univers, PU-1) : son créateur reste crédité par `owner_sub`.
    shared: bool | None = None


class Page(BaseModel):
    items: list[ResourceView]
    total: int
    limit: int
    offset: int
    lang: Lang


T = TypeVar('T')


class PolicyPage(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
    lang: Lang


class SearchHit(BaseModel):
    id: str
    type: EntityType
    score: float
    name: LocalizedText | None = None
    excerpt: LocalizedText
    sources: list[dict[str, Any]]


class SearchPage(PolicyPage[SearchHit]):
    mode: Literal['text', 'semantic']
    index_pending: bool


class ConsentView(BaseModel):
    universe_id: str
    external_allowed: bool


class RevelationView(BaseModel):
    id: str
    universe_id: str
    campaign_ref: str
    resource_id: str
    scope: Literal['presence', 'field', 'all_fields']
    field_path: str | None
    revealed_by: str
    revealed_at: UTCDate


# Discriminated HTTP schemas expose each typed data contract; conversion below
# still uses the domain's complete entity/id/visibility validators.
_entity_fields = {key: (field.annotation, field) for key, field in EntityCreate.model_fields.items()
                  if key not in ('type', 'data')}
_entity_inputs = tuple(create_model(kind.title() + 'Input', __base__=StrictModel,
    **_entity_fields, type=(Literal[kind], ...), data=(schema, Field(default_factory=dict, validate_default=True)))
    for kind, schema in DATA_SCHEMAS.items())
EntityInput = Annotated[Union[_entity_inputs], Field(discriminator='type')]


class GMGrant(StrictModel):
    user_sub: UserSub
    can_edit: bool = False


class ServiceGrant(StrictModel):
    service_sub: str = Field(pattern=rf'^service/{SLUG}$', max_length=200)
    campaign_ref: CampaignRef
    operations: list[Literal['read', 'write', 'reveal']] = Field(min_length=1, max_length=3)


ScenarioRef = Annotated[str, StringConstraints(pattern=rf'^scenario/{SLUG}$', max_length=200)]


class ShareSet(StrictModel):
    """Niveau de partage de l'univers, ou d'un de ses scénarios partagé à part (PU-1, PU-3)."""
    level: Literal['private', 'people', 'public']
    scenario_id: ScenarioRef | None = None
    copy_allowed: bool | None = None  # univers seulement : ceux qui le reçoivent peuvent s'en faire une copie (PU-14)


class UniverseCopyCreate(StrictModel):
    id: LocalId


class Withdrawal(StrictModel):
    """Retrait de la bibliothèque publique décidé par la modération de rpg-hub (PU-24), ou sa levée."""
    withdrawn: bool
    scenario_id: ScenarioRef | None = None


class ShareRecipientAdd(StrictModel):
    user_sub: UserSub
    scenario_id: ScenarioRef | None = None


class WorldSet(StrictModel):
    """Monde partagé de l'univers, créé ou renommé par son créateur (PU-8)."""
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class WorldLink(StrictModel):
    campaign_ref: CampaignRef


Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Summary = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Rumor = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
WorldResources = Annotated[list[LocalId], Field(max_length=20)]


class WorldEventProposal(StrictModel):
    """Événement marquant proposé (IA ou MJ) ; `origin_key` : entrée de la mémoire de campagne d'où il vient."""
    title: Title
    summary: Summary
    rumor: Rumor
    resource_ids: WorldResources = []
    origin_key: Annotated[str | None, StringConstraints(pattern=r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$')] = None


class WorldEventProposals(StrictModel):
    proposals: Annotated[list[WorldEventProposal], Field(min_length=1, max_length=20)]


class WorldEventValidation(StrictModel):
    """Décision du MJ de la campagne (PU-9), avec ses corrections."""
    decision: Literal['official', 'dismissed']
    title: Title | None = None
    summary: Summary | None = None
    rumor: Rumor | None = None
    resource_ids: WorldResources | None = None


class WorldEventResolution(StrictModel):
    """Le créateur tranche un conflit (PU-11)."""
    decision: Literal['official', 'rejected']
    title: Title | None = None
    summary: Summary | None = None
    rumor: Rumor | None = None


class WorldNewsSeen(StrictModel):
    upto_seq: Annotated[int, Field(ge=0)]


class CampaignLink(StrictModel):
    campaign_ref: CampaignRef
    # Version de l'univers propre à la campagne (MC-12, MC-13) : copiée de la base (`base`) ou de la version d'une
    # campagne précédente du même univers dont l'appelant est MJ. Absent : rattachement sans version (lit la base).
    version_from: Literal['base'] | CampaignRef | None = None


class VersionSelection(StrictModel):
    resource_ids: list[LocalId] = Field(min_length=1, max_length=500)


class BaseUpdateDecision(VersionSelection):
    decision: Literal['accept', 'decline']


class Reveal(StrictModel):
    resource_id: LocalId
    campaign_ref: CampaignRef
    scope: Literal['presence', 'field', 'all_fields']
    field_path: str | None = Field(default=None, max_length=300)


class Consent(StrictModel):
    external_allowed: bool


class Change(BaseModel):
    path: str
    kind: str
    change: Literal['created', 'updated', 'removed', 'unchanged', 'skipped']


class ImportReport(BaseModel):
    dry_run: bool
    created: list[str]
    updated: list[str]
    unchanged: list[str]
    required_revisions: dict[str, int]
    unknown_files: list[str]
    consent_restore_skipped: bool
    policy_changes: list[Change]
    extension_changes: list[Change]


class ErrorInfo(BaseModel):
    code: str
    message: str
    details: list = Field(default_factory=list)


class ErrorEnvelope(BaseModel):
    error: ErrorInfo
    request_id: str


class StartLocation(StrictModel):
    location_id: LocalId


class RemovalItem(StrictModel):
    id: LocalId
    expected_revision: int = Field(ge=1)


class Removal(StrictModel):
    items: list[RemovalItem] = Field(min_length=1, max_length=200)


class ReadinessItem(BaseModel):
    key: Literal['name', 'rules', 'start_location', 'scenario']
    done: bool
    value: str | None


class Readiness(BaseModel):
    universe_id: str
    items: list[ReadinessItem]
    done: int
    total: int
    ready: bool
    suggested_start_location_id: str | None
    counts: dict[str, int]
    players_visible: int
    launch_url: str | None


class NotesReport(BaseModel):
    created: list[str]
    ignored: list[str]


class ReviewReport(BaseModel):
    removed: list[str] = Field(default_factory=list)
    updated: list[str]
