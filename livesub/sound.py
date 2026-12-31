"""Compares how Japanese words sound, which a program does more reliably than a language model.

A model knows the list of names and still reads over "やすみちゃん" where かすみちゃん was called, so such places
are pointed out to it. And it likes to explain an odd word with one that fits the topic but sounds nothing
like it, so its corrections are checked against the sound.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from . import kana

SUFFIX = "ちゃん|くん|さん|さま|たん"
CALL = re.compile(rf"([ぁ-ゖー]{{2,}}?|[ァ-ヺー]{{2,}}?)({SUFFIX})")
PARTICLES = "はがのともにをでや"  # what a name often follows without a gap, as in 今日は|やすみちゃん
ORDINARY = {"おばあ", "おじい", "おにい", "おねえ", "おかあ", "おとう", "おきゃく", "おまわり", "おひめ", "みんな", "あか", "みな"}


def hiragana(text: str) -> str:
    return re.sub("[ァ-ヶ]", lambda m: chr(ord(m[0]) - 96), text)


def katakana(text: str) -> str:
    return re.sub("[ぁ-ゖ]", lambda m: chr(ord(m[0]) + 96), text)


def signs(text: str) -> tuple[str, list[int]]:
    """The letters of `text` in one plain form, and where each of them stands."""
    out, at = [], []
    for i, c in enumerate(text):
        for x in hiragana(unicodedata.normalize("NFKC", c)).lower():
            if x.isalnum() and x != "ー":
                out.append(x)
                at.append(i)
    return "".join(out), at


def plain(text: str) -> str:
    return signs(text)[0]


def in_chinese(zh: str) -> str:
    """With the names that were left as they were heard in katakana, which look like names also to those who cannot
    read hiragana: やすみちゃん becomes ヤスミ酱."""
    zh = re.sub(r"([ぁ-ゖァ-ヺー]*)ちゃん(?!ねる|ぽん|と)", lambda m: katakana(m[1]) + "酱", zh)
    names = re.sub("[ぁ-ゖ][ぁ-ゖー]+", lambda m: katakana(m[0]), zh)
    return names if sum(a != b for a, b in zip(zh, names)) * 3 < len(zh) else zh  # otherwise the line was not translated at all


def _near(heard: str, name: str) -> bool:
    """One sound was taken for another, or the first one was lost. Shorter names resemble too many others."""
    return len(name) >= 3 and (heard == name[1:] or len(heard) == len(name) and sum(a != b for a, b in zip(heard, name)) == 1)


class _Person:
    def __init__(self, row: dict):
        self.reading = hiragana(re.sub(r"\s", "", row["reading"]))
        names = [re.sub(f"(?:{SUFFIX})$", "", n.strip()) for n in re.split("[、,，/]", row["nick"])]
        names += re.findall("[ぁ-ゖァ-ヺー]+$", row["name"])  # 中須|かすみ
        self.calls = {hiragana(n): n for n in names if re.fullmatch("[ぁ-ゖァ-ヺー]{2,}", n)}

    def is_called(self, sound: str) -> bool:
        return (any(sound.endswith(c) for c in self.calls) or bool(self.reading) and sound.endswith(self.reading) or self.reading.startswith(sound)
                or self.reading.endswith(sound) and (len(sound) > 2 or not self.calls))

    def nearly(self, sound: str) -> str:
        """The name of this person that `sound` was probably meant to be."""
        if found := next((n for s, n in self.calls.items() if _near(sound, s)), ""):
            return found
        given = self.reading[-len(sound):]  # nobody says where the surname ends, but the given name comes last
        return given if len(self.reading) > len(given) + 1 and len(given) == len(sound) and _near(sound, given) else ""


def misheard(texts: list[str], names: list[dict]) -> dict[str, str]:
    """Words in `texts` that are nearly a listed name, and that name: forms of address, and what is written in katakana
    because the recogniser knew no word for it."""
    people = [_Person(row) for row in names if "nick" in row]
    out: dict[str, str] = {}
    for m in (m for text in texts for m in CALL.finditer(text)):
        tries = [m[1]] + ([m[1][1:]] if hiragana(m[1][0]) in PARTICLES and len(m[1]) > 3 else [])
        if any(hiragana(x) in ORDINARY or any(p.is_called(hiragana(x)) for p in people) for x in tries):
            continue
        for heard in tries:
            near = {n for p in people if (n := p.nearly(hiragana(heard)))}
            if len(near) == 1:
                out[heard + m[2]] = near.pop() + m[2]
            if near:
                break
    for word in {w for text in texts for w in re.findall("[ァ-ヺー]{4,}", text)} if names else ():
        if not any(hiragana(word).endswith(hiragana(r)) for row in names for r, _ in readings(row)) and (name := nearest(word, names, 0.12)):
            out.setdefault(word, name)
    return out


# ------------------------------------------------------------------ how far two readings are apart

_ROWS = {"": "あいうえお", "k": "かきくけこ", "g": "がぎぐげご", "s": "さしすせそ", "z": "ざじずぜぞ", "t": "たちつてと", "d": "だぢづでど", "n": "なにぬねの",
         "h": "はひふへほ", "b": "ばびぶべぼ", "p": "ぱぴぷぺぽ", "m": "まみむめも", "r": "らりるれろ"}
_MORAE = {c: (k, v) for k, row in _ROWS.items() for c, v in zip(row, "aiueo")}
_MORAE |= {"や": ("y", "a"), "ゆ": ("y", "u"), "よ": ("y", "o"), "わ": ("w", "a"), "を": ("", "o"), "ゔ": ("b", "u"), "ん": ("N", ""), "っ": ("Q", ""), "ゖ": ("g", "a")}
_SMALL = {"ゃ": "a", "ゅ": "u", "ょ": "o", "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o", "ゎ": "a"}
_CLOSE = [{"k", "g"}, {"s", "z"}, {"t", "d"}, {"h", "b", "p"}, {"m", "n"}, {"r", "d"}, {"s", "t"}, {"z", "d"}, {"y", ""}, {"w", ""}, {"h", ""}, {"r", "n"}]
_CLOSE_VOWELS = [{"i", "e"}, {"u", "o"}, {"i", "u"}]
LONG = "L"


@lru_cache(5000)
def _morae(reading: str) -> list[tuple[str, str]]:
    """(consonant, vowel) for every beat. こう and えい are drawn-out vowels, just like こー and えー."""
    out: list[tuple[str, str]] = []
    for c in hiragana(reading):
        last = out[-1] if out else ("", "")
        if c in _SMALL and last[1] and last[0] != LONG:
            out[-1] = (last[0], _SMALL[c])
        elif c == "ー" or last[1] and last[0] != LONG and (c == "う" and last[1] in "ou" or c == "い" and last[1] == "e" or c == "お" and last[1] == "o"):
            out.append((LONG, last[1]))
        elif c in _MORAE or c in _SMALL:
            out.append(_MORAE.get(c) or ("", _SMALL[c]))
    return out


def beats(reading: str) -> int:
    return len(_morae(reading))


def _swap(a: tuple[str, str], b: tuple[str, str]) -> float:
    """What it takes to mistake one beat for another: 0 for the same, 1 for nothing in common."""
    if LONG in (a[0], b[0]):
        return 1.0 if a[1] != b[1] else 0.0 if a == b else 0.15 if "" in (a[0], b[0]) else 0.6
    consonant = 0 if a[0] == b[0] else 0.2 if any(a[0] in p and b[0] in p for p in _CLOSE) else 0.5
    vowel = 0 if a[1] == b[1] else 0.3 if {a[1], b[1]} in _CLOSE_VOWELS else 0.5
    return consonant + vowel


def _lose(beat: tuple[str, str], first: bool) -> float:
    return 0.3 if beat[0] in (LONG, "Q") else 0.5 if first or beat[0] in ("", "N") else 1.0


def _blend(first: tuple[str, str], then: tuple[str, str], one: tuple[str, str]) -> float:
    """What it takes to say two beats as one, as in クオ for コ and ブユ for ビュ. Foreign words are run together like this."""
    return 0.3 + _swap((first[0], then[1]), one) if then[0] in ("", "y") and first[0] not in (LONG, "Q", "N") else 9.0


def apart(a: str, b: str, most: float = 1.0) -> float:
    """How different two readings in kana sound, from 0 (the same) to 1. Beyond `most` the exact figure does not matter."""
    x, y = _morae(a), _morae(b)
    if not x or not y:
        return 1.0
    size, grid = max(len(x), len(y)), [[0.0]]
    for j, v in enumerate(y):
        grid[0].append(grid[0][-1] + _lose(v, not j))
    for i, u in enumerate(x):
        row = [grid[i][0] + _lose(u, not i)]
        for j, v in enumerate(y):
            row.append(min(grid[i][j + 1] + _lose(u, not i), row[j] + _lose(v, not j), grid[i][j] + _swap(u, v),
                           grid[i - 1][j] + _blend(x[i - 1], u, v) if i else 9.0, grid[i][j - 1] + _blend(y[j - 1], v, u) if j else 9.0))
        grid.append(row)
        if min(row) > most * size and min(grid[i]) > most * size:
            return 1.0
    return grid[-1][-1] / size


def bare(word: str) -> str:
    """Without the ちゃん or さん, which would make any two names alike."""
    return re.sub(f"(?<=..)(?:{SUFFIX})+$", "", re.sub(r"\s", "", word))


def readings(row: dict) -> list[tuple[str, str]]:
    """Everything a listed name may sound like, and how that is written: all of it, its parts, and its nicknames."""
    whole = row["reading"] or row["name"]
    names = [(x, row["name"]) for x in (whole, *re.split(r"[\s・]+", whole))] + [(x, bare(x)) for x in re.split("[、,，/]", row.get("nick") or "")]
    return [(r, written) for n, written in names if len(r := bare(n)) > 1 and re.fullmatch("[ぁ-ゖァ-ヺー・]+", r)]


def nearest(reading: str, names: list[dict], most: float = 0.2) -> str:
    """The one name on the list that sounds nearly like `reading`, or nothing."""
    near = sorted(min(((apart(bare(reading), r), written) for r, written in readings(row)), default=(1.0, "")) for row in names)
    alone = len(near) == 1 or len(near) > 1 and near[1][0] > near[0][0] + 0.05
    return near[0][1] if near and near[0][0] <= most and alone else ""


KANJI = re.compile(r"[\u3400-\u9fff]")
OWN = re.compile(r"[ぁ-ゖァ-ヺ\u3400-\u9fff]")  # what Japanese itself is written in
LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", ("えー びー しー でぃー いー えふ じー えいち あい じぇー けー える えむ えぬ おー ぴー きゅー あーる えす "
                                                "てぃー ゆー ぶい だぶりゅー えっくす わい ぜっと").split()))


def without(text: str, known: list[str]) -> str:
    """`text` with the words blotted out that are `known`, which are given in plain form, the longest first."""
    there, at = signs(text)
    for word in known:
        start = there.find(word)
        while start >= 0:
            end = start + len(word)
            text = text[:at[start]] + "。" * (at[end - 1] + 1 - at[start]) + text[at[end - 1] + 1:]
            there = there[:start] + "。" * len(word) + there[end:]
            start = there.find(word, end)
    return text


def compounds(text: str) -> list[tuple[str, str]]:
    """Neighbouring words that are no hiragana, and katakana by itself, each as it is written and as it is read."""
    out: list[tuple[str, str]] = []
    for part in re.split(r"[。、！？!?\n]+", text):
        words, at, run = kana.words(part), 0, []
        for shown, sound in (*words, ("", "")):  # what is shown is the text itself, but in wide letters
            own, at = part[at:at + len(shown)], at + len(shown)
            if re.fullmatch("[A-Z]{1,4}", own):
                sound = "".join(LETTERS[c] for c in own)
            if re.search("[ァ-ヺ\u3400-\u9fff々A-Z]", own) and KANA_ONLY.fullmatch(sound):
                run.append((own, sound))
                continue
            spans = [run[i:j] for i in range(len(run)) for j in range(i + 1, min(len(run), i + 5) + 1)]
            out += [("".join(o for o, _ in s), "".join(r for _, r in s)) for s in spans if len(s) > 1 or re.fullmatch("[ァ-ヺー]+", s[0][0])]
            run = []
    return out


def garbled(texts: list[str], names: list[tuple[str, str]], known: list[str] = ()) -> dict[str, str]:
    """What is spelled with characters that only have the sound of a name in common with it, and that name. `names` are
    readings, each with what it stands for. `known` is how all of them are written, in plain form, the longest first.
    A single word of the language is left alone: it was probably meant."""
    found: list[tuple[float, str, str]] = []
    texts = [without(t, [k for k in known if len(k) > 4 or KANJI.search(k)]) for t in texts]
    for heard, sound in dict.fromkeys(x for t in texts for x in compounds(t)):
        size, near = beats(sound), []
        if size < 4 or plain(heard) in known:
            continue
        for reading, name in names:
            length = beats(reading)
            # Foreign names are mangled worst. Of a short one, no more than one consonant may be: スクスタ, not フクスタ.
            foreign = size == length == 4 and re.fullmatch("[ァ-ヺー]+", heard + name) and [v for _, v in _morae(sound)] == [v for _, v in _morae(reading)]
            most = 0.125 if foreign else 0.0 if min(size, length) < 5 else 0.2 if OWN.search(name) or re.fullmatch("[ァ-ヺー]+", heard) else 0.23
            if length > 3 and abs(length - size) <= size / 3 and (d := apart(sound, reading, most)) <= most:
                near.append((d, name))
        near.sort()
        if near and all(n == near[0][1] or d > near[0][0] + 0.03 for d, n in near):
            found.append((near[0][0], heard, near[0][1]))
    out: dict[str, str] = {}
    for _, heard, name in sorted(found, key=lambda x: (x[0], -len(x[1]))):
        if not any(heard in x or x in heard for x in out):
            out[heard] = name
    return out


def _within(needle: list[tuple[str, str]], there: list[tuple[str, str]]) -> tuple[float, int, int]:
    """The part of `there` that sounds most like `needle`: how different it is for every beat, and from where to where it goes."""
    row, before = [(0.0, j) for j in range(len(there) + 1)], None
    for i, u in enumerate(needle):
        new = [(row[0][0] + _lose(u, not i), 0)]
        for j, v in enumerate(there):
            ways = [(row[j + 1][0] + _lose(u, not i), row[j + 1][1]), (new[j][0] + _lose(v, False), new[j][1]), (row[j][0] + _swap(u, v), row[j][1])]
            if before:
                ways.append((before[j][0] + _blend(needle[i - 1], u, v), before[j][1]))
            new.append(min(ways))
        before, row = row, new
    end = min(range(len(row)), key=lambda j: row[j][0])
    return row[end][0] / len(needle), row[end][1], end


def phrases(text: str, known: list[tuple[str, str]], most: float, loose: bool = False) -> dict[str, str]:
    """What stands in `text` in place of one of the long phrases `known`, given as (reading, how it is written): the words
    there, and the phrase. A phrase of ten beats and more is told from everything else also when half of its words were misheard.
    `loose`: it may begin and end within a word."""
    out: dict[str, str] = {}
    for part in re.split(r"(?<=[。！？!?])", text):
        words, there, at = [], [], 0  # where each word stands, and which beats it has
        for shown, sound in kana.words(part):
            new = _morae(sound) if KANA_ONLY.fullmatch(sound) else []
            words.append((at, at + len(shown), len(there), len(there) + len(new)))
            at += len(shown)
            there += new
        if at != len(part):
            continue
        near = sorted((*_within(x, there), written) for reading, written in known if len(there) >= 0.7 * len(x := _morae(reading)))
        if not near or near[0][0] > most or any(d < near[0][0] + 0.05 for d, _, _, w in near[1:] if w != near[0][3]):
            continue
        _, first, last, written = near[0]
        sure, mine = near[0][0] < 0.1, []  # 天王|陣: with all the rest the same, it was only cut into other words
        for a, b, x, y in words:
            share = (min(y, last) - max(x, first)) / max(1, y - x)
            if 0 < share < 1 and x >= first and y - x == b - a and KANA_ONLY.fullmatch(part[a:b]):  # ひなき|でーす
                mine.append((a, a + last - x))
            elif share >= (0.5 if loose or sure else 0.8):
                mine.append((a, b))
            elif share > 0.2 and not (loose or sure):  # half a word belongs to something else
                mine = []
                break
        if not mine:
            continue
        begin, end = mine[0][0], mine[-1][1]
        begin -= next((k for k in range(len(written), 0, -1) if part[:begin].endswith(written[:k])), 0)  # 近江|かなた役: read in another way
        if plain(heard := part[begin:end]) != plain(written):
            out[heard] = written
    return out


def heard_in(name: str, text: str, most: float = 0.35) -> bool:
    """Whether something in `text` sounds like `name`, however it is written there."""
    if plain(name) in plain(text):
        return True
    needle = _said(name)
    return any(_within(needle, there)[0] <= most for part in re.findall(r"[^。！？!?\s]{1,90}", text) if needle and (there := _said(part)))


def _said(text: str) -> list[tuple[str, str]]:
    """The beats of a text, or where there is no dictionary those of what is in kana."""
    return _morae("".join(x for _, sound in kana.words(text) or ((text, text),) for x in KANA_ONLY.findall(sound)))


def suffix(word: str) -> str:
    return m[0] if (m := re.search(f"(?<=..)(?:{SUFFIX})+$", word)) else ""


KANA_ONLY = re.compile("[ぁ-ゖァ-ヺー・\\s、。！？!?]+")


def listed(text: str, names: list[dict]) -> set[str]:
    """The names on the list that stand in `text`."""
    there = plain(text)
    return {w for row in names for w in (row["name"], *re.split("[、,，/]", row.get("nick") or "")) if len(x := plain(w)) > 1 and x in there}


def plausible(heard: str, meant: str, reading: str, names: list[dict]) -> bool:
    """Whether what sounds like `heard` can have been `meant`, which sounds like `reading`.

    A name that is expected here may be mangled worse than other words. Readings that are not in kana cannot be
    compared, and are given the benefit of the doubt.
    """
    if not KANA_ONLY.fullmatch(heard) or not KANA_ONLY.fullmatch(reading):
        return True
    word, sound = bare(meant), bare(reading)
    ways = [sound]
    for row in names:
        known = readings(row)
        if word == row["name"] or any(word == w or apart(sound, r) < 0.1 for r, w in known):
            ways += [r for r, _ in known]  # who is called by the surname alone may be written down in full
    most = 0.45 if len(ways) > 1 and len(_morae(heard)) > 2 else 0.36
    return min(apart(bare(heard), w) for w in ways) <= most
