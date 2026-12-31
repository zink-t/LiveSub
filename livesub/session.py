"""One open stream: ingest, delay buffer, recognition and translation, on a shared timeline.

Global time T counts seconds from the first sample of the session. Every reconnect starts a
new ffmpeg process ("run") whose own clock starts at 0 and is placed at `run.offset`.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import math
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import numpy as np

from . import about, cli, ffmpeg, measure
from .align import Tape
from .api import EngineError, Usage
from .asr import LOCAL, Recognizer, to_lines
from .choice import Choices
from .config import CACHE_DIR, Config
from .danmaku import Danmaku
from .files import LocalFile
from .lyrics import FOUND, Lyrics
from .making import Maker
from .pace import ALONG, EARS, MOST, PENS, SPARE, UNKNOWN, Memory, Pace, Picture, pace
from .resolver import MEDIA_EXT, POLL, POSTED, UA, ResolveError, Source, is_media, resolve
from .rolling import Rolling
from .segmenter import FRAME_S, RATE, Segment, Segmenter, SileroStream
from .songs import CLEAR, CLEARLY, FITS, STRANGE as STRANGE_LEAST, TALK, UNKNOWN, Ear, Follower, Row, Song
from .terms import Terms
from .text import SENTENCE_END, Line, in_sentences, replace_words
from .translate import Translator

log = logging.getLogger("livesub.session")
UNTRANSLATED = "翻译失败，暂显示原文。"  # how the problem starts that goes away with the next translation
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DVR_SECONDS = 20 * 60  # how far back a live stream can be rewound
FILE_SECONDS = 5 * 60  # the same for a file of the viewer. Further back it is read once more, instead of having a second copy on the disk
VOD_AHEAD = 150  # a recording is not processed further ahead of the viewer than this
NOBODY = -1e6  # where the viewer is while the subtitles are made for a file: nothing is due, so there is time for everything
WAITING = 16  # pieces of sound that lie ready for the engine then
TRIES = 4  # how often something may fail then, before it is given up
IDLE_STOP = 30  # seconds without any player page before the stream (and API spending) stops
PAGE_STOP = 90  # the same without a sign of the web page that shows the picture itself
LEAD_IN = 10  # after a jump, listening starts this much earlier, so that the first line is whole
PAUSE_STOP = 45 * 60
RETRY_FOR = 180  # how long a broken live stream is retried before it counts as over
SETTLE = 5  # a background that is being typed is looked up once it has stayed the same this long
SOON = 15  # what the viewer reaches within this time is recognised without waiting for the names
GROUP, MORE = 12, 24  # lines translated together at most, and where a recording leaves time for it
SAID = 6  # lines before a piece that a model gets which hears and translates in one step
LEISURE = 15  # seconds a part of a recording must lie ahead for the slower, better way of hearing it
AGAIN = 10  # seconds until what failed in a recording is tried again, twice as long after every further failure
FAR = 75  # pieces of a recording may be longer if what is being read lies this far ahead
ROOM = 45  # in a recording, lines due later than this wait until there are enough of them for a whole group
MAX_BACKLOG = MOST  # recognition further behind than this skips ahead
PAUSE, PIECE = 2.0, 15.0  # speech ends after so many seconds without a voice, and is cut after so many at the latest
VIEW, VIEWED = 20.0, 12  # what is said in so many seconds after a line of a recording helps to translate it, but no more lines than this
FIRST = 4.0  # seconds that the first lines of a recording, or those after a jump, wait for that at most
BUSY = 30  # further behind than this, sound without a recognisable voice is no longer looked into
CLOSE = 7.0  # seconds of delay up to which every hiccup of the stream is made room for, and not only what happens all the time
TOO_LATE = 4.0  # speech of a live stream that would get its subtitle this much too late is not recognised any more
DELIVERY = 0.8  # seconds from a finished piece of video until it can be played, with something to spare
AHEAD = 15.0  # seconds that lyrics are given out before they are sung. By then it shows whether the song goes on
LOOKS = 2.0  # seconds between looks at whether somebody sings, while nothing is recognised
WHOLE = 28.0  # seconds that are heard again as a whole while a song is not recognised: in pieces of 5 seconds only half as much is understood
EVERY = 6.0  # seconds from one such time to the next
LAID, LAID_EVERY = 27.0, 24.0  # seconds of sound in which the lyrics are looked for at once, and from one such piece to the next
LAID_AGAIN = 10.0  # the same for a live stream
MOST_LAID = 6  # times that a piece is looked at for one song
SOUGHT_AGAIN = 18.0  # seconds from one search through all songs to the next
ONCE_MORE = 45.0  # seconds after which an earlier line of a song belongs to another performance of it
BREAK = 5.0  # seconds without words that are an interlude, in which there is time to tell what is being sung
TELL_AGAIN = 600.0  # seconds before the same song is told once more: it may only be recognised anew after an interlude
CARD, TO_READ, FADES = 7.0, 3.0, 1.0  # seconds that this stays up, how long it has to stay at least, and how long before the next line it goes
LEAST_LAID = 8.0  # seconds of new sound for which that is worth it
STRANGE = 15.0  # seconds that an unknown song has been going on before it is looked for by its words
SEARCHES = 4  # how often that is tried in one song
PATIENCE = 8  # segments of such sound that may bring nothing before a paid engine only gets every fourth


@dataclass
class HlsSegment:
    name: str
    start: float
    duration: float
    run: "Run"
    key: float | None = None  # when its first key frame is shown, looked up only where pieces need not begin with one


@dataclass
class Run:
    index: int
    offset: float  # global time of its first sample
    dir: Path
    base: float = 0.0  # what turns the times inside its files into global time
    epoch: int = 0
    kind: str = "mpegts"
    quick: bool = False  # cut every second
    cc: int = -1  # discontinuity counter, assigned with the first segment
    settings: bytes = b""  # of its picture, as the last key frame had them
    tail: bytes = b""  # what the last piece handed on to the next
    seen: set = field(default_factory=set)
    length: float = 0.0
    samples: int = 0


@dataclass
class Cue:
    id: int
    start: float
    end: float
    src: str
    zh: str | None
    lang: str
    state: str  # wait | done | error
    seg: int  # the pending segment it belongs to
    heard: str = ""  # as recognised; `src` has misheard words corrected
    owed: bool = False  # its first translation is still missing, which holds the picture back
    redone: bool = False
    lyric: tuple[Song, int] | None = None  # the line of a song it is, if it comes from there
    card: dict | None = None  # what is told about the song, with the line after which there is time for it

    def __post_init__(self):
        self.heard = self.heard or self.src

    def public(self) -> dict:
        return {"id": self.id, "s": round(self.start, 3), "e": round(self.end, 3), "src": self.src,
                "zh": self.zh or "", "lang": self.lang, "st": self.state} | ({"card": self.card} if self.lyric else {})


@dataclass
class Heard:
    """A line that was recognised, whether it is shown or not."""
    sid: int
    line: Line
    cue: int = 0  # its subtitle, if it has one


class Session:
    def __init__(self, cfg: Config, http: aiohttp.ClientSession, broadcast, *, url: str, quality: str = "best",
                 title: str = "", media: list | None = None, caps: dict | None = None, begin: float = 0.0, page: str = "",
                 memory: Memory | None = None, lyrics: Lyrics | None = None, maker: Maker | None = None, choices: Choices | None = None, file: LocalFile | None = None, export: bool = False, before: Session | None = None,
                 aside: bool = False, cookies: list | None = None):
        """`export`: nobody watches, all of a recording is to get its subtitles as soon as possible.
        `aside`: the web page itself goes on showing the picture, and gets the subtitles laid over it. Only the sound is read here.
        `before`: a closed session of the same recording. What it knows is not worked out again."""
        self.id = uuid.uuid4().hex[:10]
        self.file, self.export, self.aside = file, export, aside
        self.blind = export or aside  # there is no picture
        self.tape = Tape() if aside else None
        self.cfg, self.broadcast = cfg, broadcast
        self.url, self.quality, self.media, self.caps = url, quality, media or [], caps or {}
        self.cookies = cookies or []  # of the viewer, see signin.py
        self.title = title or (file.stem if file else url)
        self.page_title = title
        self.page = page  # what the page says about the programme, as seen in the viewer's browser
        self.danmaku: Danmaku | None = None  # what others wrote while they watched
        self.informed: asyncio.Task | None = None  # finds out what the site says about it
        self.loop = asyncio.get_running_loop()
        self.dir = CACHE_DIR / self.id
        self.usage = before.usage if before else Usage()
        self.terms = before.terms if before else Terms(cfg, http, self.usage)
        self.terms.changed = self._send_terms
        self.terms.address, self.terms.choices = file.id if file else url, choices
        self.recognizer = Recognizer(cfg, http, self.usage, self.terms)
        self.others: list[Line] = []  # what a second engine heard, for the translator
        self.deaf = ""  # why it cannot
        self.translator = Translator(cfg, http, self.usage, self.terms)
        self.studied: str | None = None  # the background the names belong to, as Terms.key()
        self.background = (self.terms.key(), 0.0)  # the present one, and since when
        self.studying: asyncio.Task | None = None

        self.state = "starting"  # starting | running | ended | error
        self.note = "正在读取视频…" if file else "正在解析链接…"
        self.full: deque[bool] = deque(maxlen=20)  # whether the graphics card was, in the last ten seconds
        self.problem = ""
        self.source: Source | None = None
        self.closed = False
        self.plan = ("mpegts", False)
        self.codec = ""

        self.duration = 0.0  # of a recording, once known
        begin = 0.0 if export else max(0.0, begin)
        self.begin = begin  # where the viewer wants to start watching a recording
        self.run_from = max(0.0, begin - LEAD_IN)  # where the next run of a recording starts reading
        self.part_from = self.run_from  # where the part begins that is being read in one go
        self.at_end = False  # and whether it reaches to the end
        self.covered: list[tuple[float, float]] = []  # parts of a recording that have all their subtitles
        self.missed = False  # something of it could not be recognised
        self.finished = False  # an export has nothing left to do
        self.progress: deque[tuple[float, float]] = deque(maxlen=240)  # how far it was, during the last two minutes
        self.epoch = 0  # counts the jumps to parts that are not at hand; each starts a new playlist
        self.epoch_at = time.time()
        self.begun, self.begun_in = 0.0, -1  # when the first lines came after the start or a jump, and after which
        self.jumped = asyncio.Event()
        self.heard: list[tuple[float, float, tuple, int]] = []  # parts of a recording that were recognised, how, and as which segment
        self.vain = 0  # segments without a recognisable voice that have brought no words, in a row

        self.runs: list[Run] = []
        self.segments: deque[HlsSegment] = deque()
        self.media_seq = 0
        self.next_cc = 0
        self.playable = 0.0  # end of the newest finished HLS segment
        self.longest = 2.0
        self.edge = 0.0  # newest received audio
        self.edge_log: deque[tuple[float, float]] = deque()
        self.lags: deque[tuple[float, float]] = deque(maxlen=400)
        self.peaks: deque[tuple[float, float]] = deque(maxlen=400)  # how far the video that could be played was behind, each time before more of it came
        self.grown_at = 0.0  # when more of it came last
        self.idle: deque[tuple[float, float]] = deque(maxlen=40)  # when the stream paused, and for how long, since it comes in pieces
        self.prepared = asyncio.Event()  # the engines are ready, or will not be
        self.hearing: deque[float] = deque(maxlen=20)  # seconds that recognition of the live stream took lately
        self.writing: deque[float] = deque(maxlen=20)  # the same for translation
        self.memory = memory or Memory()
        self.picture = Picture(self.memory.stream(url))
        # Subtitles that come too late although there should have been time enough: the picture moves away by a second, like after a stop.
        self.tardy: deque[bool] = deque(maxlen=6)  # whether the latest ones were
        self.words = Picture(self.memory.stream(url, self._by()))
        self.stops = 0  # how often the picture has run dry, as the player counts it
        self.beat = time.time()  # when data last arrived
        self.steady_from = float("inf")  # audio before this arrived as backlog when connecting
        self.playhead = NOBODY if export else self.begin
        self.playhead_moved = time.time()
        self.last_client = self.page_seen = time.time()
        self.sites = self.hunt = False

        self.proc: subprocess.Popen | None = None
        self.segmenter: Segmenter | None = None
        self.cues: dict[int, Cue] = {}
        self.next_id = 1
        self.pending: dict[int, list] = {}  # segment id -> [start time, unfinished cues or None]
        self.failed: Counter[int] = Counter()  # how often, by the id of the segment or of the first line
        self.asr_queue: asyncio.Queue = asyncio.Queue()
        self.commit_queue: asyncio.Queue = asyncio.Queue()
        self.lyrics, self.maker = lyrics, maker
        self.follower = Follower()  # knows when somebody sings, and what
        self.known: dict[str, int] = {}  # how many songs it has from each file
        self.said: deque[Heard] = deque(maxlen=800)
        self.sung: dict[tuple[int, int], int] = {}  # line of a song -> its subtitle
        self.captions: list[tuple[str, float, float]] = []  # which songs are to be told, from when until when
        self.shown: list[tuple[str, float, float]] = []  # and which the viewer was told, also if their lines have changed since
        self.singing = asyncio.Lock()
        self.looked_at = 0.0  # up to where that was thought about last
        self.wanted = cfg["songs"]
        self.searching: asyncio.Task | None = None
        self.ear: Ear | None = None
        self.whole: asyncio.Task | None = None  # the last half minute is being heard again
        self.whole_at = 0.0  # up to where that was done last
        self.asking: dict[int, asyncio.Task] = {}  # questions on their way about who made a song
        self.pieces: deque[Segment] = deque(maxlen=12)  # what was heard last of a recording
        self.laying: asyncio.Task | None = None  # the lyrics are being looked for in the sound
        self.laid: deque[tuple[int, int, float, float]] = deque(maxlen=200)  # song, number of the piece, up to where there was sound, and when the song would have begun
        self.sought: deque[float] = deque(maxlen=50)  # from when on all songs were tried
        self.laid_at = 0.0  # up to where that was done in a live stream
        self.searches: deque[float] = deque(maxlen=SEARCHES)  # up to where unknown songs were looked for, the last times
        self.to_translate: deque[Cue] = deque()
        self.translate_event = asyncio.Event()
        self.translating: set[asyncio.Task] = set()
        self.tasks: list[asyncio.Task] = []
        self.method = self._method()  # with which settings all this is made, "" if they were changed on the way
        if before:
            self._go_on(before)

    # ------------------------------------------------------------------ life cycle

    def start(self) -> None:
        for coro in (self._main(), self._asr_dispatch(), self._asr_commit(), self._follow(), self._translate_loop(), self._housekeeping()):
            self.tasks.append(asyncio.create_task(self._guard(coro)))

    async def _guard(self, coro):
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a crashed worker must be visible, not silent
            log.exception("worker crashed")
            self._fail(f"内部错误：{type(e).__name__}: {e}")

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._remember()
        self._kill()
        if self.file:
            self.file.lose()  # nobody waits for more of it
        if self.danmaku:
            await self.danmaku.close()
        self.tasks += [t for t in (self.informed, self.studying, self.searching, self.whole, self.laying, *self.asking.values(), *self.translating) if t]
        for t in self.tasks:
            if t is not asyncio.current_task():
                t.cancel()
        await asyncio.gather(*(t for t in self.tasks if t is not asyncio.current_task()), return_exceptions=True)
        await cli.POOL.close()
        await asyncio.sleep(0.2)
        await asyncio.to_thread(shutil.rmtree, self.dir, True)

    def _fail(self, message: str, sites: bool = False, hunt: bool = False) -> None:
        """`sites`: newer parsers for web sites might help, see parsers.py. `hunt`: so might a look at the page, see finding.py."""
        self.state, self.note, self.sites, self.hunt = "error", message, sites, hunt or sites
        if self.export:  # no more work, or money, is to go into it
            while not self.asr_queue.empty():
                self.asr_queue.get_nowait()
            self.to_translate.clear()
        self._kill()

    def _method(self) -> str:
        """How a recording is heard and translated now. Not all that the settings ask for need be here yet."""
        return repr([self.cfg[k] for k in ("asr", "translate", "prompts", "knowledge", "songs", "segment")] + [self.recognizer.absent, self.translator.provider])

    def serves(self, url: str, file: LocalFile | None, anyway: bool = False) -> bool:
        """Whether a new session of this recording can go on with what this one has made, `anyway` also if another engine is to do the rest."""
        same = self.file.id == file.id if self.file and file else not self.file and not file and self.url == url
        return bool(same and self.source and not self.source.is_live and (anyway or self.method == self._method()))

    def _go_on(self, old: Session) -> None:
        """Takes over the subtitles of a closed session, and all that is needed to go on from there."""
        old.cover()
        for name in ("covered", "duration", "heard", "next_id", "cues", "others", "follower", "known", "said", "sung", "looked_at", "pieces", "laid", "sought", "searches"):
            setattr(self, name, getattr(old, name))
        if old.method != self.method:  # another engine does the rest, but does not hear all of it anew
            self.heard = [(a, b, self._how(), i) for a, b, _, i in self.heard]
        self.translator.known = old.translator.known
        if self.terms.state != "working":
            self.studied = old.studied
        left = [c for c in self.cues.values() if c.state != "done"]
        for c in self.cues.values():
            c.owed = False
        for c in left:
            c.state = "wait"
        self._translate_again(left)

    def _start_at(self, t: float, lead: float = 0.0) -> None:
        """Lets a recording begin there."""
        self.begin, self.run_from = t, max(0.0, t - lead)
        self.part_from, self.at_end = self.run_from, False
        if not self.export:
            self.playhead = t

    def cover(self) -> None:
        """Notes how far the subtitles of the present part of a recording are complete."""
        upto = math.inf if self.at_end and not self.pending else self.ready() if self.segmenter else 0.0
        parts = sorted([*self.covered, (self.part_from, upto)] if upto > self.part_from else self.covered)
        self.covered = []
        for a, b in parts:
            if self.covered and a <= self.covered[-1][1] + 0.1:
                self.covered[-1] = (self.covered[-1][0], max(b, self.covered[-1][1]))
            else:
                self.covered.append((a, b))

    @property
    def all_there(self) -> bool:
        """Whether there are subtitles for all of a recording."""
        self.cover()
        return bool(self.duration and not self.missed and self.covered and self.covered[0][0] <= 0 and self.covered[0][1] >= self.duration - 1.5)

    def _own(self) -> Source:
        """The file of the viewer. A name such as 20261230_1 says nothing about what it is."""
        name = self.file.stem
        return Source(title=name, name=name if re.search(r"[^\W\d_]{2}", re.sub(r"^(?:IMG|VID|MVI?|DSC|PXL|REC|video|录屏|录制)(?![a-z])", "", name, flags=re.I)) else "",
                      is_live=False, via="file", urls=[self.file.url])

    def _kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    # ------------------------------------------------------------------ ingest

    async def _main(self) -> None:
        prepare = asyncio.create_task(self._prepare_engine())
        live_edge = max(4, math.ceil((PIECE + 8) / 4))
        failures = 0
        lost_at = 0.0
        was_live = False

        async def back_off() -> bool:
            """Waits before the next attempt. False once the stream counts as over."""
            nonlocal failures, lost_at
            failures += 1
            lost_at = lost_at or time.time()
            if time.time() - lost_at > RETRY_FOR:
                self.state, self.note = ("error", "视频流断开且重连失败") if self.export else ("ended", "直播已结束或长时间无法重连")
                return False
            self.note = f"连接中断，正在第 {failures} 次重连…"
            await asyncio.sleep(min(1.5 * failures, 10))
            return True

        try:
            while not self.closed:
                try:
                    source = self._own() if self.file else await asyncio.to_thread(
                        resolve, self.url, self.quality, self.page_title, self.media, live_edge, self.cfg["sync"]["mode"] == "near", self.cookies
                    )
                    if source.is_live and self.export:
                        return self._fail("直播尚未结束，暂不支持导出")
                    if was_live and not source.is_live:
                        # The address now serves the finished recording; do not start it over.
                        self.state, self.note = "ended", "直播已结束"
                        return
                    self.source, was_live = source, source.is_live
                except ResolveError as e:
                    if not self.playable:
                        return self._fail(str(e), e.sites)
                    if not await back_off():
                        return
                    continue
                self.title = self.source.title
                self.want_danmaku()
                if not self.informed:
                    self.informed = asyncio.create_task(self._inform(source))
                if not self.playable:
                    self.note = "正在打开视频…" if self.file else "正在连接视频流…"
                    if source.begin and not source.is_live and not self.begin and not self.export:
                        self._start_at(source.begin, LEAD_IN)
                if source.codec:
                    self.plan = ffmpeg.plan_video(ffmpeg.family(source.codec), self.caps)
                if source.is_live:
                    got, _, tail = await self._run(source)
                    if self.closed or self.state != "starting" and self.state != "running":
                        return
                else:
                    got, tail = await self._recording(source)
                    if self.state == "error":
                        return
                    if self.file and self.file.problem:
                        return self._fail(self.file.problem)
                if (failures or self.file) and not any(r.samples if self.blind else r.length for r in self.runs):
                    return self._fail(self._explain(tail), not self.file and source.via.startswith(("yt-dlp", "streamlink")), not self.file)
                if got > 20:
                    failures, lost_at = 0, 0.0
                if not await back_off():
                    return
        finally:
            await asyncio.gather(prepare, return_exceptions=True)

    async def _recording(self, source: Source) -> tuple[float, list[str]]:
        """Plays a recording, and again from wherever the viewer jumps to. Returns only when it breaks off."""
        total = 0.0
        while True:
            self.jumped.clear()
            if not source.urls or self.duration and self.run_from > self.duration - 2:
                self._start_at(0.0)
            got, clean, tail = await self._run(source)
            total += got
            if self.jumped.is_set():
                continue
            if self.state == "error" or self.file and self.file.problem:
                return total, tail
            if not got and source.urls and source.opener:
                source.urls = []  # ffmpeg cannot read this one by itself, so there will be no jumping
                continue
            # A server that goes silent looks like the end of the video, unless much of it is still to come.
            reached = self.edge if self.blind else self.playable
            missing = not self.file and self.seekable and got > 30 and reached < self.duration - 30
            if got and clean and not missing or self.duration and max(self.playable, self.edge) > self.duration - 5:
                self.state, self.note, self.at_end = "ended", "", True
            elif not got or self.seekable:
                self.run_from = max(self.run_from, reached)
                return total, tail
            elif self.export:
                self._fail("视频读取中断")
                return total, tail
            else:
                self.state, self.note = "ended", "视频流提前中断"
            await self.jumped.wait()

    @property
    def seekable(self) -> bool:
        return bool(self.source and not self.source.is_live and self.source.urls and self.duration)

    def seek(self, t: float) -> None:
        """Continue a recording at a moment that is not at hand."""
        if not self.seekable:
            raise EngineError("当前视频不支持跳转")
        if self.tasks and self.tasks[0].done():
            raise EngineError("视频连接已断开，请重新打开")
        self.cover()
        self._start_at(min(max(0.0, t), max(0.0, self.duration - 2)), LEAD_IN)
        self.playhead_moved = self.epoch_at = time.time()
        self.playable = self.edge = self.run_from
        self.epoch += 1
        self.segments.clear()
        self.media_seq = 0
        self.segmenter = None
        while not self.asr_queue.empty():  # what is being recognised already still gets its lines
            self.asr_queue.get_nowait()
        self.pending.clear()
        self.state, self.note = "running", ""
        self.jumped.set()
        self._kill()

    async def _prepare_engine(self) -> None:
        try:
            await asyncio.gather(self.translator.prepare(), self.recognizer.prepare())  # in this order, see LocalWhisper._load
        except EngineError as e:
            self.problem = str(e)
            if self.export:
                self._fail(str(e))
        else:
            if self.export and self.recognizer.absent:
                self._fail("识别模型尚未下载，请先在“引擎”页下载")
            await measure.engines(self.cfg, self.memory)
            self.broadcast({"type": "speeds", "speeds": self.memory.view()})
        finally:
            self.prepared.set()

    def _explain(self, tail: list[str]) -> str:
        text = "\n".join(tail)
        if "matches no streams" in text:
            return "当前视频无音轨，无法生成字幕"
        if self.file and "Invalid data" in text:
            return "文件格式不受支持或已损坏"
        for mark, msg in (("403", "视频源拒绝访问（HTTP 403），链接可能已过期，请刷新原网页重试"),
                          ("404", "视频地址不存在（HTTP 404），直播可能已结束"),
                          ("Invalid data", "链接未返回有效视频流")):
            if mark in text:
                return msg
        return "无法打开视频流。\n" + "\n".join(tail[-4:])

    async def _run(self, src: Source) -> tuple[float, bool, list[str]]:
        got, clean, tail = await self._run_once(src)
        if got == "replan" and not self.jumped.is_set():  # the codec needs another container: same source, new process
            got, clean, tail = await self._run_once(src)
        return got if isinstance(got, float) else 0.0, clean, tail

    async def _run_once(self, src: Source) -> tuple[float | str, bool, list[str]]:
        """Runs ffmpeg until it exits. Returns (seconds received or "replan", clean exit, log tail)."""
        offset = max(self.playable, self.edge) if src.is_live else self.run_from
        run = Run(len(self.runs), offset, self.dir / str(len(self.runs)), offset if src.is_live else 0.0, self.epoch, self.plan[0], self.fast)
        if not src.is_live:
            self.edge = offset
            if self.tape:
                self.tape.clear()
            for old in self.runs:
                if old.epoch != run.epoch:
                    await asyncio.to_thread(shutil.rmtree, old.dir, True)
        run.dir.mkdir(parents=True, exist_ok=True)
        self.runs.append(run)
        cmd = ffmpeg.build(urls=src.urls, headers=src.headers, cookies=src.cookies, form=src.form, piped=not src.urls,
                           live=src.is_live, segment_type=self.plan[0], transcode=self.plan[1], start=0.0 if src.is_live else offset, quick=run.quick,
                           silent=self.blind, own=bool(self.file))
        proc = self.proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL if src.urls else subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=NO_WINDOW, bufsize=0, cwd=run.dir,
        )
        ear = self.ear = Ear(SileroStream(), run.offset, self.follower.listen)
        segmenter = self.segmenter = Rolling(ear, offset=run.offset)
        self._tune()
        tail: deque[str] = deque(maxlen=25)
        flags = {"replan": False, "beat": time.time()}

        threads = [threading.Thread(target=self._read_pcm, args=(proc, run, segmenter, flags), daemon=True),
                   threading.Thread(target=self._read_log, args=(proc, tail, flags), daemon=True)]
        if not src.urls:
            threads.append(threading.Thread(target=self._feed, args=(proc, src, tail), daemon=True))
        for t in threads:
            t.start()
        try:
            while proc.poll() is None:
                await asyncio.sleep(0.05 if run.quick else 0.1 if src.is_live else 0.3)
                if run.epoch != self.epoch:  # a jump while this was being started
                    proc.kill()
                self._collect(run)
                self._mark_edge()
                if self.aside and run.epoch == self.epoch:
                    self.playable = self.edge
                if (self.segments or self.blind and run.samples) and self.state == "starting":
                    self.state, self.note = "running", ""
                elif (run.length or self.aside and run.samples) and self.note and run.epoch == self.epoch:
                    self.note = ""
                if src.is_live and time.time() - flags["beat"] > 25:
                    log.warning("no data for 25 s, restarting ingest")
                    proc.kill()
            await asyncio.to_thread(threads[0].join, 5)
            await asyncio.to_thread(threads[1].join, 2)
            self._collect(run)
        finally:
            if proc.poll() is None:
                proc.kill()
        if flags["replan"]:
            return "replan", True, list(tail)
        if proc.returncode and run.epoch == self.epoch:
            log.warning("ffmpeg exited with %s:\n%s", proc.returncode, "\n".join(tail))
        return run.samples / RATE, proc.returncode == 0, list(tail)

    def _feed(self, proc, src: Source, tail) -> None:
        fd = None
        try:
            fd = src.opener()
            while proc.poll() is None:
                data = fd.read(65536)
                if not data:
                    break
                proc.stdin.write(data)
        except (OSError, ValueError):
            pass  # ffmpeg went away
        except Exception as e:  # noqa: BLE001 - streamlink raises its own family of errors
            log.warning("stream reader stopped: %s", e)
            tail.append(str(e))
        finally:
            for f in (proc.stdin, fd):
                try:
                    f.close()
                except Exception:  # noqa: BLE001
                    pass

    def _read_log(self, proc, tail, flags) -> None:
        found = False
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if "Opening '" not in line:
                tail.append(line)
            if not self.duration and self.source and not self.source.is_live and (m := ffmpeg.DURATION.search(line)):
                self.duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
            m = None if found or self.blind else ffmpeg.VIDEO_LINE.search(line)
            if m and "attached pic" not in line:
                found = True
                self.codec = "h264 deep" if ffmpeg.DEEP.search(line) else m.group(1)
                plan = ffmpeg.plan_video(self.codec, self.caps)
                if plan != self.plan:
                    log.info("%s needs %s, restarting ffmpeg", self.codec, plan)
                    self.plan = plan
                    flags["replan"] = True
                    proc.kill()

    def _read_pcm(self, proc, run: Run, segmenter: Segmenter, flags) -> None:
        odd = b""
        assert self.source is not None
        live = self.source.is_live
        settle_at = 0.0
        while True:
            # Not reading blocks ffmpeg, which is how recordings are kept from racing ahead.
            # Little is prepared right after a jump, since viewers often jump several times.
            while (not live and (self.asr_queue.qsize() > WAITING if self.export else self.edge - self.playhead > min(VOD_AHEAD, 30 + 4 * (time.time() - self.epoch_at)))
                   and not self.closed and proc.poll() is None):
                time.sleep(0.2)
            data = proc.stdout.read(32000)
            if not data:
                break
            now = time.time()
            if run.samples and now - self.beat > 0.4:
                self.idle.append((now, now - self.beat))
            flags["beat"] = self.beat = now
            if not run.samples:
                # A reconnect moves the live moment, so the old measurements no longer apply.
                self.edge_log.clear()
                self.peaks.clear()
                self.steady_from = float("inf")
                settle_at = time.time() + 4
            elif self.steady_from == float("inf") and time.time() > settle_at:
                self.steady_from = self.edge
            data = odd + data
            odd = data[len(data) & ~1 :]
            pcm = np.frombuffer(data[: len(data) & ~1], "<i2").astype(np.float32) / 32768
            run.samples += len(pcm)
            if run.epoch != self.epoch:  # the viewer went elsewhere
                break
            if self.tape:
                self.tape.add(run.offset + (run.samples - len(pcm)) / RATE, pcm)
            self.edge = run.offset + run.samples / RATE
            if not live:
                far = self.edge > self.playhead + FAR
                segmenter.max_len = round((max(self.recognizer.longest, PIECE) if far else PIECE) / FRAME_S)
            for seg in segmenter.feed(pcm):
                self.loop.call_soon_threadsafe(self._on_segment, seg, run.epoch)
        if not flags["replan"]:
            for seg in segmenter.flush():
                self.loop.call_soon_threadsafe(self._on_segment, seg, run.epoch)

    def _collect(self, run: Run) -> None:
        """Pick up HLS segments ffmpeg has finished."""
        if run.epoch != self.epoch:
            return
        try:
            text = (run.dir / "ffmpeg.m3u8").read_text("utf-8")
        except OSError:
            return
        duration, before = 0.0, self.playable
        for row in text.splitlines():
            if row.startswith("#EXTINF:"):
                duration = float(row[8:].split(",")[0])
            elif row and not row.startswith("#"):
                name = Path(row).name
                if name in run.seen:
                    continue
                run.seen.add(name)
                if run.cc < 0:
                    run.cc = self.next_cc
                    self.next_cc += 1
                key, begin, end = self._look(run, name)
                if end is not None and 0.02 < (exact := end - run.offset - run.length) < duration + 5:
                    duration = exact
                elif not run.length and self.source and self.source.is_live:
                    duration += begin  # ffmpeg counts from the first picture, and some sites send a second or two of sound before it
                self.segments.append(HlsSegment(name, run.offset + run.length, duration, run, key))
                run.length += duration
                self.playable = run.offset + run.length
                self.longest = max(self.longest * 0.98, duration)
        live = bool(self.source and self.source.is_live)
        if live and self.playable > before:
            now = time.time()
            if before >= self.steady_from and now - self.grown_at > 0.25:  # otherwise these came together
                self.peaks.append((now, self.live_edge() - before))
            self.grown_at = now
        if live or self.file:
            while len(self.segments) > 10 and self.segments[0].start < (self.playable - DVR_SECONDS if live else self.playhead - FILE_SECONDS):
                old = self.segments.popleft()
                self.media_seq += 1
                try:
                    (old.run.dir / old.name).unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _look(run: Run, name: str) -> tuple[float | None, float, float | None]:
        """When the first key frame of a piece is shown, how long after the sound the picture of the first piece begins, and when the piece ends."""
        if run.kind != "mpegts" or not run.quick and run.length:
            return None, 0.0, None
        try:
            data = (run.dir / name).read_bytes()
            if run.quick:
                read = data
                data, run.tail = ffmpeg.carry(data, run.tail)
                whole, run.settings = ffmpeg.with_settings(data, run.settings)
                if whole is not read:
                    (run.dir / name).write_bytes(whole)
        except OSError as e:
            log.warning("piece %s cannot be looked at: %s", name, e)
            return None, 0.0, None
        key, end = (ffmpeg.key_frame(data), ffmpeg.last_shown(data)) if run.quick else (None, None)
        return (None if key is None else run.base + key, 0.0 if run.length else max(0.0, ffmpeg.key_frame(data, False) or 0.0),
                None if end is None else run.base + end)

    def keys(self) -> list[float]:
        """Moments at which playing can begin: all of the last ones, before that a few seconds apart."""
        out: list[float] = []
        found = [s for s in self.segments if s.key is not None]
        # The very first piece may have a single picture at its end, after which the browser may lose what follows.
        for s in [s for s in found if s.key < s.start + s.duration - 0.15] or found:
            if not out or s.start > self.playable - 40 or s.key > out[-1] + 4:
                # Near the end of its piece hls.js would take the next one, which has no key frame.
                out.append(round(max(s.start, min(s.key, s.start + s.duration - 0.35)), 2))
        return out

    async def grown(self, count: int) -> None:
        """Returns once the playlist reaches the piece with this number, or after a while without it."""
        until = time.time() + 4
        while self.media_seq + len(self.segments) <= count and self.state in ("starting", "running") and not self.closed and time.time() < until:
            await asyncio.sleep(0.04)

    @property
    def quick(self) -> bool:
        """Whether the pieces of the picture are as short as they can be."""
        return any(s.run.quick for s in self.segments)

    def playlist(self) -> str:
        segs, quick = list(self.segments), self.quick
        longest = max([s.duration for s in segs] or [2])
        out = ["#EXTM3U", "#EXT-X-VERSION:7",
               f"#EXT-X-TARGETDURATION:{max(1, round(longest)) if quick else math.ceil(longest)}",
               f"#EXT-X-MEDIA-SEQUENCE:{self.media_seq}",
               f"#EXT-X-DISCONTINUITY-SEQUENCE:{segs[0].run.cc if segs else 0}",
               "#EXT-X-SERVER-CONTROL:CAN-BLOCK-RELOAD=YES" if quick else "#EXT-X-INDEPENDENT-SEGMENTS"]
        run = None
        for s in segs:
            if s.run is not run:
                if run is not None:
                    out.append("#EXT-X-DISCONTINUITY")
                if s.run.kind == "fmp4":
                    out.append(f'#EXT-X-MAP:URI="{s.run.index}/init.mp4"')
                run = s.run
            out += [f"#EXTINF:{s.duration:.6f},", f"{s.run.index}/{s.name}"]
        if self.state == "ended":
            out.append("#EXT-X-ENDLIST")
        return "\n".join(out) + "\n"

    # ------------------------------------------------------------------ recognition

    def _how(self) -> tuple:
        asr = self.cfg["asr"]
        return asr["provider"], asr["models"].get(asr["provider"], asr["local_model"]), asr["language"], self.cfg["prompts"]["asr"], self.recognizer.careful, asr["second"], self.cfg.along() and (self.cfg["songs"] == "quiet") + 1

    def _heard_before(self, seg: Segment) -> bool:
        """Whether this part of a recording was recognised on an earlier visit, in the same way."""
        spoken = seg.audio_start + np.flatnonzero(seg.talk) * FRAME_S
        if not len(spoken):  # a faint voice
            spoken = np.arange(seg.start, seg.end, FRAME_S)
        new = spoken
        for start, end, how, _ in self.heard:
            if how == self._how():
                new = new[(new < start - 0.1) | (new > end + 0.1)]
        return len(new) * FRAME_S < min(0.6, len(spoken) * FRAME_S / 2)

    def _worth_it(self, seg: Segment) -> bool:
        """Music and applause can go on for hours. An engine that costs money is not sent all of it."""
        if seg.sure or self.recognizer.provider == "local" or self.vain < PATIENCE:
            return True
        self.vain += 1
        return self.vain % 4 == 0

    def _on_segment(self, seg: Segment, epoch: int = 0) -> None:
        if epoch != self.epoch or self.export and self.state == "error" or self._heard_before(seg) or not self._worth_it(seg):
            return
        sid = self.next_id
        self.next_id += 1
        self.pending[sid] = [seg.start, None]
        self.asr_queue.put_nowait((sid, seg))

    def _context(self, before: float, n: int) -> list[tuple[str, str]]:
        """The lines just before a moment. After a jump, those from elsewhere say nothing about this part."""
        cues = [c for c in self.cues.values() if before - 180 < c.start < before]
        return [(c.src, c.zh or "") for c in sorted(cues, key=lambda c: c.start)[-n:]]

    def _begun(self, cue: Cue) -> int:
        """How many of the lines just before this one are the beginning of its sentence, and translated by now."""
        count, signs = 0, len(cue.heard)
        for c in sorted((c for c in self.cues.values() if cue.start - 20 < c.start < cue.start), key=lambda c: -c.start)[:3]:
            signs += len(c.src)
            if not c.zh or c.lyric or cue.start - c.end > 0.4 or c.src[-1:] in SENTENCE_END or c.lang != cue.lang or signs > 60:
                break
            count, cue = count + 1, c
        return count

    def _ahead(self, start: float, seconds: float) -> bool:
        """Whether this part of a recording is not due for that long."""
        return bool(self.source and not self.source.is_live and start > self.playhead + seconds)

    def _late(self, seg: Segment) -> bool:
        """Whether recognition is too far behind to look into sound without a recognisable voice."""
        if self.source and self.source.is_live:
            return self.live_edge() - seg.end > BUSY
        return seg.start < self.playhead

    def _unnamed(self, seg: Segment) -> bool:
        """Whether a part of a recording had better wait for the names, which help to recognise it. Only while there is time."""
        if not (self.recognizer.named or self.export) or not self.source or self.source.is_live or seg.start < self.playhead + SOON:
            return False
        if self.export and self.lyrics and self.cfg["songs"] == "lyrics" and self.terms.topic:
            self.lyrics.want(self.terms.topic)  # nobody waits for the first song, so it can have its lyrics as well
            if self.lyrics.busy:
                return True
        if self.informed and not self.informed.done():
            return True
        key = self.terms.key()
        return bool(key) and (key != self.studied or self.studying is not None and not self.studying.done())

    async def _asr_dispatch(self) -> None:
        running: set[asyncio.Task] = set()
        while True:
            sid, seg = await self.asr_queue.get()
            if self.source and self.source.is_live and self.live_edge() - seg.end > MAX_BACKLOG and self.asr_queue.qsize():
                self.pending.pop(sid, None)
                self.problem = "识别速度落后于直播，已跳过部分片段；建议换用更轻量的模型或云端引擎"
                continue
            while sid in self.pending and self._unnamed(seg):
                await asyncio.sleep(0.2)
            if sid not in self.pending:  # the viewer has jumped since
                continue
            if not seg.sure and self.asr_queue.qsize() and self._late(seg):
                self.pending.pop(sid, None)
                continue
            while len(running) >= self.recognizer.concurrency:
                await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            task = asyncio.create_task(self._hear(seg))
            running.add(task)
            task.add_done_callback(running.discard)
            self.commit_queue.put_nowait((sid, seg, self._how(), task))

    async def _hear(self, seg: Segment) -> list[Line]:
        """What is said in a segment. A second engine listens as well where there is time, and never holds up the first."""
        if self.recognizer.absent:
            return []
        if self.cfg["songs"] == "lyrics" and self.recognizer.provider != "local" and self.follower.by_heart(seg.start, seg.end):
            log.info("the song goes on from %.0f to %.0f s", seg.start, seg.end)  # its lyrics are shown already, and listening costs something
            return []
        leisure = self._ahead(seg.start, LEISURE)
        said = {"said": self._context(seg.start, SAID)} if self.cfg.along() else {}
        if self.source and self.source.is_live:
            t = time.time()
            lines = await self.recognizer.transcribe(seg, **said)
            self.hearing.append(time.time() - t)
            return lines
        other = self.recognizer.other if leisure and self.translator.compares and not self.cfg.along() else None
        if not other or other.absent:
            self.deaf = ""
            return await self._complete(seg, await self.recognizer.transcribe(seg, leisure, **said), leisure, said)
        second = asyncio.create_task(other.transcribe(seg, True))
        try:
            lines = await self._complete(seg, await self.recognizer.transcribe(seg, leisure), leisure)
            done, _ = await asyncio.wait({second}, timeout=min(VOD_AHEAD, max(0.1, seg.start - self.playhead - LEISURE)))
            if not done:
                log.info("the second engine is too slow for %.0f s", seg.start)
            elif e := second.exception():
                log.warning("the second engine fails: %r", e)
                self.deaf = f"第二识别引擎不可用，已回退单引擎识别。{str(e)[:160]}"
            else:
                self.others = [x for x in self.others if not seg.start <= (x.start + x.end) / 2 <= seg.end] + second.result()
                self.deaf = ""
        finally:
            second.cancel()
        return lines

    async def _complete(self, seg: Segment, lines: list[Line], leisure: bool, said: dict | None = None) -> list[Line]:
        """With what was passed over in a part of a recording, if there is time to hear it once more."""
        least = self.recognizer.leaves
        if not least or not leisure or not lines and not seg.sure:
            return lines
        for part in seg.unheard([(x.start, x.end) for x in lines], least):
            if self.follower.sung(part.start, part.end):
                continue
            try:
                more = await self.recognizer.transcribe(part, leisure, again=True, **(said or {}))
            except EngineError as e:
                log.info("no second look at what was passed over: %s", e)
                break
            log.info("passed over from %.0f to %.0f s: %s", part.start, part.end, [x.text for x in more])
            lines = sorted(lines + more, key=lambda x: x.start)
        return lines

    async def _asr_commit(self) -> None:
        """Publishes results in stream order even when recognition ran in parallel."""
        while True:
            sid, seg, how, task = await self.commit_queue.get()
            try:
                lines = await task
            except EngineError as e:
                self.problem = str(e)
                if not self._given_up(e, sid) and not self._later(sid, seg.start, self._hear_again, sid, seg):
                    self.missed = True
                    self.pending.pop(sid, None)
                if e.fatal:
                    await asyncio.sleep(2)
                continue
            except Exception as e:  # noqa: BLE001
                log.exception("recognition failed")
                self.problem = f"识别出错：{type(e).__name__}: {str(e)[:160]}"
                if not self.export or not self._given_up(EngineError(self.problem), sid) and not self._later(sid, seg.start, self._hear_again, sid, seg):
                    self.missed = True
                    self.pending.pop(sid, None)
                continue
            if not self.problem.startswith(UNTRANSLATED):
                self.problem = self.deaf
            if lines or seg.sure:
                self.vain = 0
            else:
                self.vain += 1
            gone = []
            if self.source and not self.source.is_live:
                # Around the edge of a part heard earlier, the new lines replace the old ones. Segments of
                # the same visit never overlap.
                old = {i for a, b, _, i in self.heard if min(b, seg.end) - max(a, seg.start) > 0.1}
                gone = [c for c in self.cues.values() if c.seg in old and seg.start - 0.3 <= (c.start + c.end) / 2 <= seg.end + 0.3]
                for c in gone:
                    del self.cues[c.id]
                    self._paid(c)
                self.pieces.append(seg)
            await self._take(sid, seg.start, seg.end, lines, gone)
            if self.source and not self.source.is_live:
                self.heard.append((seg.start, seg.end, how, sid))
            if self.export and (looking := [t for t in (self.laying, self.searching) if t and not t.done()]):
                await asyncio.wait(looking)  # for the song that this belongs to. Otherwise it would soon be too far back

    async def _take(self, sid: int, start: float, end: float, lines: list[Line], gone: list[Cue] = ()) -> None:
        """What was recognised between two moments becomes subtitles, unless it was sung and the viewer wants something else then."""
        if lines:
            await asyncio.to_thread(self.follower.hear, start, end, [(x.start, x.end, x.text) for x in lines])
        else:
            self.follower.hear(start, end, [])
        self.said = deque((h for h in self.said if not start <= (h.line.start + h.line.end) / 2 <= end), self.said.maxlen)
        async with self.singing:
            await self._think(self.edge if self.source and self.source.is_live else end)
            in_sentences(lines)
            shown = [x for x in lines if not self._sung(x)]
            cues = dict(zip(map(id, shown), self._publish(sid, shown, gone)))
            self.said.extend(Heard(sid, x, cues[id(x)].id if id(x) in cues else 0) for x in lines)
            self._arrange()
        self._fit()

    def _publish(self, sid: int, lines: list[Line], gone: list[Cue] = ()) -> list[Cue]:
        """Makes subtitles of what was recognised in a segment, and has them translated."""
        off = self.translator.provider == "none"
        fresh = []
        for x in lines:
            done = off or x.zh is not None
            cue = Cue(self.next_id, x.start, x.end, x.text, None if off else x.zh, x.lang, "done" if done else "wait", sid, owed=not done)
            self.next_id += 1
            self.cues[cue.id] = cue
            fresh.append(cue)
        waiting = [c for c in fresh if c.state == "wait"]
        if waiting:
            if self.begun_in != self.epoch:
                self.begun, self.begun_in = time.time(), self.epoch
            if sid in self.pending:  # not when the viewer has jumped since
                self.pending[sid][1] = len(waiting)
            self.to_translate.extend(waiting)
            self.translate_event.set()
        else:
            self.pending.pop(sid, None)
            if fresh:
                self._note_lag(fresh[0].start)
        self._send_cues(fresh, gone)
        return fresh

    # ------------------------------------------------------------------ songs

    async def _think(self, upto: float) -> None:
        """Finds out what was sung up to a moment."""
        self.looked_at = upto
        if self.cfg["songs"] == "heard":
            return
        if self.lyrics and self.cfg["songs"] == "lyrics":
            topic = self.terms.topic
            if topic:
                self.lyrics.want(topic)
            for name in filter(None, (topic and topic.name, FOUND)):
                done = self.known.get(name, 0)
                if more := self.lyrics.open(name)[done:]:  # a copy: more are coming in meanwhile
                    self.known[name] = done + len(more)
                    await asyncio.to_thread(lambda: [self.follower.library.add(s) for s in more])
        try:
            await asyncio.to_thread(self.follower.follow, upto)
        except Exception:  # noqa: BLE001 - there are subtitles without this as well
            log.exception("songs could not be followed")
            self.follower.spans = []

    def _sung(self, line: Line) -> bool:
        """Whether something recognised is not shown, because it was sung."""
        if self.cfg["songs"] == "heard" or not self.follower.spans:
            return False
        middle, last = (line.start + line.end) / 2, self.follower.spans[-1]
        what = (last if middle >= last.end else self.follower.at(middle) or last).song
        return what != TALK if self.cfg["songs"] == "quiet" else what >= 0 and not self.follower.aside(line.start, line.end, line.text, line.whole, self.cfg.along())

    def _arrange(self) -> None:
        """Brings the subtitles that are still to come in line with what is known by now about the songs."""
        soon, fresh, gone = self.playhead + 0.5, [], []

        def drop(number: int) -> None:
            if cue := self.cues.pop(number, None):
                gone.append(cue)
                self._paid(cue)

        for h in self.said:
            if h.line.start > soon and self._sung(h.line) != (h.cue == 0):
                if h.cue:
                    drop(h.cue)
                    h.cue = 0
                elif cues := self._publish(h.sid, [h.line]):
                    h.cue = cues[0].id
        lines = self.follower.lyrics(soon, AHEAD) if self.cfg["songs"] == "lyrics" else []
        if self.duration:  # what would only be sung after the end of a recording
            lines = [(key, a, min(b, self.duration), row) for key, a, b, row in lines if a < self.duration - 0.5]
        talk = [(h.line.start, h.line.end) for h in self.said if h.cue and h.line.end > soon]  # over the first or last words of a song
        lines = [x for x in lines if sum(max(0.0, min(b, x[2]) - max(a, x[1])) for a, b in talk) < 0.4 * (x[2] - x[1])]
        keep = {}
        for key, start, end, row in lines:
            old = self.cues.get(self.sung.get(key, 0))
            if old and (abs(old.start - start) < 0.25 or old.start <= soon < old.end):
                keep[key] = old.id
            elif start > soon:
                cue = keep[key] = self._lyric(self.follower.library.songs[key[0]], key[1], start, end, row)
                fresh.append(self.cues[cue])
        for key, number in self.sung.items():
            if keep.get(key) != number and number in self.cues and self.cues[number].end > soon:  # those about to end are not among the lines any more
                drop(number)
        self.sung = {k: n for k, n in self.sung.items() if n in self.cues} | keep
        told = {c.id for c in fresh}
        self._send_cues(fresh + [c for c in self._announce() if c.id not in told], gone)
        if waiting := [c for c in fresh if c.state == "wait"]:
            self.to_translate.extend(waiting)
            self.translate_event.set()
        self._look_for_song()

    def _announce(self) -> list[Cue]:
        """Lets every song tell once what is being sung, and by whom. Returns the lines for which that is new."""
        parts: list[list[Cue]] = []  # the lines of each performance
        for c in sorted((c for c in self.cues.values() if c.lyric), key=lambda c: c.start):
            song, number = c.lyric
            before = parts[-1][-1] if parts else None
            # The same song once more is another performance, unless only a refrain comes back.
            if not before or before.lyric[0] is not song or number <= before.lyric[1] and c.start - before.start > ONCE_MORE:
                parts.append([])
            parts[-1].append(c)
        cards, near = {}, [*self.shown]
        for part, after in zip(parts, [*parts[1:], None]):
            song = part[0].lyric[0]
            if song.made is None and self.lyrics and not self.export:
                self._ask_who(song)
            if not any(c.card for c in part) and not self.follower.certain(song, part[0].start, part[-1].end):
                continue
            told = any(c.card and c.card["at"][0] <= self.playhead for c in part)
            up = None if told else next((x for x in self.shown if x[0] == song.ja and self.playhead < x[1] + CARD and part[0].start - CARD < x[1] < part[-1].end + CARD), None)
            if up:  # it is on the screen, only its line is another one now
                found = min(part, key=lambda c: abs(c.start - up[1])).id, *up[1:]
            else:
                found = self._when_to_tell(part, after[0].start if after else None)
            if found:
                if not told and not up and any(x[0] == song.ja and abs(found[1] - x[1]) < TELL_AGAIN for x in near):
                    continue
                if found[1] > self.playhead:
                    near.append((song.ja, *found[1:]))
                cards[found[0]] = {"at": [round(x, 2) for x in found[1:]], "name": song.ja, "zh": song.zh, **(song.made or {})}
        changed = []
        for c in self.cues.values():
            if c.lyric and c.card != cards.get(c.id):
                c.card = cards.get(c.id)
                changed.append(c)
        self.captions = [(c["name"], *c["at"]) for c in cards.values()]
        return changed

    def _when_to_tell(self, part: list[Cue], after: float | None) -> tuple[int, float, float] | None:
        """When to tell about a song: in its first interlude, or with its first line if it has none. The line that this belongs to, and from
        when until when there is time. `after` is when the next song begins."""
        song = part[0].lyric[0]
        breaks = []
        for c, following in zip(part, [*part[1:], None]):
            k = c.lyric[1]
            silent, sung = c.start + song.sung(k), following.start if following else after
            if k + 1 < len(song.rows) and not (following and following.lyric[1] == k + 1):  # the next line is not there, or not yet
                sung = min(c.start + song.rows[k + 1].start - song.rows[k].start, math.inf if sung is None else sung)
            if sung is not None and sung - silent >= BREAK:
                breaks.append((c, silent, sung - FADES))
        known = {c.id: x for c, *x in breaks}
        if told := next((c for c in part if c.card and c.card["at"][0] <= self.playhead), None):  # once is enough
            return told.id, *known.get(told.id, told.card["at"])

        def in_time(c: Cue, until: float) -> bool:
            return bool(c.card) or until - TO_READ > self.playhead

        if found := next((x for x in breaks if in_time(x[0], x[2])), None):
            return found[0].id, *found[1:]
        last, spans = part[-1], self.follower.spans
        rows, k = song.rows, last.lyric[1]
        goes_on = after is None and (not spans or spans[-1].song >= 0 and self.follower.library.songs[spans[-1].song] is song and not spans[-1].over)
        if goes_on and any(song.rest(j) >= BREAK and last.start + rows[j].start - rows[k].start < (self.duration or math.inf) for j in range(k + 1, len(rows))):
            return None  # it is still to come
        first = next((c for c in part if in_time(c, c.start + CARD)), None)
        return first and (first.id, first.start, first.start + CARD + TO_READ)

    def _ask_who(self, song: Song) -> None:
        async def ask():
            if await self.lyrics.credits(song):
                self._send_cues(self._announce())

        if id(song) not in self.asking and time.time() >= self.lyrics.rest:
            task = self.asking[id(song)] = asyncio.create_task(ask())
            task.add_done_callback(lambda _: self.asking.pop(id(song), None))

    def _lyric(self, song: Song, number: int, start: float, end: float, row: Row) -> int:
        off = self.translator.provider == "none"
        done = off or bool(row.zh)
        cue = Cue(self.next_id, start, end, row.text, None if off else row.zh or None, "", "done" if done else "wait", 0, lyric=(song, number))
        self.next_id += 1
        self.cues[cue.id] = cue
        return cue.id

    def _look_for_song(self) -> None:
        """A song that is not among the known ones is looked for by what was understood of it."""
        spans = self.follower.spans
        if self.cfg["songs"] != "lyrics" or not self.lyrics or not spans or spans[-1].song != UNKNOWN or self.searching and not self.searching.done():
            return
        start, end = max(spans[-1].start, spans[-1].end - 90), spans[-1].end
        tried = [t for t in self.searches if t > spans[-1].start]
        if end - max([start, *tried]) < STRANGE or len(tried) >= SEARCHES:
            return
        lines = [x for x in list(self.follower.lines) if start <= x[0] < end]
        if sum(len(x[2]) >= 8 for x in lines) >= 2:
            self.searches.append(end)
            self.searching = asyncio.create_task(self._search(lines))

    async def _search(self, lines: list) -> None:
        if await self.lyrics.find(lines):
            async with self.singing:
                await self._think(self.looked_at)
                self._arrange()

    async def _listen_on(self) -> None:
        """Goes on thinking about songs while nothing is recognised, and when the viewer wants something else."""
        changed, self.wanted = self.wanted != self.cfg["songs"], self.cfg["songs"]
        live = self.source and self.source.is_live and self.state == "running"
        if (changed or live and self.wanted != "heard" and self.edge - self.looked_at >= LOOKS) and not self.singing.locked():
            async with self.singing:
                await self._think(self.edge if live else self.looked_at)
                self._arrange()
        if live:
            self._hear_whole()
            self._fit()

    def _hear_whole(self) -> None:
        """While somebody sings and it is not known what, the local model hears the last half minute once more, all together."""
        spans = self.follower.spans
        if (self.cfg["songs"] != "lyrics" or not spans or spans[-1].song != UNKNOWN or spans[-1].end - spans[-1].start < EVERY or self.recognizer.provider != "local"
                or not self.ear or self.edge - self.whole_at < EVERY or self.asr_queue.qsize() or self.whole and not self.whole.done()
                or len(self.hearing) < 3 or sorted(self.hearing)[len(self.hearing) // 2] > 1.5):  # a slow computer has enough to do
            return
        self.whole_at = self.edge
        self.whole = asyncio.create_task(self._whole(self.ear.last(WHOLE)))

    async def _whole(self, seg: Segment) -> None:
        # Songs mix languages, and Whisper translates what is not in the one it is told.
        heard = []
        for lang in dict.fromkeys((self.cfg["asr"]["language"], "en")):
            try:
                words, lang = await self.recognizer.follow(seg, lang)
            except Exception as e:  # noqa: BLE001 - it is only tried
                log.info("the last half minute could not be heard again: %r", e)
                return
            heard += [(x.start, x.end, x.text) for x in to_lines(words, lang, seg)]
            await asyncio.to_thread(self.follower.hint, seg.start, seg.end, heard)
            async with self.singing:
                await self._think(self.edge)
                self._arrange()
            if self.follower.spans[-1:] and self.follower.spans[-1].song != UNKNOWN:
                return

    def _fit(self) -> None:
        """Lets the local model look where the lyrics of a known song are in the sound. That finds the place of lines that nobody
        could make out, and shows where a performance takes longer than the disc."""
        if self.cfg["songs"] == "lyrics" and self.recognizer.follows and not (self.laying and not self.laying.done()) and ((job := self._unlaid()) or self._strange()):
            self.laying = asyncio.create_task(self._lay(job))

    def _unlaid(self) -> tuple[float, np.ndarray, list[tuple[int, list[int], float]], float] | None:
        """The next piece of sound to look at: when it begins, the sound, the songs that it may be, with their lines in there and when
        they would have begun, and how much of the sound is new."""
        if self.source and self.source.is_live:
            if self.asr_queue.qsize() or self.edge - self.laid_at < LAID_AGAIN or not self.ear or len(self.hearing) < 3 or sorted(self.hearing)[len(self.hearing) // 2] > 1.5:
                return None
            seg = self.ear.last(LAID)
            if not seg or seg.end - seg.start < LEAST_LAID or not (due := self.follower.due(seg.start, seg.end)):
                return None
            new, self.laid_at = min(LAID, self.edge - self.laid_at), self.edge
            return seg.start, seg.audio, due, new / LAID
        pieces = list(self.pieces)
        for n in sorted({int(t // LAID_EVERY) for x in pieces for t in (x.start, x.end)}):
            start = n * LAID_EVERY
            there = [x for x in pieces if x.end > start and x.start < start + LAID]
            upto = min(start + LAID, max((x.end for x in there), default=0.0))
            if upto < self.playhead or sum(min(x.end, upto) - max(x.start, start) for x in there) < LEAST_LAID:
                continue
            due = []
            for song, rows, begun in self.follower.due(start, upto):
                done = [x for x in self.laid if x[:2] == (song, n)]
                before = max((x[2] for x in done if abs(x[3] - begun) < 2), default=start)
                if len(done) < MOST_LAID and (upto - before >= LEAST_LAID or before < upto == start + LAID):
                    due.append((song, rows, begun))
                    self.laid.append((song, n, upto, begun))
            if not due:
                continue
            return start, self._sound(start, upto), due, 1.0
        return None

    def _sound(self, start: float, end: float) -> np.ndarray:
        """A part of a recording that was heard already."""
        sound = np.zeros(round((end - start) * RATE), np.float32)
        for x in list(self.pieces):
            at = round((x.audio_start - start) * RATE)
            part = x.audio[max(0, -at):max(0, len(sound) - at)]
            sound[max(0, at):max(0, at) + len(part)] = part
        return sound

    def _strange(self) -> tuple[float, int] | None:
        """From when on somebody sings something that should be looked for among all songs, and what it was taken for."""
        live = bool(self.source and self.source.is_live)
        if live and (self.asr_queue.qsize() or not self.ear or len(self.hearing) < 3 or sorted(self.hearing)[len(self.hearing) // 2] > 1):
            return None
        pieces = list(self.pieces)
        since = self.edge - LAID if live else max(self.playhead, min((x.start for x in pieces), default=math.inf))
        upto = self.edge if live else max((x.end for x in pieces), default=0.0)
        if since >= upto:
            return None
        for a, b, song in self.follower.strange(since, upto):
            if live:
                return (since, song) if b > upto - 3 and upto - LAID - max(self.sought, default=-LAID) >= SOUGHT_AGAIN else None
            while b - a >= STRANGE_LEAST:
                if (a + LAID <= upto or b < upto - 3) and not any(abs(a - x) < SOUGHT_AGAIN - 1 for x in self.sought):
                    return a, song
                a += SOUGHT_AGAIN
        return None

    async def _seek(self, at: float, taken_for: int) -> None:
        """Tries all songs on what is sung, by how they begin and by their refrains. Often there is nothing in what was made out of it."""
        self.sought.append(at)
        songs, live = self.follower.library, bool(self.source and self.source.is_live)
        start = at if live else max(0.0, at - 2)
        sound = self.ear.last(LAID).audio if live else self._sound(start, start + LAID)
        for which, whole in (([taken_for], True), (range(len(songs.songs)), False)):
            parts = [(n, x) for n in which if n >= 0 for x in songs.parts(n, whole)]
            if not parts:
                continue
            fit = await self.recognizer.fits(sound, ["".join(r.text for r in songs.songs[n].rows[a:b]) for n, (a, b) in parts])
            best = max(range(len(parts)), key=fit.__getitem__)
            song, (a, b) = parts[best]
            rows = songs.songs[song].rows
            same = "".join(r.sound for r in rows[a:b])
            other = max((x for x, (n, (c, d)) in zip(fit, parts) if n != song or whole and "".join(r.sound for r in rows[c:d]) != same), default=0.0)
            log.info("singing from %.0f s: %s fits %.2f, the next %.2f", start, songs.songs[song].ja, fit[best], other)
            if fit[best] < FITS or fit[best] - other < CLEARLY:
                continue
            [found] = await self.recognizer.lay(sound, [[r.text for r in rows[a:b]]])
            begins = {k: start + x[0] - rows[k].start for k, x in enumerate(found, a) if x and x[1] >= CLEAR}
            if len(begins) < 2:
                continue
            begun, by = self.follower.as_due(song, float(np.median(list(begins.values()))), list(begins))
            laid = [(k + by, start + x[0], x[1]) for k, x in enumerate(found, a) if x and (not by or k in begins)]
            self.follower.find(song, begun, (min(begins) + by, max(begins) + by + 1) if by else (a, b))
            self.follower.lay(song, begun, start, start + len(sound) / RATE, laid)
            async with self.singing:
                await self._think(self.looked_at)
                self._arrange()
            return

    async def _lay(self, job: tuple | None) -> None:
        try:
            while job or (at := self._strange()):
                if job:
                    await self._look_for(job)
                else:
                    await self._seek(*at)
                job = self._unlaid()
        except Exception as e:  # noqa: BLE001 - it is only tried
            log.info("the lyrics could not be looked for in the sound: %r", e)

    async def _look_for(self, job: tuple) -> None:
        start, sound, due, new = job
        places = await self.recognizer.lay(sound, [[self.follower.library.songs[song].rows[k].text for k in rows] for song, rows, _ in due])
        for (song, rows, begun), found in zip(due, places):
            self.follower.lay(song, begun, start, start + len(sound) / RATE, [(k, start + x[0], x[1]) for k, x in zip(rows, found) if x], new)
        async with self.singing:
            await self._think(self.looked_at)
            self._arrange()

    def song(self) -> str:
        """What is being sung where the viewer is."""
        now = self.follower.at(self.playhead) if self.cfg["songs"] == "lyrics" else None
        return self.follower.library.songs[now.song].ja if now and now.song >= 0 else ""

    # ------------------------------------------------------------------ close to the live moment

    @property
    def fast(self) -> bool:
        """Whether the viewer wants to be as close to the live moment as possible. Then the picture never waits for a subtitle."""
        return bool(self.source and self.source.is_live and self.cfg["sync"]["mode"] == "near")

    def _tune(self) -> None:
        """Passes the settings on to what cuts the speech."""
        if ear := self.segmenter:
            s, live = self.cfg["segment"], bool(self.source and self.source.is_live)
            # An engine that hears everything only once gets pieces as long as there is time for.
            words = self.pace().words if live else PIECE
            pause = min(PAUSE, words / 4) if live else PAUSE
            ear.configure(s["threshold"], pause, words if not live or self._again() else words - self._gap(), s["noisy"])
            ear.roll(self._again())

    def _engines(self) -> tuple[str, str]:
        """What hears and what translates, by the names under which their speed is remembered."""
        asr, pen = self.cfg["asr"], self.translator.provider
        ear = f'{asr["provider"]} {asr["local_model"] if asr["provider"] == "local" else asr["models"][asr["provider"]]}'
        if self.cfg.along():
            return f"along {ear}", "pen none"
        return f"ear {ear}", f'pen {pen} {self.cfg["translate"]["models"].get(pen, "")}'

    def _by(self) -> str:
        return "|".join(self._engines())

    def _speed(self) -> tuple[float, float]:
        """Seconds that the engines usually need for a piece of a live stream: as measured now, else earlier, else by experience."""
        def usual(took: deque, name: str, guess: float) -> float:
            if len(took) >= 5:
                return float(np.quantile(sorted(took)[:-1], 0.9))  # a single slow one says nothing
            return self.memory.engine(name, guess)

        (ear, pen), provider = self._engines(), self.translator.provider
        if self.cfg.along():
            return usual(self.hearing, ear, ALONG.get(self.recognizer.provider, UNKNOWN)), 0.0
        guess = EARS.get(ear.removeprefix("ear "), EARS.get(self.recognizer.provider, UNKNOWN))
        return usual(self.hearing, ear, guess), 0.0 if provider == "none" else usual(self.writing, pen, PENS.get(provider, UNKNOWN))

    def _again(self) -> bool:
        """Whether the newest seconds are heard several times. That makes up for the little there is to hear close to the live moment.
        With more time, whole sentences heard once come out a little better."""
        return self.fast and self.recognizer.follows

    def _gap(self) -> float:
        """Seconds between two pieces of the stream, or nothing if it flows."""
        pauses = [x for t, x in self.idle if time.time() - t < 60]
        return min(10.0, float(np.quantile(pauses, 0.8)) if len(pauses) >= 5 else self.source.piece if self.source else 0.0)

    def pace(self) -> Pace:
        """How much time everything gets, and how far behind the live moment the picture is because of it."""
        now, mode = time.time(), "near" if self.cfg["sync"]["mode"] == "near" else "calm"
        recent = [lag for t, lag in self.lags if now - t < 180]
        late = max(float(np.quantile(recent, 0.95)) if len(recent) >= 12 else 0.0, self.words.least(now) - 0.3)
        return pace(mode, *self._speed(), self._closest() if self.quick or self.aside or mode == "near" else self.longest * 1.5 + 3, self.cfg["sync"]["total"], late, self._gap(), self._again())

    def _due_by(self) -> float:
        """What was said before this moment has to be recognised now."""
        now = time.time()
        moment = self.live_edge() - self.pace().words
        pauses = [x for t, x in self.idle if now - t < 30]
        if len(pauses) >= 3 and now - self.beat > 0.15:  # the stream comes in pieces, and the next one takes its time
            moment += max(0.0, float(np.median(pauses)) - (now - self.beat))
        return moment

    def on_stops(self, count: int) -> None:
        """The player tells how often the picture has run dry."""
        if count > self.stops and self.fast:
            log.info("the picture ran dry at %.1f s", self.suggested_delay())
            self.picture.stopped(self.suggested_delay(), time.time())
        self.stops = count

    def _remember(self) -> None:
        """Keeps what this stream has taught for the next time."""
        if self.source and self.source.is_live and len(self.hearing) >= 5:
            now, (ear, pen), (hears, writes) = time.time(), self._engines(), self._speed()
            engines = {ear: hears} | ({pen: writes} if len(self.writing) >= 5 else {})
            delays = {self._by(): self.words.least(now)} | ({"": self.picture.least(now)} if self.fast else {})
            self.memory.keep(self.url, delays, engines)

    def relearn(self) -> None:
        """Forgets what was measured in this stream, since the viewer wants it to be found out anew."""
        self.picture, self.words = Picture(), Picture()
        for old in (self.lags, self.tardy, self.hearing, self.writing, self.peaks):
            old.clear()

    async def _follow(self) -> None:
        """Hears the newest seconds again and again, for an engine that can do that."""
        await self.prepared.wait()  # loading the model takes long, and says nothing about how fast it is
        while True:
            await asyncio.sleep(0.05)
            ear = self.segmenter
            if not ear or not ear.rolling or self.recognizer.absent:
                continue
            now = time.time()
            if len(self.idle) >= 3 and now - self.beat <= 0.15 and now - self.idle[-1][0] < 1:
                continue  # a piece of the stream is just coming in
            ear.forget(self.live_edge() - self.suggested_delay() - TOO_LATE)
            if not (piece := ear.due(self._due_by())):
                continue
            sid, t = self.next_id, time.time()
            self.next_id += 1
            self.pending[sid] = [piece.seg.start, None]
            try:
                words, lang = await self.recognizer.follow(piece.seg)
            except Exception as e:  # noqa: BLE001
                if not isinstance(e, EngineError):
                    log.exception("recognition failed")
                self.problem = str(e) if isinstance(e, EngineError) else f"识别出错：{type(e).__name__}: {str(e)[:160]}"
                self.pending.pop(sid, None)
                ear.skip()
                await asyncio.sleep(2)
                continue
            self.hearing.append(time.time() - t)
            if not self.problem.startswith(UNTRANSLATED):
                self.problem = ""
            words = ear.settle(piece, words, self._due_by())
            await self._take(sid, piece.seg.start, words[-1][1] if words else piece.seg.start, [x for x in to_lines(words, lang, piece.seg) if re.search(r"[^\W_ーっッ]", x.text)])

    def _given_up(self, e: Exception, id: int) -> bool:
        """An export ends when the engine cannot go on, such as when the quota is used up. It can be continued from there."""
        given_up = self.export and self.state != "error" and (isinstance(e, EngineError) and e.fatal or self.failed[id] >= TRIES)
        if given_up:
            self._fail(str(e))
        return self.export and self.state == "error"

    def _later(self, id: int, start: float, action, *args) -> bool:
        """Has another go at a part of a recording that failed, if there is still time for it."""
        wait = AGAIN * 2 ** self.failed[id]
        self.failed[id] += 1
        if due := self._ahead(start, wait + LEISURE):
            self.loop.call_later(wait, action, *args)
        return due

    def _hear_again(self, sid: int, seg: Segment) -> None:
        if sid in self.pending:  # otherwise the viewer has jumped since
            self.asr_queue.put_nowait((sid, seg))

    # ------------------------------------------------------------------ translation

    async def _translate_loop(self) -> None:
        running = self.translating
        while True:
            await self.translate_event.wait()
            self.translate_event.clear()
            while self.to_translate:
                while len(running) >= 3:
                    await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                batch = self._next_batch()
                if not batch:
                    break
                task = asyncio.create_task(self._translate(batch))
                running.add(task)
                task.add_done_callback(running.discard)
            if self.to_translate:  # lines that wait for more of them, but not for ever
                self.loop.call_later(0.2, self.translate_event.set)

    def _next_batch(self) -> list[Cue]:
        """Lines that belong together. What the viewer will see next comes first, also after a jump."""
        # Right after a jump, the lines just before it are still wanted: the picture waits until they are done.
        seen = self.playhead if self.playhead > self.begin else self.begin - LEAD_IN
        queue = sorted((c for c in self.to_translate if c.id in self.cues), key=lambda c: (c.end < seen, c.start))
        self.to_translate = deque(queue)
        if self._can_wait(queue):
            return []
        most = MORE if queue and self._ahead(queue[0].start, ROOM) else GROUP
        near = [c for c in queue[: most + 1] if abs(c.start - queue[0].start) < 90]
        if len(near) > most:  # better between two topics than between a question and its answer
            near = near[: max(range(most - 5, most + 1), key=lambda k: near[k].start - near[k - 1].end + k * 0.05)]
        taken = {c.id for c in near}
        self.to_translate = deque(c for c in queue if c.id not in taken)
        return near

    def _can_wait(self, queue: list[Cue]) -> bool:
        """Translated a few at a time, and without what is said next, lines are understood less well. So they wait for more of them,
        as long as that does not make them late."""
        if not queue or not self.source or self.state == "ended":
            return False
        first = queue[0].start
        if self.export:
            return len(queue) < MORE + 3 and (not self.at_end or any(left is None for _, left in self.pending.values()))
        if self.source.is_live:
            p = self.pace()
            return not self.fast and len(queue) < GROUP and self.live_edge() - first < p.delay - p.pen - SPARE["calm"]
        if self.duration and self.edge >= self.duration - 2 and not self.asr_queue.qsize() and not self.commit_queue.qsize():
            return False  # there will be no more
        if first < self.playhead + ROOM:
            # Before playing begins, or goes on after a jump, there is a moment for it. Later nothing is worth coming late.
            return self.playhead <= self.begin and max(c.end for c in queue) < first + VIEW and time.time() - self.begun < FIRST
        return len(queue) < MORE + 3

    async def _translate(self, batch: list[Cue]) -> None:
        context = self._context(batch[0].start, 16 if self.source and not self.source.is_live else 8)
        first, final = batch[0].start - 0.5, max(c.end for c in batch) + 0.5
        second = "\n".join(x.text for x in sorted(self.others, key=lambda x: x.start) if x.end > first and x.start < final)
        last = max(c.start for c in batch)
        live = bool(self.source and self.source.is_live)
        view, most = (30, 4) if live else (VIEW, VIEWED)
        after = [c.heard for c in sorted(self.cues.values(), key=lambda c: c.start) if last < c.start < last + view][:most]
        # In a recording there is usually time to think first, which brings out names and words that were misheard.
        think = self._ahead(min(c.start for c in batch), ROOM - 15)
        names, own = self.terms.list, {c.id for c in batch}
        said = [(c.src, c.zh) for c in sorted(self.cues.values(), key=lambda c: c.start) if c.zh and c.id not in own]
        t = time.time()
        try:
            out, fixes = await self.translator.translate([c.heard for c in batch], context, batch[0].lang, after, think, said, second, self._begun(batch[0]))
            if live:
                self.writing.append(time.time() - t)
            for cue, zh in zip(batch, out):
                if zh is None and cue.state == "done":
                    continue  # a second look that brought nothing: keep the first translation
                cue.zh, cue.state = zh, "done" if zh is not None else "error"
                if not cue.lyric:
                    cue.src = replace_words(cue.heard, fixes)
                elif zh and self.lyrics:
                    self.lyrics.learn(*cue.lyric, zh)
            self._look_back(batch, fixes)
            if self.problem.startswith(UNTRANSLATED):
                self.problem = ""
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, EngineError):
                log.exception("translation failed")
            self.problem = f"{UNTRANSLATED}{e}"
            waiting = [c for c in batch if c.state == "wait"]
            if waiting and self._given_up(e, waiting[0].id):
                return
            if waiting and self._later(waiting[0].id, waiting[0].start, self._translate_again, waiting):
                return
            for cue in waiting:
                cue.state = "error"
        self._send_cues(batch)
        if self.terms.list and self.terms.list is not names:  # they arrived while this was under way
            self._renew(batch)
        for cue in batch:
            self._paid(cue)

    def _translate_again(self, cues: list[Cue]) -> None:
        self.to_translate.extend(cues)
        self.translate_event.set()

    def _paid(self, cue: Cue) -> None:
        """The picture need not wait for this line any longer."""
        entry = self.pending.get(cue.seg) if cue.owed else None
        cue.owed = False
        if entry and entry[1]:
            entry[1] -= 1
            if not entry[1]:
                self.pending.pop(cue.seg, None)
                self._note_lag(entry[0])

    def _look_back(self, batch: list[Cue], fixes: dict[str, str]) -> None:
        """A word understood only now may have been wrong a few lines earlier. Those lines are still
        waiting to be shown, because the picture is delayed, so they can be translated again in time."""
        if not fixes:
            return
        queued = {c.id for c in self.to_translate} | {c.id for c in batch}
        again = [c for c in self.cues.values() if c.start > self.playhead + 1.5 and c.start < batch[0].start and c.state == "done"
                 and not c.redone and not c.lyric and c.id not in queued and replace_words(c.src, fixes) != c.src]
        for c in again:
            c.redone = True  # the present translation stays up until the new one arrives
        self.to_translate.extend(again)
        if again:
            log.info("translating %d earlier line(s) again: %s", len(again), fixes)
            self.translate_event.set()

    async def _inform(self, source: Source) -> None:
        """Gathers what the site says about the programme, while the video is already starting."""
        page, name = source.about, source.name or self.page_title
        self.terms.channel, self.terms.poster, self.terms.title = source.author, source.poster, "" if MEDIA_EXT.search(name) or name == self.url else name
        if not page and not self.file and not is_media(self.url):
            # The page as sent and the page as shown can both be lacking: one is a mere shell, the other shortened.
            page = max(self.page, await asyncio.to_thread(about.fetch, self.url, UA), key=len)
            if POSTED.search(urlsplit(self.url).netloc):
                page = re.sub("^出演：", "投稿者：", page, flags=re.M)  # the author of the page is all that these sites name
        self.terms.page = about.complete(about.undated(page) if source.is_live else page, 频道=self.terms.channel, 标题=self.terms.title, 分类=source.category)
        self.terms.known = True
        self.background = (self.terms.key(), 0.0)
        self._send_terms()

    def pick(self, name: str, keep: bool) -> None:
        """The viewer has chosen a knowledge file. What was shown stays as it is."""
        self.terms.pick(name, keep)
        self.background = (self.terms.key(), 0.0)  # there is nothing to wait for
        self._send_terms()

    def _watch_background(self, now: float) -> None:
        """Looks up the names behind the background once the page is known, and again after it was changed."""
        if not self.informed or not self.informed.done():
            return
        key = self.terms.key()
        if key != self.background[0]:
            self.background = (key, now)
        if key != self.studied and now - self.background[1] >= SETTLE:
            self.studied = key
            if self.studying:
                self.studying.cancel()
            self.studying = asyncio.create_task(self._study())

    async def _study(self, again: bool = False) -> None:
        before = self.terms.list
        await self.terms.study(again)
        if self.terms.list or before:
            self._renew(list(self.cues.values()))
        if self.maker:
            self.maker.by_itself(self.terms)

    def restudy(self) -> None:
        """Forgets what is known about the background, because the viewer wants it done anew."""
        if self.studying:
            self.studying.cancel()
        self.studied = self.terms.key()
        self.studying = asyncio.create_task(self._study(True))

    def want_danmaku(self) -> None:
        """Fetches the messages of the site if they are to be shown. On the page itself the site does that."""
        if not self.source or self.blind or self.file or self.closed or not self.cfg["ui"].get("danmaku", True):
            return
        if not self.danmaku:
            self.danmaku = Danmaku(self.url, self.source.is_live, lambda view, rows: self.broadcast(self.remarks(view, rows)), lambda: self.playhead, self._moment)
        self.danmaku.start()

    def remarks(self, view: dict | None = None, rows: list | None = None) -> dict:
        """The messages for the player: new ones, or all there are."""
        d = self.danmaku
        return {"type": "danmaku", "sid": self.id, "all": rows is None, **(view or (d.view() if d else {"state": "", "note": ""})), "items": list(d.items) if rows is None and d else rows or []}

    def _moment(self, at: float) -> float | None:
        """Which time of the subtitles the live moment had back then."""
        return None if self.steady_from == math.inf else self.live_edge() - (time.time() - at)

    def _send_terms(self) -> None:
        self.broadcast({"type": "terms", "sid": self.id, "terms": self.terms.public()})

    def _renew(self, cues: list[Cue]) -> None:
        """Lines translated without the names get another go, if there is still time before they are shown."""
        self.translator.known.clear()  # what was concluded without the names may be wrong
        queued = {c.id for c in self.to_translate}
        again = [c for c in cues if c.start > self.playhead + 1.5 and c.state == "done" and c.id not in queued and not c.lyric]
        if again:  # the present translation stays up until the new one arrives
            log.info("translating %d line(s) again with the names", len(again))
            self.to_translate = deque(sorted([*self.to_translate, *again], key=lambda c: c.start))
            self.translate_event.set()

    def retranslate(self, start: float) -> int:
        """Translate the lines from `start` on again, after the prompts changed."""
        if self.translator.provider == "none":
            raise EngineError("请先选择翻译引擎")
        queued = {c.id for c in self.to_translate}
        cues = [c for c in self.cues.values() if c.end >= start and c.id not in queued and c.state != "wait" and not c.lyric]
        for c in cues:
            c.state = "wait"
        self.to_translate.extend(cues)
        self.translate_event.set()
        return len(cues)

    def _send_cues(self, cues: list[Cue], gone: list[Cue] = ()) -> None:
        cues = [c for c in cues if c.id in self.cues]
        if cues or gone:
            self.broadcast({"type": "cues", "sid": self.id, "cues": [c.public() for c in cues], "gone": [c.id for c in gone]})

    # ------------------------------------------------------------------ sync

    def live_edge(self) -> float:
        """The live moment, smoothed.

        Data arrives in bursts of one source segment, so the newest sample jumps. The upper
        envelope of (edge - wall clock) is a steady line that advances with real time.
        """
        now = time.time()
        return now + max((d for _, d in self.edge_log), default=self.edge - now)

    def _note_lag(self, start: float) -> None:
        # Connecting delivers several old segments at once; their age says nothing about our speed.
        if self.source and self.source.is_live and start >= self.steady_from:
            lag, delay = self.live_edge() - start, self.suggested_delay()
            self.lags.append((time.time(), lag))
            self.tardy.append(lag > delay + 0.3)
            if sum(self.tardy) >= 2:
                log.info("subtitles come %.1f s after their words, with a delay of %.1f s", lag, delay)
                self.words.stopped(delay, time.time())
                self.tardy.clear()

    def ready(self) -> float:
        """Subtitles are final for everything before this moment."""
        settled = self.segmenter.settled if self.segmenter else 0.0
        if self.state == "ended":
            settled = self.edge
        return min([settled] + [p[0] for p in self.pending.values()])

    def suggested_delay(self) -> float:
        """How far behind the live moment the picture is best shown now."""
        delay = self.pace().delay
        if not self.fast and self.pending and self.ready() >= self.steady_from and time.time() - self.beat < 8:
            delay = max(delay, self.live_edge() - self.ready())  # the picture waits for what is overdue, so it will be later anyway
        return min(MAX_BACKLOG, delay)

    def _closest(self) -> float:
        """The smallest delay at which the picture itself is there in time, unless it comes from elsewhere. Within what counts as close there is room for every hiccup,
        beyond that only for what happens all the time. Where it has stopped nevertheless, experience counts."""
        if self.aside:
            return 0.0
        want, now = 2.0, time.time()
        late = [x for t, x in self.peaks if now - t < 120]
        piece = self.source.piece if self.source else 0.0
        if len(late) >= 3:
            want = max(want, min(max(CLOSE, piece + 2.5), max(late) + DELIVERY))
        if len(late) >= 8:
            want = max(want, float(np.quantile(late, 0.8)) + DELIVERY)
        else:  # little is known yet, but no piece can come before it is complete
            want = max(want, piece + POLL + DELIVERY)
        return max(want, self.picture.least(now))

    def _mark_edge(self) -> None:
        if self.source and self.source.is_live and self.state == "running":
            now = time.time()
            self.edge_log.append((now, self.edge - now))
            while self.edge_log and now - self.edge_log[0][0] > 60:
                self.edge_log.popleft()

    async def _housekeeping(self) -> None:
        rest, was = False, None
        while True:
            await asyncio.sleep(0.5)
            now = time.time()
            LOCAL.watch()
            self.full.append(LOCAL.crowded())
            if self.source and self.source.is_live and self.state == "running":
                self._mark_edge()
                self._tune()
                if now - self.last_client > IDLE_STOP:
                    self.state, self.note = "ended", "播放器已关闭，已停止拉流"
                    self.closed_by_idle()
                elif self.aside and now - self.page_seen > PAGE_STOP:
                    self.state, self.note = "ended", "原网页已关闭，已停止拉流"
                    self.closed_by_idle()
                elif now - self.playhead_moved > PAUSE_STOP:
                    self.state, self.note = "ended", "暂停时间过长，已停止拉流"
                    self.closed_by_idle()
            self._watch_background(now)
            await self._listen_on()
            if self.export and not self.finished and self.state != "error":
                if hasattr(ctypes, "windll"):
                    ctypes.windll.kernel32.SetThreadExecutionState(1)  # the computer counts as in use, and does not go to sleep
                self.progress.append((now, self.ready()))
                before, rest = rest, self._nothing_left()
                self.finished = before and rest  # some work only begins when the rest is done
            self.broadcast(self.status())
            if (now_is := (self.state, self._trouble(), self.note if self.state in ("error", "ended") else "")) != was:
                was = now_is
                log.info("%s", "；".join(x for x in now_is if x))

    def _trouble(self) -> str:
        """What the viewer should know."""
        return "显存不足，字幕生成明显变慢；请关闭占显存程序或换用轻量模型" if sum(self.full) >= 6 and self.state == "running" else self.problem

    def _nothing_left(self) -> bool:
        """Whether an export has all it can get."""
        under_way = [t for t in (self.laying, self.searching, self.whole, self.studying, self.informed, *self.asking.values(), *self.translating) if t and not t.done()]
        return (self.at_end and not self.pending and not self.to_translate and not under_way and self.studied == self.terms.key()
                and not any(c.state == "wait" for c in self.cues.values()))

    def _left(self) -> float | None:
        """Seconds that an export will still take, going by the last two minutes."""
        if self.finished or not self.duration or len(self.progress) < 20:
            return None
        (t, a), (now, b) = self.progress[0], self.progress[-1]
        return round((self.duration - b) * (now - t) / (b - a)) if b > a + 1 else None

    def closed_by_idle(self) -> None:
        for t in self.tasks[:1]:
            t.cancel()
        self._kill()

    def on_playhead(self, t: float, epoch: int = 0) -> None:
        if epoch != self.epoch or self.export:  # sent before a jump
            return
        if abs(t - self.playhead) > 0.05:
            self.playhead_moved = time.time()
        back, self.playhead = t < self.playhead - 5, t
        self.shown = [x for x in self.shown if x[1] <= t]  # whoever goes back is told again at the same place
        self.shown += [x for x in self.captions if x[1] <= t < x[1] + CARD and not any(y[0] == x[0] and abs(y[1] - x[1]) < CARD for y in self.shown)]
        if back:  # what is told about a song may have its place earlier now
            self._send_cues(self._announce())

    async def align(self, piece: np.ndarray, patience: float) -> float | None:
        """At which moment the page is that has just played this piece of sound. It may be ahead of what was read here, so there is some `patience`."""
        until = time.time() + patience
        while self.tape and not self.closed:
            if (t := await asyncio.to_thread(self.tape.when, piece)) is not None or time.time() > until:
                return t
            await asyncio.sleep(1)
        return None

    def apply_settings(self) -> None:
        if self.method != self._method():
            self.method = ""
        self._tune()
        self.translator.known.clear()  # they may have followed from a background that has changed
        if self.terms.note:
            self.studied = None  # the new settings may have repaired what was wrong
        self.problem = ""

    def status(self) -> dict:
        now = time.time()
        live = bool(self.source and self.source.is_live)
        recent = [x for t, x in self.lags if now - t < 60]
        p = self.pace() if live else None
        return {
            "type": "status", "sid": self.id, "state": self.state, "note": self.note, "problem": self._trouble(), "sites": self.sites and self.state == "error", "hunt": self.hunt and self.state == "error",
            "title": self.title, "url": self.url, "live": live, "now": now,
            "edge": round(self.edge, 3), "line": round(self.live_edge() - now, 3) if live else None,
            "playable": round(self.playable, 3), "ready": round(self.ready(), 3),
            "first": round(self.segments[0].start, 3) if self.segments else round(self.run_from, 3),
            "duration": round(self.duration, 3), "seekable": self.seekable, "epoch": self.epoch, "begin": round(max(0.0, self.playhead), 3),
            "file": self.file.public() if self.file else None, "complete": not live and self.all_there, "aside": self.aside,
            "export": {"done": self.finished, "left": self._left()} if self.export else None,
            "suggested": round(self.suggested_delay(), 1) if live else 0, "segment": round(self.longest, 2),
            "pace": {"words": round(p.words, 1), "ear": round(p.ear, 1), "pen": round(p.pen, 1), "held": p.held, "known": len(self.hearing) >= 5} if p else None,
            "fast": self.fast, "quick": self.quick, "keys": self.keys(), "lag": round(float(np.median(recent)), 1) if len(recent) > 4 else None,
            "song": self.song(), "backlog": self.asr_queue.qsize(), "translating": len(self.to_translate),
            "runs": [{"cc": r.cc, "offset": r.base} for r in self.runs if r.cc >= 0],
            "via": self.source.via if self.source else "", "codec": self.codec,
            "quality": self.source.quality if self.source else "", "qualities": self.source.qualities if self.source else [],
            "usage": self.usage.as_dict(),
        }


def clean_cache() -> None:
    if CACHE_DIR.is_dir():
        shutil.rmtree(CACHE_DIR, ignore_errors=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
