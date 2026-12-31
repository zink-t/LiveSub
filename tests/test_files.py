"""Videos on the viewer's computer: read through the page, played like others, or given all their subtitles at once."""
import asyncio
import json
import struct
import subprocess
import time
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from livesub import ffmpeg, files, knowledge, session
from livesub.api import EngineError
from livesub.asr import Line, Recognizer
from livesub.config import Config
from livesub.server import EXTENSION_ORIGIN, App
from livesub.translate import Translator


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """Two minutes, somebody "speaking" in every ten seconds for six."""
    path = tmp_path_factory.mktemp("video") / "幕后 花絮.mp4"
    subprocess.run([ffmpeg.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10", "-f", "lavfi", "-i", "anoisesrc=a=0.3:r=16000,volume='lt(mod(t,10),6)':eval=frame",
                    "-t", "120", "-c:v", "libx264", "-g", "20", "-c:a", "aac", str(path)], check=True)
    return path


class Page:
    """What the player page does for a file, and what it is told."""

    def __init__(self, http, ws, path):
        self.http, self.ws, self.path, self.data = http, ws, path, path.read_bytes()
        self.status, self.cues, self.reads, self.there, self.starts = {}, {}, 0, True, 0

    @property
    def file(self):
        return {"id": f"{self.path.name}|1", "name": self.path.name, "size": len(self.data)}

    async def listen(self):
        async for m in self.ws:
            if m.type != WSMsgType.TEXT:
                break
            d = m.json()
            if d["type"] == "read":
                self.reads += 1
                if self.there:
                    await self.ws.send_bytes(struct.pack(">II", d["reader"], d["piece"]) + self.data[d["from"]:d["to"]])
                else:
                    await self.ws.send_json({"type": "unread", "reader": d["reader"]})
            elif d["type"] == "session" and d["session"]:
                self.status, self.cues = d["session"], {c["id"]: c for c in d["cues"]}
                self.starts += 1
            elif d["type"] == "status":
                self.status = d
            elif d["type"] == "cues":
                self.cues = {i: c for i, c in self.cues.items() if i not in d["gone"]} | {c["id"]: c for c in d["cues"]}

    async def open(self, **more):
        n = self.starts
        async with self.http.post("/api/open", json={"file": self.file, "caps": {}, **more}) as r:
            assert r.status == 200, await r.text()
        await until(lambda: self.starts > n)

    @property
    def done(self):
        return bool((self.status.get("export") or {}).get("done"))


async def until(check, most=20.0):
    t0 = time.time()
    while not check():
        assert time.time() - t0 < most, "not in time"
        await asyncio.sleep(0.05)


@pytest.fixture
def play(tmp_path, monkeypatch, video):
    """Runs steps against the real server, with engines that hear and translate what they are told to."""
    monkeypatch.setattr(session, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(Config.__init__, "__defaults__", (tmp_path / "c.json",))
    engines = SimpleNamespace(heard=[], translated=[], broken=None)

    async def transcribe(self, seg, *a, **k):
        if engines.broken and len(engines.heard) >= engines.broken[0]:
            raise engines.broken[1]
        engines.heard.append((round(seg.start), round(seg.end)))
        return [Line(seg.start, seg.end, f"at {seg.start:.0f}", "en")]

    async def translate(self, texts, *a, **k):
        engines.translated += texts
        return ["在 " + t[3:] for t in texts], {}

    async def ready(self):
        pass

    monkeypatch.setattr(Recognizer, "transcribe", transcribe)
    monkeypatch.setattr(Recognizer, "prepare", ready)
    monkeypatch.setattr(Translator, "translate", translate)
    monkeypatch.setattr(Translator, "prepare", ready)

    def run(steps):
        async def main():
            app = App()
            app.cfg.data["asr"]["provider"] = app.cfg.data["translate"]["provider"] = "deepseek"
            app.cfg.data["songs"] = "heard"
            async with TestClient(TestServer(app.build()), headers={"Origin": EXTENSION_ORIGIN}) as http, http.ws_connect("/ws") as ws:
                page = Page(http, ws, video)
                task = asyncio.create_task(page.listen())
                try:
                    await steps(app, page, engines)
                finally:
                    task.cancel()

        asyncio.run(main())

    return run


def test_a_file_gets_all_its_subtitles_and_can_then_be_played(play):
    async def steps(app, page, engines):
        await page.open(export=True)
        assert page.status["title"] == "幕后 花絮" and page.status["file"] == page.file
        await until(lambda: page.done)
        assert page.status["complete"] and not page.status["problem"] and not page.status["playable"], "there is nothing to watch meanwhile"
        cues = sorted(page.cues.values(), key=lambda c: c["s"])
        assert cues[0]["s"] < 2 and cues[-1]["e"] > 112 and all(c["st"] == "done" and c["zh"] for c in cues)
        heard, n = list(engines.heard), len(page.cues)
        assert len(heard) == len(set(heard)), "nothing is paid for twice"

        await page.open(at=0)  # and now it is watched
        assert len(page.cues) == n and page.status["complete"]
        await until(lambda: page.status["playable"] > 20)
        await asyncio.sleep(0.6)
        assert engines.heard == heard and len(page.cues) == n
        async with page.http.get(f"/hls/{app.session.id}/index.m3u8") as r:
            assert r.status in (200, 404)  # the address is a matter of the player

    play(steps)


def test_an_export_goes_on_after_the_quota_was_used_up_even_with_another_engine(play):
    async def steps(app, page, engines):
        engines.broken = (3, EngineError("额度已耗尽", fatal=True))
        await page.open(export=True)
        await until(lambda: page.status["state"] == "error")
        assert page.status["note"] == "额度已耗尽" and not page.done
        await asyncio.sleep(1.2)
        assert len(engines.heard) == 3 and page.status["state"] == "error", "it does not go on by itself"
        first = {c["src"] for c in page.cues.values()}
        assert first

        engines.broken = None
        app.cfg.data["asr"]["provider"] = "openai"
        await page.open(export=True, keep=True)
        assert {c["src"] for c in page.cues.values()} >= first
        await until(lambda: page.done)
        assert page.status["complete"] and all(c["zh"] for c in page.cues.values())
        assert len(engines.heard) == len(set(engines.heard)), "what was heard is not heard again"

        n = len(engines.heard)
        app.cfg.data["asr"]["provider"] = "deepseek"
        await page.open(export=True)  # chosen anew, to be made by another engine
        await until(lambda: page.done and page.status["complete"])
        assert len(engines.heard) == 2 * n

    play(steps)


def test_an_export_uses_the_knowledge_file_that_was_chosen_for_it(play):
    knowledge.FOLDER.mkdir()
    (knowledge.FOLDER / "a.json").write_text(json.dumps({"name": "星组", "match": ["星組"], "entries": [{"kind": "用语", "ja": "星", "zh": "星"}]}, ensure_ascii=False), "utf-8")

    async def steps(app, page, engines):
        await page.open(export=True)
        await until(lambda: page.done)
        assert app.session.terms.topic is None, "the name says nothing about it"
        n = len(engines.heard)
        await page.open(export=True, knowledge="off")
        await until(lambda: page.done)
        assert len(engines.heard) == n, "it was made without one already"
        await page.open(export=True, knowledge="星组")
        await until(lambda: page.done)
        assert app.session.terms.topic.name == "星组" and len(engines.heard) == 2 * n, "all of it is made anew"
        await page.open(at=0)
        assert app.session.terms.choice()["name"] == "星组" and page.status["complete"], "it stays when the file is played"
        async with page.http.post("/api/open", json={"file": page.file, "caps": {}, "knowledge": "没有这份"}) as r:
            assert r.status == 400 and app.session, "what is open stays"

    play(steps)


def test_a_failure_now_and_then_does_not_end_an_export(play, monkeypatch):
    monkeypatch.setattr(session, "AGAIN", 0.05)

    async def steps(app, page, engines):
        engines.broken = (2, EngineError("网络连接失败"))
        await page.open(export=True)
        await until(lambda: page.status.get("problem") or page.status["state"] == "error")
        engines.broken = None
        await until(lambda: page.done or page.status["state"] == "error")
        if page.status["state"] == "error":  # four times in a row
            await page.open(export=True, keep=True)
            await until(lambda: page.done)
        assert page.status["complete"] and max(e for _, e in engines.heard) > 112

    play(steps)


def test_after_the_page_was_reloaded_the_file_is_dropped_again(play, monkeypatch):
    monkeypatch.setattr(files, "PIECE", 1 << 14)
    monkeypatch.setattr(files, "KEPT", 2)

    async def steps(app, page, engines):
        page.there = False
        await page.open(at=0)
        await until(lambda: page.status["state"] == "error" or page.status["problem"])
        assert files.LOST in (page.status["note"], page.status["problem"])
        page.there = True
        await page.open(at=30)
        await until(lambda: page.status["playable"] > 40)
        assert page.status["state"] in ("running", "ended") and files.LOST not in (page.status["note"], page.status["problem"])

    play(steps)


def test_any_part_of_a_file_can_be_asked_for(play, video):
    async def steps(app, page, engines):
        file = files.LocalFile(page.file, app.broadcast)
        app.session = SimpleNamespace(file=file, close=lambda: asyncio.sleep(0))
        size, whole = len(page.data), page.data
        for asked, code, part in [({}, 200, whole), ({"Range": "bytes=0-"}, 206, whole), ({"Range": "bytes=5-9"}, 206, whole[5:10]),
                                  ({"Range": f"bytes={size - 4}-"}, 206, whole[-4:]), ({"Range": f"bytes=7-{size + 50}"}, 206, whole[7:])]:
            async with page.http.get(file.url, headers=asked) as r:
                assert r.status == code and await r.read() == part, asked
        async with page.http.get(file.url, headers={"Range": f"bytes={size}-"}) as r:
            assert r.status == 416
        async with page.http.get(file.url.replace(file.token, "0" * 32)) as r:
            assert r.status == 404, "nobody else finds it"
        app.session = None

    play(steps)


def test_a_file_that_is_too_short_or_empty_is_refused():
    for size in (0, -1, None, "9"):
        with pytest.raises(EngineError):
            files.LocalFile({"id": "a", "name": "a.mp4", "size": size}, print)


def test_only_the_last_pieces_stay_in_memory(monkeypatch):
    monkeypatch.setattr(files, "PIECE", 10)
    monkeypatch.setattr(files, "KEPT", 3)

    async def main():
        asked = []
        f = files.LocalFile({"id": "a", "name": "a.mp4", "size": 95}, asked.append)
        for n in range(9):
            f._want(n)
            f.take(files.HEAD.pack(f.number, n) + bytes(10))
        assert len(f.pieces) == 3 and [a["piece"] for a in asked] == list(range(9))
        f.take(files.HEAD.pack(f.number + 1, 9) + bytes(5))  # meant for another reader
        last = f._want(9)
        assert asked[-1]["from"] == 90 and asked[-1]["to"] == 95 and f._want(10) is None
        f.again()
        assert [a["piece"] for a in asked[-2:]] == [9, 9]
        f.take(files.HEAD.pack(f.number, 9) + bytes(3))  # the file has changed meanwhile
        assert last.cancelled() and f.problem == files.LOST

    asyncio.run(main())


def test_the_name_tells_something_only_if_somebody_chose_it():
    def name(x):
        s = SimpleNamespace(file=files.LocalFile({"id": "a", "name": x, "size": 1}, print))
        return session.Session._own(s).name

    assert name("虹咲 6th Live Day1.mkv") == "虹咲 6th Live Day1"
    assert not any(map(name, ("20261230_120533.mp4", "VID_20261230.mp4", "IMG-0012.MOV", "录屏 2026-12-30.mp4")))


def test_reading_a_file_with_ffmpeg():
    def options(**more):
        return " ".join(ffmpeg.build(urls=["http://127.0.0.1:1/file/x/video.mkv"], headers={}, piped=False, live=False, own=True, **more))

    seen, unseen = options(), options(silent=True, start=30.0)
    assert "-http_proxy none" in seen and "-request_size" not in seen and "-f hls" in seen
    assert "-f hls" not in unseen and "0:V" not in unseen and unseen.endswith("pipe:1") and "-ss 30.000" in unseen


@pytest.mark.parametrize("line, deep", [
    ("Stream #0:0: Video: h264 (High), yuv420p(tv, bt709, progressive), 1920x1080", False),
    ("Stream #0:0: Video: h264 (High 10), yuv420p10le(progressive), 1920x1080", True),
    ("Stream #0:0: Video: h264 (High 4:4:4 Predictive), yuv444p, 1280x720", True),
])
def test_pictures_that_chrome_cannot_show(line, deep):
    assert bool(ffmpeg.DEEP.search(line)) == deep
