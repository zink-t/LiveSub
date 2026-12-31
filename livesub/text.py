"""Turning recognised text into subtitle lines: splitting, timing and junk filtering."""
from __future__ import annotations

import functools
import math
import re
from dataclasses import dataclass

import numpy as np

from .segmenter import FRAME_S, Segment

SENTENCE_END = "。！？!?…"
SOFT_BREAK = "、，,;；:："
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uff66-\uff9f]")


@dataclass
class Line:
    start: float
    end: float
    text: str
    lang: str = ""
    zh: str | None = None  # where hearing and translating are one step
    whole: str = ""  # the sentence that it is a part of


def in_sentences(lines: list[Line]) -> None:
    """Tells every line which sentence it is a part of."""
    parts = []
    for i, x in enumerate(lines):
        parts.append(x)
        if i + 1 == len(lines) or re.search(r"[。．.!！?？…]\W*$", x.text) or lines[i + 1].start - x.end > 1.5:
            whole = "".join(p.text for p in parts)
            for p in parts:
                p.whole = whole
            parts = []


def weight(text: str) -> float:
    """Rough speaking time of a text, in arbitrary units (one CJK character = 1)."""
    return sum(1.0 if CJK.match(c) else 0.38 if c.isalnum() else 0.15 for c in text) or 0.1


def split_text(text: str, limit: float = 26.0, merge: float = 5.0) -> list[str]:
    """Split at sentence ends, then at commas or spaces while a piece is wider than `limit`.

    A sentence shorter than `merge` shares a line with the next one; 0 keeps every sentence apart.
    """
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    # A full stop only ends a sentence when followed by a space, so "3.5" and "U.S.A" survive.
    parts = re.findall(rf".+?(?:[{SENTENCE_END}]+[」』”\"'）)]*|\.(?=\s)|$)\s*", text)
    out: list[str] = []
    for part in (p.strip() for p in parts):
        if not part:
            continue
        if out and weight(out[-1]) < merge and weight(out[-1]) + weight(part) <= limit:
            out[-1] = join(out[-1], part)
        else:
            out.append(part)
    final: list[str] = []
    for part in out:
        while weight(part) > limit:
            cut = _soft_cut(part, limit)
            if cut <= 0 or cut >= len(part):
                break
            final.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            final.append(part)
    return final


def join(a: str, b: str) -> str:
    return a + b if a and b and CJK.match(a[-1]) or a[-1:] in SENTENCE_END + SOFT_BREAK and CJK.match(b[:1] or " ") else f"{a} {b}"


KANA = re.compile(r"[\u3040-\u30ff]")
HAN = re.compile(r"[\u3400-\u9fff]")
HANGUL = re.compile(r"[\uac00-\ud7af]")


def tongue(text: str) -> str:
    """The language as far as the script gives it away: ja, ko, zh or nothing. A few characters of Chinese may as well be Japanese."""
    return "ja" if KANA.search(text) else "ko" if HANGUL.search(text) else "zh" if len(HAN.findall(text)) > 1 else ""


# Endings after which a Japanese speaker has usually finished a clause.
# Particles that belong to what follows: "...の | 遺体", "...と | みて".
DANGLING_JA = re.compile(r"[ぁ-んァ-ヶ一-龠々ー\d](の|と|って|という)$")
CLAUSE_JA = re.compile(r"(です|ます|ました|でした|ません|ね|よ|よね|から|けど|けれど|ので|のに|して|って|たら|んだ|った|かな)$")


# After these the noun or the verb is still to come that they belong to: 本当にあの | 子想い, お願いという | タイトル.
OPEN_JA = re.compile(r"((?<=[ぁ-んァ-ヶ一-龠々ー])(の|(?<!だ)な|という|っていう)|[こそあど]の|[こそあど]んな|ちょっと|もう|まだ|まあ|なんか|すごく|すごい|結構|ぜひ|とても|やっぱり|本当に|一緒に|みんな|皆さん)$")


# Words that say nothing without what stands before them: もらう|ため, 行った|とき
LEANS_JA = re.compile(r"\s*(ため|こと|とき|時(?![間代期計])|よう(?![やこ])|ところ|もの(?!す)|はず|わけ|つもり|ほう|方(?![法向面言])|くらい|ぐらい|みたい|らしい)")
# The same after て: 知って|もらう, 言って|くれて, っ|ていう
HELPS_JA = re.compile(r"\s*(もら|くれ|くださ|下さ|いただ|ほし|欲し|しま[うっい]|おき|み(た|て|る|よ)|い(る|た|て|ない|ま[すし])|いう|言う)")


def rests(text: str, after: str = "") -> float:
    """How well a Japanese speaker can be left after these words: 1 where a clause has ended, -1 where the next word is needed."""
    if OPEN_JA.search(text) or LEANS_JA.match(after) or text[-1:] in "てで" and HELPS_JA.match(after):
        return -1.0
    return 1.0 if CLAUSE_JA.search(text) and not text.endswith("って") else 0.0  # その大会って, or a verb: which one is hard to say


@functools.lru_cache(maxsize=4)
def _budoux(kind: str):
    import budoux

    return budoux.load_default_japanese_parser() if kind == "ja" else budoux.load_default_simplified_chinese_parser()


def phrase_ends(text: str) -> set[int]:
    """Character positions where a line may end without tearing a word apart."""
    if KANA.search(text) or HAN.search(text):
        ends, pos = set(), 0
        for phrase in _budoux("ja" if KANA.search(text) else "zh").parse(text):
            pos += len(phrase)
            ends.add(pos)
    else:
        ends = {m.end() for m in re.finditer(r"\s+", text)}
    return (ends | {i + 1 for i, c in enumerate(text) if c in SOFT_BREAK + SENTENCE_END}) - {0, len(text)}


def _script(ch: str) -> str:
    if "\u3040" <= ch <= "\u309f":
        return "hira"
    if "\u30a0" <= ch <= "\u30ff":
        return "kata"
    return "han" if HAN.match(ch) else "latin" if ch.isalnum() else "other"


def script_changes(text: str) -> set[int]:
    """Weaker break points inside long compounds: 学園|スクール, 2026|ときめき. A noun keeps its
    trailing hiragana, since that is an inflection or a particle."""
    kinds: list[str] = []
    for c in text:
        kinds.append(kinds[-1] if c == "ー" and kinds else _script(c))
    return {i for i in range(1, len(text)) if kinds[i] != kinds[i - 1] and not (kinds[i] == "hira" and kinds[i - 1] == "han")
            and text[i] not in "ー々ヶヵ" and text[i - 1] not in "ヶヵ" and "other" not in (kinds[i],)}


def best_cut(text: str, limit: float, pause: dict[int, float] | None = None) -> int:
    """Where to break an over-long text: at a phrase end, ideally at a comma, a clause end or an
    audible pause, and such that the pieces come out about equally long. 0 if it cannot be cut."""
    total = weight(text)
    target = total / max(2, math.ceil(total / limit))
    allowed = None if pause is None else pause.keys()
    ends = {i: 0.0 for i in phrase_ends(text)}
    if CJK.search(text):
        for i in script_changes(text):
            ends.setdefault(i, 7.0)
    if allowed is not None:
        ends = {i: c for i, c in ends.items() if i in allowed}
        if not any(weight(text[:i]) <= limit * 1.2 for i in ends):
            ends |= {i: 12.0 for i in allowed if i not in ends}  # better inside a word than off the screen
    acc, best, best_cost = 0.0, 0, float("inf")
    for i, ch in enumerate(text[:-1], 1):
        acc += weight(ch)
        if i not in ends:
            continue
        if acc > limit * 1.2 and best:
            break
        head = text[:i].rstrip()
        cost = abs(acc - target) / limit * 14 + ends[i]
        cost -= 9 if head[-1:] in SENTENCE_END else 6 if head[-1:] in SOFT_BREAK else 3 if CLAUSE_JA.search(head) else 0
        cost -= min((pause or {}).get(i, 0.0), 0.6) * 14
        if DANGLING_JA.search(head):
            cost += 5
        if min(acc, total - acc) < 4:
            cost += 8
        if cost < best_cost:
            best, best_cost = i, cost
    return best


def _soft_cut(text: str, limit: float) -> int:
    return best_cut(text, limit)


def longest_pause(seg: Segment) -> float:
    """Seconds of the longest silence between two voiced frames of the segment."""
    voiced = np.flatnonzero(seg.talk)
    return float((np.diff(voiced).max() - 1) * FRAME_S) if len(voiced) > 1 else 0.0


def time_lines(texts: list[str], seg: Segment, lang: str) -> list[Line]:
    """Give each text its own time span, for recognisers that return no timestamps.

    Length is spread over the voiced frames only, so a two-second pause inside the segment
    does not push later lines out of place; each boundary then moves to the nearest pause.
    """
    if not texts:
        return []
    n = len(texts)
    probs = seg.probs if len(seg.probs) else np.ones(max(1, int((seg.end - seg.audio_start) / FRAME_S)), np.float32)
    voiced = (seg.talk if len(seg.probs) else probs >= 0.35).astype(np.float64)
    if voiced.sum() < n * 3:
        voiced = np.ones(len(probs))
    spoken = np.cumsum(voiced)
    smooth = np.convolve(probs, np.ones(3) / 3, "same")
    weights = np.array([weight(t) for t in texts])
    share = np.cumsum(weights) / weights.sum() * spoken[-1]
    radius = int(0.9 / FRAME_S)

    cuts = [0]
    for i in range(n - 1):
        want = int(np.searchsorted(spoken, share[i]))
        lo = max(cuts[-1] + 6, want - radius)
        hi = min(len(probs) - 6 * (n - 1 - i), want + radius)
        if hi - lo >= 3:
            dist = np.abs(np.arange(lo, hi) - want) * FRAME_S
            want = lo + int(np.argmin(smooth[lo:hi] + dist * 0.35))
        cuts.append(max(cuts[-1] + 1, min(want, len(probs) - 1)))
    cuts.append(len(probs))

    lines = []
    for i, text in enumerate(texts):
        a, b = cuts[i], max(cuts[i] + 1, cuts[i + 1])
        hits = np.flatnonzero(voiced[a:b])
        if len(hits):
            a, b = a + int(hits[0]), a + int(hits[-1]) + 1
        start = seg.audio_start + a * FRAME_S
        end = max(seg.audio_start + b * FRAME_S, start + 0.3)
        lines.append(Line(start, end, text, lang))
    return lines


def _in_order(rows: list[tuple[float | None, str]], seconds: float) -> list[tuple[float, str]]:
    """The same with a time for each, or nothing if the times are not to be trusted."""
    known = [t for t, _ in rows if t is not None]
    back = sum(b < a - 0.5 for a, b in zip(known, known[1:]))
    if len(known) < 0.7 * len(rows) or known[-1] > seconds + 1 or back > 0.1 * len(known) or len(known) > 2 and known[-1] - known[0] < 0.1 * len(known):
        return []
    out: list[tuple[float, str]] = []
    for t, text in rows:
        least = out[-1][0] if out else 0.0
        out.append((max(least, t if t is not None else least + weight(out[-1][1]) / 7 if out else 0.0), text))
    return out


def _onset(t: float, talk: np.ndarray, begins: np.ndarray) -> int:
    """The frame at which somebody starts to speak about `t` seconds into the clip, or else that moment itself."""
    at = min(max(0, round(t / FRAME_S)), len(talk) - 1)
    near = begins[np.abs(begins - at) * FRAME_S <= 0.25]
    if len(near):
        return int(near[np.abs(near - at).argmin()])
    later = np.flatnonzero(talk[at : at + round(1.5 / FRAME_S)])
    return at + int(later[0]) if len(later) else at


HUM = re.compile(r"(?:う*ん+|う+|あ+|お+|は+|へ+え*|ほ+う?|ふ+ん*|ええ+|わ+あ*|m+h*m*|u+h+|huh|u+m+|h+m+|a+h+|o+h+|음+|으음|어+|아+|응+|嗯+|啊+|哦+|呃+|噢+|唔+)+", re.I)


def is_hum(text: str) -> bool:
    """Whether somebody makes a mere sound, mostly to show that he is listening: うん、うん。 As a question it says something."""
    letters = re.sub(r"[\W_ー〜～っッぁぅぉァゥォ]+", "", text)
    letters = "".join(chr(ord(c) - 96) if "ァ" <= c <= "ン" else c for c in letters)
    return text.rstrip()[-1:] not in "？?" and letters != "ううん" and bool(HUM.fullmatch(letters))  # that one means no


def _telling(rows: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """The same without the sounds that listeners make while others talk. Each would take the place of what is said.
    One that answers a question stays, and so does one that is heard by itself."""
    words = [(t, t + weight(text) / 6) for t, text in rows if not is_hum(text)]
    out: list[tuple[float, str]] = []
    last = (-10.0, "")
    for t, text in rows:
        answers = last[1].rstrip()[-1:] in ("？", "?") and t - last[0] < 4
        last = (t, text)
        if is_hum(text) and (out and is_hum(out[-1][1]) or not answers and any(a - 1.5 < t < b + 1.5 for a, b in words)):
            continue
        out.append((t, text))
    return out


def place(rows: list[tuple[float | None, str]], seg: Segment, lang: str, limit: float = 26.0) -> list[Line]:
    """Lines from what a model heard and when, by its account, each utterance began, in seconds of the clip.

    Only one line is on screen at a time. What people say in quick succession therefore shares one as long as it fits,
    or nobody could read any of it.
    """
    talk = seg.talk if len(seg.probs) else np.ones(max(1, round((seg.end - seg.audio_start) / FRAME_S)), bool)
    timed = _in_order(rows, len(talk) * FRAME_S) if rows else []
    if not timed:
        return time_lines([x for _, text in rows for x in split_text(text)], seg, lang)
    timed = _telling(timed)

    def part(a: int, b: int) -> Segment:
        start, end = (seg.audio_start + x * FRAME_S for x in (a, b))
        return Segment(start, end, seg.audio[:0], start, talk[a:b].astype(np.float32))

    begins = np.array([i for i in np.flatnonzero(talk) if not talk[max(0, i - 3) : i].any()], int)
    starts = np.maximum.accumulate([_onset(t, talk, begins) for t, _ in timed]).tolist() if timed else []
    spoken = np.concatenate([[0], np.cumsum(talk)]) * FRAME_S
    pieces: list[tuple[int, str]] = []
    for k, (at, (_, text)) in enumerate(zip(starts, timed)):
        size = weight(text)
        if size <= limit:
            pieces.append((at, text))
            continue
        # Others put in a word while somebody talks at length. He has finished when a line begins late enough for all of it to have been said.
        until = next((b for b in starts[k + 1 :] if spoken[b] - spoken[at] >= size / 11), len(talk))
        until = max(at + 1, min(until, at + _most(size)))
        pieces += [(round((x.start - seg.audio_start) / FRAME_S), x.text) for x in time_lines(split_text(text, limit), part(at, until), lang)]
    groups: list[tuple[int, str]] = []
    for at, text in sorted(pieces, key=lambda x: x[0]):
        if groups:
            since, said = groups[-1]
            sizes = weight(said), weight(text)
            # As long as it takes to read a translation, which has about two thirds of the letters.
            if (at - since) * FRAME_S < 0.7 + 0.07 * sizes[0] and sum(sizes) <= limit + (6 if min(sizes) <= 6 else 0):
                groups[-1] = (since, join(said, text) if said[-1] in SENTENCE_END + SOFT_BREAK + "." else f"{said} {text}")
                continue
            at = max(at, since + 1)
        groups.append((at, text))
    lines: list[Line] = []
    for (at, text), (until, _) in zip(groups, [*groups[1:], (len(talk), "")]):
        lines += time_lines([text], part(at, max(at + 1, min(until, at + _most(weight(text))))), lang)
    return lines


def _most(size: float) -> int:
    """The frames that a text of this weight takes at most. Only singers are slower, and in noise it does not show when somebody has finished."""
    return round((1.2 + size / 3) / FRAME_S)


def tighten(lines: list[Line], seg: Segment) -> list[Line]:
    """Trim silence from line edges.

    Whisper counts the pause before a word as part of it, which makes lines appear early.
    """
    voiced = np.flatnonzero(seg.talk)
    if not len(voiced):
        return lines
    times = seg.audio_start + voiced * FRAME_S
    for line in lines:
        inside = times[(times >= line.start - 0.01) & (times < line.end)]
        if len(inside):
            line.start = max(line.start, min(float(inside[0]) - 0.03, line.start + 1.2))
            line.end = max(line.start + 0.3, min(line.end, float(inside[-1]) + FRAME_S + 0.1))
    return lines


def _torn(text: str, rest: str) -> bool:
    """Whether a break here would split a word in kana. A drawn-out word can be timed as if it paused inside: は|ーい."""
    if not (KANA.match(text[-1:]) and KANA.match(rest[:1])):
        return False
    if rest[0] in "ーぁぃぅぇぉっゃゅょァィゥェォッャュョ":  # never begin a word
        return True
    return not CLAUSE_JA.search(text) and len(text) not in phrase_ends(text + rest) | script_changes(text + rest)


def group_words(words: list[tuple[float, float, str]], lang: str, limit: float = 26.0) -> list[Line]:
    """Build lines from word timestamps. `words` are (start, end, text) on the global timeline."""
    lines: list[Line] = []

    def emit(chunk):
        text = "".join(w[2] for w in chunk)
        if weight(text) > limit:
            pause, pos = {}, 0
            for w, following in zip(chunk, chunk[1:]):
                pos += len(w[2])
                pause[pos] = max(0.0, following[0] - w[1])
            cut = best_cut(text, limit, pause)
            if cut:
                pos = n = 0
                while pos < cut:
                    pos += len(chunk[n][2])
                    n += 1
                emit(chunk[:n])
                emit(chunk[n:])
                return
        if text.strip():
            text = re.sub(r"(?<=[。！？、，…]) +", "", text.strip())
            lines.append(Line(chunk[0][0], max(chunk[-1][1], chunk[0][0] + 0.2), text, lang))

    cur: list[tuple[float, float, str]] = []
    for i, word in enumerate(words):
        if cur:
            gap = word[0] - cur[-1][1]
            text = "".join(w[2] for w in cur)
            tail = text.rstrip()[-1:]
            ended = tail in SENTENCE_END or tail == "." and word[2].startswith(" ")
            split = gap > 0.8 and (gap > 2 or not _torn(text, "".join(w[2] for w in words[i : i + 12])))
            if split or ended and (weight(text) >= 5 or gap > 0.3):
                emit(cur)
                cur = []
        cur.append(word)
    if cur:
        emit(cur)
    return lines


# Phrases speech models are known to invent over music or silence (subtitle credits in their training data).
JUNK = [
    re.compile(p, re.I)
    for p in (
        r"amara\.org|DimaTorzok",
        r"^\W*(Субтитры|Редактор субтитров|Продолжение следует).{0,40}$",
        r"字幕(由|志愿者|製作|制作|提供).{0,16}$",
        r"请不吝点赞.*订阅",
        r"請不吝點贊.*訂閱",
        r"明镜与点点|明鏡與點點",
        r"^(中文字幕|字幕by).{0,12}$",
        r"^\W*字幕(を|の)?ご?(視聴|清聴).{0,24}$",  # nobody says that of subtitles
        r"^\W*字幕(作成|制作)者?(\W+字幕(作成|制作)者?)*\W*$",
        r"^\W*字幕(作成|制作)者\W+\S{1,12}\W*$",
        r"Instagram\W+Twitter|Sound Hodori",
        r"^\W*[〔〈][^〕〉]{1,8}[〕〉]\W*$",
        r"^\W*(制作|作詞|作词|作曲|編曲|编曲)\s*[:：]\s*\S{1,12}\W*$",
        r"^\W*(subtitles? by|transcribed by|captions? by).{0,40}$",
        r"^\W*[ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮー]+\W*$",  # small kana by themselves are no word
        r"^\W*[をにのもとてが-ぢづ-どば-ぽヲニノモトテガ-ヂヅ-ドバ-ポ]\W*$",  # nor is the last sound of one
        r"^\W*(?!(\S)(\s+\1)+\W*$)([ァ-ヴ]\s+){7,}[ァ-ヴ]\W*$",  # ド ノ ノ ノ ネ ノ ノ ノ: what it made of a noise. Not ラ ラ ラ
        r"^\W*$",
    )
]
SUSPECT = [
    re.compile(p, re.I)
    for p in (
        r"^(ご|字幕)(視聴|清聴)(いただき)?ありがとうございま(した|す)[。!！]?$",
        r"^(最後まで)?(ご視聴|見て)いただき(、)?ありがとうございま(した|す)[。!！]?$",
        r"^チャンネル登録.*(お願い|よろしく).*$",
        r"^(作詞|作曲|編曲)(\W*(作詞|作曲|編曲|初音ミク))*\W*$|^\W*初音ミク\W*$",
        r"^(\S{2,12}?) ?\1 ?\1…$",  # a loop, already shortened
        r"^\W*thank(s| you)( so much| very much)? for watching\W*$",
        r"^\W*(please )?(like and )?subscribe.*$",
        r"^시청해\s?주셔서 감사합니다\W*$",
        r"^(谢谢|感谢)(大家)?(的)?(观看|收看)\W*$",
    )
]
# What they say of nothing but music, and people say as well. In 3.7 hours of a concert, with pieces of 5 seconds, Whisper wrote 101 times
# おめでとうございます. One of these had a voice in it, and nobody had said it once.
POLITE = re.compile(r"^\W*(おめでとうございます|エンディング|終わり|お疲れ(様|さま)でした|ごちそうさまでした|ごきげんよう|(ごきげんよう\W*)?また(見てね|お会いしましょう))\W*$")


def is_junk(text: str, confident: bool = True, voice: bool = True) -> bool:
    """`confident` is False when the recogniser itself doubted that anyone was speaking, `voice` when none was detected."""
    t = text.strip()
    return any(p.search(t) for p in JUNK) or (not confident and any(p.search(t) for p in SUSPECT)) or (not voice and bool(POLITE.search(t)))


def too_fast(text: str, seconds: float) -> bool:
    """Whether nobody could have said this in that time. Sentences invented for the end of a cheer are
    squeezed into its last moment."""
    return weight(text) >= 5 and weight(text) > 20 * max(seconds, 0.05)


def squash_repeats(text: str) -> str:
    """'ああああああああ' -> 'ああああ…' and 'no no no no no no' -> 'no no no…'."""
    text = text.replace("\ufffd", "")
    text = re.sub(r"(.)\1{6,}", lambda m: m.group(1) * 4 + "…", text)
    return re.sub(r"(.{2,24}?)(?:\s*\1){4,}", lambda m: (m.group(1) + (" " if m.group(1).isascii() else "")) * 2 + m.group(1) + "…", text)


def drop_loops(lines: list[Line]) -> list[Line]:
    """Laughter and music can send a recogniser into a loop. Remove what it produced there."""
    out: list[Line] = []
    i = 0
    while i < len(lines):
        j = i
        key = re.sub(r"\W", "", lines[i].text)
        while j < len(lines) and re.sub(r"\W", "", lines[j].text) == key:
            j += 1
        looped = re.fullmatch(r"(.{1,3}?)\1{2,}", key) and lines[i].text.rstrip().endswith("…")
        if not (looped and j - i >= 2):
            keep = lines[i:j] if j - i < 3 else lines[i : i + 1]
            out += keep
        i = j
    return out


def replace_words(text: str, fixes: dict[str, str]) -> str:
    """Puts in the right words. Words in Latin letters are only replaced as a whole ("art" is not in "start")."""
    for heard in sorted(fixes, key=len, reverse=True):
        left = r"(?<![A-Za-z0-9])" if heard[:1].isascii() else ""
        right = r"(?![A-Za-z0-9])" if heard[-1:].isascii() else ""
        text = re.sub(left + re.escape(heard) + right, lambda _: fixes[heard], text)
    return text
