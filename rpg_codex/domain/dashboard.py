"""Tableau de bord d'un univers : bilan (durée, complexité, niveau) et manques (CDC « Créer un univers par chat », lot 3).

UC-16 : tout est calculé ici, sans IA, par des règles explicites et publiées avec le résultat (`rules`). Le même univers
donne le même tableau de bord quelle que soit l'IA qui l'a écrit, dans le chat comme dans le Studio ; `fingerprint`
l'atteste. Seul le niveau lit rpg-rules (facteur de puissance des créatures des rencontres), avec un cache par édition.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict
from threading import Lock

from sqlmodel import select

from .models import Entity, MapPlace, Relation, UniverseMap
from .repository import DomainError, current_version_in_session

RULES_VERSION = 3  # 2 : manques des cartes (universe.no_map, location.no_map) ; 3 : manques relevés à la réception d'une carte 3D

# ---------- Durée (UC-13) ----------
SCENE_MINUTES = 30      # une scène jouée
ENCOUNTER_MINUTES = 30  # en plus, par rencontre (combat)
CLUE_MINUTES = 5        # en plus, par indice à découvrir

# ---------- Complexité (UC-13) ----------
# score = scènes + 2 × embranchements + factions + (PNJ + lieux + indices) / 2 + liens / 4 (divisions entières)
COMPLEXITY_LEVELS = ((10, "simple"), (30, "medium"))  # score < 10 : simple ; < 30 : moyenne ; sinon : complexe
COMPLEXITY_LABELS = {"simple": {"en": "simple", "fr": "simple"}, "medium": {"en": "medium", "fr": "moyenne"},
                     "complex": {"en": "complex", "fr": "complexe"}}

# ---------- Niveau (UC-13) ----------
# Niveau conseillé des personnages : pour chaque rencontre, le plus grand facteur de puissance (FP, `cr_value` de
# rpg-rules) de ses créatures, arrondi au supérieur et borné à 1–20 ; la fourchette va de la rencontre la plus faible
# à la plus forte.
MAX_LEVEL = 20

RULES = {
    "version": RULES_VERSION,
    "duration": {"scene_minutes": SCENE_MINUTES, "encounter_minutes": ENCOUNTER_MINUTES, "clue_minutes": CLUE_MINUTES,
                 "rounding_minutes": 30,
                 "text": {"en": f"{SCENE_MINUTES} min per scene, +{ENCOUNTER_MINUTES} min per encounter, +{CLUE_MINUTES} min "
                                "per clue, summed over every scenario and rounded to the half hour. An order of magnitude.",
                          "fr": f"{SCENE_MINUTES} min par scène, +{ENCOUNTER_MINUTES} min par rencontre, +{CLUE_MINUTES} min "
                                "par indice, sur tous les scénarios, arrondi à la demi-heure. C'est un ordre de grandeur."}},
    "complexity": {"weights": {"scene": 1, "branch": 2, "faction": 1, "npc_location_clue": 0.5, "relation": 0.25},
                   "thresholds": {"simple": 10, "medium": 30},
                   "text": {"en": "score = scenes + 2 × branches (extra outcomes leading to another scene) + factions + "
                                  "(NPCs + locations + clues) / 2 + links / 4; below 10 simple, below 30 medium, else complex.",
                            "fr": "score = scènes + 2 × embranchements (issues supplémentaires menant à une autre scène) + "
                                  "factions + (PNJ + lieux + indices) / 2 + liens / 4 ; moins de 10 : simple, moins de 30 : "
                                  "moyenne, au-delà : complexe."}},
    "level": {"max": MAX_LEVEL,
              "text": {"en": "Recommended character level: for each encounter, the highest challenge rating of its "
                             "creatures, rounded up (1 to 20); the range goes from the weakest to the strongest encounter.",
                       "fr": "Niveau conseillé des personnages : pour chaque rencontre, le plus grand facteur de puissance "
                             "de ses créatures, arrondi au supérieur (1 à 20) ; la fourchette va de la rencontre la plus "
                             "faible à la plus forte."}},
    "gaps": {"text": {"en": "Each gap follows a fixed rule (code below); important gaps first, then by element id.",
                      "fr": "Chaque manque suit une règle fixe (code ci-dessous) ; les manques importants d'abord, puis "
                            "par identifiant d'élément."}},
}

# Règles des manques (UC-14), dans l'ordre d'affichage : code, gravité, message {name} en/fr.
IMPORTANT, SUGGESTION = "important", "suggestion"
GAP_RULES = {
    "universe.no_location": (IMPORTANT, "The universe has no location yet.", "L’univers n’a encore aucun lieu."),
    "universe.no_npc": (IMPORTANT, "The universe has no NPC yet.", "L’univers n’a encore aucun PNJ."),
    "universe.no_scenario": (IMPORTANT, "The universe has no scenario to play yet.", "L’univers n’a encore aucun scénario à jouer."),
    "scenario.no_act": (IMPORTANT, "{name} has no act.", "{name} n’a aucun acte."),
    "act.no_scene": (IMPORTANT, "{name} has no scene.", "{name} n’a aucune scène."),
    "location.no_npc": (IMPORTANT, "{name} has no NPC.", "{name} n’a aucun PNJ."),
    "universe.no_description": (SUGGESTION, "The universe has no description.", "L’univers n’a pas de description."),
    "universe.no_faction": (SUGGESTION, "The universe has no faction.", "L’univers n’a aucune faction."),
    "universe.no_lore": (SUGGESTION, "The universe has no history or lore entry.", "L’univers n’a aucune fiche d’histoire ou de lore."),
    "universe.no_map": (SUGGESTION, "The universe has no map.", "L’univers n’a aucune carte."),
    "location.no_faction": (SUGGESTION, "{name} has no faction or guild.", "{name} n’a ni faction ni guilde."),
    "location.no_description": (SUGGESTION, "{name} has no description.", "{name} n’a pas de description."),
    "location.no_map": (SUGGESTION, "{name} is placed on no map.", "{name} n’est placé sur aucune carte."),
    "npc.no_description": (SUGGESTION, "{name} has neither a role nor a description.", "{name} n’a ni rôle ni description."),
    "npc.unplaced": (SUGGESTION, "{name} is in no location and no scene.", "{name} n’est dans aucun lieu ni aucune scène."),
    "faction.no_member": (SUGGESTION, "{name} has no member.", "{name} n’a aucun membre."),
    "faction.no_purpose": (SUGGESTION, "{name} has no purpose.", "{name} n’a pas de raison d’être."),
    "race.no_description": (SUGGESTION, "{name} has neither an appearance nor a description.", "{name} n’a ni apparence ni description."),
    "scenario.no_summary": (SUGGESTION, "{name} has no summary.", "{name} n’a pas de résumé."),
    "scenario.no_conclusion": (SUGGESTION, "{name} has no conclusion.", "{name} n’a pas de conclusion."),
    "scene.no_objective": (SUGGESTION, "{name} has no objective.", "{name} n’a pas d’objectif."),
    "scene.no_location": (SUGGESTION, "{name} takes place nowhere.", "{name} ne se déroule dans aucun lieu."),
    "scene.no_npc": (SUGGESTION, "{name} has no NPC.", "{name} n’a aucun PNJ."),
    "scene.no_outcome": (SUGGESTION, "{name} has no outcome.", "{name} n’a aucune issue."),
}
# Manques relevés à la réception d'une carte 3D (CDC « Cartes 3D », DC-14) : un manque par carte et par contrôle du rapport
# de la carte (`scene3d.report`), code `map.<contrôle>`, sans bloquer ; le paquet refusé (`origin.last_rejected`) est important.
MAP_PREFIX = {"en": "Map “{name}”: ", "fr": "Carte « {name} » : "}
MAP_CONTROLS = {
    "echelle": ("the image or the cell size does not match the grid", "l’image ou la taille d’une case ne correspond pas à la grille"),
    "mur_ouvert": ("a wall, door or window end touches no other wall", "une extrémité de mur, de porte ou de fenêtre ne touche aucun autre mur"),
    "murs_non_verifies": ("the walls are too many or too close to be checked", "les murs sont trop nombreux ou trop serrés pour être vérifiés"),
    "ambiance_manquante": ("an ambiance (day, dusk or night) is missing", "une ambiance (jour, crépuscule ou nuit) manque"),
    "porte_non_alignee": ("a door is not aligned on the grid", "une porte n’est pas alignée sur la grille"),
    "porte_sans_calque": ("a door has no layer", "une porte n’a pas de calque"),
    "calque_sans_porte": ("a door layer matches no door", "un calque de porte ne correspond à aucune porte"),
    "etat_manquant": ("a door has no open or closed state", "une porte n’a pas son état ouvert ou fermé"),
    "etat_initial": ("an element has no single starting state", "un élément n’a pas un et un seul état de départ"),
    "calque_invalide": ("a layer has an empty footprint", "l’emprise d’un calque est vide"),
    "calque_incomplet": ("a layer lacks an ambiance file", "un calque n’a pas son fichier pour une ambiance"),
    "calque_taille": ("a layer image does not have the size of its footprint", "l’image d’un calque n’a pas la taille de son emprise"),
    "secret_visible": ("a layer would show a secret to players (made stricter)", "un calque montrerait un secret aux joueurs (rendu plus strict)"),
    "secret_incoherent": ("a secret layer belongs to a door that is not secret", "un calque secret appartient à une porte qui n’est pas secrète"),
    "aucun_mur": ("the map has no wall", "la carte n’a aucun mur"),
    "droits_non_declares": ("the rights on models and textures are not declared", "les droits sur les modèles et textures ne sont pas déclarés"),
    "region_inconnue": ("the region map it is cut from does not exist", "la carte de région dont elle est découpée n’existe pas"),
    "region_niveau": ("the map it is cut from is a place, not a region", "la carte dont elle est découpée est un lieu, pas une région"),
    "region_sans_scene": ("the region map it is cut from is in 2D", "la carte de région dont elle est découpée est en 2D"),
    "decoupe_incoherente": ("its footprint does not match its grid", "son emprise ne correspond pas à sa grille"),
}
for _code, (_en, _fr) in MAP_CONTROLS.items():
    GAP_RULES["map." + _code] = (SUGGESTION, MAP_PREFIX["en"] + _en + ".", MAP_PREFIX["fr"] + _fr + ".")
GAP_RULES["map.package_rejected"] = (IMPORTANT, MAP_PREFIX["en"] + "the last package was refused, the previous map is kept.",
                                     MAP_PREFIX["fr"] + "le dernier paquet a été refusé, la carte précédente est gardée.")
RULES["gaps"]["codes"] = {
    code: {"severity": severity, "en": en.replace("{name}", "<element>"), "fr": fr.replace("{name}", "<élément>")}
    for code, (severity, en, fr) in GAP_RULES.items()}
RULES["gaps"]["inhabited"] = {
    "en": "A location is inhabited when it has a population, contains other locations or is the homeland of a race; only "
          "inhabited locations need NPCs and factions.",
    "fr": "Un lieu est habité s’il a une population, contient d’autres lieux ou est la terre d’origine d’un peuple ; seuls "
          "les lieux habités appellent des PNJ et des factions."}

# Facteur de puissance par (édition, référence) : les données de rules ne changent pas pour une édition publiée.
_CR_CACHE: OrderedDict = OrderedDict()
_CR_LOCK = Lock()
CR_CACHE_SIZE = 2048


def has_text(value):
    return isinstance(value, dict) and any(isinstance(text, str) and text.strip() for text in value.values())


def names(row):
    name = row.name or {}
    en, fr = name.get("en"), name.get("fr")
    return {"en": en or fr or row.id, "fr": fr or en or row.id}


def duration_label(minutes):
    hours, rest = divmod(minutes, 60)
    if minutes == 0:
        return {"en": "nothing to play yet", "fr": "rien à jouer pour l’instant"}
    if hours == 0:
        return {"en": f"~{rest} min of play", "fr": f"~{rest} min de partie"}
    text = f"~{hours} h" + (f" {rest:02d}" if rest else "")
    return {"en": text + " of play", "fr": text + " de partie"}


def challenge(rules, reference):
    """FP d'une créature de rules (`cr_value`) ; None si rules ne le donne pas."""
    key = (reference["edition_id"], reference["ref"])
    with _CR_LOCK:
        if key in _CR_CACHE:
            _CR_CACHE.move_to_end(key)
            return _CR_CACHE[key]
    loaded = rules.load(reference)
    value = None
    for lang in ("en", "fr"):
        data = (loaded.get("entities", {}).get(lang) or {}).get("data") or {}
        candidate = data.get("cr_value")
        if isinstance(candidate, (int, float)) and not isinstance(candidate, bool) and math.isfinite(candidate) and candidate >= 0:
            value = float(candidate)
            break
    with _CR_LOCK:
        _CR_CACHE[key] = value
        while len(_CR_CACHE) > CR_CACHE_SIZE:
            _CR_CACHE.popitem(last=False)
    return value


def compute(universe, entities, relations, rules, maps=0, placed=frozenset(), map_reports=()):
    """Tableau de bord d'un univers à partir de son contenu (vue MJ complète). Pur et déterministe.

    `maps` : nombre de cartes de l'univers ; `placed` : lieux placés sur au moins une carte (lot 6) ; `map_reports` :
    (id, nom, contrôles du rapport, paquet refusé ou None) des cartes 3D."""
    by_type = {}
    for row in sorted(entities, key=lambda value: value.id):
        by_type.setdefault(row.type, []).append(row)
    get = {row.id: row for row in entities}
    rows = lambda kind: by_type.get(kind, [])

    # ----- durée -----
    acts_of = {}
    for act in rows("act"):
        acts_of.setdefault(act.data.get("scenario_id"), []).append(act.id)
    scenes_of = {}
    for scene in rows("scene"):
        scenes_of.setdefault(scene.data.get("act_id"), []).append(scene)
    children = {}
    for child in rows("encounter") + rows("clue"):
        children.setdefault(child.data.get("scene_id"), []).append(child)

    def scene_minutes(scene):
        extra = children.get(scene.id, [])
        return (SCENE_MINUTES + ENCOUNTER_MINUTES * sum(row.type == "encounter" for row in extra)
                + CLUE_MINUTES * sum(row.type == "clue" for row in extra))

    scenarios = []
    for scenario in rows("scenario"):
        scenes = [scene for act_id in acts_of.get(scenario.id, []) for scene in scenes_of.get(act_id, [])]
        minutes = sum(scene_minutes(scene) for scene in scenes)
        scenarios.append({"id": scenario.id, "name": names(scenario), "scenes": len(scenes), "minutes": minutes,
                          "label": duration_label(minutes)})
    raw = sum(item["minutes"] for item in scenarios)
    total = int(30 * math.floor(raw / 30 + 0.5))
    duration = {"minutes": total, "raw_minutes": raw, "label": duration_label(total), "scenarios": scenarios}

    # ----- complexité -----
    branches = 0
    for scene in rows("scene"):
        leading = {issue["next_scene_id"] for issue in scene.data.get("issues", []) if issue.get("next_scene_id")}
        branches += max(0, len(leading) - 1)
    factors = {"scenes": len(rows("scene")), "branches": branches, "factions": len(rows("faction")),
               "npcs": len(rows("npc")), "locations": len(rows("location")), "clues": len(rows("clue")),
               "relations": len(relations)}
    score = (factors["scenes"] + 2 * branches + factors["factions"]
             + (factors["npcs"] + factors["locations"] + factors["clues"]) // 2 + factors["relations"] // 4)
    level_name = next((name for limit, name in COMPLEXITY_LEVELS if score < limit), "complex")
    complexity = {"score": score, "level": level_name, "label": COMPLEXITY_LABELS[level_name], "factors": factors}

    # ----- niveau -----
    levels, missing, unavailable = [], 0, False
    for encounter in rows("encounter"):
        values = []
        for creature in encounter.data.get("creatures", []):
            try:
                value = challenge(rules, creature["rules_ref"])
            except DomainError as error:
                value = None
                unavailable = unavailable or error.code == "service_unavailable"
            if value is None:
                missing += 1
            else:
                values.append(value)
        if values:
            levels.append(min(MAX_LEVEL, max(1, math.ceil(max(values)))))
    if not rows("encounter"):
        status = "no_encounter"
    elif not levels:
        status = "rules_unavailable" if unavailable else "unknown"
    else:
        status = "partial" if missing else "known"
    level = {"status": status, "min": min(levels) if levels else None, "max": max(levels) if levels else None,
             "encounters": len(rows("encounter")), "unresolved_creatures": missing}
    if levels:
        span = str(level["min"]) if level["min"] == level["max"] else f"{level['min']}–{level['max']}"
        level["label"] = {"en": "level " + span, "fr": "niveau " + span}
    else:
        level["label"] = {"no_encounter": {"en": "no encounter yet", "fr": "aucune rencontre pour l’instant"},
                          "rules_unavailable": {"en": "rules unavailable", "fr": "règles indisponibles"},
                          "unknown": {"en": "unknown", "fr": "inconnu"}}[status]

    # ----- manques -----
    gaps = []

    def gap(code, row=None):
        severity, en, fr = GAP_RULES[code]
        label = names(row) if row is not None else {"en": "", "fr": ""}
        gaps.append({"code": code, "severity": severity, "entity_id": row.id if row is not None else universe.id,
                     "entity_type": row.type if row is not None else "universe",
                     "message": {"en": en.format(name=label["en"]), "fr": fr.format(name=label["fr"])}})

    def map_gap(code, map_id, name, count=1):
        severity, en, fr = GAP_RULES[code]
        more = f" (×{count})" if count > 1 else ""
        gaps.append({"code": code, "severity": severity, "entity_id": map_id, "entity_type": "map",
                     "message": {"en": en.format(name=name.get("en") or name.get("fr") or map_id) + more,
                                 "fr": fr.format(name=name.get("fr") or name.get("en") or map_id) + more}})

    links = {}
    for relation in relations:
        links.setdefault((relation.kind, "source", relation.source_id), []).append(relation.target_id)
        links.setdefault((relation.kind, "target", relation.target_id), []).append(relation.source_id)
    contained = lambda location_id: links.get(("contains", "source", location_id), [])

    def area(location_id):
        """Le lieu et tout ce qu'il contient (une guilde d'un quartier compte pour la ville)."""
        seen, pending = {location_id}, [location_id]
        while pending:
            for child in contained(pending.pop()):
                if child not in seen:
                    seen.add(child)
                    pending.append(child)
        return seen

    in_scene = {npc_id for scene in rows("scene") for npc_id in scene.data.get("npc_ids", [])}
    scene_places = {}
    for scene in rows("scene"):
        if scene.data.get("location_id"):
            scene_places.setdefault(scene.data["location_id"], set()).update(scene.data.get("npc_ids", []))
    homelands = {race.data.get("homeland_id") for race in rows("race") if race.data.get("homeland_id")}

    if not has_text(universe.description):
        gap("universe.no_description")
    for kind, code in (("location", "universe.no_location"), ("npc", "universe.no_npc"), ("scenario", "universe.no_scenario"),
                       ("faction", "universe.no_faction"), ("lore", "universe.no_lore")):
        if not rows(kind):
            gap(code)
    if not maps:  # sans carte, un seul manque pour l'univers plutôt qu'un par lieu
        gap("universe.no_map")
    for location in rows("location"):
        if not has_text(location.body):
            gap("location.no_description", location)
        if maps and location.id not in placed:
            gap("location.no_map", location)
        inhabited = (location.data.get("population") or 0) > 0 or contained(location.id) or location.id in homelands
        if inhabited:
            places = area(location.id)
            located = lambda kind: any(get.get(source) is not None and get[source].type == kind
                                       for place in places for source in links.get(("located_in", "target", place), []))
            if not located("npc") and not any(scene_places.get(place) for place in places):
                gap("location.no_npc", location)
            if not located("faction"):
                gap("location.no_faction", location)
    for npc in rows("npc"):
        if not has_text(npc.body) and not has_text(npc.data.get("role")):
            gap("npc.no_description", npc)
        if not links.get(("located_in", "source", npc.id)) and npc.id not in in_scene:
            gap("npc.unplaced", npc)
    for faction in rows("faction"):
        if not links.get(("member_of", "target", faction.id)):
            gap("faction.no_member", faction)
        if not has_text(faction.data.get("purpose")) and not has_text(faction.body):
            gap("faction.no_purpose", faction)
    for race in rows("race"):
        if not has_text(race.body) and not has_text(race.data.get("appearance")):
            gap("race.no_description", race)
    for scenario in rows("scenario"):
        if not acts_of.get(scenario.id):
            gap("scenario.no_act", scenario)
        if not has_text(scenario.data.get("summary")) and not has_text(scenario.body):
            gap("scenario.no_summary", scenario)
        if not scenario.data.get("conclusions"):
            gap("scenario.no_conclusion", scenario)
    for act in rows("act"):
        if not scenes_of.get(act.id):
            gap("act.no_scene", act)
    for scene in rows("scene"):
        if not has_text(scene.data.get("objective")):
            gap("scene.no_objective", scene)
        if not scene.data.get("location_id"):
            gap("scene.no_location", scene)
        if not scene.data.get("npc_ids"):
            gap("scene.no_npc", scene)
        if not scene.data.get("issues"):
            gap("scene.no_outcome", scene)
    for map_id, name, controls, rejected in map_reports:
        if rejected:
            map_gap("map.package_rejected", map_id, name)
        counts = {}
        for control in controls:
            counts[control["code"]] = counts.get(control["code"], 0) + 1
        for code, count in sorted(counts.items()):
            if "map." + code in GAP_RULES:
                map_gap("map." + code, map_id, name, count)
    order = {code: index for index, code in enumerate(GAP_RULES)}
    gaps.sort(key=lambda value: (value["severity"] != IMPORTANT, value["entity_id"] != universe.id, value["entity_id"],
                                 order[value["code"]]))

    counts = {kind: len(values) for kind, values in sorted(by_type.items())}
    counts["relations"] = len(relations)
    result = {"universe_id": universe.id, "name": names(universe), "counts": counts, "duration": duration,
              "complexity": complexity, "level": level, "gaps": gaps,
              "gap_counts": {IMPORTANT: sum(value["severity"] == IMPORTANT for value in gaps),
                             SUGGESTION: sum(value["severity"] == SUGGESTION for value in gaps)},
              "summary": summary(duration, complexity, level, gaps), "rules": RULES}
    result["fingerprint"] = hashlib.sha256(json.dumps({key: value for key, value in result.items() if key != "rules"},
                                                      sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return result


def summary(duration, complexity, level, gaps):
    """La phrase du bilan, la même dans le chat et dans le Studio (« ~3 h de partie, complexité moyenne… »)."""
    important = sum(value["severity"] == IMPORTANT for value in gaps)
    en = f"{duration['label']['en']}, {complexity['label']['en']} complexity, {level['label']['en']}"
    fr = f"{duration['label']['fr']}, complexité {complexity['label']['fr']}, {level['label']['fr']}"
    en += f"; {len(gaps)} gap(s), {important} important." if gaps else "; nothing missing."
    fr += f" ; {len(gaps)} manque(s), dont {important} important(s)." if gaps else " ; rien ne manque."
    return {"en": en[0].upper() + en[1:], "fr": fr[0].upper() + fr[1:]}


class DashboardMixin:
    """Méthode de l'AccessService : vue MJ complète (créateur, co-créateur, MJ autorisé, service délégué)."""

    def universe_dashboard(self, actor, universe_id, *, campaign_ref=None):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            universe = self._full(session, actor, universe_id, campaign_ref, "read")
            entities = list(session.exec(select(Entity).where(Entity.universe_id == universe_id)))
            relations = list(session.exec(select(Relation).where(Relation.universe_id == universe_id)))
            maps, placed, reports = 0, frozenset(), []
            if current_version_in_session(session) >= 13:  # cartes (migration 13)
                cards = session.exec(select(UniverseMap.id, UniverseMap.name, UniverseMap.origin, UniverseMap.scene3d)
                                     .where(UniverseMap.universe_id == universe_id).order_by(UniverseMap.id)).all()
                maps = len(cards)
                placed = frozenset(session.exec(select(MapPlace.location_id).where(MapPlace.universe_id == universe_id)))
                reports = [(map_id, name, ((scene3d or {}).get("report") or {}).get("controls") or [],
                            (origin or {}).get("last_rejected")) for map_id, name, origin, scene3d in cards]
        # rpg-rules (facteurs de puissance) est lu hors de la transaction, qui ne reste pas ouverte pendant ces appels.
        return compute(universe, entities, relations, self.rules, maps, placed, reports)
