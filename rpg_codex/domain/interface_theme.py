"""Interface de l'univers (CDC « Direction artistique par univers », lot 6, DAU-17 à DAU-20).

La partie « interface » de la fiche remplace, dans les parties de l'univers, l'accent (l'or de la charte) et la police des
titres (Cinzel). Le reste de la charte ne change jamais : fond, polices de narration et d'interface, formes, couleurs de
sens, accessibilité (DAU-18).

- Accent (DAU-19) : lisible (4,5:1) sur le fond et sur la surface de la charte, comme ses couleurs de sens, et assez
  loin de chacune d'elles. Sinon, la teinte voisine conforme la plus proche le remplace.
- Police (DAU-20) : seulement celles de `TITLE_FONTS`, dont rpg-table, rpg-characters et rpg-hub servent les fichiers.
- `theme` : ce que les interfaces posent sur leurs variables ; `None` partout garde la charte (fiche absente ou invalide).
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

# Polices libres (SIL OFL 1.1 vérifiée, sans nom de police réservé, comme la charte) dont le sous-ensemble latin couvre
# les lettres accentuées du français, œ et æ compris (Ÿ manque à Cormorant SC, IM Fell English SC et Exo 2, comme à
# Cinzel de la charte). Même liste dans `title-fonts.css` de rpg-table, rpg-characters
# et rpg-hub, qui servent les fichiers : la modifier dans les quatre dépôts.
TITLE_FONTS = ("Cinzel", "Cormorant SC", "IM Fell English SC", "Grenze Gotisch", "Texturina", "Sancreek", "Tektur",
               "Exo 2")

# Charte (DA-1, DA-5) : fond et surface sous un texte (ceux de son test de contraste), texte sombre posé sur l'accent,
# couleurs de sens.
SURFACE = "#1f1f25"
BACKGROUND = "#16161a"
ON_ACCENT = "#16161a"
MEANINGS = {"danger": "#e5675a", "move": "#5fc98a", "bonus": "#4cc9e0", "reaction": "#e070c8", "private": "#b99cff"}
MIN_CONTRAST = 4.5
# Distance OKLab sous laquelle l'accent se confond avec une couleur de sens ; les couleurs de sens sont à 0,12 au moins
# l'une de l'autre, l'or de la charte à 0,14 de la plus proche.
MIN_DISTANCE = 0.10
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _linear(channel):
    channel /= 255
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _rgb(color):
    return [int(color[i:i + 2], 16) for i in (1, 3, 5)]


def _luminance(color):
    r, g, b = map(_linear, _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    """Rapport de contraste WCAG 2."""
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _oklab_of_linear(r, g, b):
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)  # noqa: E741
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def _oklab(color):
    return _oklab_of_linear(*map(_linear, _rgb(color)))


def distance(a, b):
    """Distance OKLab (perceptive) entre deux couleurs."""
    return math.dist(_oklab(a), _oklab(b))


def _linear_of_oklch(lightness, chroma, hue):
    a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
    l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3  # noqa: E741
    m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
            -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
            -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)


def _hex_of_oklch(lightness, chroma, hue):
    """Couleur sRGB de cette luminosité et de cette teinte, la chroma réduite juste assez pour rester affichable."""
    def inside(c):
        return all(-1e-6 <= v <= 1 + 1e-6 for v in _linear_of_oklch(lightness, c, hue))
    low, high = 0.0, chroma
    if not inside(high):
        for _ in range(16):
            middle = (low + high) / 2
            low, high = (middle, high) if inside(middle) else (low, middle)
        chroma = low
    channels = []
    for value in _linear_of_oklch(lightness, chroma, hue):
        value = min(max(value, 0.0), 1.0)
        value = 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
        channels.append(round(value * 255))
    return "#" + "".join(f"{v:02x}" for v in channels)


def _oklch(color):
    lightness, a, b = _oklab(color)
    return lightness, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def check(accent):
    """Raisons de refuser l'accent tel quel : `contrast`, puis `meaning:<sens>` pour chaque couleur de sens trop proche."""
    accent = accent.lower()
    reasons = [] if min(contrast(accent, SURFACE), contrast(accent, BACKGROUND)) >= MIN_CONTRAST else ["contrast"]
    return reasons + [f"meaning:{name}" for name, value in MEANINGS.items() if distance(accent, value) < MIN_DISTANCE]


@lru_cache(maxsize=256)
def conform(accent):
    """(accent appliqué, raisons) : l'accent lui-même s'il est conforme, sinon la teinte voisine conforme la plus proche.

    Recherche sur une grille OKLCH : teinte décalée de 0 à 180° par pas de 5° des deux côtés, luminosité égale ou plus
    claire par pas de 0,01 ; on garde le candidat conforme le plus proche de l'accent demandé."""
    accent = accent.lower()
    reasons = check(accent)
    if not reasons:
        return accent, []
    origin = _oklab(accent)
    lightness, chroma, hue = _oklch(accent)
    best, best_cost = None, math.inf
    for step in range(0, 181, 5):
        for shift in ((0,) if step == 0 else (step, -step)):
            level = lightness
            while level <= 0.99:
                candidate = _hex_of_oklch(level, chroma, hue + shift)
                cost = math.dist(_oklab(candidate), origin)
                if cost >= best_cost:
                    if level > lightness and _oklch(candidate)[0] > lightness:
                        break  # plus clair ne fera que s'éloigner davantage
                elif not check(candidate):
                    best, best_cost = candidate, cost
                    break
                level += 0.01
    return best or "#d4af64", reasons


def _strong(accent):
    """Variante claire de l'accent (survol, contour de focus), comme `--da-gold-strong` pour l'or : la plus claire jusqu'à
    +0,08 de luminosité qui reste conforme, elle aussi ; sinon l'accent lui-même."""
    lightness, chroma, hue = _oklch(accent)
    for step in range(8, 0, -1):
        candidate = _hex_of_oklch(min(lightness + step / 100, max(lightness, 0.97)), chroma, hue)
        if candidate != accent and not check(candidate):
            return candidate
    return accent


def theme(interface):
    """Variables de l'interface d'une partie ; chaque valeur `None` garde celle de la charte."""
    interface = interface if isinstance(interface, dict) else {}
    accent, font = interface.get("accent"), interface.get("title_font")
    applied = conform(accent.lower())[0] if isinstance(accent, str) and HEX.match(accent) else None
    return {"accent": applied, "accent_strong": _strong(applied) if applied else None,
            "accent_soft": applied + "26" if applied else None, "on_accent": ON_ACCENT if applied else None,
            "title_font": font if isinstance(font, str) and font in TITLE_FONTS else None}
