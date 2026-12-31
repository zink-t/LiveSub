"""The button that renews the components which know web sites, and the start of the program with them."""
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import parsers, resolver, server, session
from livesub.api import EngineError
from livesub.config import Config
from livesub.parsers import Parsers
from livesub.server import EXTENSION_ORIGIN, App
from livesub.session import Session

ROOT = Path(__file__).parent.parent
OLD, NEW = {"yt-dlp": "2026.12.12", "streamlink": "8.6.3"}, {"yt-dlp": "2027.1.2", "streamlink": "8.6.3"}


@pytest.fixture
def python(monkeypatch):
    """Takes the place of pip and of the trial. `after` is what is there once pip was done."""
    said = SimpleNamespace(calls=[], pip=(0, ""), trial=(0, ""), now=dict(OLD), after=dict(NEW))

    async def run(*args):
        said.calls.append(" ".join(args[1:]))
        if args[0] == "-c":
            return said.trial
        if not said.pip[0]:
            said.now = dict(OLD) if "==" in args[-1] else said.after
        return said.pip

    monkeypatch.setattr(parsers, "_python", run)
    monkeypatch.setattr(parsers, "versions", lambda: dict(said.now))
    monkeypatch.setattr(parsers, "package_sites", lambda: [])
    return said


def test_newer_ones_are_fetched_and_tried(python):
    p = Parsers()
    assert asyncio.run(p.update()) == {"changed": True, "versions": NEW, "busy": False, "stale": True}
    assert len(python.calls) == 2 and python.calls[0].endswith("--upgrade yt-dlp streamlink") and "Streamlink()" in python.calls[1]


def test_another_site_is_asked_if_one_has_nothing(python, monkeypatch):
    monkeypatch.setattr(parsers, "package_sites", lambda: ["https://a/simple", "https://b/simple"])
    run = parsers._python

    async def first_fails(*args):
        if "https://a/simple" in args:
            python.calls.append("a")
            return 0, "Could not fetch URL https://a/simple/yt-dlp/: x"
        return await run(*args)
    monkeypatch.setattr(parsers, "_python", first_fails)
    assert asyncio.run(Parsers().update())["changed"]
    assert python.calls[0] == "a" and "-i https://b/simple --upgrade" in python.calls[1]


def test_without_newer_ones_nothing_has_to_start_anew(python):
    python.after = dict(OLD)
    assert asyncio.run(Parsers().update()) == {"changed": False, "versions": OLD, "busy": False, "stale": False}
    assert len(python.calls) == 1


def test_a_failure_is_explained_and_can_be_tried_again(python):
    p, python.pip = Parsers(), (1, "WARNING: Retrying\nERROR: No matching distribution found for yt-dlp\n[notice] something\n")
    with pytest.raises(EngineError, match="检查网络(.|\n)*No matching distribution"):
        asyncio.run(p.update())
    assert not p.busy and not p.stale
    python.pip = (0, "")
    assert asyncio.run(p.update())["changed"]


def test_being_offline_does_not_count_as_up_to_date(python):
    python.after, python.pip = dict(OLD), (0, "Could not fetch URL https://pypi.org/simple/yt-dlp/: connection error: x - skipping\nRequirement already satisfied: yt-dlp\n")
    with pytest.raises(EngineError, match="无法连接 pypi.org"):
        asyncio.run(Parsers().update())


def test_what_cannot_be_used_is_put_back(python):
    p, python.trial = Parsers(), (1, "ImportError: cannot import name 'HLSStreamWorker'")
    with pytest.raises(EngineError, match="已自动回滚至原版本"):
        asyncio.run(p.update())
    assert python.calls[-1].endswith("yt-dlp==2026.12.12 streamlink==8.6.3") and python.now == OLD and not p.stale


def test_the_trial_asks_for_what_the_resolver_uses():
    code, said = asyncio.run(parsers._python("-c", parsers.TRIAL))
    assert code == 0, said
    used = set(re.findall(r"^\s+from (streamlink[\w.]*) import", (ROOT / "livesub" / "resolver.py").read_text("utf-8"), re.M))
    assert used and used <= set(re.findall(r"from (streamlink[\w.]*) import", parsers.TRIAL))


def test_the_program_does_not_end_while_something_would_be_lost(monkeypatch, tmp_path):
    monkeypatch.setattr(Config.__init__, "__defaults__", (tmp_path / "c.json",))

    async def main():
        app = App()
        async with TestClient(TestServer(app.build()), headers={"Origin": EXTENSION_ORIGIN}) as http:
            async def ask():
                async with http.post("/api/restart", json={}) as r:
                    return (await r.json())["ok"]

            async with http.get("/api/parsers") as r:
                assert set((await r.json())["versions"]) == set(parsers.NAMES)
            app.parsers.busy = True
            assert not await ask()
            app.parsers.busy = False
            app.session = SimpleNamespace(export=True, finished=False, state="running")
            assert not await ask()
            app.session = None
            assert not app.leaving.is_set() and await ask()
            await asyncio.wait_for(app.leaving.wait(), 3)

    asyncio.run(main())


@pytest.mark.parametrize("why, offered", [("nothing can read it", True), ("offline", False), ("ffmpeg", True)])
def test_the_page_offers_it_where_it_may_help(why, offered, monkeypatch, tmp_path):
    monkeypatch.setattr(session, "CACHE_DIR", tmp_path / "cache")

    def resolve(url, *a, **k):
        if why == "ffmpeg":  # the address that was found does not work
            return resolver.Source(title="t", is_live=False, via="yt-dlp/Youtube", urls=[str(tmp_path / "missing.mp4")])
        if why == "offline":
            raise resolver.ResolveError("当前直播间未开播：t")
        monkeypatch.setattr(resolver, "_streamlink", lambda *a, **k: None)
        monkeypatch.setattr(resolver, "_ytdlp", lambda *a, **k: (_ for _ in ()).throw(resolver.ResolveError("yt-dlp: Unsupported URL")))
        return resolver.resolve("https://example.com/watch")

    monkeypatch.setattr(session, "resolve", resolve)
    monkeypatch.setattr(session, "RETRY_FOR", 1)

    async def main():
        s = Session(Config(tmp_path / "c.json"), None, lambda m: None, url="https://example.com/watch", caps={})
        s.recognizer.prepare = lambda: asyncio.sleep(0)
        s.start()
        try:
            for _ in range(400):
                if s.state == "error":
                    break
                await asyncio.sleep(0.05)
            assert s.state == "error" and s.status()["sites"] is offered, s.note
        finally:
            await s.close()

    asyncio.run(main())


def test_the_program_starts_anew_although_a_page_is_open(tmp_path):
    """The real one, in a folder of its own: the page is let go at once, and the next start gives another process."""
    script = """
import asyncio, json, time, aiohttp
from livesub import host
from livesub.config import STATE_FILE
from livesub.server import EXTENSION_ORIGIN
async def restart(port, listen):
    async with aiohttp.ClientSession(headers={"Origin": EXTENSION_ORIGIN}) as http:
        ws = await http.ws_connect(f"http://127.0.0.1:{port}/ws") if listen else None
        async with http.post(f"http://127.0.0.1:{port}/api/restart", json={}) as r:
            assert (await r.json())["ok"]
        if ws:
            async def drain():
                async for _ in ws: pass
            await asyncio.wait_for(drain(), 8)
pid = lambda: json.loads(STATE_FILE.read_text("utf-8"))["pid"]
port = host.ensure(); one = pid()
asyncio.run(restart(port, True))
port = host.ensure(); two = pid()
asyncio.run(restart(port, False))
for _ in range(100):
    if not STATE_FILE.exists(): break
    time.sleep(.1)
print("done", one != two, STATE_FILE.exists())
"""
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=os.environ | {"LIVESUB_HOME": str(tmp_path), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert r.stdout.strip() == "done True False", r.stdout + r.stderr


def test_the_buttons_are_where_somebody_looks_for_them():
    page, app, panel = ((ROOT / "extension" / n).read_text("utf-8") for n in ("player.html", "app.js", "panel.js"))
    assert re.search(r'<div id="wait".*id="waitUpdate"[^>]*>更新解析组件<', page) and "$('waitUpdate').hidden = !failed || !st?.sites;" in app
    assert panel.index("'故障排查'") < panel.index("app.updateParsers()") < panel.index("'导出日志'")
    assert json.loads(json.dumps(Parsers().view())).keys() == {"versions", "busy", "stale"} and hasattr(server.App, "restart")
