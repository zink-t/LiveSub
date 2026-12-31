"""Local server behind the extension's player page: the delayed HLS stream and the control API."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import numpy as np
from aiohttp import WSMsgType, web

from . import __version__, about, align, cli, knowledge, logs, measure, parsers
from .api import EngineError, Usage, extract_json
from .asr import LOCAL, LOCAL_MODELS, SPARE, Recognizer, add_msvc_dlls
from .lyrics import Lyrics
from .making import Maker
from .choice import NONE, Choices
from .config import LOCK_FILE, PROVIDERS, RUNTIME, STATE_FILE, Config, move_old
from .files import LocalFile
from .finding import Finder
from .pace import Memory
from .plamo import PLAMO
from .switching import GB, Switching, installed, missing, models, title
from .segmenter import Segment
from .session import Session, clean_cache
from .terms import Terms
from .translate import Translator, list_models
from .updates import Updates

log = logging.getLogger("livesub.server")
EXTENSION_ORIGIN = "chrome-extension://" + Path(__file__).with_name("extension_id.txt").read_text("utf-8").strip()
WATCH = 1.5  # seconds between looks at the folder with the files about topics
SOUND = "360p"  # the picture that comes with the sound, when only that is needed
IDLE_EXIT = 60  # seconds without a player page before the server ends
LARGE = 10  # GB of graphics memory above which large-v3 is the first choice, as in picks.js. The user wants turbo otherwise: hardly worse, and three times as fast


class App:
    def __init__(self):
        self.cfg = Config()
        self.cfg.one_step()
        logs.know(self.cfg)
        self.memory = Memory()  # of how fast everything is here
        self.clients: set[web.WebSocketResponse] = set()
        self.session: Session | None = None
        self.open_lock = asyncio.Lock()
        self.switching = Switching(self.cfg, self.switched, lambda: self.broadcast({"type": "switching", "switching": self.switching.view()}))
        self.lyrics = Lyrics(lambda: self.broadcast({"type": "lyrics", "lyrics": self.lyrics.view()}))
        self.choices = Choices(self.cfg)
        self.maker = Maker(self.cfg, lambda: self.broadcast({"type": "making", "making": self.maker.view()}))
        self.finder = Finder(self.cfg, lambda: self.broadcast({"type": "finding", "finding": self.finder.view()}))
        self.parsers = parsers.Parsers()
        self.updates = Updates(self.broadcast)
        self.leaving = asyncio.Event()  # this program is to be started anew
        self.http: aiohttp.ClientSession = None  # type: ignore[assignment]  # set on startup

    # -------------------------------------------------------------- plumbing

    def broadcast(self, msg: dict) -> None:
        data = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients):
            if not ws.closed:
                asyncio.ensure_future(self._send(ws, data))

    @staticmethod
    async def _send(ws, data: str) -> None:
        try:
            await ws.send_str(data)
        except (ConnectionError, RuntimeError):
            pass

    @web.middleware
    async def guard(self, request: web.Request, handler):
        """Only our extension may talk to the server.

        Checking Host defeats DNS rebinding, checking Origin defeats requests from web sites.
        """
        if request.host.rpartition(":")[0] not in ("127.0.0.1", "localhost"):
            raise web.HTTPForbidden(text="forbidden host")
        if request.headers.get("Origin", EXTENSION_ORIGIN) != EXTENSION_ORIGIN:
            raise web.HTTPForbidden(text="forbidden origin")
        if request.method == "POST" and request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        if request.method == "POST" and self.updates.installing:
            return web.json_response({"error": "LiveSub 正在更新，请稍候。"}, status=409)
        try:
            return await handler(request)
        except ValueError as e:  # a body that is not JSON, or a setting of the wrong kind
            return web.json_response({"error": f"请求格式无效：{e}"}, status=400)
        except EngineError as e:
            log.info("%s was answered with: %s", request.path, e)
            return web.json_response({"error": str(e)}, status=400)

    async def startup(self, app: web.Application) -> None:
        self.http = aiohttp.ClientSession(trust_env=True)
        await asyncio.to_thread(clean_cache)
        if self.cfg.fresh and ((await asyncio.to_thread(graphics_card, 4)) or {"gb": 0})["gb"] > LARGE:
            self.cfg.data["asr"]["local_model"] = "large-v3"
        await asyncio.to_thread(self.config_view)  # pays for the one-time imports before the window opens
        loop = asyncio.get_running_loop()

        def quiet(loop, ctx):
            # Windows reports every browser connection that is dropped mid-transfer.
            if not isinstance(ctx.get("exception"), ConnectionResetError):
                loop.default_exception_handler(ctx)

        loop.set_exception_handler(quiet)
        self.checking = asyncio.create_task(self.updates.check())
        self.watching = asyncio.create_task(self.watch())
        self.tidying = asyncio.create_task(cli.tidy())  # what was left when this program was cut short
        for model in (LOCAL, SPARE, PLAMO):
            model.listeners.append(lambda: loop.is_closed() or loop.call_soon_threadsafe(self.broadcast, {"type": "model", "model": self.model_status()}))

    async def watch(self) -> None:
        """Tells the page when a file about a topic was added or changed, by the viewer or by an agent of theirs."""
        told = before = await asyncio.to_thread(knowledge.view)
        while True:
            await asyncio.sleep(WATCH)
            now = await asyncio.to_thread(knowledge.view)
            if now != told and now == before:  # not while it is still being written
                old = {t["name"]: t for t in told["topics"]}
                told, fresh = now, [t | {"new": t["name"] not in old} for t in now["topics"] if old.get(t["name"]) != t]
                self.broadcast({"type": "topics", "fresh": fresh, **now})
            before = now

    async def shutdown(self, app: web.Application) -> None:
        """Comes before the server waits for its connections to end, and ffmpeg would hold on to one for as long as it lives."""
        if self.session:
            await self.session.close()
        for ws in list(self.clients):
            await ws.close()

    async def cleanup(self, app: web.Application) -> None:
        self.checking.cancel()
        await asyncio.gather(self.checking, return_exceptions=True)
        self.watching.cancel()
        await asyncio.to_thread(PLAMO.stop)
        await cli.POOL.close()
        await self.maker.close()
        await self.finder.close()
        await self.lyrics.close()
        await self.http.close()

    def model_status(self) -> dict:
        return LOCAL.status() | {"installed": [m for m in LOCAL_MODELS if LOCAL.installed(m)], "spare": SPARE.status(), "plamo": PLAMO.status()}

    # -------------------------------------------------------------- video

    async def measure(self) -> None:
        try:
            await measure.network(self.http, self.cfg, self.memory)
        except Exception:  # noqa: BLE001 - it goes by experience then
            log.warning("the connection cannot be measured", exc_info=True)
        self.broadcast({"type": "speeds", "speeds": self.memory.view()})

    async def speed(self, request):
        """Measures everything anew, because the viewer asked for it. What was learnt from streams is forgotten."""
        await asyncio.gather(measure.network(self.http, self.cfg, self.memory), measure.engines(self.cfg, self.memory, load=True, again=True))
        self.memory.forget()
        if self.session:
            self.session.relearn()
        self.broadcast({"type": "speeds", "speeds": self.memory.view()})
        return web.json_response(self.memory.view())

    async def ping(self, request):
        return web.json_response({"app": "livesub", "version": __version__})

    async def hls(self, request):
        s = self.session
        if not s or s.id != request.match_info["sid"]:
            raise web.HTTPNotFound()
        name = request.match_info["name"]
        if name == "index.m3u8":
            if (wanted := request.query.get("_HLS_msn", "")).isdigit():  # the player asks for the next piece before there is one
                await s.grown(int(wanted))
            return web.Response(text=s.playlist(), content_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
        if not re.fullmatch(r"\d+/(\d+\.(ts|m4s)|init\.mp4)", name):
            raise web.HTTPNotFound()
        path = s.dir / name
        if not path.is_file():
            raise web.HTTPNotFound()
        kind = "video/mp2t" if name.endswith(".ts") else "video/mp4"
        return web.FileResponse(path, headers={"Content-Type": kind, "Cache-Control": "no-store"})

    # -------------------------------------------------------------- API

    async def get_config(self, request):
        return web.json_response(self.config_view())

    def config_view(self) -> dict:
        return {"config": self.cfg.public(), "local_models": LOCAL_MODELS, "model": self.model_status(), "speeds": self.memory.view(),
                "switching": self.switching.view(), "lyrics": self.lyrics.view(), "making": self.maker.view(), "finding": self.finder.view(), "parsers": self.parsers.view(), **knowledge.view()}

    async def set_config(self, request):
        patch = await request.json()
        if not isinstance(patch, dict):
            raise web.HTTPBadRequest()
        return web.json_response(await self.change(patch))

    async def switch(self, request):
        """Changes the engines. If that takes a model that is not here, the page is told so, and with `download` the change waits for it."""
        b = await request.json()
        if "cancel" in b:
            self.switching.cancel(b["cancel"])
        elif "retry" in b:
            self.switching.retry(b["retry"])
        elif "adopt" in b:
            if todo := self.switching.adopt(b["adopt"] if isinstance(b["adopt"], dict) else None):
                await self.change(todo["back"])
                self.switching.start(todo["chosen"], todo["needs"])
        elif not isinstance(patch := b.get("patch"), dict):
            raise web.HTTPBadRequest()
        elif not (needs := await asyncio.to_thread(missing, self.cfg, patch)):
            return web.json_response(await self.change(patch))
        elif not b.get("download"):
            return web.json_response({"missing": [{"name": title(m), "gb": GB.get(m, 3)} for m in needs]})
        else:
            self.switching.start(patch, needs)
        return web.json_response(self.config_view())

    async def switched(self, patch: dict, name: str, lacked: str) -> None:
        view = await self.change(patch)
        self.broadcast({"type": "switched", "name": name, "lacked": lacked, **view})

    async def change(self, patch: dict) -> dict:
        for name, p in (patch.get("providers") or {}).items():
            if isinstance(p, dict) and "base_url" in p:
                p["base_url"] = str(p["base_url"]).strip().rstrip("/")
                if not re.match(r"https?://[^/]+", p["base_url"]):
                    raise EngineError("接口地址必须以 http:// 或 https:// 开头")
            if isinstance(p, dict) and "key" in p:
                p["key"] = str(p["key"]).strip()
                if p["key"] and not p["key"].isascii():
                    raise EngineError("API Key 含有非法字符，请重新复制")
        if patch.get("knowledge", self.cfg["knowledge"]) != self.cfg["knowledge"]:
            patch["knowledge_since"] = time.time()
            self.choices.pages.clear()  # this is the latest word
        self.switching.forget(patch)
        before = measure.services(self.cfg)
        self.cfg.update(patch)
        self.cfg.one_step()
        self.switching.settle()
        if measure.services(self.cfg) != before:
            self.measuring = asyncio.create_task(self.measure())
        if self.cfg.translate_provider() != "plamo":
            await asyncio.to_thread(PLAMO.stop)
        if self.session and set(patch) - {"ui"}:
            self.session.apply_settings()
        if self.session and "ui" in patch:
            self.session.want_danmaku()
        logs.know(self.cfg)
        if patch.get("make_knowledge") and self.session:
            self.maker.by_itself(self.session.terms)
        if self.cfg["songs"] == "lyrics" and set(patch) & {"songs", "knowledge"}:
            if topic := self.session.terms.topic if self.session else knowledge.choose(self.cfg["knowledge"], ""):
                self.lyrics.want(topic)
        view = self.config_view()
        self.broadcast({"type": "config", **view})
        return view

    async def file(self, request):
        """A file of the viewer, for ffmpeg."""
        s = self.session
        if not s or not s.file or s.file.token != request.match_info["token"]:
            raise web.HTTPNotFound()
        return await s.file.serve(request)

    async def open(self, request):
        b = await request.json()
        file = LocalFile(b["file"], self.broadcast, str(request.url.origin())) if isinstance(b.get("file"), dict) else None
        pick = b.get("knowledge") if file else None  # which file about a topic it is to be, as chosen before an export
        if pick and pick != NONE and not knowledge.named(pick):
            raise EngineError("这份知识库已经不在了")
        async with self.open_lock:
            old, self.session = self.session, None
            if old:
                await old.close()
            page = b.get("page") if isinstance(b.get("page"), dict) else {}
            aside = bool(b.get("aside")) and not file
            before = old if old and (file or old.export or b.get("export") or old.aside or aside) and old.serves(str(b.get("url") or ""), file, bool(b.get("keep"))) else None
            if pick:
                if before and (before.terms.topic.name if before.terms.topic else NONE) != pick:
                    before = None  # what is there was made with another one
                self.choices.pages[file.id] = pick
            s = self.session = Session(
                self.cfg, self.http, self.broadcast, url=str(b.get("url") or ""), title=str(b.get("title") or "")[:300],
                quality=str(b.get("quality") or (SOUND if aside else self.cfg["stream"]["quality"])),
                media=b.get("media") if isinstance(b.get("media"), list) else None,
                caps=b.get("caps") if isinstance(b.get("caps"), dict) else None, begin=float(b.get("at") or 0),
                page=about.from_page(page.get("meta") or {}, page.get("data") or []), memory=self.memory, lyrics=self.lyrics, maker=self.maker, choices=self.choices,
                file=file, export=bool(b.get("export")), before=before, aside=aside,
                cookies=b.get("cookies") if isinstance(b.get("cookies"), list) else None,
            )
            log.info("opening %s, %s", s.url or "a file", s.title)
            s.start()
            self.switching.complete()
        self.broadcast({"type": "session", "session": s.status(), "terms": s.terms.public(), "cues": [c.public() for c in s.cues.values()]})
        return web.json_response({"sid": s.id})

    async def align(self, request):
        """Where the web page is that plays the programme itself, by a piece of its sound."""
        b, s = await request.json(), self.session
        if not s or b.get("sid") != s.id:
            raise EngineError("视频已关闭")
        piece = np.frombuffer(base64.b64decode(str(b.get("sound") or "")), "<i2").astype(np.float32) / 32768
        return web.json_response({"t": await s.align(piece[-10 * align.RATE :], min(20.0, float(b.get("patience") or 0)))})

    async def stop(self, request):
        async with self.open_lock:
            if self.session:
                await self.session.close()
                self.session = None
        self.broadcast({"type": "session", "session": None, "terms": None, "cues": []})
        return web.json_response({"ok": True})

    async def seek(self, request):
        b = await request.json()
        if not self.session or b.get("sid") != self.session.id:
            raise EngineError("视频已关闭")
        self.session.seek(float(b.get("t") or 0))
        self.broadcast(self.session.status())
        return web.json_response({"epoch": self.session.epoch})

    async def retranslate(self, request):
        if not self.session:
            raise EngineError("当前无活跃直播")
        b = await request.json()
        return web.json_response({"count": self.session.retranslate(float(b.get("from") or 0))})

    async def models(self, request):
        provider = request.query.get("provider", "")
        if provider not in (*PROVIDERS, *cli.TOOLS):
            raise web.HTTPBadRequest()
        if provider in cli.TOOLS:
            return web.json_response({"models": [{"name": m.name, "hears": m.hears} for m in await cli.models(provider)]})
        return web.json_response({"models": [{"name": m} for m in await list_models(self.cfg, self.http, provider)]})

    async def test(self, request):
        kind = (await request.json()).get("kind")
        t0 = time.time()
        if kind == "translate":
            out, _ = await Translator(self.cfg, self.http, Usage()).translate(["Hello everyone, welcome to the stream!"], [], "en")
            return web.json_response({"ok": True, "ms": round((time.time() - t0) * 1000), "text": out[0]})
        rec = Recognizer(self.cfg, self.http, Usage())
        if rec.absent:
            raise EngineError("所选模型尚未下载")
        await rec.prepare()
        noise = np.random.default_rng(0).normal(0, 0.002, 16000 * 2).astype(np.float32)
        await rec.transcribe(Segment(0, 2, noise, 0))
        return web.json_response({"ok": True, "ms": round((time.time() - t0) * 1000), "text": ""})

    async def show_knowledge(self, request):
        """Opens the folder with the files about topics, for the viewer to look into, change or add to. With `make`, a subscription is
        to write one about that topic, or about the page that is open; with `text`, it is what some other AI has answered.
        `pick` is the file for what is playing, and with `keep` for all of its channel; `later` puts the question away. With `here`, the
        file that is written is for what is playing, where none of the others was right."""
        b, s = await request.json(), self.session
        if {"pick", "later", "here"} & set(b) and (not s or b.get("sid") != s.id):
            raise EngineError("视频已关闭")
        if "pick" in b:
            s.pick(str(b["pick"]), bool(b.get("keep", True)))
            if self.cfg["songs"] == "lyrics" and (topic := knowledge.named(str(b["pick"]))):
                self.lyrics.want(topic)
            return web.json_response({"ok": True})
        if b.get("later"):
            s.terms.put_away()
            self.maker.by_itself(s.terms)
            self.broadcast({"type": "terms", "sid": s.id, "terms": s.terms.public()})
            return web.json_response({"ok": True})
        if "make" in b:
            keep = bool(b.get("keep", True))
            self.maker.start(str(b["make"] or "")[:200], s.terms.page if s and not b.get("here") else "", (lambda name: self.made(s, name, keep)) if b.get("here") else None, s.id if b.get("here") else "")
            if b.get("here"):
                s.terms.put_away()
                self.broadcast({"type": "terms", "sid": s.id, "terms": s.terms.public()})
            return web.json_response(self.maker.view())
        if b.get("stop"):
            self.maker.stop()
            return web.json_response({"ok": True})
        if "text" in b:
            try:
                name, count = await asyncio.to_thread(lambda: knowledge.put(extract_json(str(b["text"]))))
            except EngineError as e:
                raise EngineError("未检测到完整知识库，请粘贴 AI 回复中的完整 JSON 代码块" if "JSON" in str(e) else str(e)) from None
            return web.json_response({"name": name, "count": count})
        if sys.platform != "win32":
            raise EngineError(f"知识库目录：{knowledge.FOLDER}")
        knowledge.FOLDER.mkdir(exist_ok=True)
        os.startfile(knowledge.FOLDER)
        return web.json_response({"ok": True})

    def made(self, s: Session, name: str, keep: bool) -> None:
        """A file was written for a programme. The next one may be on by now, but the channel is known all the same."""
        if s is not self.session:
            s.terms.pick(name, keep)
            return
        s.pick(name, keep)
        if self.cfg["songs"] == "lyrics" and (topic := knowledge.named(name)):
            self.lyrics.want(topic)

    async def export_log(self, request):
        """One text for whoever is to find out what went wrong."""
        b = await request.json()
        state, tools = {}, await asyncio.gather(*map(cli.look, cli.TOOLS), return_exceptions=True)
        if s := self.session:
            said = s.status()
            state["正在播放"] = {k: said[k] for k in ("title", "url", "state", "note", "problem", "via", "live", "codec", "quality", "duration", "lag", "suggested", "pace", "backlog", "translating", "usage")}
            state["背景"] = {k: v for k, v in s.terms.public().items() if k not in ("list", "about")} | {"names": len(s.terms.list)}
        card, topics = await asyncio.gather(asyncio.to_thread(graphics_card), asyncio.to_thread(knowledge.view))
        state |= {"GPU": card or "没有 NVIDIA 显卡", "模型": self.model_status(), "命令行": {k: v if isinstance(v, dict) else repr(v) for k, v in zip(cli.TOOLS, tools)},
                  "速度": self.memory.view(), "下载": self.switching.view(), "解析组件": self.parsers.view(), "知识库": {**topics, "生成": self.maker.view()}, "播放器": b.get("page") if isinstance(b.get("page"), dict) else {}}
        lines = [str(x) for x in b["lines"]] if isinstance(b.get("lines"), list) else []
        return web.json_response({"text": await asyncio.to_thread(logs.collect, self.cfg, state, lines)})

    async def show_parsers(self, request):
        return web.json_response(await asyncio.to_thread(self.parsers.view))

    async def update_parsers(self, request):
        """Newer yt-dlp and streamlink, because a site cannot be read any more."""
        return web.json_response(await self.parsers.update())

    async def software_update(self, request):
        if request.headers.get("Origin") != EXTENSION_ORIGIN:
            raise web.HTTPForbidden()
        body = await request.json()
        if body == {"action": "check"}:
            await self.updates.check()
        elif (self.updates.asset and body == {"action": "install", "version": self.updates.asset.version}
              and not self.updates.installing):
            if self.at_work() or self.open_lock.locked() or self.session and self.session.state in ("starting", "running"):
                return web.json_response({"error": "请先停止播放，等待导出、下载或其他任务完成后再更新。"}, status=409)
            await self.updates.apply()
            if self.updates.state == "ready":
                asyncio.get_running_loop().call_later(0.5, self.leaving.set)
        else:
            return web.json_response({"error": "请重新检查版本。"}, status=409)
        return web.json_response(self.updates.view())

    async def restart(self, request):
        """Ends this program, unless something would be lost. The page starts it anew."""
        if ok := not self.at_work():
            asyncio.get_running_loop().call_later(0.3, self.leaving.set)
        return web.json_response({"ok": ok})

    def at_work(self) -> bool:
        """Whether something goes on that must not be cut short: a download, a file about a topic, or the subtitles of a whole video."""
        s = self.session
        return bool(self.updates.installing or self.switching.busy or self.maker.busy or self.finder.busy or self.parsers.busy or "downloading" in (LOCAL.state, SPARE.state, PLAMO.state)
                    or s and s.export and not s.finished and s.state in ("starting", "running"))

    async def study(self, request):
        """Has the background of the page that is open worked out anew."""
        if not self.session:
            raise EngineError("当前无活跃直播")
        self.session.restudy()
        return web.json_response({"ok": True})

    async def making(self, request):
        return web.json_response(await self.maker.thinker.offers())

    async def finding(self, request):
        return web.json_response(await self.finder.thinker.offers())

    async def find(self, request):
        """Has a subscription look for the video of a page that no parser can read. The answer goes back to /api/open."""
        b = await request.json()
        if b.get("stop"):
            self.finder.stop()
            return web.json_response({"ok": True})
        return web.json_response(await self.finder.find(b))

    async def choice(self, request):
        """Which file about a topic would be used for a video file that is not open yet."""
        b = await request.json()
        terms = Terms(self.cfg, self.http, Usage())
        terms.choices, file = self.choices, LocalFile(b, self.broadcast)
        return web.json_response(terms.ahead(file.id, file.title))

    async def ask_for_knowledge(self, request):
        return web.json_response({"prompt": knowledge.request()})

    async def prepare_model(self, request):
        which = (await request.json()).get("which")
        if not all(map(installed, models(self.cfg))):
            self.switching.complete()
        elif which == "plamo":
            await PLAMO.ensure(again=True)
        elif which == "second":  # the one that hears recordings as well
            other = Recognizer(self.cfg, self.http, Usage()).other
            if other and other.provider == "local":
                await other.prepare()
        else:
            asr = self.cfg["asr"]
            await LOCAL.ensure(asr["local_model"], asr["device"])
        return web.json_response(self.model_status())

    async def gpu(self, request):
        return web.json_response({"gpu": await asyncio.to_thread(graphics_card)})

    async def command_lines(self, request):
        """Whether the command lines that can stand in for an API are there, and signed in."""
        return web.json_response(dict(zip(cli.TOOLS, await asyncio.gather(*map(cli.look, cli.TOOLS)))))

    async def set_up_command_line(self, request):
        """Opens a window for installing one or signing in. Only the viewer's click on the button leads here."""
        b = await request.json()
        if b.get("name") not in cli.TOOLS:
            raise web.HTTPBadRequest()
        await asyncio.to_thread(cli.set_up, b["name"], bool(b.get("install")))
        return web.json_response({"ok": True})

    async def ws(self, request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=4 << 20, compress=False)  # pieces of a video do not get smaller
        await ws.prepare(request)
        self.clients.add(ws)
        s = self.session
        if time.time() - self.memory.probed > measure.FRESH:  # the player was started, and the connection may be another one today
            self.memory.probed = time.time()
            self.measuring = asyncio.create_task(self.measure())
        try:
            await ws.send_json({"type": "hello", "update": self.updates.view(), **self.config_view(), "session": s.status() if s else None, "terms": s.terms.public() if s else None,
                                "cues": [c.public() for c in s.cues.values()] if s else []})
            if s:
                await ws.send_json(s.remarks())
            if s and s.file:
                s.file.again()
            async for msg in ws:
                if msg.type == WSMsgType.BINARY and self.session and self.session.file and len(msg.data) > 8:
                    self.session.file.take(msg.data)
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if data.get("type") == "note":
                    log.info("page: %s", str(data.get("text"))[:2000])
                if data.get("type") == "unread" and self.session and self.session.file and data.get("reader") == self.session.file.number:
                    self.session.file.lose()
                if data.get("type") == "playhead" and self.session and data.get("sid") == self.session.id:
                    self.session.page_seen = time.time()
                    if data.get("t") is not None:  # not known yet where the web page is
                        self.session.on_playhead(float(data["t"]), int(data.get("epoch") or 0))
                    self.session.on_stops(int(data.get("stops") or 0))
        finally:
            self.clients.discard(ws)
        return ws

    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=16 << 20)
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)
        app.on_cleanup.append(self.cleanup)
        app.add_routes([
            web.get("/ws", self.ws), web.get("/api/ping", self.ping),
            web.get("/api/gpu", self.gpu), web.get("/api/config", self.get_config), web.post("/api/config", self.set_config), web.post("/api/switch", self.switch),
            web.post("/api/open", self.open), web.post("/api/stop", self.stop),
            web.post("/api/seek", self.seek), web.post("/api/align", self.align), web.post("/api/retranslate", self.retranslate), web.get("/api/models", self.models),
            web.post("/api/test", self.test), web.post("/api/speed", self.speed), web.post("/api/prepare-model", self.prepare_model),
            web.post("/api/knowledge", self.show_knowledge), web.get("/api/knowledge", self.ask_for_knowledge), web.post("/api/choice", self.choice), web.get("/api/making", self.making), web.get("/api/find", self.finding), web.post("/api/find", self.find), web.post("/api/terms", self.study), web.post("/api/log", self.export_log),
            web.post("/api/update", self.software_update),
            web.get("/api/parsers", self.show_parsers), web.post("/api/parsers", self.update_parsers), web.post("/api/restart", self.restart),
            web.get("/api/cli", self.command_lines), web.post("/api/cli", self.set_up_command_line),
            web.get(r"/hls/{sid}/{name:.+}", self.hls), web.get("/file/{token}/{name}", self.file),
        ])
        return app


def graphics_card(patience: float = 10) -> dict | None:
    """The NVIDIA card with the most memory, if there is one."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             errors="replace", timeout=patience, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        rows = [line.rsplit(",", 1) for line in out.splitlines() if "," in line]
        name, size = max(rows, key=lambda r: int(r[1]))
        return {"name": name.strip(), "gb": round(int(size) / 1024)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


async def until_idle(app: App) -> None:
    """Returns once the player has been closed for a while. What must not be cut short is allowed to finish."""
    seen = time.time()
    while time.time() - seen < IDLE_EXIT:
        await asyncio.sleep(1)
        if app.clients or app.at_work():
            seen = time.time()
        if app.clients and app.session:
            app.session.last_client = seen


def lock():
    """An open file that only one server can hold, or None. Released by the system when the process ends."""
    f = open(LOCK_FILE, "ab")
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def main() -> None:
    ap = argparse.ArgumentParser(prog="livesub", description="Normally started by the extension, through livesub/host.py.")
    ap.add_argument("--port", type=int, default=0, help="default: any free port")
    ap.add_argument("--stay", action="store_true", help="keep running without a player page")
    args = ap.parse_args()
    RUNTIME.mkdir(parents=True, exist_ok=True)
    for out in (sys.stdout, sys.stderr):
        out.reconfigure(encoding="utf-8", errors="replace")
    logs.begin()
    held = lock()
    if not held:
        print("already running")
        return
    add_msvc_dlls()
    move_old(knowledge.FOLDER.with_name("知识库"), knowledge.FOLDER)
    move_old(RUNTIME / "歌词", RUNTIME / "lyrics")

    async def serve():
        app = App()
        runner = web.AppRunner(app.build(), access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", args.port).start()
            port = runner.addresses[0][1]
            STATE_FILE.write_text(json.dumps({"port": port, "pid": os.getpid()}), "utf-8")
            log.info("LiveSub %s listens on port %s", __version__, port)
            ends = [asyncio.create_task(app.leaving.wait())] + ([] if args.stay else [asyncio.create_task(until_idle(app))])
            await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
            for t in ends:
                t.result() if t.done() else t.cancel()
            log.info("starting anew" if app.leaving.is_set() else "no player page left, bye")
        finally:
            STATE_FILE.unlink(missing_ok=True)
            await runner.cleanup()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    finally:
        held.close()
