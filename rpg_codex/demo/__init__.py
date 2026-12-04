"""Paquet de la démo de recette (CDC « Parcours jusqu'à la première séance et démo de recette », lot 0).

Univers et scénario « Le Phare des Brumes » (~30 min), passages par fonctionnalité avec leur CDC d'origine et leur
activation, profils des personnages prêts. Contenu synthétique, livré avec le service ; voir docs/demo.md.
"""
from copy import deepcopy
from functools import cache
import json
from pathlib import Path


@cache
def _load():
    return json.loads((Path(__file__).parent / 'phare-des-brumes.json').read_text(encoding='utf-8'))


def package():
    return deepcopy(_load())
