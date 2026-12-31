"""Lyrics with their times and a Chinese translation, for the songs of a topic and for those that turn up.

They are fetched from the net on this computer when the viewer asks for them, and kept in the folder lyrics beside the settings: one file for
each topic of knowledge file, and one for songs that were found by what was heard of them. NetEase Cloud Music has nearly every Japanese song,
mostly with a translation. LRCLIB has some more, without one. What lacks a translation gets it from the viewer's own engine while the
song is on, and keeps it.

A wrong song in here does little harm: it is shown only if what is heard agrees with it, line after line.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import aiohttp

from .config import RUNTIME
from .knowledge import Topic
from .songs import Library, Row, Song, agreement, letters
from .sound import plain

log = logging.getLogger("livesub.lyrics")
FOLDER = RUNTIME / "lyrics"
FOUND = "听出来的歌"  # the file for songs of no topic
NETEASE, LRCLIB = "https://music.163.com/api", "https://lrclib.net/api"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"}
AT_ONCE = 3  # songs looked up side by side
AGAIN = 30 * 86400  # seconds until a song without lyrics is looked up once more
RULES = 3  # of looking them up. With new ones, songs without lyrics or from LRCLIB are looked up at once
REST = 600  # seconds until the next try after the site refused
FORM = 1  # of the files; what `letters` makes of a line stands in them
LEAST = 5  # lines, less is no song
SURE = 25.0  # votes that a song found by its words needs, see songs.py

STAMP = re.compile(r"\[(\d+):(\d+)(?:[.:](\d+))?\]")
CREDIT = re.compile(r"^\s*(作[词詞曲]|编曲|編曲|[词詞曲唱]|歌手|演唱|原唱|翻[译譯]|制作|by|lyrics?|music|arrange\w*|vocals?|混音|母带|和声|吉他|贝斯|鼓|录音|监制|出品|发行|企划|封面"
                    r"|OP|SP|ISRC|[\w\s/]{1,14})\s*[:：]", re.I)
SINGER = re.compile(r"^[^:：\s]{1,16}[:：]\s*(?=\S)")  # who sings the line, as fans note it
NO_LYRICS = re.compile(r"^\s*(歌|作[词詞曲]|[编編]曲)\s*[:：]|^\S{1,16}\s*[:：]\s*$")  # and what is none of the lyrics anywhere in it
NOT_SUNG = re.compile(r"^\W*(作[词詞曲]|[编編]曲|制作|製作|填[词詞]|翻[译譯]|字幕)[^:：]{0,14}[:：]|^\s*[-–—~～]+\s*(終わり|おわり|完|end|fin)\s*[-–—~～]+\s*$", re.I)  # also at the end
NOTE = re.compile(r"\s*[(（][^()（）]*(翻[译譯]|转载|字幕组)[^()（）]*[)）]|^\W*(填[词詞]|翻[译譯]|校对|字幕)[^:：]{0,6}[:：].*|^[^(（]*(未经.{0,8}(授权|允许)|(禁止|请勿).{0,6}转载).*$")  # of who translated it
MAKERS = {"歌手": "歌 歌手 演唱 原唱 唱 vocal vocals singer", "作词": "作词 作詞 词 詞 填词 词曲 詞曲 lyric lyrics lyricist words", "作曲": "作曲 曲 词曲 詞曲 music composer composed",
          "编曲": "编曲 編曲 arrange arranger arranged arrangement"}
MAKER = re.compile(r"^\s*([^:：]{1,24}?)\s*[:：]\s*(\S.{0,90}?)\s*$")
NOBODY = {"无", "暂无", "未知", "none", "unknown", "-", "—"}
SAME = 0.5  # of the lines have to be the same in two texts of one song
OTHER_VERSION = re.compile(r"tv size|movie size|short|ver\.|remix|live", re.I)
WITHOUT_VOICE = re.compile(r"off.?vocal|instrumental|カラオケ|伴奏", re.I)


class Refused(Exception):
    """The site does not answer, or not any more."""


def stamped(text: str) -> list[tuple[float, str]]:
    """The lines of an LRC file by time. A line can have several times."""
    out = []
    for line in (text or "").splitlines():
        body = " ".join(STAMP.sub("", line).split())
        out += [(int(m) * 60 + int(s) + (int(f) / 10 ** len(f) if f else 0), body) for m, s, f in STAMP.findall(line)]
    return sorted(out, key=lambda r: r[0])


def rows(text: str, translation: str = "", length: float = 0) -> list[Row]:
    """The lines that are sung, without the names of those who made the song."""
    lines, zh, out = stamped(text), {round(t, 2): x for t, x in stamped(translation) if x}, []
    names = [m[0].rstrip(" :：") for _, x in lines[12:] if (m := SINGER.match(x))]
    marked = len(names) >= 3
    bare = (lambda x: SINGER.sub("", x)) if marked else str
    for i, (at, line) in enumerate(lines):
        if not line or NO_LYRICS.match(line) or i < 12 and CREDIT.match(line) and not (marked and (i > 4 or re.split("[:：]", line)[0].strip() in names)) or not (sound := letters(bare(line))):
            continue
        end = next((t for t, _ in lines[i + 1:] if t > at + 0.3), length or at + 8)
        out.append(Row(at, end, bare(line), bare(zh.get(round(at, 2), "")), sound))
    return out


def makers(text: str) -> dict[str, str]:
    """Who sings and who made a song, as far as it stands above the lyrics."""
    out: dict[str, str] = {}
    for _, line in stamped(text)[:14]:
        if not (m := MAKER.match(line)) or m[2].lower() in NOBODY:
            continue
        for word in re.split(r"[\s&＆/、・,，]+", m[1].lower()):
            for label, words in MAKERS.items():
                if word in words.split():
                    out.setdefault(label, re.sub(r"\s*/\s*", " / ", m[2]))
    return out


def tag(source: str) -> str:
    """Site and number of a song, of what is noted about where it came from."""
    return " ".join(re.split("[，,]", source)[0].split()[:2])


def alike(title: str, wanted: str) -> float:
    """How much a title found resembles the one wanted. What stands in brackets behind it counts little: a site may leave it out or have another."""
    def bare(x: str) -> str:
        return re.sub(r"[(（\[].*", "", x).strip() or x

    def ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, plain(a), plain(b)).ratio()

    if bare(wanted) == wanted:
        return ratio(bare(title), wanted)
    return max(ratio(title, wanted), ratio(bare(title), bare(wanted)) - 0.05)  # the very same version first


def without_title(ja: str, lines: list[Row]) -> list[Row]:
    """Some lyrics begin with "title - singer" as if it was sung."""
    return lines[1:] if lines and lines[0].start < 1 and plain(lines[0].text).startswith(plain(ja)) and re.search(r"\s[-–—]\s", lines[0].text) else lines


def only_sung(ja: str, lines: list[Row]) -> list[Row]:
    """Without the names of those who made or translated it, which may stand between the lyrics as well."""
    lines = [r for r in without_title(ja, lines) if not NOT_SUNG.match(r.text)]
    for r in lines:
        r.zh = NOTE.sub("", r.zh)
    return lines


class Lyrics:
    def __init__(self, changed=lambda: None, folder: Path | None = None):
        self.http: aiohttp.ClientSession | None = None
        self.changed, self.folder = changed, folder or FOLDER
        self.files: dict[str, dict] = {}  # name of the topic -> what stands in its file
        self.songs: dict[str, list[Song]] = {}  # the same, ready for use. Only ever added to
        self.task: asyncio.Task | None = None
        self.topic = ""  # what is being fetched, or was last
        self.total = self.done = 0
        self.problem = ""
        self.rest = 0.0  # no more questions before this time
        self.asked: set[int] = set()  # songs that were looked at because of their words
        self.pages: dict[str | int, list[dict]] = {}  # name of a singer, or number of a page -> the songs there
        self.turning = asyncio.Lock()  # so that no page is fetched twice
        self.singers: dict[str, list[str]] = {}  # site and number of a song -> who sings it, as the site has it
        self.heads: dict[str, dict[str, str]] = {}  # the same -> what stands above its lyrics
        self.performers: dict[str, set[str]] = {}  # name of a topic -> who sings there

    # ------------------------------------------------------------------ the files

    def _path(self, name: str) -> Path:
        return self.folder / (re.sub(r'[\\/:*?"<>|]', "_", name) + ".json")

    def open(self, name: str) -> list[Song]:
        """The songs that are at hand for a topic."""
        if name not in self.files:
            try:
                data = json.loads(self._path(name).read_text("utf-8"))
                data = data if isinstance(data.get("songs"), dict) else {}
            except (OSError, ValueError, AttributeError):
                data = {}
            self.files[name] = {"form": FORM, "songs": data.get("songs", {})}
            self.songs[name] = []
            for ja, s in self.files[name]["songs"].items():
                try:
                    lines = [Row(*r) for r in s["rows"]]
                except (KeyError, TypeError):
                    continue
                if data.get("form") != FORM:
                    for r in lines:
                        r.sound = letters(r.text)
                if lines := only_sung(ja, lines):
                    self.songs[name].append(Song(ja, s.get("zh", ""), lines, made if isinstance(made := s.get("made"), dict) else None))
        return self.songs[name]

    def _save(self, name: str) -> None:
        path = self._path(name)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.files[name], ensure_ascii=False), "utf-8")
            tmp.replace(path)
        except OSError as e:
            log.warning("cannot keep the lyrics: %s", e)

    def _keep(self, name: str, ja: str, zh: str, lines: list[Row], source: str) -> None:
        made, lines = self._made(source), only_sung(ja, lines)
        self.files[name]["songs"][ja] = {"zh": zh, "from": source, "looked": round(time.time()), "rules": RULES, **({"made": made} if made else {}),
                                         "rows": [[round(r.start, 2), round(r.end, 2), r.text, r.zh, r.sound] for r in lines]}
        if lines and all(s.ja != ja for s in self.songs[name]):  # better ones for a song in use serve from the next start on
            self.songs[name].append(Song(ja, zh, lines, made))

    def _made(self, source: str) -> dict[str, str] | None:
        """Who sings a song and who made it, as far as the site has told."""
        key = tag(source)
        if key not in self.heads and key not in self.singers:
            return None
        made, singers = dict(self.heads.get(key, {})), self.singers.get(key, [])
        # NetEase counts composers among the singers. Whoever stands first does sing.
        others = {plain(x) for label in ("作词", "作曲", "编曲") for x in re.split("[/、,，&＆・]", made.get(label, ""))}
        if singers := singers[:1] + [x for x in singers[1:] if plain(x) not in others]:
            made["歌手"] = " / ".join(singers)
        return {k: made[k] for k in MAKERS if made.get(k)}

    async def credits(self, song: Song) -> bool:
        """Finds out who sings a song and who made it, if it came without that. Tells whether there is something now."""
        name, kept = next(((n, self.files[n]["songs"].get(s.ja)) for n, all_songs in self.songs.items() for s in all_songs if s is song), ("", None))
        if song.made is not None or not kept or time.time() < self.rest:
            return False
        song.made = {}  # it is on its way
        try:
            source = kept.get("from") or ""
            if source.startswith("网易云音乐"):
                number = tag(source).split()[-1]
                self._songs((await self._get(f"{NETEASE}/song/detail", {"ids": f"[{number}]"})).get("songs"))
                await self._read(number, 0)
                made = self._made(source)
            else:
                made = await self._same(song, name)
                if not made and source.startswith("LRCLIB"):
                    who = (await self._get(f"{LRCLIB}/get/{tag(source).split()[-1]}", {})).get("artistName")
                    made = {"歌手": str(who)} if who else None
        except (Refused, asyncio.CancelledError) as e:
            song.made = None
            if not isinstance(e, Refused):
                raise
            log.info("nobody tells who made a song: %s", e)
            self.rest = max(self.rest, time.time() + 60)
            return False
        song.made = kept["made"] = made or {}
        await asyncio.to_thread(self._save, name)
        return bool(made)

    async def _same(self, song: Song, name: str) -> dict[str, str] | None:
        """The same for lyrics from elsewhere: by a song of that title which has the same words, or none but the right singers."""
        lines, tried = [r.sound for r in song.rows if len(r.sound) >= 8], set()
        for words in dict.fromkeys(((f"{song.ja} {name}" if name != FOUND else song.ja), song.ja)):
            for x in [x for x in await self._search(words) if x["id"] not in tried and alike(x["name"], song.ja) >= 0.9 and not WITHOUT_VOICE.search(x["name"])][:3]:
                tried.add(x["id"])
                there = "".join(r.sound for r in await self._read(x["id"], x["length"]))
                ours = alike(x["name"], song.ja) > 0.97 and any(n in plain(x["by"]) for n in self.performers.get(name, ()))
                if lines and sum(s in there for s in lines) >= SAME * len(lines) or not there and ours:
                    return self._made(f"网易云音乐 {x['id']}")
        return None

    def learn(self, song: Song, number: int, zh: str) -> None:
        """Keeps the translation of a line that had none."""
        song.rows[number].zh = zh
        for name, all_songs in self.songs.items():
            if any(s is song for s in all_songs):
                kept = self.files[name]["songs"][song.ja]["rows"]
                if number < len(kept) and kept[number][2] == song.rows[number].text:  # there may be better ones by now
                    kept[number][3] = zh
                    self._save(name)

    def view(self) -> dict:
        songs = self.files.get(self.topic, {}).get("songs", {})
        return {"topic": self.topic, "total": self.total, "done": self.done, "found": sum(bool(s.get("rows")) for s in songs.values()),
                "busy": self.busy, "problem": self.problem}

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # ------------------------------------------------------------------ the songs of a topic

    def want(self, topic: Topic) -> None:
        """Sees to it that the songs of a topic are here. Does nothing if they are, or are on their way."""
        self.performers[topic.name] = topic.performers
        if self.busy or time.time() < self.rest:
            return
        self.open(topic.name)
        have, now = self.files[topic.name]["songs"], time.time()
        todo = [r for r in topic.songs if not (s := have.get(r["ja"])) or not s.get("rows") and now - s.get("looked", 0) > AGAIN
                or s.get("rules") != RULES and (not s.get("rows") or str(s.get("from")).startswith("LRCLIB"))]
        if self.topic != topic.name or todo:
            self.topic, self.total, self.done, self.problem = topic.name, len(topic.songs), len(topic.songs) - len(todo), ""
            self.changed()
        if todo:
            self.task = asyncio.create_task(self._gather(topic, todo))
            self.task.add_done_callback(lambda _: self.changed())

    async def _gather(self, topic: Topic, todo: list[dict]) -> None:
        queue, refused = list(reversed(todo)), []

        async def work():
            while queue and not refused:
                r = queue.pop()
                try:
                    lines, source = await self._look_up(topic, r)
                except Refused as e:
                    refused.append(e)
                    return
                old = self.files[topic.name]["songs"].get(r["ja"])
                if old and old.get("rows") and not any(x.zh for x in lines):
                    old["rules"] = RULES  # nothing better than what is here
                else:
                    self._keep(topic.name, r["ja"], r["zh"], lines, source)
                self.done += 1
                if self.done % 10 == 0:
                    await asyncio.to_thread(self._save, topic.name)
                self.changed()

        await asyncio.gather(*(work() for _ in range(AT_ONCE)))
        self.pages.clear()
        self._save(topic.name)
        if refused:
            log.warning("lyrics cannot be fetched: %s", refused[0])
            self.problem, self.rest = f"歌词暂无法下载，{REST // 60} 分钟后重试（{refused[0]}）", time.time() + REST
        log.info("lyrics of %s: %d of %d songs", topic.name, len(self.songs[topic.name]), self.total)

    async def _look_up(self, topic: Topic, r: dict) -> tuple[list[Row], str]:
        singers = topic.singers.get(r["who"], [])
        least = 2.8 if topic.performers else 1.8  # a title alone is not enough where it is known who sings: others have songs of the same name
        best: tuple[float, list[Row], str] = (0.0, [], "")
        seen: set[int] = set()

        async def places():
            for who in dict.fromkeys([*singers[:2], topic.called, ""]):
                yield await self._search(f"{r['ja']} {who}".strip())
            for who in dict.fromkeys([*singers[:2], topic.called]):  # the search leaves songs out, whatever the words
                yield await self._page(topic, who) if who else []

        async for songs in places():
            found = [dict(x) for x in songs if x["id"] not in seen and alike(x["name"], r["ja"]) >= 0.75 and not WITHOUT_VOICE.search(x["name"])]
            seen |= {x["id"] for x in found}
            for x in found:
                mine = plain(x["by"])
                x["score"] = 2 * alike(x["name"], r["ja"]) + 2 * any(n in mine for n in topic.performers) - 0.6 * bool(OTHER_VERSION.search(x["name"]))
            for x in sorted(found, key=lambda x: -x["score"])[:3]:
                if x["score"] + 0.5 <= best[0]:
                    break
                lines = await self._read(x["id"], x["length"])
                score = x["score"] + 0.5 * (sum(bool(l.zh) for l in lines) > len(lines) / 2)
                if len(lines) >= LEAST and score > best[0]:
                    best = score, lines, f"网易云音乐 {x['id']}"
            if best[0] > 4.2:  # by the right singers, and translated
                break
        if best[0] < 3.5:
            for x in await self._lrclib(r["ja"]):
                score = 2 * alike(str(x.get("trackName")), r["ja"]) + 2 * any(n in plain(str(x.get("artistName"))) for n in topic.performers)
                if x.get("syncedLyrics") and score > max(best[0], least) and len(lines := await asyncio.to_thread(rows, x["syncedLyrics"], "", x.get("duration") or 0)) >= LEAST:
                    best = score, lines, f"LRCLIB {x.get('id')}"
                    self.singers[best[2]] = [str(x["artistName"])] if x.get("artistName") else []
        return best[1:] if best[0] >= least else ([], "")

    # ------------------------------------------------------------------ any other song

    async def find(self, heard: list[tuple[float, float, str, str]]) -> bool:
        """Looks for a song by some of its words, given as from, to, letters and text. Tells whether one was found that agrees with them."""
        self.open(FOUND)
        best, found = SURE, None
        votes = [h[:3] for h in heard]
        if song := await asyncio.to_thread(self._elsewhere, votes):
            source = next(self.files[n]["songs"][song.ja].get("from", "") for n, all_songs in self.songs.items() if any(s is song for s in all_songs))
            self._keep(FOUND, song.ja, song.zh, song.rows, source)
            if song.made is not None:
                self.songs[FOUND][-1].made = self.files[FOUND]["songs"][song.ja]["made"] = song.made
            await asyncio.to_thread(self._save, FOUND)
            return True
        if time.time() < self.rest:
            return False
        try:
            for *_, text in sorted((x for x in heard if 8 <= len(x[3]) <= 60), key=lambda x: -len(x[2]))[:3]:
                for x in (await self._search(text, 1006, 6))[:4]:
                    known = {plain(s.ja) for s in (*self.songs[FOUND], *self.songs.get(self.topic, []))}
                    if x["id"] in self.asked or plain(x["name"]) in known or WITHOUT_VOICE.search(x["name"]):
                        continue
                    self.asked.add(x["id"])
                    song = Song(x["name"], "", await self._read(x["id"], x["length"]))
                    if len(song.rows) >= LEAST and (agrees := agreement(Library([song]).votes(votes)[0])) >= best:
                        best, found = agrees, (song, f"网易云音乐 {x['id']}，{x['by']}")
        except Refused as e:
            log.warning("songs cannot be looked for: %s", e)
            self.rest = time.time() + 60
        if not found:
            return False
        self._keep(FOUND, found[0].ja, "", found[0].rows, found[1])
        await asyncio.to_thread(self._save, FOUND)
        return True

    def _elsewhere(self, votes: list[tuple[float, float, str]]) -> Song | None:
        """The same among the songs of all other topics that are at hand, which takes no question."""
        best, found = SURE, None
        for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            if path.stem in (FOUND, re.sub(r'[\\/:*?"<>|]', "_", self.topic)) or not (songs := self.open(path.stem)):
                continue
            known = {plain(s.ja) for s in self.songs[FOUND]}
            table = Library(songs).votes(votes)[0]
            for n in {int(x) for x in table[:, 0]} if len(table) else ():
                if plain(songs[n].ja) not in known and (agrees := agreement(table[table[:, 0] == n])) >= best:
                    best, found = agrees, songs[n]
        return found

    # ------------------------------------------------------------------ the sites

    async def _get(self, url: str, params: dict) -> dict | list:
        # Somebody who comes back with its cookies is given the songs that are popular, whatever was asked for.
        self.http = self.http or aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar())
        for attempt in range(3):
            try:
                async with self.http.get(url, params=params, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=12)) as r:
                    if r.status == 200:
                        return json.loads(await r.text())  # NetEase calls it plain text
                    why = f"HTTP {r.status}"
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
                why = type(e).__name__
            await asyncio.sleep(1 + 2 * attempt)
        raise Refused(why)

    async def _search(self, words: str, kind: int = 1, limit: int = 10) -> list[dict]:
        data = await self._get(f"{NETEASE}/search/get", {"s": words, "type": kind, "limit": limit})
        if data.get("code") != 200:
            raise Refused(f"网易云音乐 {data.get('code')}")
        return self._songs((data.get("result") or {}).get("songs"))

    def _songs(self, found: list | None) -> list[dict]:
        for x in found or []:
            self.singers[f"网易云音乐 {x['id']}"] = [y for a in x.get("artists") or x.get("ar") or [] for y in re.split(r"\s*[,，]\s*|\s+/\s+", str(a.get("name") or "")) if y]
        return [{"id": x["id"], "name": unicodedata.normalize("NFKC", str(x["name"])), "by": " ".join(str(a.get("name")) for a in x.get("artists") or x.get("ar") or []),
                 "length": (x.get("duration") or x.get("dt") or 0) / 1000} for x in found or []]

    async def _page(self, topic: Topic, who: str) -> list[dict]:
        """The songs that stand on the page of a singer."""
        async with self.turning:
            if who not in self.pages:
                data = await self._get(f"{NETEASE}/search/get", {"s": who, "type": 100, "limit": 5})
                them = [a["id"] for a in (data.get("result") or {}).get("artists") or [] if any(n in plain(str(a.get("name"))) for n in topic.performers)][:2]
                for a in them:
                    if a not in self.pages:
                        self.pages[a] = self._songs((await self._get(f"{NETEASE}/artist/{a}", {})).get("hotSongs"))
                self.pages[who] = [x for a in them for x in self.pages[a]]
            return self.pages[who]

    async def _read(self, number: int | str, length: float) -> list[Row]:
        data = await self._get(f"{NETEASE}/song/lyric", {"id": number, "lv": 1, "kv": 1, "tv": -1})
        text, zh = ((data.get(k) or {}).get("lyric") or "" for k in ("lrc", "tlyric"))
        self.heads[f"网易云音乐 {number}"] = makers(text)
        return await asyncio.to_thread(rows, text, zh, length)

    async def _lrclib(self, title: str) -> list[dict]:
        try:
            data = await self._get(f"{LRCLIB}/search", {"track_name": title})
        except Refused:  # the smaller of the two; without it there are just fewer songs
            return []
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.http:
            await self.http.close()
