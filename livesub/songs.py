"""When somebody sings, and where in which song it is.

A concert is sung to the recording that was sold, so a line of the lyrics comes the same number of seconds after the first one as on the
disc. One number per performance, the moment at which the song would have begun, puts all of its lines in their places. The recogniser
understands only parts of what is sung, and writes many words differently. Therefore everything is spelt in plain letters by its sound.
Every five letters that stand in a song as well are a vote for that song beginning at a certain moment. Wrong votes scatter, and right
ones agree.

On stage there may be some seconds more between two parts of a song than on the disc, or less. So it is asked of every line when the song
would have begun, going by that line, and where several lines in a row agree on another moment, everything from there on is moved.

What was going on is then decided for whole minutes at once: talk, a song that is not known, or a song of the library that began at a
certain moment. Every second speaks for or against each of these, and every change has its price, so single errors do not matter.
Songs that are not known are told from talk by the sound, and by how fast the words come: about 7 letters a second when sung, 12 when
spoken, also with music behind the talk.
"""
from __future__ import annotations

import json
import math
import re
import threading
import unicodedata
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import kana
from .segmenter import FRAME, FRAME_S, RATE, Segment
from .sound import hiragana

# ------------------------------------------------------------------ the sound of words

LETTERS: dict[str, str] = {"や": "ya", "ゆ": "yu", "よ": "yo", "わ": "wa", "を": "o", "ゔ": "bu", "ん": "n", "っ": "", "ー": "", "ぢ": "zi", "づ": "zu"}
for _row, _c in (("あいうえお", ""), ("かきくけこ", "k"), ("がぎぐげご", "g"), ("さしすせそ", "s"), ("ざじずぜぞ", "z"), ("たちつてと", "t"), ("なにぬねの", "n"),
                 ("はひふへほ", "h"), ("ばびぶべぼ", "b"), ("ぱぴぷぺぽ", "p"), ("まみむめも", "m"), ("らりるれろ", "r"), ("だ  でど", "d")):
    LETTERS |= {k: _c + v for k, v in zip(_row, "aiueo") if k != " "}
SMALL = dict(zip("ゃゅょぁぃぅぇぉゎ", "auoaiueoa"))
AS_HEARD = str.maketrans("lvcqxjf", "rbkkksh")  # letters of English words that Japanese ears and recognisers take for each other


@lru_cache(20000)
def letters(text: str) -> str:
    """One plain spelling for whatever sounds alike: kanji by their reading, long vowels and double letters short."""
    out = ""
    text = unicodedata.normalize("NFKC", text)
    for at in range(0, len(text), 90):
        part = text[at:at + 90]
        for shown, sound in kana.words(part) or [(part, part)]:
            read = {"は": "わ", "へ": "え"}.get(shown) or hiragana(unicodedata.normalize("NFKC", sound)).lower()
            word = ""
            for ch in read:
                if ch in SMALL:
                    word = word[:-1] + SMALL[ch] if word[-1:] and word[-1] in "aiueo" else word + SMALL[ch]
                elif ch in LETTERS:
                    word += LETTERS[ch]
                elif ch.isalnum():
                    word += ch
            if re.search("[a-z]", shown.lower()):
                word = word.replace("ck", "k").replace("ph", "f").replace("th", "s").translate(AS_HEARD)
            for ch in word.replace("ou", "o").replace("uu", "u").replace("ei", "e").replace("f", "h"):
                if out[-1:] != ch:
                    out += ch
    return out


# ------------------------------------------------------------------ the sound of singing

HOP = RATE // 2  # a look every half second, each at the last two seconds
KEPT = 30.0  # seconds of sound that are kept to be heard again
WINDOW, STEP, LOOK = 512, 256, 124  # samples per spectrum, samples between two, spectra per look
_HZ = np.fft.rfftfreq(WINDOW, 1 / RATE)


def _bands(n: int = 40, low: float = 60, high: float = 7600) -> np.ndarray:
    """Filters that divide the spectrum the way the ear does."""
    edges = 700 * (10 ** (np.linspace(*(2595 * np.log10(1 + x / 700) for x in (low, high)), n + 2) / 2595) - 1)
    a, b, c = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    return np.clip(np.minimum((_HZ - a) / (b - a), (c - _HZ) / (c - b)), 0, None)


_BANDS, _SHAPE, _LOW = _bands(), np.hanning(WINDOW), (_HZ >= 40) & (_HZ < 160)
_BEAT, _BEAT_HZ = np.hanning(LOOK), np.fft.rfftfreq(256, STEP / RATE)
_TEMPI = [(_BEAT_HZ >= a) & (_BEAT_HZ < b) for a, b in ((0.4, 1.5), (1.5, 3), (3, 7), (7, 12), (12, 20))]


def _features(power: np.ndarray, voice: np.ndarray, before: np.ndarray) -> np.ndarray:
    """What tells singing from talk in two seconds of sound: its colour, how the loudness moves, how long single tones stay, and what the
    detector of voices makes of it, also in the eight seconds before."""
    bands, total = np.log(power @ _BANDS.T + 1e-3), power.sum(1)
    loud, mean = np.log(total + 1e-3), bands.mean(0)
    low, mid = power[:, _LOW].sum(1) / (total + 1e-9), power[:, 3:200]
    flat = np.exp(np.log(mid + 1e-6).mean(1)) / (mid.mean(1) + 1e-6)
    change = np.abs(np.diff(bands, axis=0)).mean(1)
    beat = np.abs(np.fft.rfft((loud - loud.mean()) * _BEAT, 256)) ** 2
    all_beats = beat[(_BEAT_HZ > 0.4) & (_BEAT_HZ < 20)].sum() + 1e-6
    tones = np.log(power[:, 6:130] + 1e-3)
    tones = tones - tones.mean(1, keepdims=True)
    tones /= np.linalg.norm(tones, axis=1, keepdims=True) + 1e-6
    return np.r_[mean - mean.mean(), bands.std(0), mean.mean(), loud.std(), np.quantile(loud, 0.1) - loud.max(), np.log(low.mean() + 1e-4), low.std(),
                 np.log(flat.mean() + 1e-6), flat.std(), change.mean(), change.std(), [beat[m].sum() / all_beats for m in _TEMPI],
                 [(tones[k:] * tones[:-k]).sum(1).mean() for k in (4, 10, 25)], voice.mean(), (voice > 0.5).mean(), (before > 0.5).mean(), voice.max()]


@lru_cache(1)
def _weights() -> tuple[np.ndarray, float]:
    data = json.loads(Path(__file__).with_name("singing.json").read_text("utf-8"))
    return np.array(data["weights"]), data["bias"]


class Ear:
    """Goes between the sound and the detector of voices, and tells for every half second how much it sounds like singing."""

    def __init__(self, vad, offset: float, tell):
        self.vad, self.offset, self.tell = vad, offset, tell  # tell(moment, evidence): above 0 for singing, below for anything else
        self.sound = np.zeros(0, np.float32)
        self.spectra = np.zeros((0, WINDOW // 2 + 1))
        self.first = 0  # which spectrum the first one kept is
        self.voice = np.zeros(0, np.float32)
        self.voice_first = 0
        self.looks = 0
        self.kept: deque[tuple[np.ndarray, np.ndarray]] = deque()  # the newest sound, with what the detector says of it
        self.frames = 0

    def last(self, seconds: float) -> Segment | None:
        """The newest sound as one piece."""
        kept = list(self.kept)
        if not kept:
            return None
        n = round(seconds / FRAME_S)
        sound, probs = (np.concatenate(x)[-n:] for x in zip(*kept))
        end = self.offset + self.frames * FRAME_S
        start = end - len(sound) * FRAME_S
        return Segment(start, end, sound.reshape(-1), start, probs, None, bool((probs >= 0.35).mean() > 0.1))

    def __call__(self, frames: np.ndarray) -> np.ndarray:
        probs = self.vad(frames)
        self.kept.append((frames.copy(), probs))
        self.frames += len(frames)
        while self.kept and sum(len(p) for _, p in self.kept) - len(self.kept[0][1]) > KEPT / FRAME_S:
            self.kept.popleft()
        self.sound = np.concatenate([self.sound, frames.reshape(-1)])
        if (n := (len(self.sound) - WINDOW) // STEP + 1) > 0:
            parts = np.lib.stride_tricks.sliding_window_view(self.sound, WINDOW)[::STEP][:n]
            self.spectra = np.concatenate([self.spectra, np.abs(np.fft.rfft(parts * _SHAPE, axis=1)) ** 2])
            self.sound = self.sound[n * STEP:]
        self.voice = np.concatenate([self.voice, probs])
        while True:
            a, v = round(self.looks * HOP / STEP), int(self.looks * HOP / FRAME)
            if a + LOOK > self.first + len(self.spectra) or v + 62 > self.voice_first + len(self.voice):
                break
            x, y = a - self.first, v - self.voice_first
            weights, bias = _weights()
            voice = self.voice[y:y + 62]
            self.tell(self.offset + self.looks / 2 + 1, float(_features(self.spectra[x:x + LOOK], voice, self.voice[max(0, y - 250):y + 62]) @ weights + bias))
            self.looks += 1
        if (old := round(self.looks * HOP / STEP) - self.first) > 0:
            self.spectra, self.first = self.spectra[old:], self.first + old
        if (old := int(self.looks * HOP / FRAME) - 250 - self.voice_first) > 0:
            self.voice, self.voice_first = self.voice[old:], self.voice_first + old
        return probs


# ------------------------------------------------------------------ songs that are known


@dataclass
class Row:
    start: float  # seconds after the beginning of the song
    end: float
    text: str
    zh: str
    sound: str  # its letters


@dataclass
class Song:
    ja: str
    zh: str = ""
    rows: list[Row] = field(default_factory=list)
    made: dict[str, str] | None = None  # who sings it and who made it, see lyrics.py. None until somebody has looked

    def sung(self, k: int) -> float:
        """Seconds in which a line is sung. Some lyrics only say when the next one begins, so that one before an interlude is far too long
        for its words."""
        r = self.rows[k]
        whole = r.end - r.start
        if k + 1 < len(self.rows) and self.rows[k + 1].start - r.end > 0.3:
            return whole
        return min(whole, max(2.5, SLOWLY * len(r.sound)) + 1)

    def rest(self, k: int) -> float:
        """Seconds between a line and the next one."""
        return self.rows[k + 1].start - self.rows[k].start - self.sung(k) if k + 1 < len(self.rows) else 0.0


GROUP = 5  # letters that are looked up together
SLOWLY = 0.25  # seconds for a letter. Six lines in seven are sung faster
MOST_SONGS = 200  # in a library of this many, five letters that only one song has say as much as they ever do
OF_ONE_LINE = 4.0  # letters further apart than this do not belong together
GREETINGS = "ありがとうございます おはようございます おめでとうございます ございました よろしくおねがいします おつかれさまでした".split()


@lru_cache(1)
def _greetings() -> set[str]:
    """What is said between all songs, so that it tells nothing about the one or two that have it in their lyrics."""
    return {x[i:i + GROUP] for x in map(letters, GREETINGS) for i in range(len(x) - GROUP + 1)}


class Library:
    """Songs by the letters in them."""

    def __init__(self, songs: list[Song] = ()):
        self.songs: list[Song] = []
        self.places: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for s in songs:
            self.add(s)

    def add(self, song: Song) -> None:
        text, at = "", []
        for r in song.rows:
            end = min(r.end, r.start + max(1.2, len(r.sound) * 0.16))
            text += r.sound
            at += [r.start + (end - r.start) * k / len(r.sound) for k in range(len(r.sound))]
        n = len(self.songs)
        for i in range(len(text) - GROUP + 1):
            if at[i + GROUP - 1] - at[i] < OF_ONE_LINE:
                self.places[text[i:i + GROUP]].append((n, at[i]))
        self.songs.append(song)

    def parts(self, song: int, whole: bool = False) -> list[tuple[int, int]]:
        """Some lines of a song that say for sure which it is, as the first and the one after the last: how it begins and the refrain,
        or all of it, a dozen seconds each."""
        rows = self.songs[song].rows

        def part(first: int) -> tuple[int, int]:
            last = first + 1
            while last < len(rows) and (rows[last].start < rows[first].start + PART or last < first + 2):
                last += 1
            return first, last

        begins = next((k for k, r in enumerate(rows) if len(r.sound) > GROUP), 0)
        if whole:
            out = [part(begins)]
            while out[-1][1] < len(rows):
                out.append(part(out[-1][1]))
            return out
        most, refrain = 0, begins  # the longest part that comes again
        for a in range(len(rows)):
            for b in range(a + 1, len(rows)):
                if rows[a].sound == rows[b].sound and rows[a].sound and (not a or rows[a - 1].sound != rows[b - 1].sound):
                    n = k = 0
                    while b + k < len(rows) and rows[a + k].sound == rows[b + k].sound:
                        n, k = n + len(rows[a + k].sound), k + 1
                    if n > most:
                        most, refrain = n, a
        return [part(k) for k in dict.fromkeys((begins, refrain))]

    def votes(self, lines: list[tuple[float, float, str]]) -> tuple[np.ndarray, np.ndarray]:
        """Of what was heard: rows of song, when it would have begun, weight, when heard, in which line, and which letters. And the moments of everything looked up."""
        text, at, line = "", [], []
        for n, (a, b, sound) in enumerate(lines):
            text += sound
            line += [n] * len(sound)
            at += [a + (b - a) * k / len(sound) for k in range(len(sound))]
        out, asked, names, most = [], [], {}, max(MOST_SONGS, len(self.songs))
        for i in range(len(text) - GROUP + 1):
            if at[i + GROUP - 1] - at[i] > OF_ONE_LINE:
                continue
            asked.append(at[i])
            if found := self.places.get(text[i:i + GROUP]):
                often = Counter(n for n, _ in found)
                weight = math.log(most / len(often)) if text[i:i + GROUP] not in _greetings() else 0.5
                out += [(n, at[i] - t, weight / often[n] ** 0.5, at[i], line[i], names.setdefault(text[i:i + GROUP], len(names))) for n, t in found]
        return np.array(out, float).reshape(-1, 6), np.array(asked, float)


# ------------------------------------------------------------------ what was going on

TALK, UNKNOWN = -2, -1  # instead of the number of a song
ENTER, LEAVE = 45.0, 8.0  # the price of saying that a certain song begins, and that one ends
FROM_START = 36.0  # the price of a certain song where its first line would be. Songs are sung from the beginning
QUIT = 20.0  # the same while a song is known, which seldom stops in the middle
BEGIN = 8.0  # that a song begins which is not known
JUMP, NUDGE = 40.0, 60.0  # that the song goes on elsewhere, and only a little off, which is hardly ever true
MISSED = 0.2  # what every group of letters costs that is not in the song
GOES_ON = 0.08  # what every second is worth to a song that is known
ONE_LINE, ONE_SUNG = 30.0, 45.0  # what a single line can say for a song at most, and one that sounds sung. Greetings and the like stand in many
AGAIN = 20.0  # seconds in which the same words count only once. Thanks are said three times over
REMEMBERED = 45.0  # seconds after the last words of a song that were understood, in which time speaks for it
APART = 1.3  # seconds that a vote may be away from the beginning it is counted for
SOUND, SPEED = 0.1, 1.0  # what the sound counts, and the speed of the words
WINDOW_S = 240  # seconds that are looked at together
BEFORE = 1.0  # a line of the lyrics may begin this much before its song was recognised
SURE_AFTER = 15.0  # seconds that a song has been known for before its beginning is filled in
OPENING, CLOSING = 5.0, 5.0  # how much may speak for talk where the first and the last lines of a song that is known would be
LATE = 0.3  # lyrics on the net are timed a little early
LONGEST = 12.0  # seconds a line stays at most
SURE_FOR, PAUSE = 25.0, 4.0  # seconds that a song goes on by itself after its words were understood, and the longest break between its lines in which nobody has to listen
POLITE = re.compile(r"(ござい|ごさい|願い|皆さん|みなさん|みなさま|皆様).*(ま[ー〜～]*す|ました|ましょう)|ありがとうござい|ましょう[ー〜～]*\W*$")  # what hardly any song says
# In 3.7 hours of a concert these were the only polite sentences of some length that Whisper made up over singing.
MADE_UP = re.compile(r"視聴|清聴|ごきげんよう|またお会い|コメント|チャンネル|ボタン")
NEAR_BY = 8.0  # seconds that a beginning may be away from the one that something was found out about
AROUND = 12.0  # seconds that a part of a song may be moved by. The same words come again later than that
MOVE = 4.0  # the price of moving the rest of a song, where a line that is surely somewhere else costs up to 2
MOVED = 1.0  # the same where it has been noticed already that the song goes on elsewhere
NEAR, FAR = 0.5, 2.0  # seconds that count as one for a line that is somewhere else, and how many of these count at most
PART = 13.0  # seconds of a song that are tried on a piece of sound in which nobody knows what is sung
FITS, CLEARLY = 1.3, 0.85  # how much better than noise that has to fit, and how much better than all other songs
FOUND = 60.0  # what it counts then
DIM = 0.36  # less sure than this in a quarter of a minute on average, and the lines are not there. A single one may seem to be
SEVERAL, THEIRS = 4, 0.5  # so many lines, and as sure as this on average, and it is that song. Of another song it is 0.1 to 0.2
SURELY = 0.6  # a line that is as sure as this was sung, whatever is around it
GONE = 12.0  # seconds in which that has to be so before a song is taken for over
STRANGE = 15  # seconds of singing that belong to no song before that is done
THERE, PROOF = 0.45, 60.0  # with the right words it is surer than this on average, with others less, and what each point of that counts in half a minute
RIVAL = 0.6  # the share of the most votes that another song or another part of it needs to be looked at as well
CLEAR = 0.4  # how sure it has to be where the words of a line are in the sound
ROOM = 5.0  # seconds without a line of the lyrics in which somebody may say something to the audience


@dataclass
class Span:
    start: float
    end: float
    song: int  # or TALK or UNKNOWN
    begun: float = 0.0  # when the song would have begun
    each: list[float] | None = None  # the same going by each of its lines, if it is not one moment for all
    over: bool = False  # it is known that no more of it was sung

    def times(self, rows: list[Row]) -> list[float]:
        """When its lines are sung."""
        return [r.start + b for r, b in zip(rows, self.each or [self.begun] * len(rows))]

    def around(self, moment: float, rows: list[Row]) -> float:
        """When it would have begun, going by what is sung at a moment."""
        return self.each[max(0, sum(t <= moment for t in self.times(rows)) - 1)] if self.each else self.begun


def _spoken(length: int, seconds: float) -> float:
    """How much more likely words of this speed are spoken than sung."""
    x = math.log(length / max(0.3, seconds))
    return max(-2.5, min(2.5, (x - 1.89) ** 2 / 2 / 0.36 ** 2 - (x - 2.42) ** 2 / 2 / 0.40 ** 2 - 0.1))


def _often(letters: np.ndarray, at: np.ndarray) -> np.ndarray:
    """How many times each of these was said within a short time."""
    order = np.lexsort((at, letters))
    key = letters[order] * 1e6 + at[order]
    out = np.empty(len(key))
    out[order] = np.searchsorted(key, key + AGAIN / 2, "right") - np.searchsorted(key, key - AGAIN / 2)
    return np.maximum(1, out)


def _starts(votes: np.ndarray, most: int = 40, least: float = 12.0) -> list[tuple[int, float]]:
    """The songs and beginnings for which there are the most votes."""
    if not len(votes):
        return []
    song, begun, weight = votes[:, 0].astype(int), votes[:, 1], votes[:, 2]
    half = np.floor(begun * 2).astype(int)
    lowest = half.min()
    keys, where = np.unique(song * 200000 + (half - lowest), return_inverse=True)
    sums = dict(zip(keys.tolist(), np.bincount(where, weight).tolist()))
    out: list[tuple[int, float]] = []
    for v, k in sorted(((v + max(sums.get(k + 1, 0), sums.get(k - 1, 0)), k) for k, v in sums.items() if v > least / 2.5), reverse=True):
        if v < least or len(out) >= most:
            break
        s, x = k // 200000, (k % 200000 + lowest + 0.5) / 2
        if any(q[0] == s and abs(q[1] - x) < 2.5 for q in out):
            continue
        mine = (song == s) & (np.abs(begun - x) < 1)
        order = np.argsort(begun[mine])
        upto = np.cumsum(weight[mine][order])
        out.append((s, float(begun[mine][order][np.searchsorted(upto, upto[-1] / 2)])))
    return out


def agreement(votes: np.ndarray) -> float:
    """How much speaks for the best beginning that a song can have."""
    best = 0.0
    for song, begun in _starts(votes, 3):
        mine = votes[(votes[:, 0] == song) & (np.abs(votes[:, 1] - begun) < APART)]
        best = max(best, float((mine[:, 2] / _often(mine[:, 5], mine[:, 3])).sum()))
    return best


class Follower:
    """Keeps what was heard of a programme, and says what was sung in it."""

    def __init__(self, library: Library | None = None):
        self.library = library or Library()
        self.lock = threading.Lock()  # the sound comes on another thread than the words
        self.sound: dict[int, tuple[float, int]] = {}  # second -> evidence for singing, and how many looks went into it
        self.lines: list[tuple[float, float, str, str]] = []  # what was heard: from, to, its letters, and as it was written
        self.hints: list[tuple[float, float, str]] = []  # the same heard once more in a larger piece, only to recognise a song by
        self.laid: dict[tuple[int, int, int], tuple[float, float]] = {}  # song, line and second of the sound -> when the song would have begun, and how sure that is
        self.proofs: dict[tuple[int, int, int], tuple[float, list[tuple[float, float, float]]]] = {}  # song, second of the sound and about when it would have begun -> that exactly, and of its lines when they are sung, how sure that is, and what that counts
        self.finds: dict[tuple[int, int], tuple[float, float, float]] = {}  # song and second of the sound -> when it would have begun, and from when to when it was sung for sure
        self.spans: list[Span] = []
        self.edge = 0.0  # up to where anything is known

    def listen(self, at: float, evidence: float) -> None:
        with self.lock:
            before, n = self.sound.get(int(at), (0.0, 0))
            self.sound[int(at)] = (before + evidence) if n else evidence, n + 1
            self.edge = max(self.edge, at)

    def sung(self, start: float, end: float) -> bool:
        """Whether a stretch sounds like singing rather than talk."""
        with self.lock:
            told = [s / n for t in range(int(start), int(end) + 1) if (n := self.sound.get(t, (0.0, 0))[1]) for s in (self.sound[t][0],)]
        return bool(told) and sum(told) > 0.5 * len(told)

    def hear(self, start: float, end: float, lines: list[tuple[float, float, str]]) -> None:
        """Takes what was recognised between two moments, in place of what was recognised there before."""
        rows = [(a, max(b, a + 0.1), s, text) for a, b, text in lines if (s := letters(text))]
        with self.lock:
            self.lines = sorted([x for x in self.lines if not start <= (x[0] + x[1]) / 2 <= end] + rows)
            self.edge = max(self.edge, end)

    def hint(self, start: float, end: float, lines: list[tuple[float, float, str]]) -> None:
        """Takes what was recognised of the same sound when it was heard again."""
        rows = [(a, max(b, a + 0.1), s) for a, b, text in lines if (s := letters(text))]
        with self.lock:
            self.hints = sorted([x for x in self.hints if not start <= (x[0] + x[1]) / 2 <= end] + rows)

    def lay(self, song: int, begun: float, at: float, end: float, found: list[tuple[int, float, float]], share: float = 1.0) -> None:
        """Takes where the words of a song are in a piece of sound, if it began at that moment: number of the line, when it is sung, and
        how sure that is. `share`: how much of the sound is new."""
        rows = self.library.songs[song].rows
        found = [x for x in found if len(rows[x[0]].sound) > GROUP]
        inside = [(k, sure, len(rows[k].sound)) for k, _, sure in found  # a line that is still being sung does not seem to be there yet
                  if at - 1 <= begun + rows[k].start <= end - min(3, max(1, rows[k].end - rows[k].start))]
        with self.lock:
            old = {(song, k, int(at)) for k, *_ in found}
            self.laid = {k: v for k, v in self.laid.items() if k not in old and abs(k[2] - at) < 2 * WINDOW_S}
            self.laid |= {(song, k, int(at)): (when - rows[k].start, sure) for k, when, sure in found if sure >= CLEAR and at + 0.3 < when < end - 1}
            self.proofs = {k: v for k, v in self.proofs.items() if abs(k[1] - at) < 2 * WINDOW_S}
            if len(inside) > 1:
                each = PROOF * share / sum(n for *_, n in inside)
                self.proofs[song, int(at), round(begun / NEAR_BY)] = begun, [(begun + rows[k].start, sure, n * each) for k, sure, n in inside]

    def find(self, song: int, begun: float, rows: tuple[int, int]) -> None:
        """Takes that these lines of a song were found in the sound."""
        a, b = (begun + self.library.songs[song].rows[k].start for k in (rows[0], rows[1] - 1))
        with self.lock:
            self.finds = {k: v for k, v in self.finds.items() if abs(v[1] - a) < 2 * WINDOW_S} | {(song, int(a)): (begun, a, b + 3)}

    def as_due(self, song: int, begun: float, sung: list[int]) -> tuple[float, int]:
        """The words of a refrain stand in a song several times. If that song was going on already, these lines are the ones that were due.
        Returns when the song would have begun then, and by how many lines they are further on."""
        rows, moment = self.library.songs[song].rows, begun + self.library.songs[song].rows[sung[0]].start
        for s in reversed(self.spans):
            if s.song != song or s.start > moment or s.end < moment - REMEMBERED:
                continue
            now, ways = s.around(moment, rows), []
            for by in range(-sung[0], len(rows) - sung[-1]):
                if all(rows[k].sound == rows[k + by].sound for k in sung):
                    other = moment - rows[sung[0] + by].start
                    ways.append((abs(other - now), other, by))
            if (best := min(ways))[0] < NEAR_BY:
                return best[1:]
            break
        return begun, 0

    def strange(self, since: float, upto: float) -> list[tuple[float, float, int]]:
        """From when to when somebody sings and it is not known what, or the sound speaks against it. With the song that was thought of last."""
        first, last = int(since), int(upto)
        if last - first < STRANGE:
            return []
        with self.lock:
            sound = np.array([s / n for s, n in (self.sound.get(t, (0.0, 1)) for t in range(first, last))])
            proofs = list(self.proofs.items())
        sung = np.convolve(np.clip(sound, -2.5, 2.5), np.ones(5) / 5, "same") > 0.5
        what, sure = np.full(last - first, UNKNOWN), np.full(last - first, -1.0)
        for s in self.spans:
            if s.song < 0:
                continue
            here = slice(max(0, int(s.start) - first), max(0, int(s.end) - first))
            what[here] = s.song
            for (song, *_), (begun, lines) in proofs:
                if song == s.song and abs(begun - s.begun) < AROUND:
                    ends = [t for t, *_ in lines[1:]] + [lines[-1][0] + 3]
                    for (t, x, _), end in zip(lines, ends):
                        part = slice(max(here.start, int(t) - first), max(0, min(here.stop, int(min(end, t + LONGEST)) - first)))
                        sure[part] = np.maximum(sure[part], x)
        told, around = sure >= 0, np.ones(STRANGE)
        mean = np.convolve(np.where(told, sure, 0), around)[STRANGE - 1:] / np.maximum(1, np.convolve(told, around)[STRANGE - 1:])  # of what follows
        strange = what < 0
        for a in np.flatnonzero(told & (sure < DIM) & (mean < DIM)):
            strange[a:a + STRANGE] |= what[a:a + STRANGE] == what[a]
        edges = np.flatnonzero(np.diff(np.concatenate([[False], sung & strange, [False]]).astype(np.int8)))
        out = []
        for a, b in zip((first + edges[::2]).tolist(), (first + edges[1::2]).tolist()):
            if b - a >= STRANGE:  # a song that was just sung may go on elsewhere
                out.append((float(a), float(b), next((s.song for s in reversed(self.spans) if s.song >= 0 and s.start < b and s.end > a - REMEMBERED), UNKNOWN)))
        return out

    def due(self, start: float, end: float) -> list[tuple[int, list[int], float]]:
        """The songs that may be sung in a piece of sound, which of their lines should be in there, and when each would have begun:
        the one that it seems to be, and others that have as many of the words that were understood."""
        out = []
        for s in reversed(self.spans):
            if s.song >= 0 and s.start < end and s.end > start:
                rows = self.library.songs[s.song].rows
                times = s.times(rows)
                if there := [k for k, t in enumerate(times) if start - 3 <= t <= end + 1]:
                    out.append((s.song, there, times[there[0]] - rows[there[0]].start))
                    break
        with self.lock:
            lines = [x[:3] for x in self.lines if start <= x[0] < end] + [x for x in self.hints if start <= x[0] < end]
            finds = [(FOUND, song, begun) for (song, _), (begun, a, b) in self.finds.items() if a < end and b > start]
        votes, _ = self.library.votes(lines)
        counted = finds
        for song, begun in _starts(votes, 6):
            mine = votes[(votes[:, 0] == song) & (np.abs(votes[:, 1] - begun) < APART)]
            counted.append((float((mine[:, 2] / _often(mine[:, 5], mine[:, 3])).sum()), song, begun))
        most = max((n for n, *_ in counted), default=0.0)
        for n, song, begun in sorted(counted, reverse=True)[:3]:
            if n >= RIVAL * most and not any(song == other and abs(begun - b) < AROUND for other, _, b in out):
                if len(there := [k for k, r in enumerate(self.library.songs[song].rows) if start - 3 <= begun + r.start <= end + 1]) > 1:
                    out.append((song, there, begun))
        return out

    def at(self, moment: float) -> Span | None:
        return next((s for s in reversed(self.spans) if s.start <= moment < s.end), None)

    def follow(self, upto: float) -> list[Span]:
        """Decides anew what was going on in the last minutes before a moment."""
        end = max(1, math.ceil(upto))
        begin = max(0, end - WINDOW_S)
        with self.lock:
            lines = [x for x in self.lines if begin <= x[0] < end]
            hints = [x for x in self.hints if begin <= x[0] < end]
            sound = np.array([s / n for s, n in (self.sound.get(t, (0.0, 1)) for t in range(begin, end))])
        before = self.at(begin)
        votes, asked = self.library.votes([x[:3] for x in lines] + hints)
        fresh, singing = self._decide(votes, asked, sound, [(a, b, len(s)) for a, b, s, _ in lines if len(s) >= 8], begin, end, before)
        fresh = self._completed(self._over(votes, self._placed(votes, self._refined(votes, fresh))), singing)
        kept = [Span(s.start, min(s.end, begin), s.song, s.begun, s.each) for s in self.spans if s.start < begin]
        if kept and fresh and kept[-1].end == begin and kept[-1].song == fresh[0].song and abs(self._begun(kept[-1], begin) - self._begun(fresh[0], begin)) < 1.5:
            old = kept.pop()
            fresh[0].start = old.start
            if old.song >= 0:  # the lines before are out of sight now, and stay where they were
                rows = self.library.songs[old.song].rows
                fresh[0].each = [(a if a < begin else b) - r.start for a, b, r in zip(old.times(rows), fresh[0].times(rows), rows)]
        self.spans = kept + fresh + [Span(max(s.start, end), s.end, s.song, s.begun, s.each) for s in self.spans if s.end > end]
        return self.spans

    def _begun(self, span: Span, moment: float) -> float:
        return span.around(moment, self.library.songs[span.song].rows) if span.song >= 0 else 0.0

    def _decide(self, votes, asked, sound, paces, begin: int, end: int, before: Span | None) -> tuple[list[Span], np.ndarray]:
        songs = _starts(votes)
        with self.lock:
            proofs, finds = list(self.proofs.items()), [(song, *x) for (song, _), x in self.finds.items() if begin <= x[1] < end]
        for song, begun, *_ in finds:
            if not any(s == song and abs(b - begun) < 2.5 for s, b in songs):
                songs.append((song, begun))
        n, seconds = len(songs), end - begin
        unknown, talk = n, n + 1
        worth = np.zeros((seconds, n + 2))
        when = np.clip((votes[:, 3] - begin).astype(int), 0, seconds - 1)
        looked = np.bincount(np.clip((asked - begin).astype(int), 0, seconds - 1), minlength=seconds)
        middle = begin + np.arange(seconds) + 0.5
        gift = np.zeros((seconds, n + 2))
        sung = np.convolve(np.clip(sound, -2.5, 2.5), np.ones(5) / 5, "same") > 0.5
        for i, (song, begun) in enumerate(songs):
            mine = (votes[:, 0] == song) & (np.abs(votes[:, 1] - begun) < APART)
            found, line = np.bincount(when[mine], minlength=seconds), votes[mine, 4].astype(int)
            weight = votes[mine, 2] * np.minimum(1, np.where(sung[when[mine]], ONE_SUNG, ONE_LINE) / np.bincount(line, votes[mine, 2])[line]) / _often(votes[mine, 5], votes[mine, 3])
            understood = np.flatnonzero(found)
            since = np.arange(seconds) - understood[np.maximum(0, np.searchsorted(understood, np.arange(seconds), "right") - 1)] if len(understood) else np.full(seconds, seconds)
            worth[:, i] = np.bincount(when[mine], weight, seconds) - MISSED * np.maximum(0, looked - found) + GOES_ON * (since < REMEMBERED)
            rows = self.library.songs[song].rows
            worth[(middle < begun + rows[0].start - 3) | (middle > begun + rows[-1].start + 6), i] = -50
            gift[np.abs(middle - begun - rows[0].start + 2) < 8, i] = ENTER - FROM_START
            for (other, *_), (when_begun, lines) in proofs:
                if other == song and abs(when_begun - begun) < NEAR_BY:
                    for t, sure, much in lines:
                        if begin <= t < end:
                            worth[int(t) - begin, i] += (sure - THERE) * much
            for other, when_begun, a, b in finds:
                if other == song and abs(when_begun - begun) < 2.5 and (there := (middle >= a) & (middle < b)).any():
                    worth[there, i] += FOUND / there.sum()
        by_ear = np.clip(sound, -2.5, 2.5) * SOUND / 2
        worth[:, :talk] += by_ear[:, None]
        worth[:, talk] -= by_ear
        faster = np.zeros(seconds)
        for a, b, length in paces:
            t, x = int((a + b) / 2) - begin, _spoken(length, b - a) * SPEED / 2
            if 0 <= t < seconds:
                worth[t, talk] += x
                worth[t, :talk] -= x
                faster[t] -= 2 * x

        price = np.full((n + 2, n + 2), ENTER)  # from the row to the column
        which, begins = np.array([s for s, _ in songs] + [UNKNOWN, TALK]), np.array([b for _, b in songs] + [0, 0])
        same = (which[:, None] == which[None]) & (which[:, None] >= 0)
        price[same] = JUMP
        price[same & (np.abs(begins[:, None] - begins[None]) < 5)] = NUDGE
        price[:, unknown], price[:n, unknown] = BEGIN, QUIT
        price[:, talk], price[:n, talk] = LEAVE, QUIT * 0.6
        np.fill_diagonal(price, 0)
        first = talk
        if before and before.song != TALK:
            first = unknown if before.song == UNKNOWN else next((i for i, (s, b) in enumerate(songs) if s == before.song and abs(b - self._begun(before, begin)) < 1), talk)
        best, came, every = -price[first], np.zeros((seconds, n + 2), int), np.arange(n + 2)
        for t in range(seconds):
            ways = best[:, None] - price + gift[t]
            ways[every, every] = best
            came[t] = np.argmax(ways, 0)
            best = ways[came[t], every] + worth[t]
        out: list[Span] = []
        state = int(np.argmax(best))
        for t in range(seconds - 1, -1, -1):
            song, begun = songs[state] if state < n else (UNKNOWN if state == unknown else TALK, 0.0)
            if out and (out[-1].song, out[-1].begun) == (song, begun):
                out[-1].start = begin + t
            else:
                out.append(Span(begin + t, begin + t + 1, song, begun))
            state = came[t, state]
        return out[::-1], by_ear * 2 + faster

    def _placed(self, votes: np.ndarray, spans: list[Span]) -> list[Span]:
        """Puts every line where it is sung, also when a song has more or fewer seconds somewhere in the middle than on the disc."""
        out: list[Span] = []
        noticed: list[list[float]] = []
        for s in spans:
            if out and s.song >= 0 and out[-1].song == s.song and abs(out[-1].begun - s.begun) < AROUND:
                if s.end - s.start > out[-1].end - out[-1].start:
                    out[-1].begun = s.begun
                out[-1].end = s.end
                noticed[-1].append(s.begun)
            else:
                out.append(s)
                noticed.append([s.begun])
        with self.lock:
            laid = list(self.laid.items())
        for s, elsewhere in zip(out, noticed):
            if s.song < 0:
                continue
            starts = np.array([r.start for r in self.library.songs[s.song].rows])
            mine = votes[(votes[:, 0] == s.song) & (np.abs(votes[:, 1] - s.begun) < AROUND) & (votes[:, 3] >= s.start - 1) & (votes[:, 3] <= s.end + 1)]
            line = mine[:, 4].astype(int)
            says = [mine[:, 2] / np.maximum(ONE_LINE, np.bincount(line, mine[:, 2])[line])] if len(mine) else []
            here = [(k, b, sure) for (song, k, _), (b, sure) in laid if song == s.song and abs(b - s.begun) < AROUND]
            often = Counter(k for k, _, _ in here)
            row = np.concatenate([np.clip(np.searchsorted(starts, mine[:, 3] - mine[:, 1], "right") - 1, 0, None), np.array([k for k, _, _ in here], int)]).astype(int)
            begun = np.concatenate([mine[:, 1], [b for _, b, _ in here]])
            weight = np.concatenate([*says, [sure / often[k] for k, _, sure in here]])
            if not len(begun):
                continue
            moments = np.unique(np.round(begun * 4)) / 4
            cost = np.zeros((len(starts), len(moments)))
            np.add.at(cost, row, weight[:, None] * np.minimum(np.abs(begun[:, None] - moments) / NEAR, FAR))
            best, came, every = cost[0], np.zeros(cost.shape, int), np.arange(len(moments))
            move = np.where(np.abs(moments[:, None] - elsewhere).min(1) < 1, MOVED, MOVE) if len(elsewhere) > 1 else MOVE
            for k in range(1, len(starts)):
                other = int(np.argmin(best))  # more seconds than on the disc are most likely where there is a pause already
                price = move - np.where(moments > moments[other], min(starts[k] - starts[k - 1], 8) / 10, 0)
                came[k] = np.where(best <= best[other] + price, every, other)
                best = np.where(came[k] == every, best, best[other] + price) + cost[k]
            state, chosen = int(np.argmin(best)), []
            for k in range(len(starts) - 1, -1, -1):
                chosen.append(state)
                state = came[k][state]
            chosen = np.array(chosen[::-1])
            each = np.zeros(len(starts))
            for c in np.unique(chosen):
                part = (chosen[row] == c) & (np.abs(begun - moments[c]) < 1.5)
                grid = moments[c] + np.arange(-1.5, 1.5, 0.05)
                each[chosen == c] = grid[np.argmax((np.exp(-((begun[part][None] - grid[:, None]) / 0.35) ** 2 / 2) * weight[part]).sum(1))] if part.any() else moments[c]
            s.each = each.tolist()
            s.begun = float(np.median(each))
        return out

    def _over(self, votes: np.ndarray, spans: list[Span]) -> list[Span]:
        """A song is over where none of its lines is in the sound any more. Only a minute of it may be sung."""
        out = []
        with self.lock:
            proofs = list(self.proofs.items())
        for s in spans:
            out.append(s)
            if s.song < 0:
                continue
            told = self._told(s, proofs)
            times = sorted(t for t in told if t >= s.start)
            k = len(times)
            while k and np.mean([told[x] for x in times[k - 1:] if x < times[k - 1] + STRANGE]) < DIM:
                k -= 1
            k = max([k] + [i + 1 for i, x in enumerate(times) if told[x] >= SURELY]) if k else 0
            if not k or len(times) - k < 3 or times[-1] - times[k] < GONE:
                continue
            end = math.floor(times[k] + LATE - 1)
            words = votes[(votes[:, 0] == s.song) & (np.abs(votes[:, 1] - s.begun) < AROUND) & (votes[:, 3] >= end), 2].sum()
            if words < ONE_LINE / 2:
                s.over = True
                if s.end > end:
                    out.append(Span(max(s.start + 1, end), s.end, UNKNOWN))
                    s.end = out[-1].start
        return out

    def _told(self, s: Span, proofs: list) -> dict[float, float]:
        """What the sound says of a song: when each of its lines would be sung, and how sure it is that it was."""
        told: dict[float, float] = {}
        for (song, *_), (begun, lines) in proofs:
            if song == s.song and abs(begun - s.around(lines[0][0], self.library.songs[song].rows)) < 2:
                for t, sure, _ in lines:
                    t = next((x for x in told if abs(x - t) < 0.5), t)
                    told[t] = max(told.get(t, 0.0), sure)
        return told

    def _completed(self, spans: list[Span], singing: np.ndarray) -> list[Span]:
        """Songs start with their first line and end with the last, also where nothing of these was understood, unless there was talk."""
        begin = spans[0].start
        for i, s in enumerate(spans):
            if s.song < 0 or s.end - s.start < SURE_AFTER:
                continue
            times = s.times(self.library.songs[s.song].rows)
            if OPENING and i and (a := max(spans[i - 1].start, int(times[0]) - 1)) < s.start and spans[i - 1].song < 0 and singing[a - begin:s.start - begin].sum() > -OPENING:
                spans[i - 1].end = s.start = a
            if CLOSING and not s.over and i + 1 < len(spans) and (b := min(spans[i + 1].end, int(times[-1]) + 2)) > s.end and spans[i + 1].song < 0 and singing[s.end - begin:b - begin].sum() > -CLOSING:
                spans[i + 1].start = s.end = b
        return [s for s in spans if s.end > s.start]

    @staticmethod
    def _refined(votes: np.ndarray, spans: list[Span]) -> list[Span]:
        """The beginnings once more, from all the votes of a span, the closest to each other counting most."""
        for s in spans:
            if s.song >= 0:
                mine = (votes[:, 0] == s.song) & (np.abs(votes[:, 1] - s.begun) < 1.5) & (votes[:, 3] >= s.start) & (votes[:, 3] <= s.end)
                if mine.any():
                    grid = np.arange(s.begun - 1.5, s.begun + 1.5, 0.05)
                    s.begun = float(grid[np.argmax((np.exp(-((votes[mine, 1][None] - grid[:, None]) / 0.35) ** 2 / 2) * votes[mine, 2]).sum(1))])
        return spans

    def certain(self, song: Song, start: float, end: float) -> bool:
        """Whether a song is known by more than a single line that was understood, which may stand in another song as well."""
        for s in reversed(self.spans):
            if s.song < 0 or self.library.songs[s.song] is not song or s.start > end or s.end < start - 1:
                continue
            with self.lock:
                if any(n == s.song and a < s.end and b > s.start for (n, _), (_, a, b) in self.finds.items()):
                    return True  # by its sound
                heard = [x for x in (*self.lines, *self.hints) if s.start - 1 <= x[0] <= s.end]
                proofs = list(self.proofs.items())
            told = self._told(s, proofs)
            if len(told) >= SEVERAL and np.mean(list(told.values())) >= THEIRS:
                return True  # one line after the other is in the sound where it should be
            count = 0
            for t, r in zip(s.times(song.rows), song.rows):
                parts = [r.sound[i:i + GROUP] for i in range(len(r.sound) - GROUP + 1)]
                near = " ".join(x[2] for x in heard if x[0] < t + r.end - r.start + 2 and x[1] > t - 2)
                count += bool(parts) and sum(p in near for p in parts) >= 0.25 * len(parts)
            return count > 1
        return False

    def by_heart(self, start: float, end: float) -> bool:
        """Whether a piece of sound holds nothing but lines of a song of which something was understood just now. Listening to it
        would bring nothing new. After a while something has to be understood again."""
        now = self.at(start) or next((s for s in self.spans[-1:] if s.end <= start < s.end + SURE_FOR and not s.over), None)
        if not now or now.song < 0 or not self.sung(start, end):
            return False
        rows = self.library.songs[now.song].rows
        times = now.times(rows)
        upto = start
        for t, r in zip(times, rows):  # no room for anything else
            if t + LATE <= upto + PAUSE:
                upto = max(upto, t + LATE + r.end - r.start)
        if upto + 1 < end or times[-1] < end:
            return False
        with self.lock:
            heard = [x for x in self.lines if start - SURE_FOR <= x[0] < start and len(x[2]) >= 2 * GROUP]
        understood = False
        for a, b, said, _ in heard:
            near = "".join(r.sound for t, r in zip(times, rows) if a - 4 < t + LATE < b + 2)
            parts = [said[i:i + GROUP] for i in range(len(said) - GROUP + 1)]
            understood = sum(p in near for p in parts) >= 0.5 * len(parts)
        return understood  # the last of it, that is

    def aside(self, start: float, end: float, text: str, whole: str = "", sure: bool = True) -> bool:
        """Whether something is said rather than sung in the middle of a song: where the lyrics leave room for it, and not in their
        words. Over the lyrics only what is said politely counts, as `whole` sentence. An engine that is not `sure` of what it
        hears takes singing for short thanks, so there it has to be a longer one."""
        now = self.at((start + end) / 2)
        if not now or now.song < 0:
            return False
        rows = self.library.songs[now.song].rows
        times = [(a + LATE, a + min(r.end - r.start, LONGEST) + LATE) for a, r in zip(now.times(rows), rows)]
        before = max((b for a, b in times if a <= start), default=now.start)
        after = min((a for a, _ in times if a > start), default=now.end)
        said, sung = letters(text), "".join(r.sound for r in rows)

        def strange(said: str, most: float) -> bool:
            parts = [said[i:i + GROUP] for i in range(len(said) - GROUP + 1)]
            return len(parts) >= GROUP and sum(p in sung for p in parts) < most * len(parts)

        if POLITE.search(whole) and (sure or len(letters(whole)) >= 26 and not MADE_UP.search(whole)) and strange(letters(whole), 0.35):
            return True
        return after - before >= ROOM and start > before - 0.5 and end < after + 0.5 and strange(said, 0.3)

    def lyrics(self, since: float, ahead: float) -> list[tuple[tuple[int, int], float, float, Row]]:
        """The lines sung from a moment on, by song and number, with their times. While a song goes on, also those of the next seconds."""
        out = []
        for i, s in enumerate(self.spans):
            if s.song < 0 or s.end + ahead < since:
                continue
            end = s.end + (ahead if i == len(self.spans) - 1 else 0)
            rows, last = self.library.songs[s.song].rows, -math.inf
            for k, (row, time) in enumerate(zip(rows, s.times(rows))):
                a = time + LATE
                b = a + min(row.end - row.start, LONGEST)
                if time < last:
                    continue  # this part was left out
                last = time
                if s.start - BEFORE <= a < end + 1 and b > since:
                    out.append(((s.song, k), a, b, row))
        return out
