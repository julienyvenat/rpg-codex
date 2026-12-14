"""Association automatique élément → effet visuel (CDC « Effets visuels de combat », lot 1, EV-8).

Un élément est ce qui cause une action de combat : sort, action de monstre, état, arme ou action décrite par la table,
objet ou capacité inventés dans l'univers. rpg-rules le décrit dans `events[].element` (école de magie, types de
dégâts, forme de zone, mode d'attaque). Le codex en déduit un effet : une famille (EV-3) et ses paramètres (thème,
couleur, taille). Un élément inventé sans données de règles est lu dans son nom et son texte, avec les droits de
l'appelant. La génération est déterministe et ne renvoie jamais d'erreur pour un élément inconnu : il reçoit un effet
générique (robustesse, §7 du CDC).

Lot 4 : le créateur ou le MJ modifie une association dans le Studio (EV-9, origine `modified`), et la partie « effets » de
la direction artistique de l'univers ajuste couleurs et rendu (EV-10). Les deux sont propres à l'univers de base : une
campagne qui joue sur sa propre version de l'univers les garde.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from sqlmodel import select

from .models import ArtDirection, Entity, VisualEffectAssociation, utc_now
from .repository import DomainError
from .schemas import SLUG, Localized, StrictModel
from .versions import routed

MAX_ELEMENTS = 50
Text = Field(default=None, max_length=200)


class EffectElement(StrictModel):
    """Élément tel que rpg-rules le décrit dans ses événements ; `ref` peut aussi viser `codex:item/…` ou `codex:ability/…`."""
    kind: Literal["spell", "monster_action", "condition", "action", "item", "ability"]
    ref: str | None = Field(default=None, max_length=300)
    label: str | None = Text
    school: str | None = Field(default=None, max_length=40)
    damage_types: list[str] = Field(default_factory=list, max_length=10)
    shape: str | None = Field(default=None, max_length=40)
    delivery: str | None = Field(default=None, max_length=40)
    range: str | None = Field(default=None, max_length=40)
    healing: bool = False


class EffectsRequest(StrictModel):
    elements: list[EffectElement] = Field(min_length=1, max_length=MAX_ELEMENTS)


Family = Literal["projectile", "impact", "zone_burst", "ray", "aura", "healing", "condition"]
Theme = Literal["fire", "cold", "lightning", "thunder", "acid", "poison", "necrotic", "radiant", "psychic", "force",
                "physical", "slashing", "piercing", "bludgeoning", "healing", "arcane"]
Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
Render = Literal["auto", "default", "crystalline", "smoky"]
# Références d'éléments, telles que les événements de rpg-rules et la table les nomment (docs/visual-effects.md).
REFS = {"spell": rf"spell/{SLUG}", "condition": rf"condition/{SLUG}", "monster_action": rf"monster/{SLUG}/{SLUG}",
        "item": rf"codex:item/{SLUG}", "ability": rf"codex:ability/{SLUG}", "action": rf"codex:item/{SLUG}"}


class EffectOverride(StrictModel):
    """Association modifiée dans le Studio (EV-9). `color` vide : la couleur du thème, dans le style de l'univers.
    `expected_revision` : absent pour une première modification, sinon la révision lue."""
    element: EffectElement
    effect: Family
    theme: Theme
    size: Literal["small", "medium", "large"]
    color: Color | None = None
    expected_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def matches_the_events(self):
        """La clé doit être celle que rpg-rules et la table envoient, sinon la modification ne servirait jamais."""
        ref, kind = self.element.ref, self.element.kind
        if ref is None and not self.element.label or ref is not None and not re.fullmatch(REFS[kind], ref):
            raise ValueError(f"ref of a {kind} must match {REFS[kind]}, or give a label")
        return self


class EffectsStyle(StrictModel):
    """Partie « effets » de la direction artistique de l'univers (EV-10). `render: auto` : le rendu vient des mots de la
    description (glacé et cristallin, sombre et fumeux) ; `colors` remplace la couleur d'un thème."""
    description: Localized | None = None
    render: Render = "auto"
    colors: dict[Theme, Color] = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=1)


SHAPES = {"sphere": "zone_burst", "cylinder": "zone_burst", "cube": "zone_burst", "cone": "zone_burst", "line": "ray",
          "emanation": "aura"}
SCHOOLS = {"abjuration": "arcane", "conjuration": "arcane", "divination": "psychic", "enchantment": "psychic",
           "evocation": "force", "illusion": "psychic", "necromancy": "necrotic", "transmutation": "arcane"}
CONDITIONS = {"poisoned": "poison", "prone": "physical", "grappled": "physical", "restrained": "physical",
              "petrified": "physical", "frightened": "psychic", "charmed": "psychic", "stunned": "psychic",
              "paralyzed": "psychic", "incapacitated": "psychic", "blinded": "necrotic", "unconscious": "necrotic",
              "exhaustion": "necrotic", "deafened": "thunder", "invisible": "arcane"}
PHYSICAL = {"slashing", "piercing", "bludgeoning"}
COLORS = {"fire": "#ff6a1a", "cold": "#8fd8ff", "lightning": "#a8b8ff", "thunder": "#7fa7d9", "acid": "#9be22d",
          "poison": "#6bbf3a", "necrotic": "#5b2a86", "radiant": "#ffe9a3", "psychic": "#d36bff", "force": "#b48cff",
          "physical": "#d9d4c7", "slashing": "#d9d4c7", "piercing": "#d9d4c7", "bludgeoning": "#d9d4c7",
          "healing": "#7dffb0", "arcane": "#7aa2ff"}
# Mots du nom ou du texte d'un élément inventé (FR et EN, sans accents), dans l'ordre de priorité. Un radical ambigu
# s'arrête en fin de mot (« trait » ≠ « traître », « divin » ≠ « divination ») ; « lance » est omis car c'est aussi un verbe.
THEME_WORDS = [("healing", ("soin", "soign", "gueri", "heal", "cure", "restaur")),
               ("fire", ("feu", "flamm", "enflamm", "braise", "brul", "incend", "fire", "flame", "burn", "ember")),
               ("cold", ("glace", "givre", "froid", "gel", "neige", "ice", "frost", "cold", "snow")),
               ("lightning", ("foudre", "eclair", "electr", "lightning", "shock")),
               ("thunder", ("tonnerre", "thunder")),
               ("acid", ("acide", "acid")),
               ("poison", ("poison", "venin", "toxi", "venom")),
               ("necrotic", ("necro", "ombre", "sombre", "shadow", "death")),
               ("radiant", ("radieu", "lumiere", "sacre", r"divine?s?\b", "radiant", "holy", "light")),
               ("psychic", ("psych", "esprit", "mental", "mind"))]
FAMILY_WORDS = [("ray", ("rayon", "faisceau", "ray", "beam")),
                ("aura", ("aura",)),
                ("zone_burst", ("explos", "nuage", "burst", "cloud")),
                ("projectile", ("projet", "projectile", r"traits?\b", "fleche", "bolt", "arrow", "dard", "missile", "javelot"))]
# Rendu de l'univers d'après les mots de sa direction artistique (EV-10) ; « sombre » seul ne suffit pas à la fumée.
RENDER_WORDS = [("crystalline", ("cristal", "crystal", "glace", "givre", "gel", "eclat", "ice", "frost", "shard")),
                ("smoky", ("fum", "brume", "smok", "mist", "fog", "cendre", "ash"))]
# Chaque rendu tire les couleurs des thèmes vers sa teinte : bleu-blanc glacé, gris-violet de fumée.
TINTS = {"crystalline": ("#e6fbff", 0.45), "smoky": ("#2b2633", 0.4)}


def plain(text):
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()


def found(words, text):
    """Premier thème ou famille dont un radical commence un mot du texte (« besoin » ne contient pas « soin »)."""
    return next((name for name, stems in words if any(re.search(r"\b" + stem, text) for stem in stems)), None)


def generate(element: EffectElement, text: str = "") -> dict:
    """Effet d'un élément : famille (EV-3) et paramètres. `text` : nom et texte lisibles d'un élément inventé."""
    words = plain(" ".join(filter(None, [element.label, text])))
    healing = element.healing or not element.damage_types and found(THEME_WORDS, words) == "healing"
    if healing:
        family = "healing"
    elif element.kind == "condition":
        family = "condition"
    elif element.shape in SHAPES:
        family = SHAPES[element.shape]
    elif element.delivery == "ranged":
        family = "projectile"
    elif element.delivery in ("melee", "attack", "save") or element.kind in ("monster_action", "action"):
        family = "impact"
    else:
        family = found(FAMILY_WORDS, words) or "impact"
    if healing:
        theme = "healing"
    elif element.damage_types:
        theme = element.damage_types[0]
    elif element.school in SCHOOLS:
        theme = SCHOOLS[element.school]
    elif element.kind == "condition":
        theme = CONDITIONS.get((element.ref or "").rpartition("/")[2], "arcane")
    else:
        theme = found(THEME_WORDS, words) or "arcane"
    size = "large" if family in ("zone_burst", "ray", "aura") else "small" if family == "condition" else "medium"
    return {"effect": family, "params": {"theme": theme, "color": COLORS.get(theme, COLORS["arcane"]), "size": size}}


def key(element: EffectElement) -> str:
    return element.ref or (f"label:{element.label}" if element.label else element.kind)


def mix(color, toward, share):
    a, b = (int(color[i:i + 2], 16) for i in (1, 3, 5)), (int(toward[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(x + (y - x) * share):02x}" for x, y in zip(a, b))


def render_of(effects):
    """Rendu appliqué : celui choisi, sinon celui que la description évoque, sinon `default`."""
    effects = effects or {}
    if effects.get("render", "auto") != "auto":
        return effects["render"]
    return found(RENDER_WORDS, plain(" ".join(strings(effects.get("description"))))) or "default"


def styled(association, row, effects):
    """L'association générée, sa modification du Studio (EV-9) et le style de l'univers (EV-10)."""
    render, colors = render_of(effects), (effects or {}).get("colors") or {}
    if row is not None:
        association = {"effect": row.effect, "params": {"theme": row.params["theme"], "size": row.params["size"]}}
    theme = association["params"]["theme"]
    color = row is not None and row.params.get("color") or colors.get(theme) or COLORS.get(theme, COLORS["arcane"])
    if render in TINTS and not (row is not None and row.params.get("color") or theme in colors):
        color = mix(color, *TINTS[render])
    return {"effect": association["effect"], "params": {**association["params"], "color": color, "style": render},
            "origin": "generated" if row is None else "modified"}


def style_view(direction):
    effects = (direction.effects if direction is not None else None) or {}
    return {"description": effects.get("description"), "render": effects.get("render", "auto"),
            "applied": render_of(effects), "colors": effects.get("colors") or {},
            "revision": direction.revision if direction is not None else None}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


class VisualEffectsMixin:
    """Méthode de l'AccessService : associations d'effets pour une liste d'éléments, en lecture seule."""

    def _element_text(self, session, universe_id, element, mode, campaign_ref):
        """Nom et données d'un élément du codex, tels que l'appelant les voit ; None s'il n'existe pas ou lui est caché."""
        if not (element.ref or "").startswith("codex:"):
            return ""
        try:
            resource = self.repository._resource(session, Entity, universe_id, element.ref[len("codex:"):])
        except DomainError:
            return None
        # Vue MJ : les deux langues d'un coup ; vue joueur : chaque langue projetée (avec repli), seulement ce qui est révélé.
        projections = [self._project_entity(session, resource, mode, campaign_ref, "en", bilingual=True)] if mode == "full" \
            else [self._project_entity(session, resource, mode, campaign_ref, lang) for lang in ("en", "fr")]
        if all(p is None for p in projections):
            return None
        return " ".join(strings([[p.get("name"), p.get("data")] for p in projections if p is not None]))

    def _effects_base(self, session, universe_id):
        """Associations et style sont ceux de l'univers de base, même pour une version de campagne."""
        version = self._version_of(session, universe_id)
        return version.base_id if version is not None else universe_id

    @staticmethod
    def _effect_rows(session, universe_id):
        return {row.element: row for row in session.exec(
            select(VisualEffectAssociation).where(VisualEffectAssociation.universe_id == universe_id))}

    @routed
    def resolve_visual_effects(self, actor, universe_id, elements, *, campaign_ref=None):
        self._actor(actor, "read")
        if not isinstance(elements, list) or not 1 <= len(elements) <= MAX_ELEMENTS:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            base = self._effects_base(session, universe_id)
            rows, direction = self._effect_rows(session, base), session.get(ArtDirection, base)
            associations = []
            for element in elements:
                text = self._element_text(session, universe_id, element, mode, campaign_ref)
                # Un élément caché à l'appelant garde l'effet générique : sa modification trahirait son existence. De même,
                # un joueur ne sonde pas les libellés modifiés par le MJ (une arme préparée, pas encore révélée).
                row = rows.get(key(element)) if text is not None and (mode == "full" or element.ref) else None
                associations.append({"element": key(element), **styled(generate(element, text or ""), row,
                                                                       direction.effects if direction else None)})
        return {"universe_id": universe_id, "associations": associations}

    # ---- Studio (lot 4) : associations modifiées (EV-9) et style de l'univers (EV-10) ----
    def list_visual_effects(self, actor, universe_id, *, campaign_ref=None, lang="en"):
        """Objets et capacités inventés de l'univers avec leur effet, puis chaque autre élément modifié ; vue MJ."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "read")
            rows, direction = self._effect_rows(session, universe_id), session.get(ArtDirection, universe_id)
            effects = direction.effects if direction else None
            items = []
            for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type.in_(("item", "ability")))
                                       .order_by(Entity.type, Entity.id)):
                element = EffectElement(kind=entity.type, ref="codex:" + entity.id)
                name = entity.name.get(lang) or entity.name.get("en") or entity.name.get("fr")
                row = rows.pop(key(element), None)
                items.append(self._effect_item(element, name, row, effects,
                                               self._element_text(session, universe_id, element, "full", campaign_ref)))
            for row in rows.values():
                element = EffectElement(kind=row.kind, ref=None if row.element.startswith("label:") or row.element == row.kind
                                        else row.element, label=row.label)
                items.append(self._effect_item(element, row.label, row, effects, ""))
            return {"universe_id": universe_id, "style": style_view(direction), "associations": items}

    @staticmethod
    def _effect_item(element, label, row, effects, text):
        return {"element": key(element), "kind": element.kind, "label": label,
                **styled(generate(element, text or ""), row, effects), "color_chosen": bool(row and row.params.get("color")),
                "revision": row.revision if row else None}

    def set_visual_effect(self, actor, universe_id, value: EffectOverride, *, campaign_ref=None):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            element = value.element
            row = session.get(VisualEffectAssociation, (universe_id, key(element)))
            if (row.revision if row else None) != value.expected_revision:
                raise DomainError("conflict")
            params = {"theme": value.theme, "size": value.size, "color": value.color.lower() if value.color else None}
            if row is None:
                row = VisualEffectAssociation(universe_id=universe_id, element=key(element), kind=element.kind, label=element.label,
                                              effect=value.effect, params=params, updated_by=actor.sub)
            else:
                row.effect, row.params, row.updated_by = value.effect, params, actor.sub
                row.revision += 1
                row.updated_at = utc_now()
            session.add(row)
            session.flush()
            direction = session.get(ArtDirection, universe_id)
            return self._effect_item(element, element.label, row, direction.effects if direction else None, "")

    def reset_visual_effect(self, actor, universe_id, element, *, expected_revision=None, campaign_ref=None):
        """Revient à l'effet généré ; `expected_revision` protège une modification faite entre-temps."""
        self._actor(actor, "write")
        if not isinstance(element, str) or not 1 <= len(element) <= 320:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = session.get(VisualEffectAssociation, (universe_id, element))
            if row is None:
                raise DomainError("not_found")
            if expected_revision is not None and row.revision != expected_revision:
                raise DomainError("conflict")
            session.delete(row)

    def set_visual_effects_style(self, actor, universe_id, value: EffectsStyle, *, campaign_ref=None):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            direction = session.get(ArtDirection, universe_id)
            if (direction.revision if direction else None) != value.expected_revision:
                raise DomainError("conflict")
            effects = {"description": value.description.model_dump(exclude_none=True) if value.description else None,
                       "render": value.render, "colors": {theme: color.lower() for theme, color in value.colors.items()}}
            if direction is None:
                direction = ArtDirection(universe_id=universe_id, effects=effects, updated_by=actor.sub)
            else:
                direction.effects, direction.updated_by = effects, actor.sub
                direction.revision += 1
                direction.updated_at = utc_now()
            session.add(direction)
            session.flush()
            return style_view(direction)
