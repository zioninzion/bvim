"""Fold Greek diacritics for verse search and map hits to the source text."""

import re
import unicodedata


_LETTERS = "".join(
    c
    for start, end in ((0x0370, 0x0400), (0x1F00, 0x2000))
    for c in map(chr, range(start, end))
    if c.isalpha() and unicodedata.name(c, "").startswith("GREEK ")
)
_GREEK = re.compile(f"[{_LETTERS}]")
_BASES = {c: unicodedata.normalize("NFD", c)[0] for c in _LETTERS}


def _changes(text):
    for match in _GREEK.finditer(text):
        start, end = match.span()
        letter = match[0]
        base = _BASES[letter]
        while end < len(text) and unicodedata.category(text[end]).startswith("M"):
            end += 1
        if base != letter or end > start + 1:
            yield start, end, base


def fold(text):
    pieces = []
    previous = 0
    for start, end, base in _changes(text):
        pieces.extend((text[previous:start], base))
        previous = end
    if not pieces:
        return text
    pieces.append(text[previous:])
    return "".join(pieces)


def source_spans(text, folded, spans):
    if len(text) == len(folded):
        return spans
    # Each folded letter maps to the entire source cluster, including its marks.
    boundaries = []
    previous = 0
    for start, end, _ in _changes(text):
        boundaries.extend(range(previous, start + 1))
        previous = end
    boundaries.extend(range(previous, len(text) + 1))
    return [(boundaries[start], boundaries[end]) for start, end in spans]
