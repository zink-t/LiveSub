"""Chat models that listen.

Where people talk at once, sing, shout or stand far from the microphone, models made for transcription leave out a
sixth of what is said and garble more. A chat model that is asked to write down everything misses a fraction of that,
and can say when each utterance began. It costs more and takes some seconds, for which a recording leaves time.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re

import aiohttp

from . import cli, prompts
from .api import NAMES, EngineError, Tolerant, Usage, auth, gemini_generate, need_key, request
from .chat import table
from .config import Config
from .sound import plain
from .terms import Terms
from .text import squash_repeats

log = logging.getLogger("livesub.listen")
CAREFUL = "gpt-6.3-astra"  # hears the recordings of those who use OpenAI's transcription model
UNSURE = -0.05  # mean log-probability of the first hearing
SPARSE = 4.5  # letters a second. With fewer it often left out what was said more quietly, however sure it was of the rest
REFUSED = re.compile(r"^\W*(I.m sorry|Sorry|I can.?t|I cannot|I.m unable)\b", re.I)
CLOCK = r"(?:\d+:)*\d+(?:[.,]\d+)?"
TIMED = re.compile(rf"^\W{{0,3}}[\[(（【]\s*({CLOCK})\s*s?(?:\s*[-–—~～]\s*{CLOCK}\s*s?)?\s*[\])）】]\s*[:：]?\s*(.*)$")
ENDLESS = re.compile("helium")  # models that make up a programme of their own where a short clip ends, unless they are told how long it is
APART = re.compile(r"(?<=[\u3040-\u30ff\u3400-\u9fff]) (?=[\u3040-\u30ff\u3400-\u9fff])")


ALONG = table("along", lines=[])  # each as "at|said|zh"


def listens(provider: str, model: str) -> bool:
    """Whether this is a chat model, not one that is made for transcription."""
    return provider in cli.TOOLS or provider in ("openai", "gemini") and not re.search("transcribe|whisper", model)


def doubtful(data: dict, seconds: float) -> bool:
    """Whether a transcription was a hard one, as the reply about it shows, or has little to tell for the time."""
    letters = sum(0.4 if c.isascii() else 1 for c in plain(str(data.get("text") or "")))
    odds = [t["logprob"] for t in data.get("logprobs") or [] if isinstance(t, dict) and isinstance(t.get("logprob"), (int, float))]
    return letters < SPARSE * seconds or not odds or sum(odds) / len(odds) < UNSURE


def utterances(reply: str) -> list[tuple[float | None, str]]:
    """The lines of a reply, each with its start in seconds. Without remarks about noises, and without the rounds of a
    model that got stuck."""
    out: list[tuple[float | None, str]] = []
    for row in re.sub(rf"(?<=\S)\s*(?=\[{CLOCK}\s*s?\])", "\n", reply).splitlines():
        m = TIMED.match(row)
        at, text = (sum(float(x.replace(",", ".")) * 60 ** i for i, x in enumerate(reversed(m[1].split(":")))), m[2]) if m else (None, row)
        text = squash_repeats(" ".join(text.split()))
        if len(APART.findall(text)) > 0.12 * len(text):  # it sets the words of Japanese apart
            text = APART.sub("", text)
        if text[:1] + text[-1:] in ("「」", "『』", '""', "“”") and len(text) > 2 and text[0] not in text[1:-1]:
            text = text[1:-1]
        if plain(text) and not re.fullmatch(r"[（(\[【].*[）)\]】]", text) and [t for _, t in out[-2:]] != [text, text]:
            out.append((at, text))
    return out


class Listener:
    def __init__(self, cfg: Config, http: aiohttp.ClientSession, usage: Usage, terms: Terms):
        self.cfg, self.http, self.usage, self.terms = cfg, http, usage, terms

    async def hear(self, provider: str, model: str, wav: bytes, seconds: float, lang: str, think: bool = False) -> list[tuple[float | None, str]]:
        """What is said in a clip, and when, in seconds from its beginning. With `think` the model may weigh what it heard, if it can."""
        if command := provider in cli.TOOLS:
            key = base = ""
        else:
            key, base = self.cfg.key(provider), self.cfg["providers"][provider]["base_url"].rstrip("/")
            need_key(provider, key)
        ask = self._gemini if provider == "gemini" else self._openai
        order = prompts.HEAR_ALL.format(seconds) if ENDLESS.search(model) else prompts.HEAR
        think = think and provider == "gemini"
        for names in dict.fromkeys(((*self.terms.hints(), *self.terms.calls()), ())):
            system = prompts.hear(lang, self.terms.title, names)
            if command:
                reply = await cli.hear(provider, self.usage, model, wav, seconds, system, order)
            else:
                reply, tokens_in, tokens_out = await impatient(lambda: ask(base, key, model, wav, system, order, int(1000 + 60 * seconds), think), (7 + seconds / 4) * (1 + think))
                self.usage.listened(seconds, tokens_in, tokens_out)
            rows = utterances(reply)
            # With a list of people it may think that it is to tell who is speaking, and refuse.
            if not (REFUSED.search(reply) and all(at is None for at, _ in rows)):
                return rows
        return []

    async def along(self, provider: str, model: str, wav: bytes, seconds: float, lang: str, context: list[tuple[str, str]]) -> list[tuple[float, str, str]]:
        """What is said in a clip, when, and what it means in Chinese, all in one step by a command line."""
        t = self.terms
        system = prompts.along_system(self.cfg["prompts"], t.title, t.list, t.video, self.cfg["songs"] != "quiet")
        had: set[str] = set()

        def order(seen: set[str]) -> str:
            nonlocal had
            had = seen
            return prompts.along_user(seconds, context, lang, seen)

        reply = await cli.hear(provider, self.usage, model, wav, seconds, system, order, schema=ALONG)
        try:
            rows = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])["lines"]
            rows = [r.split("|", 2) if isinstance(r, str) else (r["at"], r["said"], r["zh"]) for r in rows]
            lines = [(float(at), squash_repeats(" ".join(str(said).split())), " ".join(str(zh).split())) for at, said, zh in rows if str(said).strip()]
            had.update(said for _, said, _ in lines)
            return lines
        except (ValueError, KeyError, TypeError) as e:
            raise EngineError(f"{NAMES[provider]}：回答的格式不对") from e

    async def _openai(self, base: str, key: str, model: str, wav: bytes, system: str, order: str, room: int, think: bool) -> tuple[str, int, int]:
        body = {"model": model, "instructions": system, "store": False, "reasoning": {"effort": "low"}, "max_output_tokens": room,
                "input": [{"role": "user", "content": [{"type": "input_audio", "audio_url": "data:audio/wav;base64," + base64.b64encode(wav).decode()},
                                                       {"type": "input_text", "text": order}]}]}
        data = await Tolerant.call((base, model + "#ears"), body, ("reasoning", "max_output_tokens", "store"), lambda b: request(
            self.http, "openai", "POST", f"{base}/responses", headers=auth("openai", key), json=b, timeout=60, retries=1))
        used = data.get("usage") or {}
        said = [c.get("text") or "" for o in data.get("output") or [] if o.get("type") == "message" for c in o.get("content") or []]
        return "".join(said), used.get("input_tokens") or 0, used.get("output_tokens") or 0

    async def _gemini(self, base: str, key: str, model: str, wav: bytes, system: str, order: str, room: int, think: bool) -> tuple[str, int, int]:
        parts = [{"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode()}}, {"text": order}]
        return await gemini_generate(self.http, base, key, model, system, parts, timeout=60, think=think, room=room, as_json=False)

    async def words(self, model: str, wav: bytes, seconds: float, lang: str) -> list[tuple[float, float, str]]:
        """The same from one of Gemini's transcription models, word by word."""
        key, base = self.cfg.key("gemini"), self.cfg["providers"]["gemini"]["base_url"].rstrip("/")
        need_key("gemini", key)
        known = list(dict.fromkeys([*self.terms.hints(), *self.terms.words()]))[:200]
        body = {"model": model.removeprefix("models/"), "store": False,
                "input": [{"type": "audio", "data": base64.b64encode(wav).decode(), "mime_type": "audio/wav"}],
                "generation_config": {"transcription_config": {"mode": {"type": "verbatim", "timestamp_granularities": ["word"]}}
                                      | ({"language_codes": [lang]} if lang else {}) | ({"custom_vocabulary": known} if known else {})}}
        data = await impatient(lambda: request(self.http, "gemini", "POST", f"{base}/interactions", headers=auth("gemini", key), json=body, timeout=40), 7 + seconds / 4)
        used = data.get("usage") or {}
        self.usage.listened(seconds, used.get("total_input_tokens"), used.get("total_output_tokens"))
        words: list[tuple[float, float, str]] = []
        for part in (c for s in data.get("steps") or [] for c in s.get("content") or [] if c.get("type") == "text"):
            text, end = str(part.get("text") or "").encode(), 0  # its places are counted in bytes
            for a in part.get("annotations") or []:
                if a.get("type") != "word_info" or not isinstance(a.get("end_index"), int):
                    continue
                between = text[end:a.get("start_index") or 0].decode(errors="ignore")
                if words and between.strip():  # marks that belong to the word before
                    words[-1] = (*words[-1][:2], words[-1][2] + between.rstrip())
                shown = text[a.get("start_index") or 0:a["end_index"]].decode(errors="ignore")
                start, stop = (float(str(a.get(k) or 0).rstrip("s")) for k in ("start_offset", "end_offset"))
                words.append((start, max(start, stop), (" " if between[-1:].isspace() else "") + shown))
                end = a["end_index"]
            if words and (rest := text[end:].decode(errors="ignore").strip()):
                words[-1] = (*words[-1][:2], words[-1][2] + rest)
        return words


async def impatient(ask, patience: float):
    """Some replies take ten times as long as the others. Asked once more, the model has usually answered long before."""
    tasks = {asyncio.create_task(ask())}
    try:
        done, waiting = await asyncio.wait(tasks, timeout=patience)
        if waiting:
            log.info("no answer after %.0f s, asking again", patience)
            tasks.add(asyncio.create_task(ask()))
        while True:
            if good := next((t for t in done if not t.exception()), None):
                return good.result()
            if waiting := {t for t in tasks if not t.done()}:
                done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            else:
                raise next(iter(done)).exception()
    finally:
        for t in tasks:
            t.cancel()
