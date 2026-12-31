"""The same words once more. Programmes repeat themselves: the question on a card, a greeting, a slogan, a chorus.
What was heard well in one place tells what was said in the other, and how it was translated there."""
from __future__ import annotations

from difflib import SequenceMatcher
from functools import lru_cache

from . import kana
from .sound import beats, compounds, plain

SHORT = 12  # letters in kana. Below that two lines resemble each other by chance, or are mere courtesies
ALIKE = 0.75  # how much of the shorter line the other one must have
BEATS = 5  # of a word that is written in two ways
MOST = 3000  # lines to look through, the last three hours or so


@lru_cache(MOST + 500)  # looking up how a line is read takes some milliseconds
def _sound(text: str) -> tuple[str, frozenset[str], dict[str, str]]:
    """How a line sounds, the same in pairs of letters, and its longer words by their sound."""
    sound = plain("".join(r for _, r in kana.words(text)) or text)
    return sound, frozenset(sound[i:i + 2] for i in range(len(sound) - 1)), {r: plain(w) for w, r in compounds(text) if beats(r) >= BEATS}


def _likeness(a: str, b: str) -> float:
    same = sum(m.size for m in SequenceMatcher(None, a, b, False).get_matching_blocks() if m.size > 1)
    return same / min(len(a), len(b))


def recall(texts: list[str], said: list[tuple[str, str]]) -> list[tuple[str, str] | None]:
    """For each of `texts` a line that was `said` elsewhere, with its translation, if it sounds much the same or has a
    word that sounds the same, but is written otherwise."""
    out: list[tuple[str, str] | None] = []
    for text in texts:
        own, pairs, words = _sound(text)
        best, found = ALIKE, None
        for line in said[-MOST:]:
            other, theirs, others = _sound(line[0])
            if any(others.get(r, w) != w for r, w in words.items()):
                like = 1.0
            elif min(len(own), len(other)) < SHORT or len(pairs & theirs) < 0.6 * min(len(pairs), len(theirs)) or plain(line[0]) == plain(text):
                continue
            else:
                like = _likeness(own, other)
            if like >= best:  # of several the latest
                best, found = like, line
        out.append(found)
    return out
