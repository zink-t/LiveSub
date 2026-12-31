"""Turns a page or media URL into something ffmpeg can read."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from http.cookiejar import CookieJar
from typing import Any, Callable
from urllib.parse import urlsplit

from . import about, bilibili, signin
from .ffmpeg import FFMPEG

log = logging.getLogger("livesub.resolver")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
SCHEMES = {"http", "https", "rtmp", "rtmps", "rtsp", "srt"}
MEDIA_EXT = re.compile(r"\.(m3u8|flv|mpd|mp4|m4v|mkv|webm|mov|ts|mp3|m4a|aac|ogg|wav)$", re.I)
HEIGHT = re.compile(r"^(\d{3,4})p")
HOPELESS = re.compile(r"No suitable extractor|Unsupported URL|begin in|has not started|not yet started|has ended|been removed|没有开播|直播间未开播", re.I)  # with or without an account
CLOSED = re.compile(r"log(ged)?[ -]?in|sign(ed)?[ -]?in|cookies|members|subscri|premium|purchas|private|需要登录|需登录", re.I)  # what sites say to somebody they do not know
SENDS = re.compile(r"(referer|origin|user-agent)$", re.I)  # of what the page sent along with a request
POLL = 1.0  # how often to ask for something new when the viewer wants to be close to the live moment


class ResolveError(Exception):
    """Carries a message meant for the viewer."""
    sites = False  # whether newer parsers might read it


@dataclass
class Source:
    title: str
    is_live: bool
    via: str
    urls: list[str] = field(default_factory=list)  # read by ffmpeg directly (video[, audio])
    headers: dict[str, str] = field(default_factory=dict)
    cookies: str = ""  # for ffmpeg, which sends each one only where it belongs
    form: str = ""  # "hls" where the address does not say that it is a playlist
    opener: Callable[[], Any] | None = None  # or: returns a file-like object to pipe into ffmpeg
    quality: str = ""
    qualities: list[str] = field(default_factory=list)
    codec: str = ""  # video codec, when the site tells
    author: str = ""  # the channel; also part of the title
    poster: str = ""  # instead of it: who put the video on a site where that is hardly ever somebody in it
    name: str = ""  # the title alone
    category: str = ""  # the game that is played, on some sites
    begin: float = 0.0  # where the address asks a recording to start
    about: str = ""  # what the site says about the programme, for the translator
    piece: float = 0.0  # a live stream comes in pieces of this many seconds, when that is known


# What is in another language on these sites was made by others than those who put it there. Taken for the name of the channel,
# theirs was written down wherever people cheered.
POSTED = re.compile(r"BiliBili|AcFun|Youku|Ixigua|Weibo|Douyin|XiaoHongShu|Iqiyi|VQQ|\bv\.qq\.", re.I)  # by the name of the extractor or of the server


def clean_url(url: str) -> str:
    url = (url or "").strip().strip("<>\"'")
    if not url:
        raise ResolveError("请先输入直播链接")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme.lower() not in SCHEMES or not parts.netloc:
        raise ResolveError(f"不支持的链接：{url[:120]}")
    # Bilibili sends some browsers to a translated copy of the page, whose address the extractors do not know.
    return re.sub(r"^(https?://www\.bilibili\.com)/[a-z]{2}(?:-\w+)?/(?=video/|bangumi/)", r"\1/", url)


def is_media(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("rtmp", "rtmps", "rtsp", "srt") or bool(MEDIA_EXT.search(parts.path))


def _height(name: str) -> int:
    m = HEIGHT.match(name)
    return int(m.group(1)) if m else 0


def pick_quality(names: list[str], want: str) -> str:
    """`want` is "best", "worst", or a height such as "720p" (the closest not above it wins)."""
    if want in names:
        return want
    limit = _height(want)
    if limit:
        ranked = sorted((n for n in names if _height(n)), key=_height)
        below = [n for n in ranked if _height(n) <= limit]
        if ranked:
            return below[-1] if below else ranked[0]
    return "best" if "best" in names else names[-1]


def _cookies(jar, mine: CookieJar | None, urls: list[str]) -> str:
    """What a site set while it was being asked, one Set-Cookie value per line, and what the viewer has of those that the video comes from."""
    had = {(c.domain, c.path, c.name, c.value) for c in mine or ()}
    return "".join(f"{c.name}={c.value}; path={c.path}; domain={c.domain};\r\n" for c in jar if (c.domain, c.path, c.name, c.value) not in had) + signin.lines(mine, urls)


def _piece(playlist: str) -> float:
    """How long the pieces of a playlist are."""
    if "#EXT-X-TWITCH-PREFETCH" in playlist:  # sent on while they are still being made, so nothing has to wait for a whole one
        return 0.0
    return max((float(x) for x in re.findall(r"#EXTINF:\s*([\d.]+)", playlist)[-4:]), default=0.0)


def _hurry(session) -> None:
    """Makes streamlink fetch what is new at once. By default it looks for it once per piece, which can be a whole piece too late."""
    from streamlink.stream.hls.hls import HLSStreamWorker

    # It takes nothing below 2 s otherwise, and falls back to its default should this name ever change.
    HLSStreamWorker._RELOAD_TIME_MIN = POLL
    session.set_option("hls-playlist-reload-time", POLL)
    session.set_option("stream-segmented-queue-deadline", 10)  # pieces without anything new: a hiccup is over sooner than a new start


def _streamlink(url: str, quality: str, headers: dict, live_edge: int, quick: bool = False, form: str = "", mine: CookieJar | None = None) -> Source | None:
    """`form`: it is the address of a playlist, "hls" or "dash". `mine`: the cookies of the viewer."""
    from streamlink import NoPluginError, PluginError, StreamlinkError, Streamlink
    from streamlink.stream.hls import HLSStream
    from streamlink.stream.http import HTTPStream

    session = Streamlink()
    session.set_option("ffmpeg-ffmpeg", FFMPEG)
    session.set_option("hls-live-edge", live_edge)
    session.set_option("stream-segment-threads", 3)
    session.set_option("stream-timeout", 30.0)
    session.set_option("webbrowser", False)
    if quick:
        _hurry(session)
    session.set_option("http-timeout", 6.0)  # plugins probe dead CDN nodes several times
    if headers:
        session.http.headers.update(headers)
    for c in mine or ():
        session.http.cookies.set_cookie(c)
    try:
        name, cls, resolved = session.resolve_url(f"{form}://{url}" if form else url)
    except NoPluginError:
        return None
    # Twitch announces pieces before they are finished, to those who ask for it.
    plugin = cls(session, resolved, {"low-latency": True} if quick and name == "twitch" else None)
    plugin.save_cookies = lambda *a, **k: []  # some would keep the sign-in in a file
    try:
        streams = plugin.streams()
    except (PluginError, StreamlinkError) as e:
        raise ResolveError(f"{name}: {e}") from e
    session.set_option("http-timeout", 20.0)
    streams = {k: v for k, v in (streams or {}).items() if not k.startswith("audio")} or streams
    if not streams:
        raise ResolveError(f"{name} 未返回可播放流（可能未开播、需登录或存在地区限制）")
    names = [n for n in streams if n not in ("best", "worst", "best-unfiltered", "worst-unfiltered")]
    chosen = pick_quality(list(streams), quality)
    stream = streams[chosen]
    label = next((n for n in names if streams[n] is stream), chosen)

    is_live, piece = True, 0.0
    inner = getattr(stream, "substreams", None) or [stream]
    if isinstance(inner[0], HLSStream):
        try:
            text = session.http.get(inner[0].url, timeout=10, **_req_args(inner[0])).text
            is_live, piece = "#EXT-X-ENDLIST" not in text, _piece(text)
        except Exception as e:  # noqa: BLE001 - only decides the default pacing
            log.info("could not check for ENDLIST: %s", e)
    elif isinstance(inner[0], HTTPStream) and ".flv" not in urlsplit(inner[0].url).path:
        try:  # only something finished has a length
            with session.http.get(inner[0].url, timeout=10, **_req_args(inner[0]) | {"stream": True}) as r:
                is_live = "Content-Length" not in r.headers
        except (PluginError, StreamlinkError) as e:  # then it cannot be played either; yt-dlp may do better
            raise ResolveError(f"{name}: {str(e)[:200]}") from e

    title, author = plugin.get_title() or "", plugin.get_author() or ""
    direct, sent = [], {}
    if not is_live and all(isinstance(s, (HLSStream, HTTPStream)) for s in inner):
        # ffmpeg can jump about in a recording that it reads by itself, which a pipe does not allow.
        direct = [s.url for s in inner]
        sent = {k: v for k, v in session.http.headers.items() if k.lower() in ("user-agent", "referer", "origin")}
        sent |= _req_args(inner[0]).get("headers") or {}
    return Source(
        title=" · ".join(x.strip() for x in (author, title) if x) or url,
        author=author.strip(),
        name=title.strip(),
        category=(plugin.get_category() or "").strip(),
        urls=direct,
        headers=sent,
        cookies=_cookies(session.http.cookies, mine, direct) if direct else "",
        form="hls" if direct and isinstance(inner[0], HLSStream) and not all(".m3u8" in u for u in direct) else "",
        is_live=is_live,
        piece=piece if is_live else 0.0,
        via=f"streamlink/{name}",
        opener=stream.open,
        quality=label,
        qualities=sorted(names, key=_height, reverse=True),
    )


def _bilibili_live(url: str, quality: str) -> Source | None:
    room = bilibili.room_id(url)
    if not room:
        return None
    try:
        r = bilibili.live(room, quality, UA)
    except (OSError, ValueError, KeyError) as e:
        log.info("Bilibili's API did not help: %s", e)
        return None
    if r["live"] in (0, 2):
        raise ResolveError(f"当前直播间未开播{'，正在轮播录像' if r['live'] == 2 else ''}：{r['title'] or url}")
    if not r["url"]:
        return None
    return Source(title=r["title"] or url, is_live=True, via="bilibili", urls=[r["url"]], headers=r["headers"],
                  quality=r["quality"], qualities=r["qualities"], codec="h264", name=r["title"], about=r["about"])


def _req_args(stream) -> dict:
    return {k: v for k, v in getattr(stream, "args", {}).items() if k in ("headers", "params", "cookies")}


def _ytdlp(url: str, quality: str, extractors: list[str], mine: CookieJar | None = None) -> Source:
    import yt_dlp

    limit = _height(quality)
    cap = f"[height<={limit}]" if limit else ""
    fmt = f"b{cap}/bv*{cap}+ba/b/bv*+ba" if quality != "worst" else "w/wv*+wa"
    if re.search(r"(^|\.)(youtube\.com|youtu\.be)$", urlsplit(url).hostname or ""):
        # YouTube slows down or refuses whoever reads a whole file in one go. Its segmented copies have no such limit.
        hls = "[protocol^=m3u8]"
        fmt = (f"bv*{cap}{hls}+ba{hls}/b{cap}{hls}/" if quality != "worst" else f"wv*{hls}+wa{hls}/w{hls}/") + fmt
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "format": fmt,
        "skip_download": True,
        "socket_timeout": 15,
        "logger": log,
        "cachedir": False,
        "allowed_extractors": extractors,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            for c in mine or ():
                ydl.cookiejar.set_cookie(c)
            info = ydl.extract_info(url, download=False)
            jar = list(ydl.cookiejar)
    except yt_dlp.utils.DownloadError as e:
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).removeprefix("ERROR: ")
        raise ResolveError(f"yt-dlp: {msg[:300]}") from e
    if info.get("entries"):
        info = next((e for e in info["entries"] if e), None) or {}
    formats = info.get("requested_formats") or [info]
    urls = [f["url"] for f in formats if f.get("url")]
    if not urls:
        raise ResolveError("yt-dlp 未解析到可播放地址")
    http_headers = dict(formats[0].get("http_headers") or {})
    urls = [_reachable(u, http_headers) for u in urls]
    http_headers.pop("Cookie", None)  # it would go everywhere
    heights = {f.get("height") for f in info.get("formats", []) if f.get("height") and f.get("vcodec") != "none"}
    # Its "title" of a live stream ends in the present time.
    author, title = (str(info.get(k) or "").strip() for k in ("channel", "fulltitle"))
    posted = bool(POSTED.search(info.get("extractor_key") or ""))
    title = title or str(info.get("title") or "").strip()
    author = author or str(info.get("uploader") or "").strip()
    return Source(
        title=" · ".join(x for x in (author, title) if x) or url,
        author="" if posted else author,
        poster=author if posted else "",
        name=title,
        begin=float(info.get("start_time") or 0),
        about=about.from_ytdlp(info, posted),
        is_live=bool(info.get("is_live")),
        via=f"yt-dlp/{info.get('extractor_key', '?')}",
        urls=urls,
        headers=http_headers,
        cookies=_cookies(jar, mine, urls),
        quality=f"{info.get('height')}p" if info.get("height") else "",
        codec=formats[0].get("vcodec") if formats[0].get("vcodec") not in (None, "none") else "",
        qualities=[f"{h}p" for h in sorted(heights, reverse=True)],
    )


# Bilibili hands out one CDN node per file, and some nodes are unreachable from some networks.
# Every mirror serves the same signed path.
BILI_MIRRORS = ("upos-sz-mirroraliov.bilivideo.com", "upos-sz-mirrorcos.bilivideo.com",
                "upos-sz-mirrorali.bilivideo.com", "upos-hz-mirrorakam.akamaized.net")


_dead_until: dict[str, float] = {}


def _answers(url: str, headers: dict) -> bool:
    import requests

    try:
        with requests.get(url, headers=headers | {"Range": "bytes=0-1"}, timeout=(3.5, 6), stream=True) as r:
            return r.status_code in (200, 206)
    except requests.RequestException:
        return False


def _reachable(url: str, headers: dict) -> str:
    host = urlsplit(url).netloc
    if not host.startswith("upos-"):
        return url
    if _dead_until.get(host, 0) < time.time():
        if _answers(url, headers):
            return url
        _dead_until[host] = time.time() + 1800
    for mirror in BILI_MIRRORS:
        if mirror != host and _answers(url.replace(host, mirror, 1), headers):
            log.info("%s does not answer, using %s", host, mirror)
            return url.replace(host, mirror, 1)
    return url


def _direct(url: str, headers: dict, title: str, form: str = "", mine: CookieJar | None = None) -> Source:
    path = urlsplit(url).path.lower()
    live = form == "flv" or is_media(url) and not re.search(r"\.(mp4|m4v|mkv|webm|mov|mp3|m4a|aac|ogg|wav|ts)$", path)
    return Source(title=title or path.rsplit("/", 1)[-1] or url, is_live=live, via="direct", urls=[url], headers=headers,
                  cookies=signin.lines(mine, [url]), form="hls" if form == "hls" and ".m3u8" not in url else "")


def form_of(url: str) -> str:
    """What the address itself says about how the video comes."""
    return next((form for end, form in ((".m3u8", "hls"), (".mpd", "dash"), (".flv", "flv")) if urlsplit(url).path.lower().endswith(end)), "")


def sent(item: dict, page: str) -> dict[str, str]:
    """The headers that go with the address of a video, as the page sent them."""
    headers = {"User-Agent": UA, "Referer": page}
    for k, v in (item.get("headers") or {}).items():
        if isinstance(v, str) and not re.search(r"[\r\n]", k + v) and (SENDS.match(k) or item.get("found") and re.match(r"x-[\w-]+$", k, re.I)):
            headers[k.title()] = v
    return headers


def of_site(url: str, quality: str, live_edge: int, quick: bool, mine: CookieJar | None) -> Source:
    """A page of a site that one of the parsers knows, such as the YouTube video that another page shows."""
    try:
        if src := _streamlink(url, quality, {}, live_edge, quick, mine=mine):
            return src
    except ResolveError as e:
        log.info("%s", e)
    return _ytdlp(url, quality, ["default", "-generic"], mine)


def from_item(item: dict, page: str, quality: str, title: str, live_edge: int = 6, quick: bool = False, mine: CookieJar | None = None) -> Source | None:
    """A video whose address is known, from the browser or from a subscription, see finding.py."""
    url, headers = str(item["url"]), sent(item, page)
    form = str(item.get("form") or "") or form_of(url)
    if form == "page":
        return of_site(url, quality, live_edge, quick, mine)
    if form in ("hls", "dash"):
        return _streamlink(url, quality, headers, live_edge, quick, form, mine)
    return _direct(url, headers, title, form, mine)


def resolve(url: str, quality: str = "best", title: str = "", media: list[dict] | None = None, live_edge: int = 6,
            quick: bool = False, cookies: list[dict] | None = None) -> Source:
    """Blocking. Tries the site plugins first, then whatever media the browser was seen loading.

    `media` holds {"url", "headers", "form"} entries sniffed by the Chrome extension on that page. One that is marked as "found" was tried
    already and goes before everything else.
    `cookies` are those of the viewer. The plugins get them only for what they cannot open without: some sites do not like
    to see an account in other hands than a browser's.
    `quick` asks for the newest a live stream has, as soon as possible.
    """
    url = clean_url(url)
    errors: list[str] = []
    mine = signin.jar(cookies)

    def attempt(label, fn):
        try:
            src = fn()
            if src:
                log.info("resolved %s via %s", url, src.via)
            return src
        except ResolveError as e:
            errors.append(str(e))
        except Exception as e:  # noqa: BLE001 - third-party extractors raise anything
            log.exception("%s failed", label)
            errors.append(f"{label}: {type(e).__name__}: {str(e)[:200]}")
        return None

    def from_media(item: dict) -> Source | None:
        return attempt("streamlink", lambda: from_item(item, url, quality, title, live_edge, quick, mine))

    sniffed = [x for x in media or [] if isinstance(x, dict) and urlsplit(str(x.get("url", ""))).scheme in ("http", "https")]

    for item in sniffed:
        if item.get("found") and (src := from_media(item)):
            return _titled(src, title)

    if is_media(url):
        return _titled((attempt("streamlink", lambda: _streamlink(url, quality, {"User-Agent": UA}, live_edge, quick, form_of(url), mine)) if form_of(url) in ("hls", "dash") else None)
                       or _direct(url, {"User-Agent": UA}, title, form_of(url), mine), title)

    if bilibili.room_id(url):
        # Signed-in viewers get a better picture in their browser than the API gives to strangers.
        if sniffed and quality == "best":
            best = bilibili.fastest([str(x["url"]) for x in sniffed], sent(sniffed[0], url))
            if best and (src := from_media(next(x for x in sniffed if x["url"] == best))):
                return _titled(src, title, url)
        if src := _bilibili_live(url, quality):
            return _titled(src, title, url)
    src = attempt("streamlink", lambda: _streamlink(url, quality, {}, live_edge, quick)) or attempt(
        "yt-dlp", lambda: _ytdlp(url, quality, ["default", "-generic"])
    )
    if not src and signin.of(mine, url) and any(not HOPELESS.search(e) for e in errors):
        log.info("once more with the sign-in of the viewer, after %s", errors)
        tried, errors[:] = errors[:], []
        src = attempt("streamlink", lambda: _streamlink(url, quality, {}, live_edge, quick, mine=mine)) or attempt(
            "yt-dlp", lambda: _ytdlp(url, quality, ["default", "-generic"], mine)
        )
        errors[:] = errors or tried
    if src:
        return _titled(src, title, url)
    # An unknown site: what the browser really loaded beats guessing from the page's source.
    for item in sniffed:
        if src := from_media(item):
            return _titled(src, title)
    src = attempt("yt-dlp", lambda: _ytdlp(url, quality, ["generic"], mine))
    if src:
        return _titled(src, title, url)
    if sniffed:  # playlists streamlink could not read; ffmpeg may still manage
        item = sniffed[0]
        return _titled(_direct(item["url"], sent(item, url), title, str(item.get("form") or ""), mine), title)
    if any(CLOSED.search(e) for e in errors) and not signin.of(mine, url):
        hint = "该视频可能需要登录观看，请先在 Chrome 登录并正常播放后再点击 LiveSub 图标。\n"
    else:
        hint = "请先在网页中开始播放视频，再点击 LiveSub 图标。\n"
    unread = ResolveError(f"无法解析当前页面的视频流。{hint}\n" + "\n".join(errors))
    unread.sites = True
    raise unread


def _titled(src: Source | None, title: str, url: str = "") -> Source:
    assert src is not None
    if title and (not src.title or src.title == url or src.via == "direct" or src.title.startswith("http")):
        src.title = title
    return src
