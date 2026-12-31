"""What the program writes down while it runs, for finding out what went wrong on somebody else's computer.

There is one file for each of the last starts, where the settings are. The viewer can export them as one text, together with the state of the
program. What was watched is in there, and the page says so. Keys, addresses that work like one, and who is signed in are not: they are
taken out before anything is written, and once more on export.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import sys
import time
from pathlib import Path

from . import __version__
from .config import LOG_FILE, PROVIDERS, RUNTIME, Config

STARTS = 6  # kept
MOST = 1_500_000  # bytes of each start in what is exported: how it began and how it ended
PAGE = 300  # lines that the page may add
GONE = "…"
SECRET = [(re.compile(x, flags), to) for x, flags, to in (
    (r"\b(sk[-_]|AIza|ya29\.|gsk_)[\w*.-]{12,}", 0, GONE),
    (r"\b(Bearer|Basic)\s+[\w.~+/=-]{8,}", re.I, r"\1 " + GONE),
    (r"\beyJ[\w-]{10,}(\.[\w-]+)*", 0, GONE),
    (r"((?:api[-_]?key|authorization|cookie|password|secret|token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]{6,}", re.I, r"\1" + GONE),
    (r"([?&;][\w.-]*(?:sig|sign|signature|token|secret|auth|key|session|cookie|passw|ticket|uid|mid|user|email)[\w.-]*=|[?&;]ip=)[^&\s\"']+", re.I, r"\1" + GONE),
    (r"(/(?:sig|lsig|signature|token|ip|key)/)[^/\s\"']+", re.I, r"\1" + GONE),  # so do the addresses of YouTube's videos
    (r"(//)[^/\s:@]+:[^/\s@]+@", 0, r"\1"),  # a proxy with a password
    (r"[\w.+-]+@[\w-]+(\.[\w-]+)+", 0, GONE),
    (r"([A-Za-z]:[\\/]+Users[\\/]+|/home/|/mnt/c/Users/)[^\\/\s\"']+", re.I, r"\1" + GONE))]
_keys: set[str] = set()


def clean(text: str) -> str:
    """Without what is nobody else's business."""
    for key in sorted(_keys, key=len, reverse=True):
        text = text.replace(key, GONE)
    for pattern, to in SECRET:
        text = pattern.sub(to, text)
    return text


def hush(values: list[str]) -> None:
    """Whatever else must not turn up anywhere, such as the cookies of the viewer. Short ones say nothing, and are words of other things."""
    _keys.update(v for v in values if len(v) > 11)


def know(cfg: Config) -> None:
    """The keys in use, whatever they look like."""
    _keys.update(k for p in PROVIDERS if len(k := cfg.key(p)) > 5)


class Clean(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return clean(super().format(record))


def begin() -> None:
    """Everything that is logged goes to the output, which is the file of this start."""
    out = logging.StreamHandler(sys.stderr)
    out.setFormatter(Clean("%(asctime)s %(levelname).1s %(name)s: %(message)s", "%m-%d %H:%M:%S"))
    logging.basicConfig(level=logging.INFO, handlers=[out])
    for name in ("aiohttp.access", "faster_whisper", "httpx", "httpx2", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def fresh() -> Path:
    """The file for a new start. That of the last one is put aside, the oldest goes."""
    folder = LOG_FILE.parent
    folder.mkdir(parents=True, exist_ok=True)
    try:
        if LOG_FILE.stat().st_size:
            LOG_FILE.replace(folder / time.strftime("server-%Y%m%d-%H%M%S.log", time.localtime(LOG_FILE.stat().st_mtime)))
        for old in earlier()[STARTS - 1:]:
            old.unlink()
    except OSError:
        pass  # there is none, or a server that is about to end still has it
    return LOG_FILE


def earlier() -> list[Path]:
    """The files of the starts before this one, the latest first."""
    return sorted(LOG_FILE.parent.glob("server-*.log"), reverse=True)


def _read(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError as e:
        return f"（读不了：{type(e).__name__}）"
    if len(data) > MOST:
        data = data[:MOST // 4] + f"\n…（中间省略 {(len(data) - MOST) // 1000} KB）…\n".encode() + data[-MOST * 3 // 4:]
    return data.decode("utf-8", "replace").strip()


def _settings(cfg: Config) -> dict:
    """The settings without keys and without what the viewer wrote."""
    out = cfg.public()
    out["presets"] = len(out["presets"])
    providers = {k: v["key_source"] for k, v in out.pop("providers").items()}
    out["prompts"] = {k: f"{len(v)} 字" if isinstance(v, str) else v for k, v in out.pop("prompts").items()}
    return out | {"keys": providers}


def collect(cfg: Config, state: dict, page: list[str] = ()) -> str:
    """One text with all that helps to find a mistake. `state` is what the server knows, `page` what the player page noticed."""
    know(cfg)
    system = f"{platform.system()} {platform.release()}（{platform.version()}），{os.cpu_count()} 线程，Python {platform.python_version()}"
    parts = [("LiveSub 日志", f"版本：{__version__}\n导出时间：{time.strftime('%Y-%m-%d %H:%M:%S %z')}\n系统：{system}\n数据位置：{RUNTIME}"),
             ("现在的状态", "\n".join(f"{k}：{v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in state.items())),
             ("设置", json.dumps(_settings(cfg), ensure_ascii=False, indent=1)),
             ("播放器页面", "\n".join(str(x)[:2000] for x in page[-PAGE:]) or "没有记录"),
             ("后台，这一次", _read(LOG_FILE)), *((f"后台，{x.stem[7:]} 结束的一次", _read(x)) for x in earlier()[:STARTS - 1])]
    if (setup := RUNTIME / "install.log").is_file():
        parts.append(("安装", _read(setup)))
    return "\n\n".join(f"======== {title} ========\n{clean(text)}" for title, text in parts) + "\n"
