"""How far behind the live moment a live stream is shown, so that every subtitle is there when its words are spoken.

The delay is made of what one sentence takes: hearing enough of it, recognising it, translating it, and something to spare. "near"
gives a sentence just as long as it needs to be understood and goes as close as that allows. "calm" has a fixed total, and all that
the engines leave of it goes into longer sentences. Neither can go below what the picture itself needs to arrive.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path

from .config import RUNTIME, TOTAL

log = logging.getLogger("livesub.pace")

# Usual seconds that an engine takes for one piece, until it has been measured here.
EARS = {"local": 1.1, "local large-v3-turbo": 0.3, "elevenlabs": 0.8, "openai": 0.7, "deepseek": 1.1, "gemini": 4.6, "gemini gemini-helium": 1.8, "codex": 4.2, "agy": 6.3}
PENS = {"none": 0.0, "plamo": 0.5, "deepseek": 1.1, "agy": 2.5, "gemini": 1.7, "openai": 2.2, "codex": 2.5}
ALONG = {"codex": 5.6, "agy": 8.5}  # both in one step
UNKNOWN = 3.0  # for a service that somebody has added
# Those figures were measured where a service was this many seconds away and back. A piece of sound does not go out all at once, so
# distance counts several times there. What runs on this computer is compared with the computer of the tests instead.
HERE = {"openai": 0.13, "elevenlabs": 0.115, "deepseek": 0.26, "gemini": 0.016, "local": 1.0, "plamo": 1.0}
TRIPS = {"ear": 3, "along": 3, "pen": 1}
NEAR = {"codex": "openai", "agy": "gemini"}  # command lines that talk to the same company
# Seconds of speech that are heard at once, and seconds to spare. With three seconds instead of five, sentences come out in shreds
# that nobody can translate well: four marks less in our tests, for two seconds. Beyond five there is little to gain.
WORDS = {"near": 5.0, "calm": 5.0}
SPARE = {"near": 0.5, "calm": 1.5}
LONGEST = {"near": 10.0, "calm": 15.0}
AFTER = 3.0  # with a stream that comes in pieces, the last seconds of a piece have to wait for the next one to be understood
MOST = 90.0  # recognition further behind than this skips ahead
KEEP = 200  # streams whose delay is remembered
FILE = RUNTIME / "pace.json"


@dataclass(frozen=True)
class Pace:
    words: float  # seconds that speech may wait before it has to be recognised
    ear: float
    pen: float
    delay: float  # of the picture behind the live moment
    held: bool = False  # the picture could not come any sooner, whatever the engines do

    @property
    def spare(self) -> float:
        return self.delay - self.words - self.ear - self.pen


def pace(mode: str, ear: float, pen: float, picture: float, total: float = 15.0, late: float = 0.0, gap: float = 0.0, again: bool = True) -> Pace:
    """`picture`: the delay below which it would stop again and again. `late`: how late subtitles have really been, if that is known.
    `gap`: seconds between two pieces of the stream. An engine that cannot hear everything `again` has to wait for the end of the
    sentence, which may be in the next one."""
    spent, spare, total = ear + pen, SPARE[mode], min(TOTAL[1], max(TOTAL[0], total))
    least = max(WORDS[mode], gap + AFTER if again and gap >= 1 else 0.0 if again else WORDS["near"] + gap) + spent + spare
    base = max(least, picture, total if mode == "calm" else 0.0)
    words = min(LONGEST[mode], base - spent - spare)
    # What is late in spite of all this moves the picture only. Longer sentences would make it later still.
    delay = min(MOST, max(base, late + 0.3 if late else 0.0))
    return Pace(words, ear, pen, math.ceil(delay * 2 - 0.1) / 2, picture > max(least, total if mode == "calm" else 0.0))


class Picture:
    """The smallest delay at which the picture of a stream does not stop, as far as experience goes: after a stop there is a second more
    of it, and once it has gone well for a while, half a second less, again and again. What stops twice is left alone for longer."""
    HOLD, STEP, LONG = 180.0, 30.0, 1800.0

    def __init__(self, known: float = 0.0, now: float | None = None):
        self.known, self.since, self.hold, self.stops = known, time.time() if now is None else now, 60.0, 0

    def stopped(self, delay: float, now: float) -> None:
        if self.stops and now - self.since < 5:  # still the same one
            return
        again, known = self.stops and now - self.since < 900, max(self.least(now), delay) + 1
        self.hold = min(self.LONG, self.hold * 2) if again else self.HOLD
        self.known, self.since, self.stops = min(20.0, known), now, self.stops + 1

    def least(self, now: float) -> float:
        return max(0.0, self.known - 0.5 * max(0, (now - self.since - self.hold) // self.STEP + 1)) if self.known else 0.0


class Memory:
    """What was found out earlier: the delay of each stream, and how fast the engines are on this computer. Streams are kept as
    fingerprints, so that the file does not tell what somebody has watched.

    `engines` holds the seconds that an engine took and what `probes` said at that time. A probe is the way to a service and back in
    seconds, or how much longer than usual an engine on this computer takes for a fixed piece of work. So when the connection is slower
    today than it was yesterday, that is known before the first sentence."""

    def __init__(self, path: Path = FILE):
        self.path = path
        try:
            data = json.loads(path.read_text("utf-8"))
            self.streams, self.engines, self.probes = dict(data["streams"]), dict(data["engines"]), dict(data["probes"])
        except (OSError, ValueError, KeyError, TypeError):
            self.streams, self.engines, self.probes = {}, {}, {}
        self.probed = 0.0  # when, by this process
        self.lost: set[str] = set()  # services that did not answer then

    @staticmethod
    def _of(url: str, engines: str = "") -> str:
        return hashlib.sha256((url.split("?")[0].rstrip("/") + engines).encode()).hexdigest()[:16]

    def stream(self, url: str, engines: str = "") -> float:
        """The delay that a stream turned out to need: for its picture, or for its subtitles with these `engines`."""
        value = self.streams.get(self._of(url, engines))
        return min(20.0, float(value)) if isinstance(value, (int, float)) else 0.0

    def engine(self, name: str, usual: float) -> float:
        """Seconds that an engine will probably take: as long as it did here, or else as `usual`, but over the connection of today."""
        job, provider = name.split(" ")[:2]
        now, took, then = self.probes.get(NEAR.get(provider, provider)), usual, HERE.get(NEAR.get(provider, provider))
        try:
            known, probe = self.engines[name]
            if 0 <= known < 60:
                took, then = float(known), probe
        except (KeyError, TypeError, ValueError):
            pass
        if not now or not then:
            return took
        if provider in ("local", "plamo"):
            return took * min(20.0, max(0.25, now / then))
        return min(took + 10, max(took * 0.3, took + TRIPS[job] * (now - then)))

    def probe(self, found: dict[str, float]) -> None:
        self.probes |= {k: round(v, 3) for k, v in found.items()}
        self.probed = time.time()
        self._save()

    def keep(self, url: str, delays: dict[str, float], engines: dict[str, float]) -> None:
        """`delays`: for the picture (""), and for the subtitles with the engines of that name."""
        for by, delay in delays.items():
            self.streams.pop(key := self._of(url, by), None)  # so that the latest stand last
            if delay:
                self.streams[key] = round(delay, 1)
        self.streams = dict(list(self.streams.items())[-KEEP:])
        for name, took in engines.items():
            provider = name.split(" ")[1]
            self.engines[name] = [round(took, 2), self.probes.get(NEAR.get(provider, provider))]
        self._save()

    def forget(self) -> None:
        """Everything about streams, when somebody wants it to be found out anew."""
        self.streams = {}
        self._save()

    def view(self) -> dict:
        """For the page, which has the usual seconds of every model: what was measured, and how much more or less it is for the others."""
        away = {k: v - HERE[k] for k, v in self.probes.items() if k in HERE and k not in ("local", "plamo")}
        away |= {k: away[v] for k, v in NEAR.items() if v in away}
        return {"took": {k: round(self.engine(k, 0), 2) for k in self.engines}, "at": round(self.probed),
                "shift": {job: {k: round(n * v, 2) for k, v in away.items()} for job, n in TRIPS.items()},
                "lost": sorted(self.lost), "times": {k: v for k, v in self.probes.items() if k in ("local", "plamo")},
                "trip": {k: round(v * 1000) for k, v in self.probes.items() if k not in ("local", "plamo")}}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"streams": self.streams, "engines": self.engines, "probes": self.probes}), "utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("cannot remember the delay: %s", e)
