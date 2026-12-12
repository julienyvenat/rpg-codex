"""Association automatique élément → effet visuel (CDC « Effets visuels de combat », lot 1, EV-8).

Un élément est ce qui cause une action de combat : sort, action de monstre, état, arme ou action décrite par la table,
objet ou capacité inventés dans l'univers. rpg-rules le décrit dans `events[].element` (école de magie, types de
dégâts, forme de zone, mode d'attaque). Le codex en déduit un effet : une famille (EV-3) et ses paramètres (thème,
couleur, taille). Un élément inventé sans données de règles est lu dans son nom et son texte, avec les droits de
l'appelant. La génération est déterministe et ne renvoie jamais d'erreur pour un élément inconnu : il reçoit un effet
générique (robustesse, §7 du CDC). La modification dans le Studio et le style de l'univers (EV-9, EV-10) viendront
au lot 4 ; d'ici là, toute association a l'origine `generated`.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import Field

from .models import Entity
from .repository import DomainError
from .schemas import StrictModel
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
        """Nom et données d'un élément du codex, tels que l'appelant les voit ; vide s'il n'existe pas ou lui est caché."""
        if not (element.ref or "").startswith("codex:"):
            return ""
        try:
            resource = self.repository._resource(session, Entity, universe_id, element.ref[len("codex:"):])
        except DomainError:
            return ""
        # Vue MJ : les deux langues d'un coup ; vue joueur : chaque langue projetée (avec repli), seulement ce qui est révélé.
        projections = [self._project_entity(session, resource, mode, campaign_ref, "en", bilingual=True)] if mode == "full" \
            else [self._project_entity(session, resource, mode, campaign_ref, lang) for lang in ("en", "fr")]
        return " ".join(strings([[p.get("name"), p.get("data")] for p in projections if p is not None]))

    @routed
    def resolve_visual_effects(self, actor, universe_id, elements, *, campaign_ref=None):
        self._actor(actor, "read")
        if not isinstance(elements, list) or not 1 <= len(elements) <= MAX_ELEMENTS:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            associations = [{"element": key(element), **generate(element, self._element_text(session, universe_id, element, mode,
                                                                                               campaign_ref)),
                             "origin": "generated"} for element in elements]
        return {"universe_id": universe_id, "associations": associations}
