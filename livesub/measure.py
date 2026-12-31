"""How fast the engines will be on this computer and over this connection, found out before anything has been played.

An engine on this computer gets a fixed piece of work. For a service, it is timed how long the shortest question takes to get there and
back: how long its model thinks is the same for everybody. Neither needs a key or costs anything. What a stream really takes counts more
later on, see `pace.Memory`.
"""
from __future__ import annotations

import asyncio
import logging
import time

import aiohttp

from .api import EngineError
from .asr import LOCAL, LocalWhisper
from .config import DEFAULTS, Config
from .pace import NEAR, Memory
from .plamo import PLAMO

log = logging.getLogger("livesub.measure")
FRESH = 600.0  # seconds after which starting the player measures again


async def reach(http: aiohttp.ClientSession, url: str) -> float | None:
    """Seconds to the service and back, on a connection that is already open. Nothing if it fails twice."""
    took, failed = [], 0
    while len(took) < 5:
        t = time.perf_counter()
        try:
            async with http.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=5)) as r:  # any answer will do
                await r.read()
            took.append(time.perf_counter() - t)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
            failed += 1
            if failed == 2:
                log.info("%s cannot be reached: %s", url.split("/")[2] if "//" in url else url, type(e).__name__)
                return None
    return min(took[1:])  # the first one opens the connection


def services(cfg: Config) -> dict[str, str]:
    """Where the services are. All of them, also without a key: the lists compare them before one is chosen."""
    return {name: cfg["providers"][name]["base_url"] for name in ("openai", "elevenlabs", "deepseek", "gemini")}


async def network(http: aiohttp.ClientSession, cfg: Config, memory: Memory) -> None:
    where = services(cfg)
    found = dict(zip(where, await asyncio.gather(*(reach(http, url) for url in where.values()))))
    lost = {k for k, v in found.items() if not v}
    # The command lines talk to the same companies, but not by way of an address that somebody has entered.
    memory.lost = lost | {tool for tool, k in NEAR.items() if k in lost and where[k] == DEFAULTS["providers"][k]["base_url"]}
    memory.probe({k: v for k, v in found.items() if v})


async def engines(cfg: Config, memory: Memory, load: bool = False, again: bool = False) -> None:
    """Times the engines on this computer that are in use, once for each time that they are started."""
    asr, found = cfg["asr"], {}
    try:
        if asr["provider"] == "local" and LocalWhisper.installed(asr["local_model"]):
            if load:
                await LOCAL.ensure(asr["local_model"], asr["device"])
            if ratio := await LOCAL.effort(again):
                found["local"] = ratio
        if cfg.translate_provider() == "plamo" and PLAMO.installed():
            if load:
                await PLAMO.ensure()
            if ratio := await PLAMO.effort(again):
                found["plamo"] = ratio
    except EngineError:
        if load:
            raise
    except Exception:  # noqa: BLE001 - then there is only experience to go by
        log.warning("an engine cannot be timed", exc_info=True)
    memory.probe(found)
