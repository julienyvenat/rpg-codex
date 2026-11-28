"""Règles maison d'un univers (moteur de règles, lot 8, RM-26).

Une règle maison remplace (`replace`), complète (`extend`) ou ajoute (`add`) une recette du système de jeu, pour cet
univers seulement. Le codex la stocke et en gouverne le cycle de vie ; rpg-rules l'exécute, sans mémoire, quand la
table la lui transmet dans `context.house_rules`.

- Proposer ou modifier : ceux qui peuvent écrire dans l'univers (propriétaire, MJ délégué `can_edit`, service autorisé).
  Toute modification remet la règle à `proposed` : elle cesse de s'appliquer jusqu'à une nouvelle validation.
- Valider, refuser, retirer : **le MJ de l'univers seul** (son propriétaire, jeton utilisateur, appartenance courante).
- Contexte de résolution : les règles validées, triées, au format attendu par rpg-rules (lecture MJ ou service autorisé).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timezone
from typing import Annotated, Literal

from pydantic import Field, StringConstraints
from sqlmodel import select

from .models import HouseRule, utc_now
from .repository import DomainError
from .schemas import SLUG, Localized, StrictModel

TARGET = r"(?:condition|activity|spell|monster|parameter)/[a-z0-9]+(?:[_-][a-z0-9]+)*(?:/[a-z0-9]+(?:[_-][a-z0-9]+)*)?"
Target = Annotated[str, StringConstraints(pattern=rf"^{TARGET}$", max_length=200)]
HouseRuleId = Annotated[str, StringConstraints(pattern=rf"^house-rule/{SLUG}$", max_length=200)]
Mode = Literal["replace", "extend", "add"]
Decision = Literal["validate", "reject", "withdraw"]
STATUSES = ("proposed", "validated", "rejected", "superseded", "withdrawn")
MAX_RECIPE_BYTES = 64 * 1024


class HouseRuleCreate(StrictModel):
    id: HouseRuleId
    target: Target
    mode: Mode
    recipe: dict
    title: Localized
    text: Localized | None = None


class HouseRulePatch(StrictModel):
    expected_revision: int = Field(ge=1)
    target: Target | None = None
    mode: Mode | None = None
    recipe: dict | None = None
    title: Localized | None = None
    text: Localized | None = None


class HouseRuleDecision(StrictModel):
    decision: Decision
    expected_revision: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=1000)


def recipe_ok(recipe):
    try:
        size = len(json.dumps(recipe, ensure_ascii=False, sort_keys=True, allow_nan=False).encode())
    except (TypeError, ValueError):
        raise DomainError("validation_error") from None
    if not isinstance(recipe, dict) or not recipe or size > MAX_RECIPE_BYTES:
        raise DomainError("validation_error")
    return recipe


def both(text):
    """Texte EN/FR complet pour rpg-rules : une langue manquante reprend l'autre."""
    if not text:
        return None
    return {"en": text.get("en") or text.get("fr"), "fr": text.get("fr") or text.get("en")}


def iso(value):
    """Date UTC ISO 8601 à la seconde (SQLite rend des dates naïves, toujours écrites en UTC)."""
    if not value:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def view(rule: HouseRule) -> dict:
    return {"id": rule.id, "universe_id": rule.universe_id, "target": rule.target, "mode": rule.mode, "recipe": rule.recipe,
            "title": rule.title, "text": rule.text, "status": rule.status, "author_sub": rule.author_sub,
            "validator_sub": rule.validator_sub, "validated_at": iso(rule.validated_at), "revision": rule.revision,
            "history": rule.history, "created_at": iso(rule.created_at), "updated_at": iso(rule.updated_at)}


def for_rules(rule: HouseRule) -> dict:
    """Format `context.house_rules` de rpg-rules (docs/resolution-contract.md du moteur)."""
    out = {"id": rule.id, "universe": rule.universe_id, "target": rule.target, "mode": rule.mode, "recipe": rule.recipe,
           "status": rule.status, "validator": rule.validator_sub, "validated_at": iso(rule.validated_at),
           "revision": rule.revision, "title": both(rule.title)}
    if rule.text:
        out["text"] = both(rule.text)
    return out


class HouseRulesMixin:
    """Méthodes de l'AccessService pour les règles maison (mêmes contrôles d'acteur et de contexte que les entités)."""

    def _house_rule(self, session, universe_id, rule_id):
        if not isinstance(rule_id, str) or not re.fullmatch(rf"house-rule/{SLUG}", rule_id):
            raise DomainError("validation_error")
        rule = session.get(HouseRule, (rule_id, universe_id))
        if rule is None:
            raise DomainError("not_found")
        return rule

    def _full(self, session, actor, universe_id, campaign_ref, operation):
        universe, mode = self._context(session, actor, universe_id, campaign_ref, operation)
        if mode != "full":
            raise DomainError("forbidden")  # les joueurs ne lisent pas la mécanique maison
        return universe

    @staticmethod
    def _event(rule, action, actor_sub, note=None):
        rule.history = [*rule.history, {"action": action, "by": actor_sub, "at": iso(utc_now()), "revision": rule.revision,
                                        **({"note": note} if note else {})}]

    def list_house_rules(self, actor, universe_id, *, campaign_ref=None, status=None, limit=50, offset=0, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        if status is not None and status not in STATUSES:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "read")
            query = select(HouseRule).where(HouseRule.universe_id == universe_id)
            if status is not None:
                query = query.where(HouseRule.status == status)
            values = [view(rule) for rule in session.exec(query.order_by(HouseRule.target, HouseRule.id))]
            return self._page(values, limit, offset, lang)

    def get_house_rule(self, actor, universe_id, rule_id, *, campaign_ref=None):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "read")
            return view(self._house_rule(session, universe_id, rule_id))

    def propose_house_rule(self, actor, universe_id, value: HouseRuleCreate, *, campaign_ref=None):
        self._actor(actor, "write")
        recipe_ok(value.recipe)
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            if session.get(HouseRule, (value.id, universe_id)) is not None:
                raise DomainError("conflict")
            rule = HouseRule(id=value.id, universe_id=universe_id, target=value.target, mode=value.mode, recipe=value.recipe,
                             title=value.title.model_dump(exclude_none=True),
                             text=value.text.model_dump(exclude_none=True) if value.text else None, author_sub=actor.sub)
            self._event(rule, "proposed", actor.sub)
            session.add(rule)
            session.flush()
            return view(rule)

    def update_house_rule(self, actor, universe_id, rule_id, patch: HouseRulePatch, *, campaign_ref=None):
        self._actor(actor, "write")
        if patch.recipe is not None:
            recipe_ok(patch.recipe)
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            rule = self._house_rule(session, universe_id, rule_id)
            if rule.revision != patch.expected_revision:
                raise DomainError("conflict")
            for name in ("target", "mode", "recipe"):
                if getattr(patch, name) is not None:
                    setattr(rule, name, getattr(patch, name))
            for name in ("title", "text"):
                if getattr(patch, name) is not None:
                    setattr(rule, name, getattr(patch, name).model_dump(exclude_none=True))
            # Une règle modifiée doit être relue : elle cesse de s'appliquer jusqu'à la validation du MJ de l'univers.
            rule.status, rule.validator_sub, rule.validated_at = "proposed", None, None
            rule.revision += 1
            rule.updated_at = utc_now()
            self._event(rule, "updated", actor.sub)
            session.add(rule)
            return view(rule)

    def decide_house_rule(self, actor, universe_id, rule_id, decision: HouseRuleDecision):
        """Seul le MJ de l'univers (son propriétaire) valide, refuse ou retire une règle maison."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            rule = self._house_rule(session, universe_id, rule_id)
            if rule.revision != decision.expected_revision:
                raise DomainError("conflict")
            allowed = {"validate": ("proposed",), "reject": ("proposed",), "withdraw": ("validated",)}[decision.decision]
            if rule.status not in allowed:
                raise DomainError("conflict")
            if decision.decision == "validate":
                check = getattr(self.rules, "check_house_rule", None)
                checked = check(self.repository._universe(session, universe_id).edition_id, for_rules(rule)) if check else None
                for other in session.exec(select(HouseRule).where(HouseRule.universe_id == universe_id, HouseRule.target == rule.target,
                                                                  HouseRule.status == "validated", HouseRule.id != rule.id)):
                    other.status = "superseded"
                    other.revision += 1
                    other.updated_at = utc_now()
                    self._event(other, "superseded", actor.sub, rule.id)
                    session.add(other)
                rule.status, rule.validator_sub, rule.validated_at = "validated", actor.sub, utc_now()
            else:
                rule.status = "rejected" if decision.decision == "reject" else "withdrawn"
            rule.revision += 1
            rule.updated_at = utc_now()
            self._event(rule, {"validate": "validated", "reject": "rejected", "withdraw": "withdrawn"}[decision.decision],
                        actor.sub, decision.note)
            if decision.decision == "validate":
                rule.history[-1]["rules_checked"] = checked is True  # contrôle à blanc par rpg-rules, s'il était joignable
            session.add(rule)
            return view(rule)

    def house_rules_context(self, actor, universe_id, *, campaign_ref=None):
        """Règles maison validées à transmettre à rpg-rules dans `context.house_rules` (même ordre, même empreinte)."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            universe = self._full(session, actor, universe_id, campaign_ref, "read")
            rules = [for_rules(rule) for rule in session.exec(select(HouseRule).where(
                HouseRule.universe_id == universe_id, HouseRule.status == "validated").order_by(HouseRule.target, HouseRule.id))]
            digest = hashlib.sha256(json.dumps(rules, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            return {"universe_id": universe_id, "edition_id": universe.edition_id, "house_rules": rules, "sha256": digest}
