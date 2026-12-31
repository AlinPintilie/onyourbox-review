"""Tiny stop-word based language identification (enough to pick stemmer, patterns and prompts)."""

from __future__ import annotations

import re

_STOP = {
    "en": "the of and to in is that for with as are on by this was be from or which an were have has their",
    "ro": "și în de la că cu pe din este care pentru sau mai prin fost sunt acest această unui unei ale",
    "fr": "le la les des et en du une est que dans pour par sur au avec qui sont ce",
    "de": "der die und das den von zu ist mit sich des auf für nicht im dem eine als auch",
    "es": "el la de que y los en del las por un una para con se es al como más",
    "it": "il di che la e per un una del della non sono con nel gli le dei",
}
_SETS = {k: set(v.split()) for k, v in _STOP.items()}


def detect_language(text: str, default: str = "en") -> str:
    words = re.findall(r"[^\W\d_]+", text.lower())[:5000]
    if len(words) < 20:
        return default
    scores = {lang: sum(1 for w in words if w in s) for lang, s in _SETS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 0.05 * len(words) else default


def passage_language(text: str, fallback: str) -> str:
    """Short excerpts can switch languages inside a document. Leave index stemming unchanged."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    if re.search("[ășțşţ]", text.lower()) and len(set(words) & _SETS["ro"]) >= 2:
        return "ro"
    votes = sorted(((len(set(words) & stops), lang) for lang, stops in _SETS.items()), reverse=True)
    (score, lang), (second, _) = votes[:2]
    if score >= 3 and score >= second + 2:
        return lang
    return fallback
