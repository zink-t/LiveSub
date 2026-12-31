"""Files about topics, written by the subscription of the viewer: when they press the button, or by itself for a page whose topic has none.

It is asked once for a topic, with the dearest model of the account unless the viewer names another, since the file serves every programme about it from
then on. That takes minutes and a good part of a quota, so it never happens for a topic that is on file, and a page or a channel that has
no topic of its own is remembered.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time

from . import cli, knowledge, prompts
from .api import NAMES, EngineError, extract_json
from .chat import table
from .config import Config
from .thinker import Thinker

log = logging.getLogger("livesub.making")
PATIENCE = 3600  # seconds that it may take. What it has taken from the quota by then would be lost
FEW = 5  # entries, less is no file
AGAIN = 30 * 86400  # seconds until a page without a topic is looked at once more
REST = 3600  # seconds until the next try by itself after one that went wrong
KEEP = 500  # pages remembered
ENTRY = {k: "boolean" if k == "guess" else "string" for k in ("kind", "ja", "zh", "read", "also", "who", "note", "when", "near", "guess", "from")}
SCHEMA = table("knowledge", name="string", about="string", match=[], hear=[], license="string", entries=ENTRY)


def _mark(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


class Maker:
    def __init__(self, cfg: Config, changed=lambda: None):
        self.cfg, self.changed = cfg, changed
        self.thinker = Thinker(cfg, "make")
        self.file = cfg.path.with_name("made.json")
        self.task: asyncio.Task | None = None
        self.next = None  # the page that was opened while a file was being written, as Terms
        self.then = None  # what is to be done with the name of the file
        self.page = ""  # the one that it is being written for, unless the viewer asked
        self.state = ""  # "" | working | done | failed
        self.note = self.name = self.by = ""
        self.count = self.searches = 0
        self.here = ""  # the session that the viewer asked for it in
        self.since = self.rest = 0.0

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def view(self) -> dict:
        return {"state": self.state, "note": self.note, "name": self.name, "count": self.count, "by": self.by, "since": round(self.since), "searches": self.searches, "here": self.here}

    def start(self, wanted: str, background: str, then=None, here: str = "") -> None:
        """Because the viewer asks for it. `wanted` is the topic in their words; without it, it is that of the page,
        which only the panel offers: on the card in the picture they always write it.
        `then` is told the name of the new file. It is called where none of the files at hand was right, so none of them is added to."""
        if self.busy:
            raise EngineError("已有知识库生成任务运行中，请等待完成")
        if not (wanted := wanted.strip()) and not background.strip():
            raise EngineError("请填写主题，或先打开一个视频")
        self._run(wanted, "" if wanted else background, then=then, here=here)

    def by_itself(self, terms) -> None:
        """For the page that is open, if the viewer wants that and nothing is on file about it."""
        unknown = terms.state == "working" or not terms.page or terms.by == "ai" and not terms.list  # the last: no work and nobody behind it
        if not self.cfg["make_knowledge"] or not terms.open or terms.asking or terms.topic or unknown or time.time() < self.rest:
            return
        if self.busy:
            self.next = terms
            return
        who = terms.channel or terms.poster
        channel, page, made = _mark(who), _mark(who, terms.title), self._made()
        if any(k in made and time.time() - made[k] < AGAIN for k in (page, channel if who else page)):
            return
        self._run("", terms.page, page, channel if who else page)

    def stop(self) -> None:
        if self.busy:
            if self.page:
                self._remember(self.page)  # or it would begin again
            self.task.cancel()

    def _run(self, wanted: str, background: str, page: str = "", channel: str = "", then=None, here: str = "") -> None:
        # Without a subscription nothing begins by itself, and nothing is to be said about that either.
        self.state, self.note, self.name, self.since = "" if page else "working", "", wanted[:60], time.time()
        self.count = self.searches = 0
        self.page, self.then, self.here = page, then, here
        self.task = asyncio.create_task(self._make(wanted, background, page, channel))
        self.task.add_done_callback(self._go_on)
        self.changed()

    def _go_on(self, _) -> None:
        terms, self.next = self.next, None
        if terms:
            terms.topic = terms.topic or knowledge.choose("auto", terms.page)  # the file just written may be about that as well
            self.by_itself(terms)

    def _searched(self, n: int) -> None:
        if n > self.searches:
            self.searches = n
            self.changed()

    async def _make(self, wanted: str, background: str, page: str, channel: str) -> None:
        try:
            try:
                who, model, effort = await self.thinker.pick()
            except EngineError as e:
                if page and e.fatal:  # nobody is signed in
                    return
                raise
            self.state = "working"
            self.by = f"{NAMES[who]}，{model}，{effort}"
            self.changed()
            topic = None if self.then else knowledge.choose("auto", wanted or background)
            log.info("a file about %s is being written by %s (%s)", wanted or "this page", model, effort)
            reply = await cli.research(who, model, effort, knowledge.instructions(who == "codex"), prompts.make_user(wanted, background, knowledge.listed(topic)), SCHEMA, PATIENCE, self._searched)
            data = extract_json(reply)
            if not isinstance(data, dict):
                raise EngineError("模型未按格式返回知识库")
            if not str(data.get("name") or "").strip() or len(data.get("entries") or []) < (1 if topic else FEW):
                if channel:
                    self._remember(channel)
                self.state, self.note = "" if page else "failed", "未检索到可整理内容，请提供更具体的主题"
                log.info("there is no topic in this")
                return
            if topic:
                data["name"] = topic.name
            self.name, self.count = await asyncio.to_thread(knowledge.put, data)
            if page:
                self._remember(page)
            if self.then:
                self.then(self.name)
            self.state = "done"
            log.info("%s is on file now, with %d entries", self.name, self.count)
        except asyncio.CancelledError:
            self.state = ""
        except EngineError as e:
            log.warning("no file about this topic: %s", e)
            self.state, self.note, self.rest = "failed", str(e), time.time() + REST
        except Exception as e:  # noqa: BLE001 - subtitles do not depend on it
            log.exception("no file about this topic")
            self.state, self.note, self.rest = "failed", type(e).__name__, time.time() + REST
        finally:
            self.changed()

    def _made(self) -> dict[str, float]:
        try:
            return {k: float(v) for k, v in json.loads(self.file.read_text("utf-8")).items()}
        except (OSError, ValueError, AttributeError, TypeError):
            return {}

    def _remember(self, mark: str) -> None:
        made = self._made() | {mark: round(time.time())}
        try:
            self.file.write_text(json.dumps(dict(sorted(made.items(), key=lambda x: x[1])[-KEEP:])), "utf-8")
        except OSError as e:
            log.warning("cannot remember the page: %s", e)

    async def close(self) -> None:
        self.next = None
        if self.busy:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
