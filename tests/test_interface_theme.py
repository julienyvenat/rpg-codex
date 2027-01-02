"""Interface de l'univers (CDC « Direction artistique par univers », lot 6, DAU-17 à DAU-20) : accent vérifié, teinte
voisine, liste des polices de titres, thème rendu aux interfaces."""
import pytest

from rpg_codex.domain.interface_theme import (MEANINGS, MIN_CONTRAST, MIN_DISTANCE, ON_ACCENT, SURFACE, TITLE_FONTS, check,
                                              conform, contrast, distance, theme)

GOLD = "#d4af64"
BACKGROUND = "#16161a"


def compliant(color):
    return (contrast(color, SURFACE) >= MIN_CONTRAST and contrast(color, BACKGROUND) >= MIN_CONTRAST
            and all(distance(color, meaning) >= MIN_DISTANCE for meaning in MEANINGS.values()))


@pytest.mark.parametrize("accent", [GOLD, "#00ffff", "#e9c983", "#ff9f1c"])
def test_a_readable_accent_distinct_from_the_meaning_colours_is_kept(accent):
    assert check(accent) == [] and conform(accent) == (accent, [])


def test_the_charter_gold_and_the_meaning_colours_are_far_apart():
    """Repère du seuil : l'or de la charte passe, les couleurs de sens sont plus loin l'une de l'autre que le seuil."""
    assert compliant(GOLD)
    values = list(MEANINGS.values())
    assert min(distance(a, b) for i, a in enumerate(values) for b in values[i + 1:]) > MIN_DISTANCE


@pytest.mark.parametrize("accent, reasons", [
    ("#22d3ee", ["meaning:bonus"]),          # cyan de l'architecte factice, presque le cyan « bonus »
    ("#5fc98a", ["meaning:move"]),           # le vert du déplacement lui-même
    ("#e5675a", ["meaning:danger"]),
    ("#1e3a8a", ["contrast"]),               # bleu nuit illisible sur le fond sombre
    ("#3b0a0a", ["contrast"]),
    ("#8a2f9a", ["contrast"]),
    ("#000000", ["contrast"]),
])
def test_an_unreadable_or_confusing_accent_is_replaced_by_a_compliant_neighbour(accent, reasons):
    """DAU-19 : contraste 4,5:1 sur le fond et sur les surfaces, et pas de confusion avec une couleur de sens."""
    assert check(accent) == reasons
    applied, why = conform(accent)
    assert why == reasons and applied != accent and compliant(applied)
    assert check(applied) == [] and conform(applied) == (applied, [])  # stable : une valeur conforme reste telle quelle
    # Voisine : la teinte conforme la plus proche, jamais un repli sur l’or de la charte.
    assert applied != GOLD


def test_the_neighbour_keeps_the_hue_of_a_dark_accent():
    """Un bleu trop sombre devient un bleu plus clair, pas une autre couleur."""
    import colorsys
    applied, _ = conform("#1e3a8a")
    hue = colorsys.rgb_to_hsv(*(int(applied[i:i + 2], 16) / 255 for i in (1, 3, 5)))[0] * 360
    assert 200 <= hue <= 250


def test_the_accent_is_normalised_to_lower_case():
    assert conform("#D4AF64") == (GOLD, [])


def test_the_title_font_list_is_the_checked_ofl_list():
    """DAU-20 : Cinzel (charte) en tête, polices libres dont les fichiers sont servis par les interfaces."""
    assert TITLE_FONTS[0] == "Cinzel"
    assert TITLE_FONTS == ("Cinzel", "Cormorant SC", "IM Fell English SC", "Grenze Gotisch", "Texturina", "Sancreek",
                           "Tektur", "Exo 2")


def test_an_empty_interface_gives_the_charter():
    empty = {"accent": None, "title_font": None, "accent_strong": None, "accent_soft": None, "on_accent": None}
    assert theme(None) == theme({}) == theme({"accent": None, "title_font": None}) == empty


def test_the_theme_gives_the_variables_of_the_interfaces():
    seen = theme({"accent": "#22D3EE", "title_font": "Tektur"})
    applied, _ = conform("#22d3ee")
    assert seen["accent"] == applied and seen["title_font"] == "Tektur" and seen["on_accent"] == ON_ACCENT
    assert seen["accent_soft"] == applied + "26"
    # Variante claire (survol, focus) : plus claire, même famille, toujours lisible.
    assert seen["accent_strong"] != applied and contrast(seen["accent_strong"], BACKGROUND) > contrast(applied, BACKGROUND)
    # Texte sombre de la charte sur l'accent : 4,5:1 au moins (boutons pleins).
    assert contrast(ON_ACCENT, applied) >= MIN_CONTRAST


@pytest.mark.parametrize("interface", [
    {"accent": "gold", "title_font": "Comic Sans MS"}, {"accent": "#12345", "title_font": "x; } body { color: red"},
    {"accent": 12, "title_font": ["Tektur"]}, "interface"])
def test_an_invalid_interface_gives_the_charter(interface):
    """Fiche invalide (ancienne valeur, police hors liste) : la charte commune."""
    assert theme(interface)["accent"] is None and theme(interface)["title_font"] is None


@pytest.mark.parametrize("accent", [GOLD, "#ff0000", "#3c5fd7", "#829868", "#22d3ee", "#000000", "#210657", "#ffffff"])
def test_the_light_variant_is_compliant_too(accent):
    """Survol et focus : la variante claire ne se confond pas non plus avec une couleur de sens (DAU-19)."""
    seen = theme({"accent": accent})
    assert check(seen["accent"]) == [] and check(seen["accent_strong"]) == []
    assert contrast(seen["accent_strong"], BACKGROUND) >= contrast(seen["accent"], BACKGROUND)
