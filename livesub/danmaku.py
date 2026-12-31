"""What others write while they watch, to be shown over the picture at the moment it belongs to.

Bilibili keeps a list for every video, with the time in it, and sends what is written in a live room to everybody who is
connected. YouTube has a chat beside a live stream, and replays it with the recording. An ordinary video on YouTube has none.
All of that is open to visitors, so nobody's sign-in is used.

The picture here is behind the live moment, but it is known by how much: a message belongs to what the site was showing when it
was written.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import struct
import time
import zlib
from collections import deque
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import parse_qs, unquote, urlsplit

import aiohttp

from . import bilibili
from .resolver import UA

log = logging.getLogger("livesub.danmaku")
KEEP = 12000  # messages kept of one programme
BACK = 60  # seconds of a replay before the viewer that are kept, once there are too many
AHEAD = 45  # seconds of a replay that are fetched before they are shown
LEAD = 12  # seconds that a message takes across the screen: those that began a moment ago are wanted as well
HELD = {"bilibili-live": 1.5, "youtube": 3.0}  # seconds that the site's own picture is behind the newest that there is of a stream
POLL = 3.0  # seconds between two looks at a running chat
LONG = 100  # letters of a message that are shown
TRIES = (3, 8, 20, 40, 60)  # seconds to wait before another attempt
PICTURE = re.compile(r"https?://[\w.-]+\.(?:ggpht|googleusercontent|hdslb)\.com/\S+")
WHITE = "#ffffff"


class Nothing(Exception):
    """There are no messages to this programme."""


def where(url: str) -> tuple[str, str]:
    """Which site it is, and what to ask it for. Both are empty for all others."""
    parts = urlsplit(url)
    host, query = parts.netloc.lower().split(":")[0], parse_qs(parts.query)
    if room := bilibili.room_id(url):
        return "bilibili-live", room
    if host == "b23.tv" or re.search(r"(^|\.)bilibili\.com$", host) and re.search(r"/video/|/bangumi/play/|/list/|/medialist/|/festival/", parts.path):
        return "bilibili", url
    if host == "youtu.be":
        return "youtube", f"https://www.youtube.com/watch?v={parts.path.strip('/')}"
    if re.search(r"(^|\.)youtube(-nocookie)?\.com$", host):
        if id := query.get("v", [""])[0] or (m[1] if (m := re.match(r"/(?:embed|live|v)/([\w-]{11})", parts.path)) else ""):
            return "youtube", f"https://www.youtube.com/watch?v={id}"
        if re.match(r"/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/live/?$", parts.path):
            return "youtube", f"https://www.youtube.com{parts.path}"
    return "", ""


# ------------------------------------------------------------------ what the sites send

def _color(value) -> str:
    return f"#{int(value) & 0xFFFFFF:06x}"


def _cut(parts: list) -> list:
    """Not more than fits on the screen for a moment. The same little picture ten times over says no more than three of them."""
    out, letters, same = [], 0, 0
    for p in parts:
        if isinstance(p, dict):
            same = same + 1 if out and out[-1] == p else 1
            if same > 3:
                continue
            letters += 2
        elif not (p := " ".join(p.replace("\u200b", "").split()) if not out else re.sub(r"\s+", " ", p)):
            continue
        else:
            p = p[:max(0, LONG - letters)]
            letters += len(p)
        out.append(p)
        if letters >= LONG:
            break
    return out if any(isinstance(p, dict) or p.strip() for p in out) else []


def from_list(xml: str) -> list[dict]:
    """A video on Bilibili. Its messages stand still at the top or the bottom, or move; those that are little programs are left out."""
    out = []
    for m in re.finditer(r'<d p="([\d.]+),(\d+),\d+,(\d+),[^"]*">(.*?)</d>', xml, re.S):
        if m[2] in "123456" and (parts := _cut([unescape(m[4])])):
            out.append({"t": float(m[1]), "still": m[2] in "45", "color": _color(m[3]), "text": parts})
    return sorted(out, key=lambda x: x["t"])


def packets(data: bytes):
    """The messages in what a live room sends: (kind, content). Several may be packed together."""
    while len(data) >= 16:
        size, head, version, kind = struct.unpack(">IHHI", data[:12])
        if size < head:
            return
        body, data = data[head:size], data[size:]
        if version == 2:
            yield from packets(zlib.decompress(body))
        else:
            yield kind, body


def packet(kind: int, content: dict | None = None) -> bytes:
    body = json.dumps(content).encode() if content else b""
    return struct.pack(">IHHII", 16 + len(body), 16, 1, kind, 1) + body


def from_room(event: dict) -> dict | None:
    """One message in a live room of Bilibili."""
    kind = str(event.get("cmd") or "").split(":")[0]
    if kind == "SUPER_CHAT_MESSAGE":
        d = event["data"]
        color = d.get("background_bottom_color")
        return {"text": _cut([str(d.get("message") or "")]), "color": WHITE, "paid": f"¥{d.get('price')}",
                "back": color if re.fullmatch("#[0-9a-fA-F]{6}", str(color)) else "#2a60b2"}
    if kind != "DANMU_MSG":
        return None
    about, text = event["info"][0], str(event["info"][1])
    sticker = about[13] if len(about) > 13 and isinstance(about[13], dict) else {}
    if PICTURE.fullmatch(str(sticker.get("url"))):
        return {"text": [{"url": sticker["url"], "alt": text}], "color": WHITE}
    parts: list = [text]
    try:
        small = json.loads(about[15]["extra"]).get("emots") or {}
    except (LookupError, TypeError, ValueError):
        small = {}
    if small:
        parts = [{"url": small[x]["url"], "alt": x} if x in small and PICTURE.fullmatch(str(small[x].get("url"))) else x
                 for x in re.split("(" + "|".join(map(re.escape, small)) + ")", text) if x]
    parts = _cut(parts)
    return {"text": parts, "color": _color(about[3]), "still": about[1] in (4, 5)} if parts else None


def _runs(message: dict) -> list:
    out = []
    for r in message.get("runs") or []:
        e = r.get("emoji")
        if not e:
            out.append(str(r.get("text") or ""))
        elif e.get("isCustomEmoji"):
            url = max((e.get("image") or {}).get("thumbnails") or [{}], key=lambda x: x.get("width") or 0).get("url") or ""
            if PICTURE.fullmatch(url):
                out.append({"url": url, "alt": (e.get("shortcuts") or [""])[0]})
        else:
            out.append(str(e.get("emojiId") or ""))
    joined: list = []
    for p in out:
        if isinstance(p, str) and joined and isinstance(joined[-1], str):
            joined[-1] += p
        else:
            joined.append(p)
    return _cut(joined)


def from_chat(actions: list) -> list[dict]:
    """Messages of YouTube's chat: `t` in a replay, `at` in a running one, in the clock of the site."""
    out = []
    for a in actions:
        replay, rows = a.get("replayChatItemAction"), [a]
        if replay:
            rows = replay.get("actions") or []
        for row in rows:
            item = (row.get("addChatItemAction") or {}).get("item") or {}
            said, paid = item.get("liveChatTextMessageRenderer"), item.get("liveChatPaidMessageRenderer") or item.get("liveChatPaidStickerRenderer")
            d = said or paid
            if not d:
                continue
            one = {"text": _runs(d.get("message") or {}), "color": WHITE}
            if paid:
                one |= {"paid": str((d.get("purchaseAmountText") or {}).get("simpleText") or ""), "back": _color(d.get("bodyBackgroundColor") or d.get("backgroundColor") or 0x1565C0)}
            if one["text"] or one.get("paid"):
                out.append(one | ({"t": int(replay.get("videoOffsetTimeMsec") or 0) / 1000} if replay else {"at": int(d.get("timestampUsec") or 0) / 1e6}))
    return out


# ------------------------------------------------------------------ fetching

class Danmaku:
    """The messages to one programme, fetched as they are needed. `send` gets the new ones, or None if all of them are to be shown anew. `playhead` says where the viewer is.
    `place` turns a moment of a live stream into the time of the subtitles, or says None as long as that is not known."""

    def __init__(self, url: str, live: bool, send, playhead, place=None):
        self.site, self.about = where(url)
        self.live, self.send, self.playhead, self.place = live, send, playhead, place
        self.items: deque[dict] = deque(maxlen=KEEP)
        self.fresh: list[dict] = []
        self.state = "loading" if self.site else ""  # "" (not on this site) | loading | ready | none | failed
        self.note = ""
        self.task: asyncio.Task | None = None
        self.http: aiohttp.ClientSession | None = None
        self.flushing: asyncio.TimerHandle | None = None

    def view(self) -> dict:
        return {"state": self.state, "note": self.note, "count": len(self.items)}

    def start(self) -> None:
        if self.site and (not self.task or self.state == "failed"):  # the one before may still be closing its connections
            self._set("loading")
            self.task = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self.flushing:
            self.flushing.cancel()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None

    def _set(self, state: str, note: str = "") -> None:
        if (state, note) != (self.state, self.note):
            self.state, self.note = state, note
            self._flush()

    def _put(self, rows: list[dict]) -> None:
        self.fresh = [*self.fresh, *rows][-KEEP:]
        if self.fresh and not self.flushing:  # a crowded room would otherwise send a hundred little parcels a second
            self.flushing = asyncio.get_running_loop().call_later(0.3, self._flush)

    def _flush(self) -> None:
        if self.flushing:
            self.flushing.cancel()
        rows, self.fresh, self.flushing = self.fresh, [], None
        if self.live:
            for r in rows:
                r["t"] = self.place(r["at"])
            self.fresh = [r for r in rows if r["t"] is None]
            rows = [{k: v for k, v in r.items() if k != "at"} for r in rows if r["t"] is not None and r["t"] > 0]  # not what was written before we came
            if self.fresh:
                self.flushing = asyncio.get_running_loop().call_later(1, self._flush)
        for r in rows:
            r["t"] = round(r["t"], 2)
        self.items.extend(rows)
        self.send(self.view(), rows)

    async def _run(self) -> None:
        tries = 0
        async with aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar(), headers={"User-Agent": UA}, timeout=aiohttp.ClientTimeout(total=30)) as self.http:
            while True:
                began = time.time()
                try:
                    await {"bilibili": self._video, "bilibili-live": self._room, "youtube": self._chat}[self.site]()
                    return
                except Nothing as e:
                    self._set("none", str(e))
                    return
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError, LookupError, TypeError, ValueError, zlib.error) as e:
                    tries = 0 if time.time() - began > 120 else tries
                    log.info("no messages from %s for now: %s: %s", self.site, type(e).__name__, str(e)[:200])
                    if tries >= len(TRIES):
                        self._set("failed", "暂无法获取弹幕")
                        return
                    await asyncio.sleep(TRIES[tries])
                    tries += 1

    async def _json(self, url: str) -> dict:
        async with self.http.get(url, headers={"Referer": "https://www.bilibili.com/"}) as r:
            data = await r.json(content_type=None)
        if data.get("code"):
            raise ValueError(f"{data['code']} {data.get('message')}")
        return data.get("data") or data.get("result") or {}

    # -------------------------------------------------------------- Bilibili

    async def _part(self) -> int:
        """The number under which Bilibili keeps the messages to this part of a video."""
        url = self.about
        if urlsplit(url).netloc == "b23.tv":
            async with self.http.get(url) as r:
                url = str(r.url)
        if m := re.search(r"/bangumi/play/(ep|ss)(\d+)", url):
            found = await self._json(f"https://api.bilibili.com/pgc/view/web/season?{'ep_id' if m[1] == 'ep' else 'season_id'}={m[2]}")
            rows = [*(found.get("episodes") or []), *(e for s in found.get("section") or [] for e in s.get("episodes") or [])]
            return next((e["cid"] for e in rows if m[1] == "ss" or str(e.get("id") or e.get("ep_id")) == m[2]), 0)
        query, m = parse_qs(urlsplit(url).query), re.search(r"\b(BV[0-9A-Za-z]{10})", url)
        aid = re.search(r"/video/av(\d+)", url)
        if not m and not aid:
            raise Nothing("当前页面不支持弹幕")
        pages = await self._json("https://api.bilibili.com/x/player/pagelist?" + (f"bvid={m[1]}" if m else f"aid={aid[1]}"))
        number = query.get("p", ["1"])[0]
        return pages[min(max(1, int(number) if number.isdigit() else 1), len(pages)) - 1]["cid"]

    async def _video(self) -> None:
        cid = await self._part()
        async with self.http.get(f"https://comment.bilibili.com/{cid}.xml", headers={"Referer": "https://www.bilibili.com/"}) as r:
            r.raise_for_status()
            rows = from_list((await r.read()).decode("utf-8", "replace"))
        if not rows:
            raise Nothing("当前视频暂无弹幕")
        self._put(rows)
        self._set("ready")

    async def _room(self) -> None:
        room = (await self._json(f"https://api.live.bilibili.com/room/v1/Room/room_init?id={self.about}"))["room_id"]
        conf = await self._json(f"https://api.live.bilibili.com/room/v1/Danmu/getConf?room_id={room}&platform=pc&player=web")
        visitor = (await self._json("https://api.bilibili.com/x/frontend/finger/spi")).get("b_3") or ""  # what the site calls somebody without an account
        host = (conf.get("host_server_list") or [{}])[-1].get("host") or "broadcastlv.chat.bilibili.com"
        async with self.http.ws_connect(f"wss://{host}/sub", headers={"Origin": "https://live.bilibili.com"}, timeout=aiohttp.ClientWSTimeout(ws_receive=45, ws_close=1)) as ws:
            await ws.send_bytes(packet(7, {"uid": 0, "roomid": room, "protover": 2, "platform": "web", "type": 2, "buvid": visitor, "key": conf["token"]}))
            beat = asyncio.create_task(self._beat(ws))
            try:
                async for m in ws:
                    if m.type == aiohttp.WSMsgType.BINARY:
                        self._put([x for kind, body in packets(m.data) if (x := self._event(kind, body))])
                raise ConnectionError("the room has hung up")
            finally:
                beat.cancel()

    def _event(self, kind: int, body: bytes) -> dict | None:
        if kind == 8:
            if json.loads(body).get("code"):
                raise ConnectionError("the room does not let us in")
            self._set("ready")
        if kind != 5:
            return None
        try:
            one = from_room(json.loads(body))
        except (LookupError, TypeError, ValueError):  # the site changes these now and then
            return None
        return one and one | {"at": time.time() - HELD["bilibili-live"]}

    @staticmethod
    async def _beat(ws) -> None:
        while True:
            await ws.send_bytes(packet(2))
            await asyncio.sleep(30)

    # -------------------------------------------------------------- YouTube

    async def _chat(self) -> None:
        # The answer to its question about cookies: none but the necessary ones.
        async with self.http.get(self.about, headers={"Cookie": "SOCS=CAI", "Accept-Language": "en"}) as r:
            r.raise_for_status()
            html = await r.text(errors="replace")
        found = re.search(r'(?:window\["ytInitialData"\]|var ytInitialData)\s*=\s*(?={)', html), re.search(r'"INNERTUBE_CONTEXT":\s*(?={)', html)
        if not all(found):
            raise ValueError("the page is not as expected")
        page, context = (json.JSONDecoder().raw_decode(html, m.end())[0] for m in found)
        bar = ((page.get("contents") or {}).get("twoColumnWatchNextResults") or {}).get("conversationBar") or {}
        if not (chat := bar.get("liveChatRenderer")):
            raise Nothing("该直播已关闭聊天" if self.live else "YouTube 仅直播及直播回放支持聊天弹幕")
        if bool(chat.get("isReplay")) == self.live:
            raise Nothing("该直播已关闭聊天" if self.live else "该视频无聊天回放")
        client = context["client"]
        self.client = {k: client[k] for k in ("clientName", "clientVersion", "visitorData") if k in client}
        # What is offered first is only a choice of the messages. The way to all of them stands in the answer.
        first = await self._ask(chat["continuations"][0]["reloadContinuationData"]["continuation"], 0)
        try:
            menu = first["header"]["liveChatHeaderRenderer"]["viewSelector"]["sortFilterSubMenuRenderer"]["subMenuItems"]
            every = menu[1]["continuation"]["reloadContinuationData"]["continuation"]
        except (LookupError, TypeError):
            every = chat["continuations"][0]["reloadContinuationData"]["continuation"]
        self._set("ready")
        await (self._follow(every) if self.live else self._replay(every))

    async def _ask(self, continuation: str, offset: float) -> dict:
        body = {"context": {"client": self.client}, "continuation": unquote(continuation)}
        if not self.live:
            body["currentPlayerState"] = {"playerOffsetMs": str(int(max(0.0, offset) * 1000))}
        async with self.http.post(f"https://www.youtube.com/youtubei/v1/live_chat/get_live_chat{'' if self.live else '_replay'}?prettyPrint=false",
                                  json=body, headers={"Origin": "https://www.youtube.com"}) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            if date := r.headers.get("Date"):
                self.ahead = time.time() - parsedate_to_datetime(date).timestamp() - 0.5  # of the site's clock
        return (data.get("continuationContents") or {}).get("liveChatContinuation") or {}

    @staticmethod
    def _next(chat: dict) -> tuple[str, float]:
        for row in chat.get("continuations") or []:
            for d in row.values():
                if isinstance(d, dict) and d.get("continuation"):
                    return d["continuation"], (d.get("timeoutMs") or 0) / 1000
        return "", 0.0

    async def _follow(self, continuation: str) -> None:
        while continuation:
            chat = await self._ask(continuation, 0)
            clock = self.ahead if abs(self.ahead) > 1.5 else 0.0  # the site tells full seconds only
            self._put([x | {"at": x["at"] + clock - HELD["youtube"]} for x in from_chat(chat.get("actions") or [])])
            continuation, patience = self._next(chat)
            await asyncio.sleep(min(POLL, patience or POLL))

    @staticmethod
    def _key(x: dict) -> tuple:
        return round(x["t"], 2), str(x["text"]), x.get("paid")

    async def _replay(self, continuation: str) -> None:
        """Fetches the part around the viewer, and goes on from there. What was fetched already is not asked for again."""
        spans: list[list[float]] = []  # the parts that are here
        seen: set = set()
        while True:
            at = max(0.0, self.playhead())
            span = next((s for s in spans if s[0] <= at + 1 and at <= s[1] + LEAD + 2), None)  # one that has only just begun ends before him
            if span and span[1] > at + AHEAD:
                await asyncio.sleep(1)
                continue
            start = span[1] if span else max(0.0, at - LEAD)
            chat = await self._ask(continuation, start)
            rows, more = from_chat(chat.get("actions") or []), bool(self._next(chat)[0])
            end = max((x["t"] for x in rows), default=start) if more else float("inf")
            if more and end <= start:  # nothing that could be shown stands in this part
                end = start + 5
            new = []
            for x in rows:
                key = self._key(x)
                if x["t"] > 0 and key not in seen:  # at zero stands what was written while everybody was waiting for the beginning
                    seen.add(key)
                    new.append(x)
            self._put(new)
            if span:
                span[1] = end
            else:
                spans.append(span := [start, end])
            if len(self.items) + len(self.fresh) > KEEP:  # a stream of many hours: what is far from the viewer is fetched again if it is wanted
                self._flush()
                self.items = deque((x for x in self.items if at - BACK <= x["t"] <= end), KEEP)
                spans[:] = [span := [max(span[0], at - BACK), end]]
                seen = {self._key(x) for x in self.items}
                self.send(self.view(), None)
            for other in [s for s in spans if s is not span and s[0] <= span[1] and span[0] <= s[1]]:
                span[0], span[1] = min(span[0], other[0]), max(span[1], other[1])
                spans.remove(other)
            await asyncio.sleep(0.25)
