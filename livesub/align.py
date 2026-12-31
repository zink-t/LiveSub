"""Finds out which moment of a programme a web page is showing, by the sound that it plays.

When the subtitles are drawn over the page of the site, the picture there has a clock of its own. In a recording that is mostly the
time of the recording, but in a live stream it can be anything. So the page records some seconds of what it plays, and here they are
looked for in the sound that ffmpeg has read. The two went different ways, through other qualities and other servers, so they are
never the same numbers, but the waves still fit.
"""
from __future__ import annotations

from collections import deque

import numpy as np

RATE = 8000  # samples a second of what is compared. Voices need no more
KEEP = 240.0  # seconds of the programme that are kept
LEAST = 1.5  # seconds of sound that are enough to be found
FITS = 0.3  # how much alike the waves have to be, from 0 to 1. The right moment gets 0.6 and more, any other 0.12 at the most
CLEARLY = 0.8  # another place that fits this much of it as well means that the sound repeats itself, such as music that is waited with
APART = 0.05  # seconds within which it counts as the same place
QUIET = 0.0001  # sound below this says nothing


def _bright(x: np.ndarray) -> np.ndarray:
    """Without the low tones, which are so much louder than everything else, and look alike everywhere."""
    return np.append(x[:1] * 0, x[1:] - 0.95 * x[:-1])


def find(whole: np.ndarray, piece: np.ndarray) -> tuple[int, float, float] | None:
    """Where the piece begins in the whole, how much it is alike there, from 0 to 1, and how much it is in the next best place."""
    n = len(piece)
    if n < LEAST * RATE or len(whole) < n:
        return None
    whole, piece = _bright(whole.astype(np.float32)), _bright(piece.astype(np.float32))
    loud = float(np.sqrt(np.sum(piece * piece)))
    if loud < QUIET * np.sqrt(n):
        return None
    size = 1 << int(len(whole) + n - 1).bit_length()
    match = np.fft.irfft(np.fft.rfft(whole, size) * np.conj(np.fft.rfft(piece, size)), size)[: len(whole) - n + 1]
    total = np.concatenate([[0.0], np.cumsum(whole.astype(np.float64) ** 2)])
    there = np.sqrt(np.maximum(total[n:] - total[:-n], (QUIET * np.sqrt(n)) ** 2))
    score = match / (there * loud)
    at = int(np.argmax(score))
    best, near = float(score[at]), round(APART * RATE)
    score[max(0, at - near) : at + near + 1] = 0
    return at, best, float(score.max())


class Tape:
    """The last minutes of the programme."""

    def __init__(self):
        self.parts: deque[tuple[float, np.ndarray]] = deque()  # when each begins, and its samples at twice the rate

    def clear(self) -> None:
        self.parts.clear()

    def add(self, start: float, pcm: np.ndarray) -> None:
        self.parts.append((start, np.round(pcm * 32767).astype(np.int16)))
        while self.parts and self.parts[0][0] < start - KEEP:
            self.parts.popleft()

    def when(self, piece: np.ndarray) -> float | None:
        """At which moment of the programme this piece ends, if it can be told for sure."""
        parts = list(self.parts)
        if not parts:
            return None
        sound = np.concatenate([x for _, x in parts])
        sound = sound[: len(sound) & ~1].reshape(-1, 2).mean(axis=1) / 32768
        if (found := find(sound, piece)) is None:
            return None
        at, best, other = found
        if best < FITS or other > CLEARLY * best:
            return None
        # Parts follow each other without a gap, except where the stream was lost for a moment.
        sample, last = 2 * (at + len(piece)), parts[0]
        for start, x in parts:
            if sample <= len(x):
                return start + sample / (2 * RATE)
            sample -= len(x)
            last = (start, x)
        return last[0] + len(last[1]) / (2 * RATE)
