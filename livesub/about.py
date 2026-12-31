"""What a web page says about the programme on it, which holds the names that recognition mishears most.

Only the description a site publishes for that one programme is read: its title, text, tags, performers
and chapters. Comments, recommendations and advertisements would lead the translator astray, and the
rest of the page may show who the viewer is.
"""
from __future__ import annotations

import json
import logging
import re
from html import unescape
from html.parser import HTMLParser
from urllib.request import Request, urlopen

log = logging.getLogger("livesub.about")
MOST = 3500  # characters handed to the model
PAGE = 4_000_000  # bytes of a page that are read
META = {"og:title", "og:description", "description", "keywords", "twitter:title", "twitter:description", "author", "og:video:tag", "og:video:actor"}
# Things a page is about. Lists of recommendations and comments have types of their own.
KIND = re.compile(r"Video|Broadcast|Episode|Series|Season|Movie|Event|Podcast|Audio|Music|LiveBlog")
PEOPLE = ("actor", "actors", "performer", "performers", "character", "director", "musicBy", "byArtist", "contributor", "creator", "author")


def _clean(text: str) -> str:
    """Without markup, addresses and empty lines, which carry no names."""
    text = unescape(re.sub(r"<(?:br|/p|/div|/li)\b[^>]*>", "\n", unescape(text), flags=re.I))
    text = re.sub(r"</?[a-z][^<>]*>", "", text, flags=re.I)
    text = re.sub(r"(?:https?://|www\.)[^\s\u3000-\u9fff\uff00-\uffef]+", "", text)
    lines = (" ".join(line.split()).rstrip(" :：→⇒▶-") for line in text.splitlines())
    return "\n".join(x for x in lines if re.search(r"\w", x))


def _list(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,、，]", value)
    if not isinstance(value, (list, tuple)):
        return []
    return list(dict.fromkeys(x for v in value if isinstance(v, str) and (x := " ".join(v.split())[:60])))


def compose(rows: list[tuple[str, object]]) -> str:
    out: list[str] = []
    for label, value in rows:
        text = "、".join(value[:40]) if isinstance(value, list) else _clean(str(value or ""))
        if text and not any(text in x for x in out):
            out.append(f"{label}：{text}")
    return "\n".join(out)[:MOST]


def _date(text) -> str:
    m = re.match(r"(\d{4})-?(\d\d)-?(\d\d)", str(text or ""))
    return "-".join(m.groups()) if m else ""


def complete(page: str, **known: str) -> str:
    """`page` with what is known otherwise, where it lacks that."""
    rows = [(k, v) for k, v in known.items() if not re.search(f"^{k}：.*{re.escape(_clean(v))}", page, re.M)]
    return "\n".join(x for x in (compose(rows), page) if x)


def undated(page: str) -> str:
    """For a live stream: one that never ends may have begun years ago, which says nothing about today."""
    return re.sub(r"^日期：.*\n?", "", page, flags=re.M)


def from_ytdlp(info: dict, posted: bool = False) -> str:
    """`posted`: whoever put it there has nothing to do with it."""
    return compose([
        ("投稿者" if posted else "频道", info.get("channel") or info.get("uploader")),
        ("标题", info.get("fulltitle") or info.get("title")),
        ("日期", _date(info.get("release_date") or info.get("upload_date"))),
        ("系列", " ".join(str(info[k]) for k in ("series", "season", "episode") if info.get(k))),
        ("分类", _list(info.get("categories") or info.get("genres"))),
        ("出演", _list(info.get("cast") or info.get("artists") or info.get("creators"))),
        ("标签", _list(info.get("tags"))),
        ("章节", _list([c.get("title") for c in info.get("chapters") or [] if isinstance(c, dict)])),
        ("简介", info.get("description")),
    ])


class _Head(HTMLParser):
    """Collects the descriptions a page gives of itself."""

    def __init__(self):
        super().__init__()
        self.meta: dict[str, str] = {}
        self.data: list[str] = []
        self.inside = False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "meta" and (name := (a.get("property") or a.get("name") or "").lower()) in META:
            old = self.meta.get(name)
            self.meta[name] = f"{old},{a.get('content', '')}" if old and name.startswith("og:video:") else old or a.get("content", "")
        self.inside = tag == "script" and a.get("type", "").lower() == "application/ld+json"
        if self.inside:
            self.data.append("")

    def handle_data(self, data):
        if self.inside:
            self.data[-1] += data

    def handle_endtag(self, tag):
        self.inside = False


def _things(node) -> list[dict]:
    """The programmes described in a page's JSON-LD."""
    if isinstance(node, list):
        return [x for n in node for x in _things(n)]
    if not isinstance(node, dict):
        return []
    kinds = node.get("@type")
    if any(KIND.search(k) for k in (kinds if isinstance(kinds, list) else [kinds]) if isinstance(k, str)):
        return [node]
    return [x for k in ("@graph", "mainEntity", "video", "subjectOf") for x in _things(node.get(k))]


def _names(value) -> list[str]:
    out = []
    for v in value if isinstance(value, list) else [value]:
        name = v.get("name") if isinstance(v, dict) else v
        out += _list([name]) if isinstance(name, str) and "://" not in name else []
    return out


def from_page(meta: dict, data: list) -> str:
    """`meta` holds the page's meta tags by name, `data` its JSON-LD blocks as text. Both may come from the browser."""
    meta = {k: v for k, v in meta.items() if k in META and isinstance(v, str)}
    things: list[dict] = []
    for block in data:
        try:
            things += _things(json.loads(block))
        except (ValueError, TypeError, RecursionError):
            continue
    t = things[0] if things else {}
    keywords = t.get("keywords") or meta.get("keywords") or meta.get("og:video:tag")
    texts = [str(x) for x in (t.get("description"), meta.get("og:description"), meta.get("description"), meta.get("twitter:description")) if x]
    return compose([
        ("标题", t.get("name") if isinstance(t.get("name"), str) else meta.get("og:title") or meta.get("twitter:title")),
        ("日期", _date(t.get("startDate") or t.get("uploadDate") or t.get("datePublished"))),
        ("系列", _names(t.get("partOfSeries") or t.get("partOfTVSeries") or t.get("superEvent"))),
        ("分类", _list(t.get("genre"))),
        ("出演", list(dict.fromkeys(n for k in PEOPLE for n in _names(t.get(k)))) or _list(meta.get("og:video:actor") or meta.get("author"))),
        ("标签", _list(keywords)),
        ("章节", _names(t.get("hasPart"))),
        ("简介", max(texts, key=len, default="")),
    ])


def from_html(html: str) -> str:
    head = _Head()
    head.feed(html)
    # YouTube shortens the text in its meta tags and keeps the whole one here.
    if m := re.search(r'"shortDescription":("(?:[^"\\]|\\.)*")', html):
        try:
            head.meta["og:description"] = json.loads(m[1])
        except ValueError:
            pass
    return from_page(head.meta, head.data)


def fetch(url: str, ua: str) -> str:
    """Blocking. What the page at this address says; empty when it cannot be read."""
    try:
        with urlopen(Request(url, headers={"User-Agent": ua, "Accept": "text/html", "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8"}), timeout=8) as r:
            if "html" not in r.headers.get("Content-Type", ""):
                return ""
            return from_html(r.read(PAGE).decode(r.headers.get_content_charset() or "utf-8", "replace"))
    except (OSError, ValueError, LookupError) as e:
        log.info("could not read the page: %s", e)
        return ""
