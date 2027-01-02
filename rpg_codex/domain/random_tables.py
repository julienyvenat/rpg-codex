"""Tables aléatoires d'un univers (CDC « Tables aléatoires », lot 0, §9 ; contrat de tirage : docs/resolution-contract.md
de rpg-rules, section « Tables aléatoires »).

Une table a un nom FR/EN, une catégorie, un dé facultatif et des lignes : texte ou référence, poids ou plage du dé,
renvoi vers une autre table de l'univers (`random-table/<slug>`) ou vers une table de base de rpg-rules
(`rules:random_table/<slug>`), niveaux du groupe, thèmes sensibles (jamais tirée si l'un d'eux est sur la ligne d'un
joueur : rpg-rules l'écarte, lot 4). Les tables de base (origine « règles », lecture seule) restent dans
rpg-rules ; le codex range les tables de l'univers :

- origine `ai` (service ou passerelle Claude) au statut `proposed`, origine `gm` (le créateur, un co-créateur ou un MJ) au
  statut `corrected` ; toute modification par une personne passe la table à `corrected`, par l'IA à `proposed` ;
- écrire : ceux qui écrivent dans l'univers (créateur, co-créateurs, MJ délégué `can_edit`, service autorisé) ;
- lire : la vue MJ seule. Un joueur ne lit jamais une table (TA-11, sécurité §7) ;
- table personnelle (TA-13, v1.1) : écrite par une personne dans sa campagne (`personal`), elle n'existe que pour son
  auteur dans cette campagne et pour les services de cette campagne, qui la tirent pour lui sans l'écrire. Les autres
  tables sont celles de l'univers : elles se partagent et se copient avec lui (sharing.py), sauf celles qui nomment un
  élément d'un scénario que le membre n'a pas reçu, qui n'existent pas pour lui ;
- tirer : le codex ne tire rien. `rules_context` donne la table et ses tables liées au format `action.table` /
  `action.tables` de l'action `roll_table` ; rpg-rules tire, la table de jeu note le tirage au journal.

Les tables appartiennent à l'univers de base : une campagne qui joue sur sa version de l'univers lit celles de la base.

Proposition par l'IA (lot 1, TA-2) : le Studio demande une proposition (tâche `random_tables` de la liste de tâches,
cible = l'univers) ; l'architecte de rpg-gm-agents (scope de service `codex:prepare`) lit le lore et les tables existantes
(`task_material`), puis enregistre ses tables (`store_proposed_random_tables`) : origine `ai`, statut `proposed`. Une
table corrigée par une personne n'est jamais réécrite par une proposition.
"""
from __future__ import annotations

import re
import secrets
from typing import Annotated, Literal, get_args

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import and_, case, false, or_, true
from sqlmodel import select

from .house_rules import iso
from .models import Entity, RandomTable, utc_now
from .repository import DomainError, current_version_in_session
from .sharing import WITHHELD
from .schemas import SENSITIVE_THEMES, SLUG, Localized, SensitiveThemeId, StrictModel
from .tasks import request_task, task_view, tasks_schema

TableId = Annotated[str, StringConstraints(pattern=rf"^random-table/{SLUG}$", max_length=150)]  # 160 dans rpg-rules, préfixe compris
Link = Annotated[str, StringConstraints(pattern=rf"^(?:random-table/{SLUG}|rules:random_table/{SLUG})$", max_length=150)]
Ref = Annotated[str, StringConstraints(pattern=rf"^(?:codex|rules):[a-z_]+/{SLUG}$", max_length=200)]
RowId = Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=60)]
Category = Literal["encounter", "loot", "name", "rumor", "event", "other"]
STATUSES = ("proposed", "corrected")
MAX_ROWS = 1000
MAX_FACES = 1000  # dé d'une table à plages, ou somme des poids (limite de rpg-rules)
MAX_TABLES = 50  # tables envoyées à rpg-rules pour un tirage, table de départ comprise
RULES_PREFIX = "codex:"
MAX_NAME = 200  # par langue, comme rpg-rules
MAX_PROPOSED = 20  # tables par proposition de l'IA
# Lore lu par l'architecte pour proposer les tables (TA-2) : fiches du monde, sans le scénario ; extraits bornés.
LORE_TYPES = ("location", "npc", "faction", "race", "lore", "item")
MAX_LORE = 300
MAX_LORE_TEXT = 600
CREATURE_TYPES = ("npc",)  # fiches de l'univers qu'une rencontre proposée peut citer (`codex:npc/<slug>`)


class Dice(StrictModel):
    count: Literal[1] = 1
    faces: int = Field(ge=2, le=MAX_FACES)


class Levels(StrictModel):
    min: int = Field(1, ge=1, le=20)
    max: int = Field(20, ge=1, le=20)


class Row(StrictModel):
    id: RowId
    label: Localized | None = None
    ref: Ref | None = None
    weight: int | None = Field(default=None, ge=1, le=MAX_FACES)
    range: list[Annotated[int, Field(ge=1, le=MAX_FACES)]] | None = Field(default=None, min_length=2, max_length=2)
    table: Link | None = None
    levels: Levels | None = None
    themes: list[SensitiveThemeId] | None = Field(default=None, max_length=len(SENSITIVE_THEMES))  # TA-9, lot 4

    @model_validator(mode="after")
    def content(self):
        if self.label is None and self.ref is None and self.table is None:
            raise ValueError("A row needs a label, a reference or a linked table")
        if self.label is not None and any(len(text) > 2000 for text in (self.label.en, self.label.fr) if text):
            raise ValueError("Label too long")
        if self.weight is not None and self.range is not None:
            raise ValueError("A row has a weight or a range, not both")
        if self.range is not None and self.range[0] > self.range[1]:
            raise ValueError("Invalid range")
        if self.levels is not None and self.levels.min > self.levels.max:
            raise ValueError("Invalid levels")
        return self


def short_name(name):
    if name is not None and any(len(text) > MAX_NAME for text in (name.en, name.fr) if text):
        raise ValueError("Name too long")
    return name


class RandomTableCreate(StrictModel):
    id: TableId
    name: Localized
    category: Category = "other"
    dice: Dice | None = None
    rows: list[Row] = Field(default_factory=list, max_length=MAX_ROWS)
    personal: bool = False  # table personnelle du MJ, dans sa campagne (TA-13)

    @model_validator(mode="after")
    def bounded(self):
        short_name(self.name)
        return self


class RandomTablePatch(StrictModel):
    expected_revision: int = Field(ge=1)
    name: Localized | None = None
    category: Category | None = None
    dice: Dice | None = None
    no_dice: bool = False  # retire le dé (passage aux poids), `dice` restant vide
    rows: list[Row] | None = Field(default=None, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def bounded(self):
        short_name(self.name)
        return self


class Party(StrictModel):
    level: int = Field(ge=1, le=20)
    size: int = Field(4, ge=1, le=20)


class RandomTableTry(StrictModel):
    """Tirage d'essai (TA-4, aperçu du Studio) : niveau du groupe et difficulté facultatifs, graine pour rejouer le tirage."""
    party: Party | None = None
    difficulty: Literal["low", "moderate", "high"] | None = None
    seed: int | None = Field(default=None, ge=0, le=2**53)


class RandomTableProposal(StrictModel):
    """Tables proposées par l'architecte (lot 1, TA-2), enregistrées d'un coup ou pas du tout."""
    tables: list[RandomTableCreate] = Field(min_length=1, max_length=MAX_PROPOSED)


def excerpt(value):
    if isinstance(value, dict):
        return {key: text[:MAX_LORE_TEXT] if isinstance(text, str) else text for key, text in value.items()}
    return value


def checked(table_id, dice, rows):
    """Mêmes refus que rpg-rules, dès l'écriture : ids de ligne uniques, plages couvrant le dé sans trou ni
    chevauchement, pas de plage sans dé, somme des poids bornée, pas de renvoi vers soi-même."""
    if len({row["id"] for row in rows}) != len(rows) or any(row.get("table") == table_id for row in rows):
        raise DomainError("validation_error")
    if dice:
        spans = sorted(tuple(row["range"]) for row in rows if "range" in row)
        if len(spans) != len(rows) or (rows and (spans[0][0] != 1 or spans[-1][1] != dice["faces"]
                                                 or any(b[0] != a[1] + 1 for a, b in zip(spans, spans[1:])))):
            raise DomainError("validation_error")
    elif any("range" in row for row in rows) or sum(row.get("weight", 1) for row in rows) > MAX_FACES:
        raise DomainError("validation_error")
    return rows


def dumped(rows):
    return [row.model_dump(exclude_none=True) for row in rows]


def view(table: RandomTable) -> dict:
    return {"id": table.id, "universe_id": table.universe_id, "name": table.name, "category": table.category,
            "dice": table.dice, "rows": table.rows, "origin": table.origin, "status": table.status,
            "personal": table.campaign_ref is not None, "campaign_ref": table.campaign_ref,
            "author_sub": table.author_sub, "updated_by": table.updated_by, "revision": table.revision,
            "created_at": iso(table.created_at), "updated_at": iso(table.updated_at)}


def for_rules(table: RandomTable) -> dict:
    """Format d'une table de `action.table` / `action.tables` de rpg-rules : ids préfixés `codex:`, renvois aussi ; origine et
    statut recopiés au journal du tirage."""
    rows = [{**row, "table": RULES_PREFIX + row["table"]} if row.get("table", "").startswith("random-table/") else row
            for row in table.rows]
    return {"id": RULES_PREFIX + table.id, "name": table.name, "category": table.category, "origin": table.origin,
            "status": table.status, **({"dice": table.dice} if table.dice else {}), "rows": rows}


def ai_actor(actor):
    """L'IA écrit avec un jeton de service (MJ IA, préparation) ou par la passerelle Claude (jeton limité à un univers)."""
    return actor.token_use == "service" or actor.universe_scope is not None


class RandomTablesMixin:
    """Méthodes de l'AccessService pour les tables aléatoires (mêmes contrôles d'acteur et de contexte que les entités)."""

    def _gm_tables(self, session, actor, universe_id, campaign_ref, operation):
        """Vue MJ de l'univers de base ; un joueur est refusé, une version de campagne n'a pas ses propres tables."""
        universe = self._full(session, actor, universe_id, campaign_ref, operation)
        if self._version_of(session, universe_id) is not None:
            raise DomainError("not_found")
        return universe

    @staticmethod
    def _seen(actor, campaign_ref):
        """Tables qui existent pour l'acteur : celles de l'univers, et les tables personnelles de la campagne lue, à lui ou,
        pour un service de cette campagne, à son MJ (TA-13)."""
        if campaign_ref is None:
            personal = false()
        else:
            personal = and_(RandomTable.campaign_ref == campaign_ref,
                            true() if actor.token_use == "service" else RandomTable.author_sub == actor.sub)
        return or_(RandomTable.campaign_ref.is_(None), personal)

    @staticmethod
    def _withheld_table(session, table):
        """Une table qui nomme un élément d'un scénario non reçu n'existe pas pour ce membre, comme les lignes de HIDDEN_BY."""
        hidden = session.info.get(WITHHELD, {}).get(table.universe_id)
        return bool(hidden) and any(row.get("ref", "").removeprefix("codex:") in hidden for row in table.rows)

    def _tables(self, session, query, seen):
        return [table for table in session.exec(query.where(seen)) if not self._withheld_table(session, table)]

    def _random_table(self, session, universe_id, table_id, seen):
        if not isinstance(table_id, str) or not re.fullmatch(rf"random-table/{SLUG}", table_id):
            raise DomainError("validation_error")
        found = self._tables(session, select(RandomTable).where(RandomTable.universe_id == universe_id,
                                                                RandomTable.id == table_id), seen)
        if not found:
            raise DomainError("not_found")
        return found[0]

    def _writable_table(self, session, actor, universe_id, table_id, campaign_ref):
        """Une table personnelle ne s'écrit que par son auteur ; les services de sa campagne la lisent seulement."""
        table = self._random_table(session, universe_id, table_id, self._seen(actor, campaign_ref))
        if table.campaign_ref is not None and (ai_actor(actor) or actor.sub != table.author_sub):
            raise DomainError("forbidden")
        return table

    def list_random_tables(self, actor, universe_id, *, campaign_ref=None, category=None, status=None, limit=50, offset=0,
                           lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        if category is not None and category not in get_args(Category) or status is not None and status not in STATUSES:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._gm_tables(session, actor, universe_id, campaign_ref, "read")
            query = select(RandomTable).where(RandomTable.universe_id == universe_id)
            if category is not None:
                query = query.where(RandomTable.category == category)
            if status is not None:
                query = query.where(RandomTable.status == status)
            values = [view(table) for table in self._tables(session, query.order_by(RandomTable.category, RandomTable.id),
                                                            self._seen(actor, campaign_ref))]
            return self._page(values, limit, offset, lang)

    def get_random_table(self, actor, universe_id, table_id, *, campaign_ref=None):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._gm_tables(session, actor, universe_id, campaign_ref, "read")
            return view(self._random_table(session, universe_id, table_id, self._seen(actor, campaign_ref)))

    def create_random_table(self, actor, universe_id, value: RandomTableCreate, *, campaign_ref=None):
        self._actor(actor, "write")
        dice = value.dice.model_dump() if value.dice else None
        rows = checked(value.id, dice, dumped(value.rows))
        if value.personal and campaign_ref is None:
            raise DomainError("validation_error")  # sans campagne, aucun MJ ne la tirerait
        with self.repository.transaction() as session:
            self._gm_tables(session, actor, universe_id, campaign_ref, "write")
            ai = ai_actor(actor)
            if value.personal and ai:
                raise DomainError("forbidden")  # l'IA propose des tables de l'univers, jamais une table personnelle
            # Un id pris, même par une table personnelle : conflit. Seuls ceux qui écrivent l'univers peuvent le constater.
            if session.get(RandomTable, (value.id, universe_id)) is not None:
                raise DomainError("conflict")
            table = RandomTable(id=value.id, universe_id=universe_id, name=value.name.model_dump(exclude_none=True),
                                category=value.category, dice=dice, rows=rows, origin="ai" if ai else "gm",
                                status="proposed" if ai else "corrected", author_sub=actor.sub, updated_by=actor.sub,
                                campaign_ref=campaign_ref if value.personal else None)
            session.add(table)
            session.flush()
            return view(table)

    def update_random_table(self, actor, universe_id, table_id, patch: RandomTablePatch, *, campaign_ref=None):
        self._actor(actor, "write")
        if patch.no_dice and patch.dice is not None:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._gm_tables(session, actor, universe_id, campaign_ref, "write")
            table = self._writable_table(session, actor, universe_id, table_id, campaign_ref)
            if table.revision != patch.expected_revision:
                raise DomainError("conflict")
            dice = None if patch.no_dice else patch.dice.model_dump() if patch.dice else table.dice
            rows = dumped(patch.rows) if patch.rows is not None else table.rows
            table.dice, table.rows = dice, checked(table.id, dice, rows)
            if patch.name is not None:
                table.name = patch.name.model_dump(exclude_none=True)
            if patch.category is not None:
                table.category = patch.category
            # Corrigée par une personne (TA-2) ; une nouvelle proposition de l'IA revient à relire.
            table.status = "proposed" if ai_actor(actor) else "corrected"
            table.updated_by = actor.sub
            table.revision += 1
            table.updated_at = utc_now()
            session.add(table)
            return view(table)

    def delete_random_table(self, actor, universe_id, table_id, *, expected_revision, campaign_ref=None):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._gm_tables(session, actor, universe_id, campaign_ref, "write")
            table = self._writable_table(session, actor, universe_id, table_id, campaign_ref)
            if table.revision != expected_revision:
                raise DomainError("conflict")
            session.delete(table)

    # ---------- proposition par l'IA (lot 1, TA-2) ----------
    def request_random_table_proposal(self, actor, universe_id, *, campaign_ref=None):
        """Le Studio demande à l'IA de proposer les tables de l'univers : tâche `random_tables` de la liste de tâches.
        Redemander remet la tâche en file ; les tables corrigées restent intactes."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            tasks_schema(session)
            if current_version_in_session(session) < 22:
                raise DomainError("schema_not_initialized")
            self._gm_tables(session, actor, universe_id, campaign_ref, "write")
            request_task(session, universe_id, "random_tables", universe_id, "requested")
            session.flush()
            return task_view(self._task(session, universe_id, "random_tables", universe_id))

    def _random_tables_material(self, session, universe_id):
        """Lore de l'univers (fiches du monde, extraits bornés) et tables existantes, pour la proposition de l'IA."""
        entities = session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type.in_(LORE_TYPES))
                                .order_by(case((Entity.type == "npc", 0), else_=1), Entity.id).limit(MAX_LORE))  # PNJ d'abord
        tables = session.exec(select(RandomTable).where(RandomTable.universe_id == universe_id, RandomTable.campaign_ref.is_(None))
                              .order_by(RandomTable.id))  # jamais une table personnelle d'un MJ
        return {"lore": [{"id": entity.id, "type": entity.type, "name": entity.name, "body": excerpt(entity.body),
                          "tags": entity.tags} for entity in entities],
                "random_tables": [view(table) for table in tables]}

    def store_proposed_random_tables(self, actor, universe_id, proposal: RandomTableProposal):
        """Enregistre les tables proposées par l'architecte (scope `codex:prepare`) : nouvelles ou remplaçant une
        proposition, origine `ai`, statut `proposed`. Une table corrigée par une personne n'est jamais réécrite."""
        self._preparer(actor)
        proposal = RandomTableProposal.model_validate(proposal.model_dump())
        if any(value.personal for value in proposal.tables):
            raise DomainError("validation_error")
        written, skipped = [], []
        with self.repository.transaction() as session:
            self.repository._universe(session, universe_id)
            if self._version_of(session, universe_id) is not None:
                raise DomainError("not_found")
            edition_id = self.repository._universe(session, universe_id).edition_id
            for value in proposal.tables:
                dice = value.dice.model_dump() if value.dice else None
                rows = checked(value.id, dice, dumped(value.rows))
                table = session.get(RandomTable, (value.id, universe_id))
                if table is not None and table.campaign_ref is not None:
                    continue  # id pris par la table personnelle d'un MJ : écartée sans la nommer à l'IA
                if table is not None and table.status == "corrected":
                    skipped.append(value.id)
                    continue
                if value.category == "encounter":
                    self._known_creatures(session, universe_id, edition_id, rows)
                if table is None:
                    table = RandomTable(id=value.id, universe_id=universe_id, origin="ai", author_sub=actor.sub)
                else:
                    table.revision += 1
                    table.updated_at = utc_now()
                table.name, table.category = value.name.model_dump(exclude_none=True), value.category
                table.dice, table.rows, table.status, table.updated_by = dice, rows, "proposed", actor.sub
                session.add(table)
                written.append(value.id)
            return {"written": written, "skipped_corrected": skipped}

    def _known_creatures(self, session, universe_id, edition_id, rows):
        """Une rencontre proposée par l'IA ne cite que des créatures des fiches de l'univers (`codex:npc/…`) ou du SRD
        (`rules:monster/…`, confirmé par rpg-rules) ; une ligne sans référence n'est permise qu'en renvoi vers une table."""
        for row in rows:
            ref = row.get("ref")
            if ref is None and row.get("table"):
                continue
            kind, _, local = (ref or "").partition(":")
            type = local.split("/", 1)[0]
            if kind == "codex" and type in CREATURE_TYPES and session.get(Entity, {"id": local, "universe_id": universe_id}):
                continue
            if kind == "rules" and type == "monster":
                self.rules.check_ref(edition_id, local, types=("monster",))
                continue
            raise DomainError("validation_error")

    def random_table_rules_context(self, actor, universe_id, table_id, *, campaign_ref=None):
        """La table et les tables de l'univers qu'elle atteint par renvoi, prêtes pour l'action `roll_table` de rpg-rules
        (`action.table`, `action.tables`). Un renvoi vers une table supprimée : conflit, rien n'est tiré."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            universe = self._gm_tables(session, actor, universe_id, campaign_ref, "read")
            return self._rules_context(session, universe, table_id, self._seen(actor, campaign_ref))

    def _rules_context(self, session, universe, table_id, seen):
        universe_id = universe.id
        start = self._random_table(session, universe_id, table_id, seen)
        linked, todo = {}, [start]
        while todo:
            for row in todo.pop().rows:
                target = row.get("table", "")
                if target.startswith("random-table/") and target != start.id and target not in linked:
                    try:  # une table personnelle d'un autre, ou retenue, n'existe pas plus qu'une table supprimée
                        found = self._random_table(session, universe_id, target, seen)
                    except DomainError:
                        raise DomainError("conflict") from None
                    if len(linked) + 1 >= MAX_TABLES:
                        raise DomainError("conflict")
                    linked[target] = found
                    todo.append(found)
        return {"universe_id": universe_id, "edition_id": universe.edition_id, "table": for_rules(start),
                "tables": [for_rules(linked[key]) for key in sorted(linked)]}

    def base_random_tables(self, actor, universe_id, *, campaign_ref=None, lang="en"):
        """Tables de base du système de l'univers (lecture seule, vue MJ) : celles de rpg-rules, sans leurs lignes."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            universe = self._gm_tables(session, actor, universe_id, campaign_ref, "read")
            edition_id = universe.edition_id
        return self.rules.base_random_tables(edition_id, lang)

    def try_random_table(self, actor, universe_id, table_id, *, campaign_ref=None, party=None, difficulty=None, seed=None,
                         lang="en"):
        """« Tirer pour essayer » : rpg-rules tire (action `roll_table`, d'après une graine tirée ici si le MJ n'en donne pas).
        Rien n'est écrit ni noté au journal ; table vide ou entièrement filtrée : le renvoi au MJ de rpg-rules est rendu tel quel."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            universe = self._gm_tables(session, actor, universe_id, campaign_ref, "read")
            context = self._rules_context(session, universe, table_id, self._seen(actor, campaign_ref))
        seed = secrets.randbelow(2**53) if seed is None else seed
        action = {"kind": "roll_table", "table": context["table"], "tables": context["tables"], "seed": seed,
                  **({"party": party.model_dump()} if party else {}), **({"difficulty": difficulty} if difficulty else {})}
        return {"seed": seed, "result": self.rules.roll_table(context["edition_id"], action, lang)}
