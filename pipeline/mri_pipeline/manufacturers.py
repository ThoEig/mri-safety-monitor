"""Manufacturer normalisation for the involved_manufacturer field.

Thomas (2026-12-10): St. Jude Medical (acquired by Abbott in 2017) and every Abbott
division are ONE company datapoint, "Abbott". The raw name as the source gives it stays
in reported_manufacturer and original_text; only involved_manufacturer is normalised.
Applied on extraction (rules.py) and to every LLM result (classify.build_update), so
the Claude and Gemini runs both always store "Abbott"."""
from __future__ import annotations

import re

_RULES = [
    (re.compile(r"\b(st\.?|saint)\s*jude'?s?\b|\babbott\b", re.I), "Abbott"),
]


def normalize(name):
    if not isinstance(name, str):
        return name
    for rx, canon in _RULES:
        if rx.search(name):
            return canon
    return name
