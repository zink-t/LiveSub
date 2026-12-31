"""Hearing a live stream that is watched only a few seconds late.

Cut into short pieces, speech is understood badly: a piece begins and ends in the middle of a sentence, and nothing before it helps. So
the newest seconds are heard again and again instead, each time together with what was said just before them. Of what comes out, only the
part up to the end of a phrase is settled. The rest is heard once more, when there is more of it.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass

import numpy as np

from .segmenter import FRAME_S, Segment, Segmenter
from .text import SENTENCE_END, SOFT_BREAK, phrase_ends, rests, script_changes

Word = tuple[float, float, str]  # start, end, text
WEAK, TORN = -1.0, -2.5  # how bad it is to stop inside a phrase, and inside a word
LATE = 2.0  # and to leave out what is due


@dataclass
class Piece:
    seg: Segment
    ended: bool  # nobody goes on talking
    edge: float  # up to where there is sound
    alone: bool = False  # without what was said before


def bare(text: str) -> str:
    return re.sub(r"\W", "", text)


def follows(words: list[Word], done: float, said: str) -> bool:
    """Whether what was heard goes on from what is settled: some of the last words are there again."""
    before = bare("".join(w[2] for w in words if w[0] < done + 1))
    said = said[-8:]
    return len(said) < 4 or any(said[i : i + 3] in before for i in range(len(said) - 2))


def apart(a: str, b: str) -> int:
    """How many letters differ between `a` and the end of `b`."""
    row = [0] * (len(b) + 1)  # wherever it begins in there
    for i, x in enumerate(a, 1):
        old, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            old, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, old + (x != y))
    return row[-1]


def fresh(words: list[Word], done: float, said: str, last: float | None = None, alone: bool = False) -> list[Word]:
    """The words after what is settled. They can be timed a little differently each time, so the words that were `said` last decide,
    if they are found there, and otherwise the time. `last`: when the last of them ended, which may be long before `done`.
    `alone`: heard without what was said before."""
    at = next((i for i, w in enumerate(words) if (w[0] + w[1]) / 2 >= done), len(words))
    near = [i for i in range(max(0, at - 4), min(len(words), at + 5) + 1) if i in (at, len(words)) or words[i][0] <= done + 1.2]
    best, most = at, 1
    for i in near:
        before, same = bare("".join(w[2] for w in words[max(0, i - 6) : i])), 0
        while same < min(len(before), len(said), 6) and before[-1 - same] == said[-1 - same]:
            same += 1
        if same > most or same == most > 1 and abs(i - at) < abs(best - at):
            best, most = i, same
    if most > 1:
        return words[best:]
    # Now and then the last words are written differently as well. The place where they are most alike is right even so.
    if len(said) >= 6:
        like = {i: apart(said[-6:], before) - (before[-1] == said[-1]) / 2 for i in near if len(before := bare("".join(w[2] for w in words[:i]))[-9:]) >= 4}
        if like and min(like.values()) <= 2:
            return words[min(like, key=lambda i: (like[i], i)) :]
    if alone:  # nothing but the very end of what was said can be there
        return words[max((i for i in range(min(4, len(words) + 1)) if said.endswith(bare("".join(w[2] for w in words[:i])))), default=0) :]
    # After a pause the first sound is often timed too early, and was not said before either.
    while last is not None and at and at < len(words) and (words[at - 1][0] + words[at - 1][1]) / 2 > max(last + 0.3, done - 1) and words[at][0] - words[at - 1][1] < 0.3:
        at -= 1
    return words[at:]


def upto(words: list[Word], edge: float, until: float) -> int:
    """How many words to settle while somebody goes on talking. What begins before `until` cannot wait for the next time."""
    text = "".join(w[2] for w in words)
    ends, weak = phrase_ends(text), script_changes(text)
    best, best_score, pos = 0, -99.0, 0
    for i, (w, following) in enumerate(zip(words, words[1:]), 1):
        pos += len(w[2])
        if edge - w[1] < 0.35:  # its end may be missing
            break
        last = w[2].rstrip()[-1:]
        score = 3.0 if last in SENTENCE_END else 1.6 if last in SOFT_BREAK else 0.8 + 0.5 * rests(text[:pos], text[pos:]) if pos in ends else WEAK if pos in weak else TORN
        score += 2 * min(1.0, max(0.0, following[0] - w[1])) + 1.2 * i / len(words)
        score -= LATE * min(1.0, max(0.0, until + 1 - following[0]))  # what follows would be due at once
        if score > best_score:
            best, best_score = i, score
    return best


def torn(words: list[Word], count: int) -> bool:
    """Whether the end of the first `count` words lies inside another one: がんば|ります."""
    text, at = "".join(w[2] for w in words), len("".join(w[2] for w in words[:count]))
    return 0 < count < len(words) and text[at - 1] not in SENTENCE_END + SOFT_BREAK + " " and words[count][0] - words[count - 1][1] < 0.3 and at not in phrase_ends(text)


class Rolling(Segmenter):
    """Works like any other segmenter until `roll` is called. Then it hands nothing out by itself, but is asked what is `due`.
    `min_silence` is then how long a pause has to be to make everything before it due."""

    LEAD = 4.0  # seconds before the new part that are heard along with it
    MOST = 28.0  # seconds heard at once
    PAUSE = 0.5  # without a voice, after which a sentence counts as finished
    MORE = 0.4  # seconds of new sound without which another look is of no use
    MUCH = 1.2  # the same after a look at which nothing could be made out
    DARK = 6.0  # seconds of such sound that are kept for the next look
    BLIP = 4  # frames; less than this is no word
    MISSED = 2.0  # seconds with a voice of which nothing was made

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.lock = threading.Lock()  # sound arrives on another thread than the one that asks
        self.rolling = False
        self.done = 0  # the frames before this one are settled
        self.said = ""  # the last words that are
        self.last = 0.0  # and when they ended
        self.looked = 0  # how much there was at the last look
        self.more = self.MORE
        self.waited = -1  # what began here has been given a little longer already
        self.alone = False  # something was missed, so the rest is heard once more at once, by itself

    def roll(self, on: bool) -> None:
        with self.lock:
            if on == self.rolling:
                return
            self.rolling = on
            if on:
                self.done = self.pos if self.open_at is None else self.open_at
                self.open_at, self.said, self.last = None, "", self.time(self.done)
            else:
                self._trim(self.done - round(self.PRE_PAD / FRAME_S))
                self._resume(self.done)

    def feed(self, pcm: np.ndarray) -> list[Segment]:
        with self.lock:
            return super().feed(pcm)

    def flush(self) -> list[Segment]:
        with self.lock:
            return [] if self.rolling else super().flush()

    @property
    def settled(self) -> float:
        return self.time(self.done) if self.rolling else super().settled

    def _step(self, frame: np.ndarray, prob: float) -> Segment | None:
        if not self.rolling:
            return super()._step(frame, prob)
        self.pos += 1
        self.audio.append(frame.copy())
        self.probs.append(prob)
        self._measure(frame, prob)
        self._trim(max(self.done - round(self.LEAD / FRAME_S), self.pos - round((self.MOST + self.LEAD) / FRAME_S)))
        return None

    def due(self, until: float) -> Piece | None:
        """What has to be heard now: everything new, after a long pause, or as soon as its beginning lies before `until`."""
        with self.lock:
            a = max(self.done, self.first)
            voice = np.array(self.probs[a - self.first :], np.float32) >= self.off
            if self.deaf:
                voice |= np.array(self.loud[a - self.first :], bool)
            spoken = a + np.flatnonzero(voice)
            if not len(spoken):
                self.done = max(self.done, self.pos - round(self.PRE_PAD / FRAME_S))  # a voice may have begun softly
                return None
            start, last = int(spoken[0]), int(spoken[-1])
            quiet = self.pos - last - 1
            ended, over = quiet * FRAME_S >= self.PAUSE, quiet >= self.min_silence
            if len(spoken) < self.BLIP:
                if ended:
                    self.done = last + 1
                return None
            alone, self.alone = self.alone, False
            if not alone and not over and (self.time(start) > until or not ended and self.pos - self.looked < round(self.more / FRAME_S)):
                return None
            self.looked = self.pos
            b = min(self.pos, last + 1 + round(self.POST_PAD / FRAME_S)) if ended else self.pos
            lead = self.PRE_PAD if alone else self.LEAD
            a = max(self.first, (start if alone else min(self.done, start)) - round(lead / FRAME_S), b - round(self.MOST / FRAME_S))
            x, y = a - self.first, b - self.first
            seg = Segment(start=self.time(start), end=self.time(last + 1), audio=np.concatenate(self.audio[x:y]), audio_start=self.time(a),
                          probs=np.array(self.probs[x:y], np.float32), loud=np.array(self.loud[x:y], bool) if self.deaf else None)
            return Piece(seg, ended, self.time(b), alone)

    def _voiced(self, start: float, end: float) -> float:
        """Seconds with a voice between two moments."""
        a, b = (min(len(self.probs), max(0, round((t - self.offset) / FRAME_S) - self.first)) for t in (start, end))
        return sum(p >= self.off for p in list(self.probs)[a:b]) * FRAME_S

    def settle(self, piece: Piece, words: list[Word], until: float) -> list[Word]:
        """The new words that are certain by now."""
        with self.lock:
            if not self.rolling:
                return []
            done = self.time(self.done)
            if not piece.alone and self._voiced(done - 2, done) > 1 and not follows(words, done, self.said):
                words = []  # it has lost its way, and invents something
            new = fresh(words, done, self.said, self.last, piece.alone)
            # Now and then the model stops in the middle, or hears nothing at all, but does well with the rest by itself.
            another = bool(new) or piece.seg.audio_start < done - 1  # than what was heard just now
            self.alone = not piece.alone and another and self._voiced(new[-1][1] if new else done, piece.edge) > self.MISSED
            count = len(new) if piece.ended or self.alone else upto(new, piece.edge, until)
            if torn(new, count) and self.waited != self.done:
                self.waited, self.more = self.done, self.MORE
                return []  # coming half a second late is better than half a word, which would be translated by itself
            got = new[:count]
            if self.alone:
                to = new[-1][1] + 0.05 if new else done
            elif piece.ended:
                to = piece.edge
            elif got:
                to = got[-1][1] + 0.05
            else:  # with more of it, it may still be understood
                to = piece.edge - self.DARK
            self.more = self.MORE if got or piece.ended else self.MUCH
            self.done = max(self.done, min(self.pos, round((to - self.offset) / FRAME_S)))
            if got:
                self.said, self.last = (self.said + bare("".join(w[2] for w in got)))[-16:], got[-1][1]
            return got

    def forget(self, before: float) -> None:
        """Gives up what was said before this moment, if it has not been settled yet."""
        with self.lock:
            at = min(self.pos, round((before - self.offset) / FRAME_S))
            if self.rolling and at > self.done:
                self.done, self.said, self.last = at, "", before

    def skip(self) -> None:
        """Gives up what is new."""
        with self.lock:
            self.done, self.said, self.last = self.pos, "", self.time(self.pos)
