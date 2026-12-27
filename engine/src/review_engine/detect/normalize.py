"""Text normalisation and tokenisation with offsets.

Matching works on folded, stemmed word tokens; every token keeps its character span so matches can
be mapped back to the original text for display and annotation.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import snowballstemmer

WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)

_STEMMER_LANG = {
    "en": "english", "ro": "romanian", "fr": "french", "de": "german", "es": "spanish",
    "it": "italian", "pt": "portuguese", "nl": "dutch", "hu": "hungarian",
}


@dataclass(frozen=True, slots=True)
class Token:
    norm: str
    start: int
    end: int


def fold(text: str) -> str:
    """Lowercase and strip diacritics (ș -> s, é -> e)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


@lru_cache(maxsize=16)
def _stemmer(lang: str):
    name = _STEMMER_LANG.get(lang)
    return snowballstemmer.stemmer(name) if name else None


@lru_cache(maxsize=200_000)
def _stem_word(word: str, lang: str) -> str:
    stemmer = _stemmer(lang)
    return stemmer.stemWord(word) if stemmer else word


def tokenize(text: str, lang: str = "en") -> list[Token]:
    out = []
    for m in WORD_RE.finditer(text):
        word = fold(m.group()).replace("’", "'")
        out.append(Token(_stem_word(word, lang), m.start(), m.end()))
    return out


def loose(text: str) -> str:
    """Folded text with punctuation removed and whitespace collapsed (for fuzzy string comparison)."""
    return " ".join(fold(m.group()) for m in WORD_RE.finditer(text))
