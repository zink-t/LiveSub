"""Translation engines: any chat model that can return JSON."""
from __future__ import annotations

import asyncio
import logging
import re

import aiohttp

from . import cli, offline, prompts
from .api import EngineError, Usage, auth, extract_json, need_key, request
from .chat import chat, table
from .config import Config
from .plamo import PLAMO, loanwords
from .recall import recall
from .sound import KANA_ONLY, in_chinese, listed, misheard, nearest, plain, plausible, suffix
from .terms import Terms
from .text import replace_words

log = logging.getLogger("livesub.translate")

# The fixes come first, so that the model settles what was said before it writes any translation.
SCHEMA = table("subtitles", fixes={k: "string" for k in ("heard", "sound", "meant", "reading")}, translations=[])  # each as "id|zh": with a record for each line, a third of what is paid for would be its form
KEEP_FIXES = 30


class Translator:
    def __init__(self, cfg: Config, http: aiohttp.ClientSession, usage: Usage, terms: Terms | None = None):
        self.cfg, self.http, self.usage = cfg, http, usage
        self.terms = terms or Terms(cfg, http, usage)
        self.known: dict[str, str] = {}  # misheard word -> what was really said, found so far in this stream

    @property
    def provider(self) -> str:
        name = self.cfg.translate_provider()
        return "none" if name == "plamo" and not PLAMO.installed() else name  # still to be fetched, see switching.py

    @property
    def compares(self) -> bool:
        """Whether it is of any use to it what a second engine heard."""
        return self.provider != "none" and not offline.only_translates(self.cfg)

    async def prepare(self) -> None:
        if self.provider == "plamo":
            await PLAMO.ensure()
        elif self.provider in cli.TOOLS:
            await cli.warm(self.provider, self.cfg["translate"]["models"][self.provider])

    async def translate(self, texts: list[str], context: list[tuple[str, str]], lang: str = "",
                        after: list[str] = (), think: bool = False,
                        said: list[tuple[str, str]] = (), second: str = "", begun: int = 0) -> tuple[list[str | None], dict[str, str]]:
        """Returns one Chinese line per input ("" for noise, None for lines the model skipped twice),
        and the words that recognition got wrong in these lines. `after` is what is said next.
        `said` is everything else that was said so far, with its translation. `second` is what another engine heard here.
        With so many of the last lines of the context the sentence has `begun` that the first line goes on with.
        With `think` the model may consider the lines first, which takes a few seconds more."""
        done: dict[int, str] = {}
        fixes: dict[str, str] = {}
        if sure := await asyncio.to_thread(self.terms.meant, texts):
            log.info("put right by the sound: %s", sure)
            texts = [replace_words(t, sure) for t in texts]
        refused: dict[str, str] = {}
        glossary = await asyncio.to_thread(self.terms.mentioned, texts)
        names = self.terms.list + glossary
        filed = self.terms.topic.known if self.terms.topic else {}
        maybe = misheard(texts, names) | await asyncio.to_thread(self.terms.garbled, texts)
        maybe = {a: b for a, b in maybe.items() if plain(a) not in filed}  # ダイヤさん is somebody else than だあやさん
        if offline.only_translates(self.cfg):
            topic = self.terms.topic
            if maybe:  # this model cannot judge for itself: セーラー服 is no uniform of テイラー
                ordinary = await asyncio.to_thread(loanwords)
                maybe = {a: b for a, b in maybe.items() if a not in ordinary}
            there = offline.glossary(texts, names, topic.spelt(texts) if topic else [], maybe, topic.known if topic else {})
            return await offline.translate(self.cfg, self.http, self.usage, texts, context, lang, self.terms.title, there, begun), sure
        todo = list(enumerate(texts, 1))
        earlier = {i: x for i, x in enumerate(await asyncio.to_thread(recall, texts, said), 1) if x}
        for attempt in range(2):
            also = "" if done else second  # asked for a few lines only, the model fills the gaps between them from there
            try:
                got, found = self._parse(await self._ask(todo, context, lang, fixes, refused, maybe, after, think, glossary, earlier, also))
            except EngineError as e:
                if len(done) == len(texts):
                    break  # the second look at a few lines failed: keep what there is
                if attempt or e.fatal or e.status:
                    raise
                log.warning("unusable translation reply (%s), asking again", e)
                continue
            done.update({i: got[i] for i, _ in todo if i in got})
            crammed = {i for i, t in todo if len(got.get(i, "")) > 1.3 * len(t) + 12} if not attempt else set()  # a whole passage in one line
            for f in found:
                heard, meant = f["heard"], f["meant"]
                if all(replace_words(t, {heard: meant}) == t for _, t in todo):
                    continue  # a word that is not there was made up
                there = [t for _, t in todo if heard in t]
                filed = self.terms.topic is not None and self.terms.topic.differ(heard, meant)
                if len(heard) < 2:  # too little to replace it everywhere, and too little to go by
                    if not attempt:
                        refused[heard] = meant
                elif plain(maybe.get(heard, "")) == plain(meant) or self._confirmed(heard, meant, second) or self._likely(f, there, names, lang, filed):
                    fixes[heard] = meant
                elif not attempt:
                    refused[heard] = meant
                    if name := "" if filed else nearest(f["sound"], names):
                        maybe[heard] = name + suffix(heard)
                    log.info("%s cannot be %s, which sounds different; nearest name: %s", heard, meant, name)
            # A line that was understood by way of a wrong word is translated once more without it.
            todo = [(i, t) for i, t in todo if i not in done or i in crammed or not attempt and any(a in t for a in refused)]
            if not todo:
                break
        if not done:
            raise EngineError("翻译模型返回格式异常，请更换模型重试")
        for a, b in fixes.items():
            self.known.pop(a, None)
            self.known[a] = b
        while len(self.known) > KEEP_FIXES:
            del self.known[next(iter(self.known))]
        return [done.get(i) for i in range(1, len(texts) + 1)], sure | fixes

    @staticmethod
    def _confirmed(heard: str, meant: str, second: str) -> bool:
        """Whether the second engine heard the word that is meant, and nowhere the other one. Then the two need not sound alike."""
        a, b, text = plain(heard), plain(meant), plain(second)
        return len(b) > 1 and b in text and a not in text and (len(a) > 2 or not KANA_ONLY.fullmatch(heard))

    @staticmethod
    def _likely(fix: dict[str, str], lines: list[str], names: list[dict], lang: str, filed: bool) -> bool:
        """Whether a word in `lines` can have been misheard this way. `filed`: it is on file as it was heard."""
        heard, meant = fix["heard"], fix["meant"]
        if filed:
            return False
        if lang not in ("", "ja"):
            return True
        # した, なる and the like are too often just what was said. Only a name is worth the risk.
        if len(plain(heard)) < 3 and KANA_ONLY.fullmatch(heard) and not any(listed(replace_words(t, {heard: meant}), names) - listed(t, names) for t in lines):
            return False
        return plausible(fix["sound"], meant, fix["reading"], names)

    @staticmethod
    def _parse(raw: str) -> tuple[dict[int, str], list[dict[str, str]]]:
        data = extract_json(raw)
        if isinstance(data, dict):
            rows = data.get("translations", data.get("lines"))
            if rows is None:  # some models answer {"1": "..."}
                rows = [{"id": k, "zh": v} for k, v in data.items() if str(k).isdigit()]
        else:
            rows = data
        out: dict[int, str] = {}
        for r in rows if isinstance(rows, list) else []:
            try:
                i, zh = re.fullmatch(r"\s*(\d+)\s*[|｜:：]?(.*)", r, re.S).groups() if isinstance(r, str) else (r["id"], r["zh"])
                out[int(i)] = in_chinese(str(zh or "").strip())
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        if not out:
            raise EngineError("翻译模型返回空结果")
        fixes = []
        for f in (data.get("fixes") or []) if isinstance(data, dict) else []:
            if isinstance(f, dict):
                f = {k: str(f.get(k) or "").strip() for k in ("heard", "sound", "meant", "reading")}
                if f["heard"] and f["meant"] and f["heard"] != f["meant"] and len(f["meant"]) <= 40:
                    fixes.append(f)
        return out, fixes

    async def _ask(self, lines, context, lang, fixes, refused, maybe, after=(), think=False, glossary=(), earlier={}, second="") -> str:
        known = self.known | fixes
        told = {a: b for a, b in known.items() if any(a in t for _, t in lines)}  # the others have nothing to do with these lines
        maybe = {a: b for a, b in maybe.items() if a not in known and any(a in t for _, t in lines)}
        return await chat(self.cfg, self.http, self.usage,
                          prompts.translate_system(self.cfg["prompts"], self.terms.list, self.terms.video, self.terms.topic is not None, bool(second)),
                          lambda seen: prompts.translate_user(lines, context, lang, told, maybe, refused, after, glossary, earlier, second, seen), SCHEMA, think=think)


async def list_models(cfg: Config, http: aiohttp.ClientSession, provider: str) -> list[str]:
    if provider == "elevenlabs":  # its list only has the voices that speak
        return ["scribe_v3", "scribe_v2"]
    key = cfg.key(provider)
    need_key(provider, key)
    base = cfg["providers"][provider]["base_url"].rstrip("/")
    url = f"{base}/models" + ("?pageSize=200" if provider == "gemini" else "")
    data = await request(http, provider, "GET", url, headers=auth(provider, key), timeout=15, retries=0)
    if provider == "gemini":
        rows = [m["name"].removeprefix("models/") for m in data.get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", ["generateContent"])]
    else:
        rows = [m["id"] for m in data.get("data", []) if isinstance(m, dict) and "id" in m]
    return sorted(rows)
