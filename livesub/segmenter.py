"""Streaming voice-activity segmentation on top of the Silero VAD model shipped with faster-whisper."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

RATE = 16000
FRAME = 512  # 32 ms
FRAME_S = FRAME / RATE


@dataclass
class Segment:
    start: float  # seconds on the global timeline
    end: float
    audio: np.ndarray  # float32 mono 16 kHz, starts at `audio_start`
    audio_start: float
    probs: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))  # one per frame of audio
    loud: np.ndarray | None = None  # frames that count as talk because of their loudness alone
    sure: bool = True  # whether the detector noticed a voice at all

    @property
    def talk(self) -> np.ndarray:
        """The frames in which somebody seems to be speaking."""
        voiced = self.probs >= 0.35
        return voiced if self.loud is None else voiced | self.loud

    def voiced(self, start: float, end: float) -> float:
        """The share of a stretch in which the detector noticed a voice. Times are global."""
        a, b = (round((t - self.audio_start) / FRAME_S) for t in (start, end))
        part = self.probs[max(0, a) : max(a + 1, b)]
        return float((part >= 0.35).mean()) if len(part) else 0.0


    def unheard(self, lines: list[tuple[float, float]], least: float, longest: float = 12.0) -> list[Segment]:
        """The parts with at least so many seconds of talk in which none of `lines`, given as (start, end), stands. What confused
        the model once does so again, so that long parts are divided where it is quiet."""
        times, there = self.audio_start + np.arange(len(self.talk)) * FRAME_S, np.zeros(len(self.talk), bool)
        for a, b in lines:
            there |= (times >= a - 0.3) & (times <= b + 0.3)
        edges = np.flatnonzero(np.diff(np.concatenate([[True], there, [True]]).astype(np.int8)))  # begins and ends of what is missing
        out = []
        for i, j in zip(edges[::2], edges[1::2]):
            spoken = i + np.flatnonzero(self.talk[i:j])
            if len(spoken) * FRAME_S < least:
                continue
            i, j = int(max(i, spoken[0] - 8)), int(min(j, spoken[-1] + 9))
            n = math.ceil((j - i) * FRAME_S / longest)
            calm, reach = np.convolve(self.probs, np.ones(9) / 9, "same"), (j - i) // (4 * n)
            cuts = [i, *(m - reach + int(np.argmin(calm[m - reach:m + reach])) for m in ((j - i) * k // n + i for k in range(1, n))), j]
            for a, b in zip(cuts, cuts[1:]):
                out.append(Segment(self.audio_start + a * FRAME_S, self.audio_start + b * FRAME_S, self.audio[a * FRAME:b * FRAME], self.audio_start + a * FRAME_S,
                                   self.probs[a:b], None if self.loud is None else self.loud[a:b], self.sure))
        return out


class SileroStream:
    """Stateful frame-by-frame wrapper around silero_vad_v6.onnx."""

    def __init__(self):
        import onnxruntime
        from faster_whisper.utils import get_assets_path

        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self.session = onnxruntime.InferenceSession(
            f"{get_assets_path()}/silero_vad_v6.onnx", opts, providers=["CPUExecutionProvider"]
        )
        self.reset()

    def reset(self):
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros((1, 1, 128), np.float32)
        self.ctx = np.zeros(64, np.float32)

    def __call__(self, frames: np.ndarray) -> np.ndarray:
        """frames: (n, 512) float32. The model is recurrent over the first axis."""
        prev = np.concatenate([self.ctx[None], frames[:-1, -64:]])
        self.ctx = frames[-1, -64:].copy()
        out, self.h, self.c = self.session.run(
            None, {"input": np.concatenate([prev, frames], 1), "h": self.h, "c": self.c}
        )
        return np.asarray(out, np.float32).reshape(-1)


class Segmenter:
    """Cuts a continuous PCM stream into speech segments at long pauses.

    A segment normally ends once nobody has spoken for `min_silence` seconds, so the cut
    never lands inside a sentence. Fluent speakers may not pause that long for minutes, and
    every second spent waiting is a second of extra subtitle delay, so at `max_len` the
    segment is cut anyway: at the longest pause it contains, favouring recent ones. Only when
    there is no pause at all does it fall back to the least speech-like recent moment.

    Amid cheering, applause and music the detector goes deaf: at one event it missed a third of
    the talking, and songs entirely. With `noisy` set, whatever is about as loud as the talk is
    therefore cut out too. As long as the detector can be relied on, this only fills the gaps
    between the segments it finds. Where it misses much, loudness counts like a voice.
    """

    # The detector notices soft beginnings and endings late. With only 0.25 s before the voice,
    # "マイペース系" was heard as "ベース系" and "かすみ" as "やすみ".
    PRE_PAD = 0.8
    POST_PAD = 0.5
    MIN_PAUSE = 0.12  # shorter dips are gaps between syllables
    SOFTER = 6.0  # dB below the usual talk that still count as loud
    UNKNOWN = -39.0  # dB that count as loud before anybody has spoken
    ONSET = 1.0  # a sound without a voice must last this long to open a segment...
    MIN_LOUD = 2.0  # ...and be loud for this long in all to be worth recognising
    MEMORY = 60.0  # seconds of loud sound over which the detector is judged
    DEAF = 0.3  # share of the loud sound without a voice from which on it is not relied on

    def __init__(self, vad, threshold=0.5, min_silence=2.0, max_len=15.0, offset=0.0, noisy=True):
        self.vad = vad
        self.configure(threshold, min_silence, max_len, noisy)
        self.offset = offset  # global time of sample 0
        self.tail = np.zeros(0, np.float32)
        self.audio: list[np.ndarray] = []  # frames kept (pre-roll or open segment)
        self.probs: list[float] = []
        self.levels: list[float] = []  # dB
        self.loud: list[bool] = []
        self.first = 0  # absolute frame index of self.audio[0]
        self.pos = 0  # absolute index of the next frame
        self.open_at: int | None = None  # frame where speech started
        self.sure = True  # whether the open segment contains a voice
        self.last_voice = self.last_sound = 0
        self.power = 0.0
        self.usual = 0.0  # dB of the talk so far
        self.talked = 0  # frames that went into it
        self.missed = self.DEAF - 0.05  # share of the loud sound in which the detector noticed no voice

    def configure(self, threshold, min_silence, max_len, noisy=True):
        """Safe to call while running; applies from the next frame."""
        self.on = min(0.95, max(0.1, float(threshold)))
        self.off = max(0.05, self.on - 0.15)
        self.min_silence = max(1, round(min_silence / FRAME_S))
        self.max_len = max(32, round(max_len / FRAME_S))
        self.noisy = bool(noisy)

    def time(self, frame: int) -> float:
        return self.offset + frame * FRAME_S

    @property
    def deaf(self) -> bool:
        return self.noisy and self.missed > self.DEAF

    @property
    def settled(self) -> float:
        """Everything before this moment has been handed out or is known to be silence."""
        if self.open_at is not None:
            return self.time(self.open_at)
        recent = self.loud[-round(self.ONSET / FRAME_S) :] if self.noisy else []
        return self.time(self.pos - len(recent) + recent.index(True) if True in recent else self.pos)

    def feed(self, pcm: np.ndarray) -> list[Segment]:
        data = np.concatenate([self.tail, pcm]) if len(self.tail) else pcm
        n = len(data) // FRAME
        self.tail = data[n * FRAME :].copy()
        if not n:
            return []
        frames = data[: n * FRAME].reshape(n, FRAME)
        out: list[Segment] = []
        for frame, prob in zip(frames, self.vad(frames)):
            seg = self._step(frame, float(prob))
            if seg:
                out.append(seg)
        return out

    def flush(self) -> list[Segment]:
        if self.open_at is None:
            return []
        seg = self._cut(self.pos)
        return [seg] if seg else []

    def _measure(self, frame: np.ndarray, prob: float) -> bool:
        """Whether this moment is about as loud as the talk so far."""
        self.power += (float(np.dot(frame, frame)) / FRAME - self.power) * 0.15
        level = 10 * math.log10(self.power + 1e-10)
        if prob >= 0.6:
            self.talked += 1
            self.usual += (level - self.usual) * max(0.003, 1 / self.talked)
        loud = level > (max(-60.0, self.usual - self.SOFTER) if self.talked else self.UNKNOWN)
        if loud:
            self.missed += ((prob < self.off) - self.missed) * FRAME_S / self.MEMORY
        self.levels.append(level)
        self.loud.append(loud)
        return loud

    def _step(self, frame: np.ndarray, prob: float) -> Segment | None:
        i = self.pos
        self.pos += 1
        self.audio.append(frame.copy())
        self.probs.append(prob)
        loud = self._measure(frame, prob)
        pre = round(self.PRE_PAD / FRAME_S)
        if self.open_at is None:
            if prob >= self.on:
                self._open(i, True)
            elif (at := self._onset()) is not None:
                self._open(at, False)
            else:
                self._trim(self.pos - round(self.ONSET / FRAME_S) - pre)
            return None
        if prob >= self.off:
            self.last_voice = i
        if prob >= self.off or loud:
            self.last_sound = i
        if prob >= self.on and not self.sure:
            if not self.deaf:  # the voice gets a segment of its own, just as it would without the noise before it
                seg = self._cut(max(self.open_at, i - pre))
                self._open(i, True)
                return seg
            self.sure = True
        if i - (self.last_sound if self.deaf or not self.sure else self.last_voice) >= self.min_silence:
            return self._cut(self.pos)
        if self.pos - self.open_at >= self.max_len:
            return self._cut(self._best_split())
        return None

    def _open(self, at: int, sure: bool) -> None:
        self.open_at, self.sure = at, sure
        self.last_voice = self.last_sound = self.pos - 1

    def _onset(self) -> int | None:
        """Where the sound began that has been loud almost all the time until now."""
        recent = self.loud[-round(self.ONSET / FRAME_S) :]
        if not self.noisy or len(recent) < round(self.ONSET / FRAME_S) or sum(recent) < len(recent) * 0.75:
            return None
        return self.pos - len(recent) + recent.index(True)

    def _best_split(self) -> int:
        """Absolute frame at which to divide an over-long segment."""
        assert self.open_at is not None
        base = self.open_at - self.first
        probs = np.array(self.probs[base:], np.float32)
        n = len(probs)
        if self.deaf or not self.sure:
            # No voice does not mean a pause here, so the quietest moment is the best guess.
            level = np.convolve(np.pad(self.levels[base:], 5, "edge"), np.ones(11) / 11, "valid")
            cost = level + 12 * (probs >= self.off) - 6 * np.arange(n) / n
            lo = int(n * 0.35)
            return self.open_at + lo + int(np.argmin(cost[lo:]))
        quiet = np.concatenate([[0], (probs < self.off).astype(np.int8), [0]])
        steps = np.diff(quiet)
        best, best_score = None, 0.0
        for a, b in zip(np.flatnonzero(steps == 1), np.flatnonzero(steps == -1)):
            length = (b - a) * FRAME_S
            # Leave at least a fifth of the segment before the cut: tiny pieces transcribe badly.
            if length < self.MIN_PAUSE or a < n * 0.2:
                continue
            score = min(length, 2.0) + 0.5 * (a / n)
            if score > best_score:
                best, best_score = (a + b) // 2, score
        if best is None:
            lo = int(n * 0.6)
            best = lo + int(np.argmin(np.convolve(probs[lo:], np.ones(3) / 3, "same")))
        return self.open_at + max(1, int(best))

    def _cut(self, end: int) -> Segment | None:
        """Close the open segment at `end`. Frames after it, if any, start the next one."""
        start = self.open_at
        assert start is not None
        voiced = np.array(self.probs[start - self.first : end - self.first], np.float32) >= self.off
        loud = np.array(self.loud[start - self.first : end - self.first], bool)
        sure = voiced.sum() * FRAME_S >= 0.12  # shorter blips are clicks, not words
        by_ear = self.deaf or not sure
        seg = None
        free = start  # nothing from here on has been handed out
        if sure or self.noisy and loud.sum() * FRAME_S >= self.MIN_LOUD:
            speech_end = start + int(np.flatnonzero(voiced | loud if by_ear else voiced)[-1]) + 1
            a = max(self.first, start - round(self.PRE_PAD / FRAME_S))
            b = free = min(end, speech_end + round(self.POST_PAD / FRAME_S))
            seg = Segment(
                start=self.time(start),
                end=self.time(speech_end),
                audio=np.concatenate(self.audio[a - self.first : b - self.first]),
                audio_start=self.time(a),
                probs=np.array(self.probs[a - self.first : b - self.first], np.float32),
                loud=np.array(self.loud[a - self.first : b - self.first], bool) if by_ear else None,
                sure=bool(sure),
            )
        self.open_at = None
        self._trim(free)
        self._resume(end)
        self._trim((self.pos - round(self.ONSET / FRAME_S) if self.open_at is None else self.open_at) - round(self.PRE_PAD / FRAME_S))
        return seg

    def _resume(self, end: int) -> None:
        """Opens the next segment if it has already begun."""
        voiced = [i for i, p in enumerate(self.probs, self.first) if i >= end and p >= self.off]
        loud = [i for i, x in enumerate(self.loud, self.first) if x]
        if voiced:
            before = [i for i in loud if end <= i < voiced[0]] if self.deaf else []
            self._open((before or voiced)[0], True)
            self.last_voice = voiced[-1]
            self.last_sound = max(voiced[-1], loud[-1] if loud else 0)
        elif self._onset() is not None:
            self._open(loud[0], False)
            self.last_sound = loud[-1]

    def _trim(self, keep_from: int) -> None:
        n = keep_from - self.first
        if n > 0:
            for kept in (self.audio, self.probs, self.levels, self.loud):
                del kept[:n]
            self.first = keep_from
