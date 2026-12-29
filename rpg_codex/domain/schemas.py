from __future__ import annotations

from typing import Annotated, Literal, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SLUG = r"[a-z0-9]+(?:[_-][a-z0-9]+)*"
LocalId = Annotated[str, StringConstraints(pattern=rf"^{SLUG}/{SLUG}$", max_length=200)]
UserSub = Annotated[str, StringConstraints(pattern=rf"^user/{SLUG}$", max_length=200)]
EditionId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:[_.-][a-z0-9]+)*$", max_length=100)]
Visibility = Literal["gm", "players"]
EntityType = Literal["location", "npc", "faction", "item", "ability", "lore", "scenario", "act", "scene", "encounter", "clue",
                     "race", "calendar"]
RelationKind = Literal["contains", "member_of", "located_in", "knows", "allied_with", "opposed_to", "related_to"]
# Édition « texte seul » de rpg-rules : univers sur un système de règles absent de la plateforme (CDC « Créer un univers
# par chat », UC-23). Le système choisi est alors nommé dans `rules_system` ; la table renvoie tout au MJ.
TEXT_ONLY_EDITION = "text-only"
RulesSystemName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
# Systèmes compatibles d'un univers (CDC « Systèmes de règles multiples », SR-6) : chaque campagne en choisit un (SR-7).
MAX_EDITIONS = 8


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Localized(StrictModel):
    en: str | None = None
    fr: str | None = None

    @model_validator(mode="after")
    def has_text(self):
        if self.en is None and self.fr is None:
            raise ValueError("At least one source language is required")
        return self


class Source(StrictModel):
    ref: str = Field(min_length=1, max_length=300)
    license: str = Field(min_length=1)
    attribution: str = Field(min_length=1)
    modifications: str | None = None
    field_path: str | None = None
    edition_id: EditionId | None = None
    lang: Literal["en", "fr"] | None = None


class LocationData(StrictModel):
    terrain: Localized | None = None
    population: int | None = Field(default=None, ge=0)


class RulesAction(StrictModel):
    name: str = Field(min_length=1, max_length=300)
    text_md: str = Field(min_length=1, max_length=20000)


class ActionsOverride(StrictModel):
    en: list[RulesAction] | None = Field(default=None, max_length=200)
    fr: list[RulesAction] | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def one_language(self):
        if self.en is None and self.fr is None:
            raise ValueError("At least one actions language is required")
        if self.en is not None and self.fr is not None and len(self.en) != len(self.fr):
            raise ValueError("Translated actions must have the same count")
        return self


class MonsterReference(StrictModel):
    ref: Annotated[str, StringConstraints(pattern=rf"^rules:monster/{SLUG}$", max_length=250)]
    edition_id: EditionId


class MonsterOverrides(StrictModel):
    hit_points: int | None = Field(default=None, ge=1)
    actions: ActionsOverride | None = None
    resistances: list[str] | None = None

    @model_validator(mode="after")
    def explicit_values(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Omit an override instead of assigning null")
        if self.resistances is not None and len(set(self.resistances)) != len(self.resistances):
            raise ValueError("Duplicate resistance")
        return self


class NPCStatBlock(StrictModel):
    base: MonsterReference
    overrides: MonsterOverrides = Field(default_factory=MonsterOverrides)


class ItemReference(StrictModel):
    ref: Annotated[str, StringConstraints(pattern=rf"^rules:(equipment|magic_item)/{SLUG}$", max_length=250)]
    edition_id: EditionId


class NPCData(StrictModel):
    role: Localized | None = None
    appearance: Localized | None = None
    race_id: LocalId | None = None
    stat_block: NPCStatBlock | None = None


class FactionData(StrictModel):
    purpose: Localized | None = None


class ItemData(StrictModel):
    mode: Literal["homebrew", "rules"] = "homebrew"
    rules_ref: ItemReference | None = None
    category: str = Field(default="other", min_length=1, max_length=100)
    weight_kg: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    value: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    value_unit: str | None = None
    properties: Localized | None = None

    @model_validator(mode="before")
    @classmethod
    def infer_mode(cls, value):
        if isinstance(value, dict) and value.get("rules_ref") is not None and "mode" not in value:
            value = {**value, "mode": "rules"}
        return value

    @model_validator(mode="after")
    def unit(self):
        if self.mode == "rules":
            if self.rules_ref is None or self.category != "other" or any(
                    value is not None for value in (self.weight_kg, self.value, self.value_unit, self.properties)):
                raise ValueError("A rules item requires only a reference")
        elif self.rules_ref is not None:
            raise ValueError("A homebrew item cannot carry a rules reference")
        if self.value is not None and not self.value_unit:
            raise ValueError("A value requires its unit")
        return self


class AbilityUsage(StrictModel):
    max_uses: int = Field(ge=1, le=1000)
    recharge: Literal["short_rest", "long_rest", "none"]


class AbilityData(StrictModel):
    """Capacité propre à un univers, hors règles. L'effet est du texte : aucun moteur d'effet exécutable."""
    kind: str = Field(default="other", min_length=1, max_length=100)
    effect: Localized | None = None
    cost: Localized | None = None
    usage: AbilityUsage | None = None
    prerequisites: list[Localized] = Field(default_factory=list, max_length=50)


class LoreData(StrictModel):
    summary: Localized | None = None


# Références rules d'un prêt-à-jouer : la 5e nomme une espèce, Starfinder 2e une ascendance et, au besoin, un héritage.
PREGEN_REFS = {"class_ref": "class", "species_ref": "species", "ancestry_ref": "ancestry", "heritage_ref": "heritage",
               "background_ref": "background"}
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


class Pregen(StrictModel):
    """Personnage prêt à jouer d'un scénario (« Rejoindre ») : références rules (classe, historique, et l'espèce ou
    l'ascendance avec son héritage éventuel) ou fiche en texte seul, ou les deux."""
    id: Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=100)]
    name: Localized
    summary: Localized | None = None
    class_ref: Annotated[str, StringConstraints(pattern=rf"^class/{SLUG}$", max_length=128)] | None = None
    species_ref: Annotated[str, StringConstraints(pattern=rf"^species/{SLUG}$", max_length=128)] | None = None
    ancestry_ref: Annotated[str, StringConstraints(pattern=rf"^ancestry/{SLUG}$", max_length=128)] | None = None
    heritage_ref: Annotated[str, StringConstraints(pattern=rf"^heritage/{SLUG}$", max_length=128)] | None = None
    background_ref: Annotated[str, StringConstraints(pattern=rf"^background/{SLUG}$", max_length=128)] | None = None
    text_sheet: Localized | None = None
    portrait_prompt: str | None = Field(default=None, min_length=1, max_length=600)
    portrait_asset: Annotated[str, StringConstraints(pattern=rf"^media:asset/{UUID_RE}$", max_length=60)] | None = None

    @model_validator(mode="after")
    def sheet(self):
        refs = [getattr(self, key) is not None for key in ("class_ref", "background_ref")]
        origin = [getattr(self, key) is not None for key in ("species_ref", "ancestry_ref")]
        refs.append(any(origin))
        if all(origin) or (self.heritage_ref is not None and self.ancestry_ref is None):
            raise ValueError("A pregen names a species, or an ancestry with its optional heritage")
        if any(refs) and not all(refs):
            raise ValueError("A pregen needs its class, species (or ancestry) and background references together")
        if not all(refs) and self.text_sheet is None:
            raise ValueError("A pregen needs rules references or a text sheet")
        # bornes compatibles avec rpg-characters (nom ≤ 200, description ≤ 16000) : un siège ne doit jamais échouer
        for value, limit in ((self.name, 120), (self.summary, 2000), (self.text_sheet, 20000)):
            if value is not None and any(len(text or "") > limit for text in (value.en, value.fr)):
                raise ValueError("Pregen text too long")
        return self


# Garde-fous de table (GF-5) : même liste de thèmes que « Mes limites » de rpg-hub (`rpg_hub/core/limits.py`, THEMES) ;
# les identifiants doivent rester identiques dans les deux dépôts.
SENSITIVE_THEMES = ("sexual-content", "sexual-violence", "torture", "gore", "harm-to-children", "animal-cruelty",
                    "self-harm", "domestic-abuse", "slavery", "discrimination", "addiction", "body-horror",
                    "spiders-insects", "confinement")
SensitiveThemeId = Literal[SENSITIVE_THEMES]


class SensitiveTheme(StrictModel):
    """Thème sensible du scénario et traitement choisi par le créateur : normal, voile (présent, jamais décrit), retiré."""
    theme: SensitiveThemeId
    treatment: Literal["normal", "veil", "removed"] = "normal"


class Milestone(StrictModel):
    """Jalon prévu du scénario (CDC XP et montée de niveau, XP-3) : fin de chapitre ou objectif atteint.

    Référencé ailleurs comme ``codex:scenario/<slug>#<id>`` ; validé par le MJ ou le MJ IA dans rpg-characters."""
    id: Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=100)]
    title: Localized
    kind: Literal["chapter_end", "objective"] = "objective"


class ScenarioData(StrictModel):
    summary: Localized | None = None
    objectives: list[Localized] = Field(default_factory=list)
    premise: Localized | None = None
    starting_conditions: list[Localized] = Field(default_factory=list)
    conclusions: list[Localized] = Field(default_factory=list)
    pregens: list[Pregen] = Field(default_factory=list, max_length=6)
    # Déclaration du créateur (Studio, REST, MCP) : fait foi dès qu'elle existe, même vide ; jamais écrite par l'IA.
    # Absente (None) tant que rien n'est déclaré : les scénarios existants gardent leurs données à l'identique.
    sensitive_themes: list[SensitiveTheme] | None = Field(default=None, max_length=len(SENSITIVE_THEMES))
    # Proposition de la préparation en amont (union des scènes préparées), à relire : ne sert que tant que le créateur
    # n'a rien déclaré. Le créateur la corrige en déclarant `sensitive_themes`.
    proposed_sensitive_themes: list[SensitiveThemeId] | None = Field(default=None, max_length=len(SENSITIVE_THEMES))
    # Absent (None) tant que le scénario n'en prévoit pas : les scénarios existants gardent leurs données à l'identique.
    milestones: list[Milestone] | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def unique_pregens(self):
        if len({pregen.id for pregen in self.pregens}) != len(self.pregens):
            raise ValueError("Duplicate pregen id")
        return self

    @model_validator(mode="after")
    def unique_themes(self):
        if self.sensitive_themes and len({t.theme for t in self.sensitive_themes}) != len(self.sensitive_themes):
            raise ValueError("Duplicate sensitive theme")
        if self.proposed_sensitive_themes and len(set(self.proposed_sensitive_themes)) != len(self.proposed_sensitive_themes):
            raise ValueError("Duplicate proposed sensitive theme")
        return self

    @model_validator(mode="after")
    def unique_milestones(self):
        if self.milestones and len({milestone.id for milestone in self.milestones}) != len(self.milestones):
            raise ValueError("Duplicate milestone id")
        return self


class ActData(StrictModel):
    scenario_id: LocalId
    position: int = Field(ge=0)
    objective: Localized | None = None


class Outcome(StrictModel):
    id: Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=100)]
    text: Localized
    next_scene_id: LocalId | None = None


class SceneData(StrictModel):
    act_id: LocalId
    position: int = Field(ge=0)
    objective: Localized | None = None
    location_id: LocalId | None = None
    npc_ids: list[LocalId] = Field(default_factory=list)
    issues: list[Outcome] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_references(self):
        if len(set(self.npc_ids)) != len(self.npc_ids) or len({issue.id for issue in self.issues}) != len(self.issues):
            raise ValueError("Duplicate NPC or outcome id")
        return self


class EncounterCreature(StrictModel):
    rules_ref: MonsterReference
    count: int = Field(ge=1, le=200)
    npc_id: LocalId | None = None


class EncounterData(StrictModel):
    scene_id: LocalId
    position: int = Field(ge=0)
    creatures: list[EncounterCreature] = Field(min_length=1)
    context: Localized | None = None


class ClueData(StrictModel):
    scene_id: LocalId
    position: int = Field(ge=0)
    text: Localized
    discovery: Localized | None = None
    target_entity_ids: list[LocalId] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_targets(self):
        if len(set(self.target_entity_ids)) != len(self.target_entity_ids):
            raise ValueError("Duplicate clue target")
        return self


class RaceData(StrictModel):
    """Peuple jouable ou non d'un univers ; descriptif, sans moteur de règles."""
    appearance: Localized | None = None
    traits: list[Localized] = Field(default_factory=list, max_length=50)
    lifespan: Localized | None = None
    languages: list[Localized] = Field(default_factory=list, max_length=50)
    homeland_id: LocalId | None = None


CalendarSlug = Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=100)]


class CalendarMonth(StrictModel):
    id: CalendarSlug
    name: Localized
    days: int = Field(ge=1, le=1000)


class CalendarDate(StrictModel):
    year: int = Field(ge=-1000000, le=1000000)
    month_id: CalendarSlug | None = None
    day: int | None = Field(default=None, ge=1, le=1000)


class CalendarEvent(StrictModel):
    id: CalendarSlug
    name: Localized
    date: CalendarDate
    description: Localized | None = None
    recurring: bool = False


class CalendarData(StrictModel):
    """Calendrier d'un univers : mois, jours de la semaine, ère, date courante et événements datés."""
    era: Localized | None = None
    months: list[CalendarMonth] = Field(default_factory=list, max_length=100)
    weekdays: list[Localized] = Field(default_factory=list, max_length=50)
    current_date: CalendarDate | None = None
    events: list[CalendarEvent] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def coherent_dates(self):
        months = {month.id: month.days for month in self.months}
        if len(months) != len(self.months):
            raise ValueError("Duplicate month id")
        if len({event.id for event in self.events}) != len(self.events):
            raise ValueError("Duplicate event id")
        for date in [self.current_date] + [event.date for event in self.events]:
            if date is None:
                continue
            if date.day is not None and date.month_id is None:
                raise ValueError("A day requires its month_id")
            if date.month_id is not None and date.month_id not in months:
                raise ValueError("Unknown month_id: declare the month in months first")
            if date.day is not None and date.day > months[date.month_id]:
                raise ValueError("Day exceeds the number of days of its month")
        return self


DATA_SCHEMAS = {
    "location": LocationData, "npc": NPCData, "faction": FactionData,
    "item": ItemData, "ability": AbilityData, "lore": LoreData, "scenario": ScenarioData, "act": ActData,
    "scene": SceneData, "encounter": EncounterData, "clue": ClueData,
    "race": RaceData, "calendar": CalendarData,
}


def schema_paths(schema, prefix):
    """Canonical paths shared by all list entries; localized text is atomic."""
    result = set()
    for name, field in schema.model_fields.items():
        path = prefix + "." + name
        result.add(path)
        pending = [field.annotation]
        while pending:
            annotation = pending.pop()
            if isinstance(annotation, type) and issubclass(annotation, BaseModel) and annotation not in (Localized, ActionsOverride):
                result.update(schema_paths(annotation, path))
            else:
                pending.extend(get_args(annotation))
    return result


def clean_data(value):
    if isinstance(value, dict):
        if set(value) == {"en", "fr"}:
            return {key: clean_data(child) for key, child in value.items()}
        return {key: clean_data(child) for key, child in value.items() if child is not None}
    if isinstance(value, list):
        return [clean_data(child) for child in value]
    return value


def rules_system_issue(edition_id, rules_system):
    """Cohérence édition / système déclaré : nommé si et seulement si l'univers est en texte seul (UC-23)."""
    if edition_id == TEXT_ONLY_EDITION and not rules_system:
        return ("A text-only universe (edition_id 'text-only') must name its rules system in rules_system, "
                "e.g. 'Starfinder'.")
    if edition_id != TEXT_ONLY_EDITION and rules_system:
        return ("rules_system names a rules system absent from the platform; it is only allowed with "
                "edition_id 'text-only'.")
    return None


def editions_issue(edition_id, editions):
    """Systèmes compatibles (SR-6) : l'édition de l'univers en fait partie ; un univers en texte seul n'en a pas d'autre."""
    if len(editions) != len(set(editions)) or not 1 <= len(editions) <= MAX_EDITIONS:
        return f"editions lists 1 to {MAX_EDITIONS} distinct rules editions."
    if edition_id not in editions:
        return "editions must include the edition_id of the universe (the edition its rules references use)."
    if TEXT_ONLY_EDITION in editions and editions != [TEXT_ONLY_EDITION]:
        return "A text-only universe plays with no other edition; attach the rules system first (attach_rules_system)."
    return None


class UniverseCreate(StrictModel):
    id: LocalId
    owner_sub: UserSub
    edition_id: EditionId
    name: Localized
    description: Localized | None = None
    rules_system: RulesSystemName | None = None
    editions: list[EditionId] | None = None

    @model_validator(mode="after")
    def universe_id(self):
        if not self.id.startswith("universe/"):
            raise ValueError("Expected a universe id")
        if self.editions is None:
            self.editions = [self.edition_id]
        issue = rules_system_issue(self.edition_id, self.rules_system) or editions_issue(self.edition_id, self.editions)
        if issue:
            raise ValueError(issue)
        return self


# Bibliothèque publique (CDC « Partage d'univers », PU-22) : genres (mêmes identifiants que le filtre de rpg-hub) et
# illustration de l'univers, un média de rpg-media.
GENRE = r"^[a-z0-9_-]{1,64}$"
Genre = Annotated[str, StringConstraints(pattern=GENRE)]
MAX_GENRES = 5
CoverAsset = Annotated[str, StringConstraints(pattern=rf"^media:asset/{UUID_RE}$", max_length=60)]


class UniversePatch(StrictModel):
    expected_revision: int = Field(ge=1)
    name: Localized | None = None
    description: Localized | None = None
    edition_id: EditionId | None = None
    rules_system: RulesSystemName | None = None
    editions: list[EditionId] | None = None
    genre: list[Genre] | None = Field(default=None, max_length=MAX_GENRES)
    cover: CoverAsset | None = None

    @model_validator(mode="after")
    def unique_genres(self):
        if self.genre and len(set(self.genre)) != len(self.genre):
            raise ValueError("Duplicate genre")
        return self


class EntityCreate(StrictModel):
    id: LocalId
    universe_id: LocalId
    type: EntityType
    name: Localized
    body: Localized | None = None
    visibility: Visibility = "gm"
    field_visibility: dict[str, Visibility] = Field(default_factory=dict)
    data: dict = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_entity(self):
        if not self.id.startswith(self.type + "/"):
            raise ValueError(f"Id type mismatch: the id of a {self.type} must start with '{self.type}/'")
        if not self.universe_id.startswith("universe/"):
            raise ValueError("Id type mismatch: universe_id must start with 'universe/'")
        validated = DATA_SCHEMAS[self.type].model_validate(self.data)
        self.data = clean_data(validated.model_dump())
        if self.type == "scenario" and not self.data.get("pregens"):
            self.data.pop("pregens", None)  # liste vide non stockée : données et archives antérieures inchangées
        allowed = {"name", "body", "tags", "sources", "data"}
        allowed.update(schema_paths(type(validated), "data"))
        for path in self.field_visibility:
            if path not in allowed:
                raise ValueError("Unknown visibility field: use name, body, tags, sources, data or a data.<field> path of this type")
        if any(not tag or len(tag) > 100 for tag in self.tags):
            raise ValueError("Invalid tag")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("Duplicate tag")
        return self


class EntityPatch(StrictModel):
    expected_revision: int = Field(ge=1)
    name: Localized | None = None
    body: Localized | None = None
    visibility: Visibility | None = None
    field_visibility: dict[str, Visibility] | None = None
    data: dict | None = None
    tags: list[str] | None = None
    sources: list[Source] | None = None


class RelationCreate(StrictModel):
    id: LocalId
    universe_id: LocalId
    source_id: LocalId
    target_id: LocalId
    kind: RelationKind
    visibility: Visibility = "gm"
    field_visibility: dict[str, Visibility] = Field(default_factory=dict)

    @model_validator(mode="after")
    def relation_id(self):
        if not self.id.startswith("relation/") or not self.universe_id.startswith("universe/"):
            raise ValueError("Id type mismatch")
        if self.source_id == self.target_id:
            raise ValueError("Self relations are not supported")
        if any(path not in {"source_id", "target_id", "kind"} for path in self.field_visibility):
            raise ValueError("Unknown visibility field")
        return self


class RelationPatch(StrictModel):
    expected_revision: int = Field(ge=1)
    source_id: LocalId | None = None
    target_id: LocalId | None = None
    kind: RelationKind | None = None
    visibility: Visibility | None = None
    field_visibility: dict[str, Visibility] | None = None


class ReorderEntry(StrictModel):
    id: LocalId
    position: int = Field(ge=0)
    expected_revision: int = Field(ge=1)


class ReorderRequest(StrictModel):
    parent_id: LocalId
    child_type: Literal["act", "scene", "encounter", "clue"]
    items: list[ReorderEntry]

    @model_validator(mode="after")
    def unique_items(self):
        if len({item.id for item in self.items}) != len(self.items) or len({item.position for item in self.items}) != len(self.items):
            raise ValueError("Duplicate reorder id or position")
        return self
