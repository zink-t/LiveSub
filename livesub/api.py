"""HTTP plumbing shared by the cloud engines."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter

import aiohttp

log = logging.getLogger("livesub.api")
NAMES = {"openai": "OpenAI API", "elevenlabs": "ElevenLabs API", "deepseek": "DeepSeek API", "gemini": "Gemini API", "custom": "自定义接口", "plamo": "本地 PLaMo",
         "codex": "OpenAI 订阅", "agy": "Gemini 订阅"}


class EngineError(Exception):
    """An engine failure with a message meant for the viewer."""

    def __init__(self, message: str, fatal: bool = False, param: str = "", status: int = 0):
        super().__init__(message)
        self.fatal = fatal  # retrying cannot help until the settings change
        self.param = param
        self.status = status


class Usage:
    def __init__(self):
        self.audio_seconds = 0.0
        self.close_seconds = 0.0  # what a chat model has listened to, which costs more
        self.heard_in = self.heard_out = 0  # its tokens
        self.tokens_in = self.tokens_out = 0  # of everything else
        self.requests = 0

    def add(self, tokens_in=0, tokens_out=0, audio=0.0):
        self.tokens_in += int(tokens_in or 0)
        self.tokens_out += int(tokens_out or 0)
        self.audio_seconds += audio
        self.requests += 1

    def listened(self, seconds: float, tokens_in=0, tokens_out=0):
        self.close_seconds += seconds
        self.heard_in += int(tokens_in or 0)
        self.heard_out += int(tokens_out or 0)
        self.requests += 1

    def as_dict(self):
        return dict(self.__dict__)


def _explain(provider: str, status: int, text: str) -> EngineError:
    name = NAMES.get(provider, provider)
    code = param = ""
    message = text[:300]
    try:
        err = json.loads(text)
        err = err[0] if isinstance(err, list) else err
        err = err.get("error") or err.get("detail") or err
        if isinstance(err, list):  # ElevenLabs lists the fields it cannot read
            err = {"message": err[0].get("msg"), "param": " ".join(map(str, err[0].get("loc") or []))}
        if isinstance(err, dict):
            message = str(err.get("message") or message)[:300]
            code = str(err.get("code") or err.get("status") or "")
            param = str(err.get("param") or "")
        elif isinstance(err, str):
            message = err[:300]
    except (ValueError, AttributeError, IndexError, TypeError):
        pass
    message = re.sub(r"(sk[-_]|AIza)[\w*-]{6,}", r"\1***", message)
    if status == 402 or code in ("insufficient_quota", "insufficient_credits", "quota_exceeded"):
        return EngineError(f"{name}：账户余额或额度不足", True, param, status)
    if status in (401, 403) or "API key not valid" in message or "API_KEY_INVALID" in text:
        return EngineError(f"{name}：API Key 无效或无权限（{message}）", True, param, status)
    if status == 404:
        return EngineError(f"{name}：接口或模型不存在，请核对模型名（{message}）", True, param, status)
    if status == 429 and re.search(r"spend(ing)? cap", message):
        return EngineError(f"{name}：已接近月度消费上限，请求被拒；请调高额度上限或切换其他引擎", True, param, status)
    if status == 429:
        return EngineError(f"{name}：请求过于频繁（已限流）", False, param, status)
    if status >= 500:
        return EngineError(f"{name}：服务暂时不可用（HTTP {status}）", False, param, status)
    return EngineError(f"{name}：请求被拒绝（HTTP {status}：{message}）", False, param, status)


async def request(http: aiohttp.ClientSession, provider: str, method: str, url: str, *, timeout=30.0,
                  retries=2, make_data=None, **kw) -> dict:
    """One API call with retries on rate limits, server errors and network trouble.

    `make_data` builds a fresh multipart body per attempt, since aiohttp consumes it.
    """
    delay = 0.8
    for attempt in range(retries + 1):
        try:
            if make_data:
                kw["data"] = make_data()
            async with http.request(method, url, timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
                text = await r.text()
                if r.status < 300:
                    try:
                        return json.loads(text)
                    except ValueError:
                        raise EngineError(f"{NAMES.get(provider, provider)}：响应非 JSON 格式，请检查接口地址") from None
                err = _explain(provider, r.status, text)
                try:
                    wait = min(6.0, float(r.headers.get("Retry-After", 0)))
                except ValueError:
                    wait = 0.0
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            what = "请求超时" if isinstance(e, asyncio.TimeoutError) else f"网络连接失败（{type(e).__name__}）"
            err, wait = EngineError(f"{NAMES.get(provider, provider)}：{what}"), 0.0
        if err.fatal or attempt == retries or err.status and err.status < 500 and err.status not in (408, 429):
            raise err
        log.warning("%s, retrying", err)
        await asyncio.sleep(max(delay, wait))
        delay *= 2
    raise AssertionError("unreachable")


class Tolerant:
    """Remembers which optional request fields a given model rejected, so they are sent only once.

    Providers keep changing which tuning fields each model accepts; dropping a rejected
    optional field beats failing every subtitle. A field may hold several values, as a tuple:
    when the first is rejected the next one is sent, and after the last the field is dropped.
    """

    _dropped: dict[tuple[str, str], Counter] = {}  # how many of its values were rejected, per field

    @classmethod
    async def call(cls, key: tuple[str, str], body: dict, optional: tuple[str, ...], send):
        dropped = cls._dropped.setdefault(key, Counter())
        while True:
            gone = dict(dropped)
            left = {k: (v if isinstance(v, tuple) else (v,))[gone.get(k, 0):] for k, v in body.items()}
            sent = {k: v[0] for k, v in left.items() if v}
            try:
                return await send(sent)
            except EngineError as e:
                if e.status not in (400, 422):
                    raise
                hay = f"{e.param} {e}".lower()
                # Another request, under way at the same time, may have been told so already.
                bad = next((k for k in optional if k in sent and k.lower() in hay), None)
                if not bad:
                    raise
                if dropped[bad] == gone.get(bad, 0):
                    log.warning("%s rejected %s, continuing %s", key, bad, f"with {left[bad][1]}" if left[bad][1:] else "without it")
                    dropped[bad] += 1


def auth(provider: str, key: str) -> dict:
    if provider in ("gemini", "elevenlabs"):
        return {"x-goog-api-key" if provider == "gemini" else "xi-api-key": key}
    return {"Authorization": f"Bearer {key}"} if key else {}


def need_key(provider: str, key: str) -> None:
    if not key and provider != "custom":
        raise EngineError(f"未填写 {NAMES[provider]} API Key", fatal=True)


def gemini_text(data: dict) -> str:
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "")
        raise EngineError(f"{NAMES['gemini']}：无返回内容{f'（{reason}）' if reason else ''}")
    parts = (cands[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


GEMINI_SAFETY = [
    {"category": f"HARM_CATEGORY_{c}", "threshold": "OFF"}
    for c in ("HARASSMENT", "HATE_SPEECH", "SEXUALLY_EXPLICIT", "DANGEROUS_CONTENT")
]


async def gemini_generate(http, base: str, key: str, model: str, system: str, parts: list,
                          timeout=30.0, think=False, room=0, as_json=True, talk: list | None = None) -> tuple[str, int, int]:
    """The reply, and how many tokens went in and came out. `talk` is what was said before in this conversation; this is added to it."""
    need_key("gemini", key)
    model = model.removeprefix("models/")
    # Flattened so that Tolerant can drop single tuning fields by name. Some models cannot think as little as others.
    asked = {"role": "user", "parts": parts}
    fields = {"thinkingLevel": ("LOW",) if think else ("MINIMAL", "LOW"), "temperature": 0.2, "safetySettings": GEMINI_SAFETY}

    async def send(f):
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [*(talk or ()), asked],
            "generationConfig": {"maxOutputTokens": room or (8192 if think else 4096)} | ({"responseMimeType": "application/json"} if as_json else {})
                                | ({"thinkingConfig": {"thinkingLevel": f["thinkingLevel"]}} if "thinkingLevel" in f else {})
                                | ({"temperature": f["temperature"]} if "temperature" in f else {}),
        } | ({"safetySettings": f["safetySettings"]} if "safetySettings" in f else {})
        return await request(http, "gemini", "POST", f"{base.rstrip('/')}/models/{model}:generateContent",
                             headers=auth("gemini", key), json=body, timeout=timeout)

    async def send_checked(f):
        try:
            return await send(f)
        except EngineError as e:
            # Gemini words this one as "Thinking level ... is not supported" without naming the field.
            if e.status == 400 and "thinking" in str(e).lower():
                e.param = "thinkingLevel"
            if e.status == 400 and "safety" in str(e).lower() and "safetySettings" in f:
                e.param = "safetySettings"
            raise

    data = await Tolerant.call((base, model + "#think" * think), fields, tuple(fields), send_checked)
    u = data.get("usageMetadata") or {}
    text = gemini_text(data)
    if talk is not None and text:
        talk += [asked, {"role": "model"} | data["candidates"][0]["content"]]
    return text, u.get("promptTokenCount") or 0, (u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0)


def extract_json(text: str):
    """Parse the JSON in a model reply, tolerating code fences and surrounding chatter."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if starts:
        try:
            return json.JSONDecoder().raw_decode(text[min(starts):])[0]
        except ValueError:
            pass
    raise EngineError("模型返回内容不是有效 JSON")
