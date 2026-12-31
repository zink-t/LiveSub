"""Models that translate and can do nothing else. They take no instructions and do not answer in JSON, but are small enough for a home computer.

PLaMo Translate is asked in the form its makers give. The names on file go along as a glossary, which also covers words that
sound like one of them; apart from that, nothing that was misheard is put right.
"""
from __future__ import annotations

import re

import aiohttp

from .api import EngineError, Usage, auth, request
from .config import Config
from .plamo import PLAMO
from .sound import in_chinese, plain

ONLY = re.compile(r"plamo.*translat", re.I)
MOST = 24  # names that go along with one request


def only_translates(cfg: Config) -> bool:
    provider = cfg.translate_provider()
    return provider == "plamo" or provider == "custom" and bool(ONLY.search(cfg["translate"]["models"][provider]))


def glossary(texts: list[str], names: list[dict], spelt: list[tuple[str, str]], maybe: dict[str, str], known: dict[str, dict]) -> dict[str, str]:
    """What stands in `texts` and is a name, with the Chinese for it. `spelt` is what is on file however it is written there,
    `maybe` what was probably misheard, with what was said."""
    pairs, by_name = [], {k: r["zh"] for k, r in known.items()}
    for r in names:
        calls = r.get("calls") or [{"ja": n.strip(), "zh": r["zh"]} for n in re.split("[、,，/]", r.get("nick") or "")]
        pairs += [(c["ja"], c["zh"]) for c in calls] + [(r["name"], r["zh"])]
        by_name |= {plain(r["name"]): r["zh"]} | {plain(c["ja"]): c["zh"] for c in calls}
    out, text = {}, "\n".join(texts)
    left = text
    for ja, zh in sorted(pairs + spelt, key=lambda x: -len(x[0])):
        if len(ja) > 1 and ja in left and ja not in out:
            out[ja] = zh
            left = left.replace(ja, "\n")  # a part of a longer name is not one by itself
    out |= {a: by_name.get(plain(b), b) for a, b in maybe.items() if a in text and a not in out}
    return dict(list(out.items())[:MOST])


def _drawn(text: str) -> str:
    """It sometimes leaves the Japanese mark for a drawn-out sound behind a Chinese word."""
    return re.sub("(?<=[一-鿿])ー+", "～", in_chinese(text))


async def translate(cfg: Config, http: aiohttp.ClientSession, usage: Usage, texts: list[str], context: list[tuple[str, str]],
                    lang: str, about: str, names: dict[str, str], begun: int = 0) -> list[str | None]:
    """One Chinese line per input. Where the lines do not come out even, the halves are asked for by themselves.
    With so many of the last lines of the context the sentence has `begun` that the first line goes on with. The model is made to go on
    from their translation, which is on the screen already. By itself, the second half of a sentence is often taken for something else."""
    texts = [" ".join(t.split()) for t in texts]
    if begun:
        rows = (await _ask(cfg, http, usage, texts, context[:-begun], lang, about, names, context[-begun:])).split("\n")
        letters = [[len(re.sub(r"\W", "", x)) for x in side] for side in (rows, texts)]
        # Where only a last "吧" is left for a whole line, the first half has told more than was said, or something got lost.
        if len(rows) == len(texts) and all(zh and 4 * zh > ja for zh, ja in zip(*letters)):
            return [_drawn(re.sub(r"^[\s，、,。…]+", "", x).strip()) for x in rows]
    rows = [x.strip() for x in (await _ask(cfg, http, usage, texts, context, lang, about, names)).split("\n") if x.strip()]
    if len(rows) == len(texts):
        return [_drawn(x) for x in rows]
    if len(texts) == 1:
        return [_drawn(" ".join(rows)) or None]
    half = len(texts) // 2
    first = await translate(cfg, http, usage, texts[:half], context, lang, about, names)
    before = [*context, *((a, b or "") for a, b in zip(texts[:half], first))][-max(8, len(context)):]
    return first + await translate(cfg, http, usage, texts[half:], before, lang, about, names)


async def _ask(cfg: Config, http: aiohttp.ClientSession, usage: Usage, texts, context, lang, about, names, begun=()) -> str:
    def said(side: str, language: str, lines=()) -> str:
        return f"<|plamo:tag|>{side}<|plamo:key|>lang<|plamo:val|>{language}<|plamo:msg|>" + "\n".join(lines)

    lang, before = lang or "ja", [(a, b) for a, b in context if b]
    prompt = "<|plamo:tag|>dataset<|plamo:msg|>translation"
    if about:
        prompt += f"<|plamo:tag|>context<|plamo:msg|>{about}"
    if before:
        prompt += said("input", lang, [a for a, _ in before]) + said("output", "zh", [b for _, b in before])
    if names:
        prompt += "<|plamo:tag|>glossary<|plamo:msg|>" + "".join(f"<|plamo:index|>{a}<|plamo:item|>{b}" for a, b in names.items())
    if begun:
        prompt += said("input", lang, ["".join(a for a, _ in begun) + texts[0], *texts[1:]])
        prompt += said("output", "zh", ["".join(re.sub(r"[\s。．.…！!？?~～]+$", "", b) for _, b in begun)])
    else:
        prompt += said("input", lang, texts) + said("output", "zh")

    body = {"prompt": prompt, "max_tokens": 120 + 60 * len(texts), "temperature": 0, "stop": ["<|plamo:tag|>"]}
    if cfg.translate_provider() == "plamo":
        await PLAMO.ensure()
        async with aiohttp.ClientSession() as direct:  # never through a proxy
            data = await request(direct, "plamo", "POST", f"{PLAMO.url}/completions", headers=auth("plamo", PLAMO.key), json=body, timeout=60)
    else:
        base = cfg["providers"]["custom"]["base_url"].rstrip("/")
        body["model"] = cfg["translate"]["models"]["custom"].strip()
        data = await request(http, "custom", "POST", f"{base}/completions", headers=auth("custom", cfg.key("custom")), json=body, timeout=60)
    u = data.get("usage") or {}
    usage.add(u.get("prompt_tokens"), u.get("completion_tokens"))
    try:
        return data["choices"][0]["text"] or ""
    except (KeyError, IndexError, TypeError):
        raise EngineError("翻译接口响应格式异常") from None
