"""The two components that know web sites, yt-dlp and streamlink: which versions are here, and getting newer ones.

Sites change all the time, and then nothing can be read from them until these two have been adapted. So the viewer can have them renewed
with a button. What is loaded already stays as it was, so the program has to be started anew afterwards, see server.py.
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from .api import EngineError
from .mirrors import package_sites

log = logging.getLogger("livesub.parsers")
NAMES = ("yt-dlp", "streamlink")
PATIENCE = 300  # seconds
UNREACHED = "Could not fetch URL"
# What resolver.py needs of them, tried in a process of its own.
TRIAL = """import yt_dlp
from streamlink import NoPluginError, PluginError, Streamlink, StreamlinkError
from streamlink.stream.hls import HLSStream
from streamlink.stream.hls.hls import HLSStreamWorker
from streamlink.stream.http import HTTPStream
Streamlink()
yt_dlp.YoutubeDL({"quiet": True})
"""


def versions() -> dict[str, str]:
    out = {}
    for name in NAMES:
        try:
            out[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            out[name] = ""
    return out


async def _python(*args: str) -> tuple[int, str]:
    """Runs this program's own Python and returns how it ended and what it said."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, *args, cwd=Path(__file__).parent.parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=os.environ | {"PYTHONUTF8": "1"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        said, _ = await asyncio.wait_for(proc.communicate(), PATIENCE)
    except asyncio.TimeoutError:
        raise EngineError("更新超时已中止，请检查网络后重试") from None
    finally:
        if proc.returncode is None:
            proc.kill()
    return proc.returncode, said.decode("utf-8", "replace")


async def _pip(sites: list[str], *what: str) -> tuple[int, str]:
    """Looks at one site after the other until one of them has it."""
    code, said = 1, ""
    for site in sites or [""]:
        code, said = await _python("-m", "pip", "--disable-pip-version-check", "--no-input", "-vv", "install", "--retries", "2", "--timeout", "15",
                                   *(("-i", site) if site else ()), *what)
        if not code and UNREACHED not in said:
            break
        log.info("nothing from %s", site or "the usual site")
    return code, said


def _why(said: str) -> str:
    lines = [x.strip() for x in said.splitlines() if x.strip()]
    return next((x[6:].strip() for x in reversed(lines) if x.startswith("ERROR:")), lines[-1] if lines else "")[:300]


class Parsers:
    def __init__(self):
        self.busy = False
        self.stale = False  # newer ones are there than those that are loaded

    def view(self) -> dict:
        return {"versions": versions(), "busy": self.busy, "stale": self.stale}

    async def update(self) -> dict:
        """Gets the newest ones. If those cannot be used, the ones from before come back."""
        if self.busy:
            raise EngineError("正在更新中，请稍候")
        self.busy = True
        try:
            before = await asyncio.to_thread(versions)
            sites = await asyncio.to_thread(package_sites)
            code, said = await _pip(sites, "--upgrade", *NAMES)
            # Where nothing can be reached, pip is content with what is installed, and only mentions it among the details.
            if code or UNREACHED in said and await asyncio.to_thread(versions) == before:
                log.warning("the parsers cannot be updated: %s", said[-2000:])
                if site := re.search(UNREACHED + r" https?://([^/\s:]+)", said):
                    raise EngineError(f"更新失败：无法连接 {site[1]}，请检查网络后重试")
                raise EngineError(f"更新失败，请检查网络后重试。\n{_why(said)}")
            after = await asyncio.to_thread(versions)
            changed = after != before
            if changed:
                code, said = await _python("-c", TRIAL)
                if code:
                    log.warning("%s cannot be used, back to %s: %s", after, before, said[-2000:])
                    code, _ = await _pip(sites, *(f"{k}=={v}" if v else k for k, v in before.items()))
                    raise EngineError("新版解析组件与当前 LiveSub 不兼容，" + ("回滚失败，请重新运行 install.bat" if code else "已自动回滚至原版本"))
                self.stale = True
            log.info("parsers: %s, before %s", after, before)
            return {**self.view(), "changed": changed, "busy": False}
        finally:
            self.busy = False
