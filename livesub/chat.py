"""One JSON question to the chat model chosen for translation, whichever provider it is from."""
from __future__ import annotations

import time
from collections.abc import Callable

import aiohttp

from . import cli
from .api import EngineError, Tolerant, Usage, auth, gemini_generate, need_key, request
from .config import Config

OPTIONAL = ("reasoning_effort", "thinking", "temperature", "response_format", "max_completion_tokens", "max_tokens")


class Held(cli.Talk):
    """A conversation with Gemini's API. It charges the full price for instructions that come with a question of its own, however often
    they were sent; only what was said before in the same conversation costs a twentieth. Its cache lasts a few minutes."""
    LASTS = 240  # seconds
    idle: list[Held] = []

    def __init__(self, key: tuple):
        super().__init__(key, "")
        self.words: list[dict] = []
        self.since = time.monotonic()

    @classmethod
    def take(cls, key: tuple) -> Held:
        """One in which this has been asked before, or a new one."""
        now = time.monotonic()
        cls.idle[:] = [t for t in cls.idle if now - t.since < cls.LASTS]
        fit = [t for t in cls.idle if t.key == key]
        if not fit:
            return cls(key)
        talk = max(fit, key=lambda t: t.turns)
        cls.idle.remove(talk)
        return talk

    def rest(self, tokens_in: int, tokens_out: int) -> None:
        """After an answer. One that went wrong is not kept, nor is one that has become dearer than to begin anew."""
        self.turns += 1
        self.count({"inputTokens": tokens_in, "outputTokens": tokens_out})
        self.since = time.monotonic()
        if not self.dear:
            self.idle.append(self)


def table(name: str, /, **parts: dict[str, str] | list | str) -> dict:
    """The schema of a reply made of lists of flat records, written as {list: {field: type}}, of lists of strings, written as {list: []},
    and of plain {field: type}."""
    def strict(properties: dict) -> dict:
        return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}

    rows = {k: {"type": v} if isinstance(v, str) else {"type": "array", "items": strict({f: {"type": kind} for f, kind in v.items()}) if v else {"type": "string"}}
            for k, v in parts.items()}
    return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": strict(rows)}}


async def chat(cfg: Config, http: aiohttp.ClientSession, usage: Usage, system: str, user: str | Callable[[set | None], str], schema: dict, think=False) -> str:
    """One question to the chosen translation model, answered in JSON.

    `think` allows it some thought first, for work that is done once and not line by line. `user` may be something that makes the
    question, given what this conversation has had already, or None where every question stands alone.
    """
    provider = cfg.translate_provider()
    if provider == "none":
        raise EngineError("未选择翻译引擎", True)
    model = cfg["translate"]["models"][provider].strip()
    if not model:
        raise EngineError("请填写翻译模型名称", True)
    if provider in cli.TOOLS:
        return await cli.ask(provider, usage, model, system, user, schema, think)
    key = cfg.key(provider)
    need_key(provider, key)
    base = cfg["providers"][provider]["base_url"].rstrip("/")
    timeout = (60 if provider == "custom" else 30) * (2 if think else 1)
    if provider == "gemini" and callable(user):
        talk = Held.take((base, key, model, system, think))
        content, *tokens = await gemini_generate(http, base, key, model, system, [{"text": user(talk.seen)}], timeout=timeout, think=think, talk=talk.words)
        usage.add(*tokens)
        if content.strip():
            talk.rest(*tokens)
        return content
    user = user if isinstance(user, str) else user(None)
    if provider == "gemini":
        content, *tokens = await gemini_generate(http, base, key, model, system, [{"text": user}], timeout=timeout, think=think)
        usage.add(*tokens)
        return content

    room = 8192 if think else 4096
    body: dict = {
        "model": model,
        "messages": [
            {"role": "developer" if provider == "openai" else "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if provider == "openai":
        body |= {"reasoning_effort": "low" if think else ("none", "low"), "response_format": schema, "max_completion_tokens": room}
    elif provider == "deepseek":
        body |= {"thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}, "max_tokens": room}
    else:
        body |= {"response_format": {"type": "json_object"}, "max_tokens": room}
    if not (think and provider == "openai"):  # not accepted together with reasoning
        body["temperature"] = 0.3

    data = await Tolerant.call(
        (base, model + "#think" * think), body, OPTIONAL,
        lambda b: request(http, provider, "POST", f"{base}/chat/completions", headers=auth(provider, key), json=b, timeout=timeout),
    )
    u = data.get("usage") or {}
    usage.add(u.get("prompt_tokens"), u.get("completion_tokens"))
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise EngineError("翻译接口响应格式异常") from None
    if not (content or "").strip():
        raise EngineError("翻译模型返回空结果")
    return content
