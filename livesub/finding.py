"""Finds the video of a page that no parser can read, with the subscription of the viewer: when they press the button for it.

The model is given what the page consists of and what it has loaded, and answers with addresses, or with what else it needs to read. Every
address is played for a moment before anything is made of it. What it gets to see comes from a stranger, the page, and may try to talk it
into something. So it has no tools; what it wants to read is fetched here, without the sign-in of the viewer and never from this
computer or the network at home; and it is not told of any cookie.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import subprocess
import threading
import time
from urllib.parse import urljoin, urlsplit

import requests

from . import cli, ffmpeg, prompts, resolver, signin
from .api import NAMES, EngineError, extract_json
from .chat import table
from .config import Config
from .thinker import Thinker

log = logging.getLogger("livesub.finding")
ROUNDS = 4  # questions, at most
PATIENCE = 240  # seconds for each
ROOM = 70_000  # letters of the page's source that the model gets
READ = 30_000  # letters of whatever it asks for
SOME = 4  # addresses at a time
TRIAL = 25  # seconds that a video may take to begin
SCHEMA = table("stream", streams=[], read=[], note="string")
SCHEMA["json_schema"]["schema"]["properties"] |= {
    "streams": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["url", "headers"],
        "properties": {"url": {"type": "string"}, "headers": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "value"], "properties": {"name": {"type": "string"}, "value": {"type": "string"}}}}}}},
    "read": {"type": "array", "items": {"type": "string"}},
}
EMBEDDED = ("youtube.com", "youtube-nocookie.com", "twitch.tv", "vimeo.com", "dailymotion.com", "nicovideo.jp", "bilibili.com")  # whose players other pages show
SYSTEMS = "edef8ba9|9a04f079|94ce86fb"  # Widevine, PlayReady, FairPlay
LOCKED = re.compile(rf"KEYFORMAT=\"(?:com\.apple|com\.microsoft|urn:uuid:(?:{SYSTEMS}))|METHOD=SAMPLE-AES|<ContentProtection[^>]*urn:uuid:(?:{SYSTEMS})", re.I)
# What is nobody's business and no part of an address: who is signed in, and with what.
PRIVATE = [(re.compile(x, re.I | re.S), to) for x, to in (
    (r"<input\b[^>]*type=[\"']?(?:hidden|password|email)[^>]*>", ""),
    (r"((?:csrf|xsrf|refresh_?token|access_?token|id_?token|session_?(?:id|key|token)|passw(?:or)?d|e-?mail|phone)[\w-]*[\"']?\s*[:=]\s*[\"'])[^\"']{4,}", r"\1…"),
    (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "…"))]
DULL = [(re.compile(x, re.I | re.S), to) for x, to in (
    (r"<!--.*?-->", ""), (r"<style\b.*?</style>", ""), (r"<svg\b.*?</svg>", ""), (r"<(?:link|path|noscript)\b[^>]*>", ""), (r"\s(?:class|style|d|srcset|sizes|aria-[\w-]+)=\"[^\"]*\"", ""),
    (r"data:[\w/+.-]+;base64,[\w+/=]+", "data:…"), (r"[A-Za-z0-9+/=_-]{3000,}", "…"), (r"\s+", " "))]
TELLING = re.compile(r"m3u8|\.mpd|\.flv|\.mp4|mpegurl|manifest|playlist|playback|stream|hls|dash|video|player|embed|<iframe|<source|\blive|cdn|jwplayer|videojs", re.I)


class Unplayable(Exception):
    """Why an address is of no use, for the model and, in the end, for the viewer."""


def condense(html: str, room: int) -> str:
    """The source of a page without what says nothing about its video. Of a long one the parts that sound like it."""
    for pattern, to in DULL + PRIVATE:
        html = pattern.sub(to, html)
    if len(html) <= room:
        return html
    step = 1500
    parts = [html[i : i + step] for i in range(0, len(html), step)]
    worth = sorted(range(len(parts)), key=lambda i: (-len(set(x.lower() for x in TELLING.findall(parts[i]))), i))[: room // step]
    out, before = [], -1
    for i in sorted(worth):
        out.append(("" if i == before + 1 else " …… ") + parts[i])
        before = i
    return "".join(out)


def _outside(url: str, page: str) -> None:
    """Refuses what is not on the internet, unless the page itself is there."""
    parts, home = urlsplit(url), urlsplit(page)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Unplayable("无效 URL")
    if parts.netloc == home.netloc:
        return
    try:
        found = {x[4][0] for x in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)}
    except OSError:
        raise Unplayable("域名解析失败") from None
    # Whoever uses a proxy may be given an address of 198.18.x.x for every name.
    if any(not (a := ipaddress.ip_address(x.split("%")[0])).is_global and a not in ipaddress.ip_network("198.18.0.0/15") for x in found):
        raise Unplayable("非公网地址")


def fetch(url: str, page: str, headers: dict | None = None, mine=None, most: int = 400_000) -> tuple[bytes, str, str]:
    """The beginning of what is there, its type, and the address it came from in the end."""
    session = requests.Session()
    for c in mine or ():
        session.cookies.set_cookie(c)
    until = time.time() + 15
    try:
        for _ in range(5):
            _outside(url, page)
            with session.get(url, headers=headers or {"User-Agent": resolver.UA, "Referer": page}, timeout=(5, 10), stream=True, allow_redirects=False) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["Location"])
                    continue
                if r.status_code >= 400:
                    raise Unplayable(f"HTTP {r.status_code}")
                data = b""
                for piece in r.iter_content(16384):
                    data += piece
                    if len(data) >= most or time.time() > until:
                        break
                return data[:most], r.headers.get("Content-Type", ""), url
    except requests.RequestException as e:
        raise Unplayable(f"连接失败（{type(e).__name__}）") from None
    raise Unplayable("重定向次数过多")


def recognise(data: bytes, kind: str = "") -> str:
    """How the video comes, by its first bytes."""
    text = data[:200_000].decode("utf-8", "replace").lstrip("\ufeff \r\n\t")
    if text.startswith("#EXTM3U") or re.match(r"(<\?xml.{0,300}?)?\s*(<!--.*?-->\s*)?<MPD\b", text, re.S):
        if LOCKED.search(text):
            raise Unplayable("受 DRM 加密保护")
        return "hls" if text.startswith("#") else "dash"
    if data[:3] == b"FLV":
        return "flv"
    if data[4:8] in (b"styp", b"moof", b"sidx") or data[:1] == b"G" and data[188:189] == b"G":
        raise Unplayable("地址为单个媒体分片，需要播放列表")
    if data[4:8] == b"ftyp" or data[:4] in (b"\x1aE\xdf\xa3", b"OggS", b"RIFF") or data[:3] == b"ID3" or re.match(r"(video|audio)/", kind) and data[:1] not in (b"<", b"{"):
        return "file"
    raise Unplayable(f"非视频流（{kind.split(';')[0] or "其他类型"}）")


def plays(source: resolver.Source) -> None:
    """Hears whether sound comes out of it."""
    stream = source.opener() if not source.urls else None
    cmd = ffmpeg.build(urls=source.urls, headers=source.headers, cookies=source.cookies, form=source.form, piped=bool(stream), live=source.is_live, segment_type="mpegts", transcode=False, silent=True)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if stream else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def feed() -> None:
        try:
            while data := stream.read(65536):
                proc.stdin.write(data)
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    if stream:
        threading.Thread(target=feed, daemon=True).start()
    end = threading.Timer(TRIAL, proc.kill)
    end.start()
    try:
        if len(proc.stdout.read(16000)) < 16000:  # half a second
            raise Unplayable("流可访问但无有效音频")
    finally:
        end.cancel()
        proc.kill()
        proc.wait()
        if stream:
            stream.close()


def attempt(item: dict, page: str, mine) -> dict:
    """The same address with all that the player needs to know about it, once it has played for a moment. Raises why it does not."""
    url = str(item.get("url") or "").strip()
    given = item.get("headers") or {}
    item = {"url": url, "headers": {str(h.get("name")): str(h.get("value")) for h in given if isinstance(h, dict)} if isinstance(given, list) else given, "found": True}
    data, kind, _ = fetch(url, page, resolver.sent(item, page), mine, 200_000)
    try:
        item["form"] = recognise(data, kind)
    except Unplayable:
        if "html" not in kind.lower() or url.split("#")[0] == page.split("#")[0]:
            raise
        item["form"] = "page"  # of a site with a parser of its own, whose video this page shows
    if item["form"] == "hls" and (first := re.search(r"#EXT-X-STREAM-INF[^\n]*\n\s*([^#\s]\S*)", data.decode("utf-8", "replace"))):
        recognise(fetch(urljoin(url, first[1]), page, resolver.sent(item, page), mine, 200_000)[0])  # only there it says how it is encrypted
    try:
        source = resolver.from_item(item, page, "worst", "", mine=mine)
    except resolver.ResolveError as e:
        raise Unplayable(str(e)[:200]) from e
    if not source:
        raise Unplayable("无法访问")
    plays(source)
    return item


class Finder:
    def __init__(self, cfg: Config, changed=lambda: None):
        self.changed = changed
        self.thinker = Thinker(cfg, "find")
        self.task: asyncio.Task | None = None
        self.note = ""  # what it is doing

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def view(self) -> dict:
        return {"busy": self.busy, "note": self.note}

    def _say(self, note: str) -> None:
        self.note = note
        self.changed()

    def stop(self) -> None:
        if self.busy:
            self.task.cancel()

    async def find(self, seen: dict) -> dict:
        """`seen` is what the browser knows of the page, see gather() in background.js."""
        if self.busy:
            raise EngineError("已有抓流任务运行中，请等待完成")
        self.task = asyncio.create_task(self._find(seen))
        try:
            return await asyncio.shield(self.task)
        except asyncio.CancelledError:
            if self.task.cancelled():
                raise EngineError("已停止") from None
            raise
        finally:
            if self.task.done():
                self._say("")

    async def _find(self, seen: dict) -> dict:
        page, mine = resolver.clean_url(str(seen.get("url") or "")), signin.jar(seen.get("cookies"))
        frames = [f for f in seen.get("frames") or [] if isinstance(f, dict)]
        if not frames:  # it was not possible to look at it in the browser
            self._say("正在获取页面…")
            try:
                data, _, _ = await asyncio.to_thread(fetch, page, page, None, None, 1_500_000)
                frames = [{"url": page, "html": data.decode("utf-8", "replace")}]
            except Unplayable as e:
                raise EngineError(f"获取页面失败：{e}") from None
        # What the page has loaded is a video now and then, only that nobody has seen the page play before.
        media = [m for m in seen.get("media") or [] if isinstance(m, dict)]
        tried: list[str] = []
        for m in media[-3:][::-1]:
            self._say("正在试播页面捕获流…")
            if good := await self._try(m, page, mine, tried):
                return {"media": [good], "by": ""}
        for f in frames[1:5]:
            if signin.site(str(f.get("url") or "")) in EMBEDDED:
                self._say("正在试播页面嵌入流…")
                if good := await self._try({"url": f["url"]}, page, mine, tried):
                    return {"media": [good], "by": ""}
        who, model, effort = await self.thinker.pick()
        by, note = f"{NAMES[who]}，{model}，{effort}", ""
        talk = [prompts.find_user(page, str(seen.get("title") or "")[:300], [r for r in seen.get("requests") or [] if isinstance(r, dict)],
                                  [(str(f.get("url") or ""), condense(str(f.get("html") or ""), ROOM // min(len(frames), 4))) for f in frames[:4]])]
        read: set[str] = set()
        for n in range(ROUNDS):
            self._say(f"{model} 正在解析视频流…" if not n else f"{model} 正在解析视频流（第 {n + 1} 轮）…")
            began = time.time()
            data = extract_json(await cli.research(who, model, effort, prompts.FIND, "\n\n".join(talk), SCHEMA, PATIENCE, search=False))
            if not isinstance(data, dict):
                raise EngineError("模型返回格式异常")
            streams = [x for x in data.get("streams") or [] if isinstance(x, dict) and x.get("url")][:SOME]
            wanted = [x for x in dict.fromkeys(str(x) for x in data.get("read") or []) if x not in read][:SOME]
            note = str(data.get("note") or "").strip()[:100]
            log.info("%s (%s) names %d streams and wants to read %d addresses, after %.0f s. %s", model, effort, len(streams), len(wanted), time.time() - began, note)
            for x in streams:
                self._say("正在验证候选视频流…")
                if good := await self._try(x, page, mine, tried):
                    return {"media": [good], "by": by}
            if n == ROUNDS - 1 or not streams and not wanted:
                break
            if wanted:
                self._say(f"正在抓取 {model} 请求的页面…")
            read.update(wanted)
            found = await asyncio.gather(*(asyncio.to_thread(self._read, x, page) for x in wanted))
            talk.append(prompts.find_more(json.dumps(data, ensure_ascii=False), tried, list(zip(wanted, found))))
        locked = any("DRM" in x for x in tried)
        raise EngineError("该视频受 DRM 加密保护，无法播放" if locked else f"未找到可播放的视频流{f'：{note}' if note else ''}")

    async def _try(self, item: dict, page: str, mine, tried: list[str]) -> dict | None:
        url = str(item.get("url") or "")
        try:
            return await asyncio.to_thread(attempt, item, page, mine)
        except Unplayable as e:
            why = str(e)
        except Exception as e:  # noqa: BLE001 - third-party code raises anything, and there may be another address
            log.exception("a stream could not be tried")
            why = type(e).__name__
        log.info("no use: %s (%s)", url, why)
        tried.append(f"{url[:600]} → {why}")
        return None

    @staticmethod
    def _read(url: str, page: str) -> str:
        try:
            data, _, _ = fetch(url, page)
            return condense(data.decode("utf-8", "replace"), READ)
        except Unplayable as e:
            return f"（获取失败：{e}）"

    async def close(self) -> None:
        if self.busy:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
