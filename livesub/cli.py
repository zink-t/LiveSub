"""Subscriptions in place of API keys: the command lines of Codex (ChatGPT) and Antigravity (Google) on this computer.

Both are asked the way their makers describe for scripts: the unchanged program, signed in by the viewer, through its standard input.
They are made for programming and could run commands or change files, while what is said in a stream is not to be trusted. So they run
in an empty folder with all of that locked, and one that uses a tool nevertheless is ended at once, together with its answer.

Starting them takes seconds. Codex runs once, as the server that its makers use for their own programs, and answers everything over its
pipe; a version that cannot do that answers one question per process, and the next process is started ahead. Both are asked several
times in the same conversation: what they have been told once is not charged in full again.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from .api import NAMES, EngineError, Usage
from .config import RUNTIME, folders_on_path
from .plamo import _release, _tied

log = logging.getLogger("livesub.cli")

FOLDER = RUNTIME / "cli"
REST = 90  # seconds that a process may wait for the next question
IDLE = 600  # the same for Codex as a server, which holds nothing but itself
TURNS, LONG = 10, 40  # questions in one conversation, and when much was told at its beginning. Each one makes the next a little dearer
MUCH = 8000  # letters
CARRIED, AGAIN = 0.05, 0.6  # what a token that was sent before costs, and how much of its instructions a new conversation pays for
WINDOWS = sys.platform == "win32"
BILLED = re.compile(r"^(OPENAI|CODEX|GEMINI|GOOGLE|ANTIGRAVITY)_(API_)?KEY$|^GOOGLE_API_KEY$", re.I)  # with one of these around, an API would be charged


class Tool(NamedTuple):
    title: str
    account: str
    homes: tuple[str, ...]  # where it is when it is not on the path
    signed: tuple[str, ...]  # the question whether somebody is signed in, answered by its exit code
    windows: str  # the makers' own commands for installing it
    others: str


TOOLS = {
    "codex": Tool("Codex", "ChatGPT", (r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin", r"%APPDATA%\npm", "~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"),
                  ("login", "status"), "irm https://chatgpt.com/codex/install.ps1 | iex", "curl -fsSL https://chatgpt.com/codex/install.sh | sh"),
    "agy": Tool("Antigravity", "Google", (r"%LOCALAPPDATA%\agy\bin", "~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"),
                ("login", "--status"), "irm https://antigravity.google/cli/install.ps1 | iex", "curl -fsSL https://antigravity.google/cli/install.sh | bash"),
}

# What Codex can do besides answering. It is started without all of it, which also saves half of the words sent along.
OFF = ("shell_tool", "unified_exec", "apps", "plugins", "multi_agent", "image_generation", "browser_use", "computer_use", "in_app_browser",
       "memories", "hooks", "goals", "tool_suggest", "skill_mcp_dependency_install")
# And what it would tell the model about itself, its tools and its folder. None of that has to do with subtitles.
LEAN = ("agents.enabled=false", "include_permissions_instructions=false", "include_environment_context=false", "include_apps_instructions=false",
        "include_collaboration_mode_instructions=false", "skills.include_instructions=false", "project_doc_max_bytes=0", 'web_search="disabled"')
HARMLESS = ("agent_message", "reasoning", "error")
SEARCHES = "webSearch"  # the one tool that is allowed, and only for writing a file about a topic
SPOKEN = ("userMessage", "agentMessage", "reasoning", "contextCompaction")  # the same, as the server calls it
DENIED = ("command", "write_file", "read_url", "execute_url", "mcp")
SPARED = re.compile(r"-(none|minimal|low|medium|high|xhigh|max|thinking)$")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")  # from the least thought to the most
DEAREST = {"codex": ("astra", "sol", "terra", "luna"), "agy": ("ultra", "carbon", "neon", "helium", "hydrogen", "flash", "lite")}  # families by price, December 2026
FRESH = 600  # seconds that a list of models is good for

Order = Callable[[set | None], str]  # makes a question, given what its conversation has had already, or None where it stands alone

NO_TOOLS = "直接回答，不要使用任何工具，不要打开文件，不要写计划。\n\n"
NEXT = "下一批。要求和输出格式不变，前面几批只作参考。\n\n"
LISTEN = "Each clip is a file. Open it with your tool for reading files, listen to it, and answer at once. Open nothing else and use no other tool.\n\n"


def find(name: str) -> str:
    """Where the program is, or nothing. It may have been installed after Chrome, and with it this program, was started."""
    homes = [os.path.expanduser(os.path.expandvars(x)) for x in TOOLS[name].homes]
    return shutil.which(name, path=os.pathsep.join([*folders_on_path(), *(x for x in homes if "%" not in x)])) or ""


def _surroundings() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not BILLED.match(k)}
    return env | {"PATH": os.pathsep.join(folders_on_path()), "NO_COLOR": "1"}


async def _run(exe: str, *args: str, timeout: float = 20) -> tuple[int, str]:
    """The exit code and what was said, for the short questions."""
    try:
        proc = await asyncio.create_subprocess_exec(exe, *args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=_surroundings(),
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        return -1, str(e)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        return proc.returncode or 0, out.decode("utf-8", "replace")
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, ""


async def look(name: str) -> dict:
    """Whether it is installed and somebody is signed in. What the programs say about the account is not passed on."""
    exe = await asyncio.to_thread(find, name)
    if not exe:
        return {"installed": False, "signed": False, "version": "", "note": ""}
    (code, said), (_, version) = await asyncio.gather(_run(exe, *TOOLS[name].signed), _run(exe, "--version"))
    signed = code == 0 and not re.search("not (logged|signed) in", said, re.I)
    billed = signed and name == "codex" and re.search("api key", said, re.I)
    return {"installed": True, "signed": signed, "version": (re.search(r"\d+(\.\d+)+", version) or [""])[0],
            "note": "当前使用 API Key 登录，将按 API 计费；如需使用订阅额度，请重新登录并选择 ChatGPT 账号。" if billed else ""}


async def ready(name: str) -> None:
    """Says what is missing, before the first subtitle fails for it."""
    state = await look(name)
    if not state["installed"]:
        raise EngineError(f"{NAMES[name]}：未检测到 {TOOLS[name].title} CLI，请在“重新打开引导”中安装", True)
    if not state["signed"]:
        raise EngineError(f"{NAMES[name]}：尚未登录，请在“重新打开引导”中登录", True)


class Model(NamedTuple):
    name: str
    hears: bool
    efforts: tuple[str, ...]  # from the least thought to the most

    def effort(self, wanted: str) -> str:
        """The one that is asked for, or else the nearest that it has."""
        known = [x for x in self.efforts if x in EFFORTS]
        if not known or wanted in self.efforts or wanted not in EFFORTS:
            return wanted
        return min(known, key=lambda x: abs(EFFORTS.index(x) - EFFORTS.index(wanted)))


_offered: dict[str, tuple[float, list[Model]]] = {}


async def models(name: str) -> list[Model]:
    """What the account can use at present. Both makers' programs say so themselves, without taking anything from the quota."""
    if name in _offered and time.monotonic() - _offered[name][0] < FRESH:
        return _offered[name][1]
    await ready(name)
    if name == "codex":
        found = await _codex_models()
    else:
        _, out = await _run(find(name), "models")
        efforts: dict[str, list[str]] = {}
        for m in re.finditer(r"^([a-z][\w.-]+-[\w.-]+)\s", out, re.M):
            own = SPARED.search(m[1])
            efforts.setdefault(SPARED.sub("", m[1]), []).append(own[1] if own else "")
        found = [Model(m, m.startswith("gemini"), tuple(sorted(filter(None, x), key=lambda e: EFFORTS.index(e) if e in EFFORTS else len(EFFORTS)))) for m, x in efforts.items()]
    if not found:
        raise EngineError(f"{NAMES[name]}：获取模型列表失败")
    _offered[name] = time.monotonic(), found
    return found


async def _codex_models() -> list[Model]:
    if server := await POOL.served():
        rows = (await asyncio.wait_for(server.call("model/list", limit=100), 30)).get("data") or []
        server.rested()
        return [Model(m["model"], "audio" in (m.get("inputModalities") or ()), tuple(x["reasoningEffort"] for x in m.get("supportedReasoningEfforts") or []))
                for m in rows if not m.get("hidden")]
    try:  # an older version writes down what it was told last
        rows = json.loads((Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json").read_text("utf-8"))["models"]
        return [Model(m["slug"], "audio" in (m.get("input_modalities") or ()), tuple(x["effort"] for x in m.get("supported_reasoning_levels") or []))
                for m in rows if m.get("visibility", "list") == "list"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def offered(name: str, model: str) -> Model:
    """What is known about a model by now."""
    return next((m for m in _offered.get(name, (0, []))[1] if m.name == model), Model(model, True, ()))


async def thinkers(name: str) -> list[Model]:
    """The models of an account that can be asked long questions. Antigravity also offers some of other makers."""
    return [m for m in await models(name) if name != "agy" or m.name.startswith("gemini")]


async def dearest(name: str) -> Model:
    """The dearest model of an account, for what is asked only once."""
    rows = await thinkers(name)
    if not rows:
        raise EngineError(f"{NAMES[name]}：无可用模型")
    return min(rows, key=lambda m: next((i for i, x in enumerate(DEAREST[name]) if x in m.name), 0))  # of a family the newest is listed first, as is a new family


# --------------------------------------------------------------------------- installing and signing in


def _commands(name: str, install: bool, windows: bool) -> str:
    """What runs in the window that opens when the viewer wants it installed, or wants to sign in."""
    tool = TOOLS[name]
    if windows:
        return "\n".join([
            "$Host.UI.RawUI.WindowTitle = 'LiveSub'",
            *([f"Write-Host '正在安装 {tool.title} CLI…'", "$env:CODEX_NON_INTERACTIVE = '1'",
               f"powershell -NoProfile -ExecutionPolicy ByPass -c \"{tool.windows}\""] if install else []),
            "$env:Path = $env:Path + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')",
            f"$exe = Join-Path ([Environment]::ExpandEnvironmentVariables('{tool.homes[0]}')) '{name}.exe'",
            f"if (-not (Test-Path $exe)) {{ $exe = (Get-Command {name} -ErrorAction SilentlyContinue).Source }}",
            "if ($exe) {",
            f"  Write-Host ''; Write-Host '即将打开浏览器登录 {tool.account} 账号。'",
            "  & $exe login",
            "  Write-Host ''; Write-Host '登录完成后关闭此窗口，返回 LiveSub 即可继续。' -ForegroundColor Green",
            f"}} else {{ Write-Host ''; Write-Host '{tool.title} 安装失败，请查看上方日志并检查网络后重试。' -ForegroundColor Red }}",
        ])
    return "\n".join(["#!/bin/bash", *([f"echo '正在安装 {tool.title} CLI…'", "export CODEX_NON_INTERACTIVE=1", tool.others] if install else []),
                      'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"', f"echo; echo '即将打开浏览器登录 {tool.account} 账号。'",
                      f"{name} login", "echo; echo '登录完成后关闭此窗口，返回 LiveSub 即可继续。'", ""])


def set_up(name: str, install: bool) -> None:
    """Opens a window in which the makers' own installer runs and the viewer signs in. LiveSub sees neither account nor password."""
    script = _commands(name, install, WINDOWS)
    if WINDOWS:
        subprocess.Popen(["powershell", "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], cwd=Path.home(),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    if sys.platform != "darwin":
        raise EngineError(f"请在终端运行：{TOOLS[name].others}，然后运行：{name} login")
    FOLDER.mkdir(parents=True, exist_ok=True)
    file = FOLDER / f"{name}.command"
    file.write_text(script, "utf-8")
    file.chmod(0o755)
    subprocess.Popen(["open", "-a", "Terminal", str(file)])


# --------------------------------------------------------------------------- processes


class Process:
    """One run of a command line. It ends together with this program, however that happens."""

    def __init__(self, name: str, key: tuple, proc: asyncio.subprocess.Process):
        self.name, self.key, self.proc = name, key, proc
        self.system: str | None = None  # what it was told to do, once it was
        self.turns = 0
        self.seen: set[str] = set()  # what it was told in this conversation
        self.spent = (0, 0)  # tokens so far
        self.since = time.monotonic()  # it waits
        self.job = _tied(proc._transport.get_extra_info("subprocess")) if WINDOWS else None
        self.errors: deque[str] = deque(maxlen=12)
        self.reader = asyncio.create_task(self._read_errors())

    async def _read_errors(self) -> None:
        while line := await self.proc.stderr.readline():
            self.errors.append(line.decode("utf-8", "replace").rstrip())

    @property
    def alive(self) -> bool:
        return self.proc.returncode is None

    async def send(self, text: str, last: bool = False) -> None:
        try:
            self.proc.stdin.write(text.encode())
            await self.proc.stdin.drain()
            if last:
                self.proc.stdin.close()
        except (ConnectionError, OSError):
            pass  # why it is gone is seen when its answer is read

    async def events(self):
        while line := await self.proc.stdout.readline():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event

    def end(self) -> None:
        if self.job:
            _release(self.job)  # and with it whatever it has started
            self.job = None
        if self.alive:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass


class Pool:
    """The processes that wait for a question, and those that answer one."""

    def __init__(self):
        self.idle: list[Process] = []
        self.busy: set[Process] = set()
        self.tasks: set[asyncio.Task] = set()
        self.server: Server | None = None
        self.starting = asyncio.Lock()

    async def served(self) -> Server | None:
        """Codex as a server, or nothing where it is a version that cannot be one."""
        async with self.starting:
            s = self.server
            if s is None or s and (s.p not in self.busy or not s.p.alive or s.reader.done()):
                self.server = await Server.begin(self)
            return self.server or None

    def _later(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def start(self, name: str, key: tuple, args: list[str], folder: Path) -> Process:
        exe = await asyncio.to_thread(find, name)
        if not exe:
            raise EngineError(f"{NAMES[name]}：未检测到 {TOOLS[name].title} CLI，请在“重新打开引导”中安装", True)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            proc = await asyncio.create_subprocess_exec(exe, *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=folder,
                                                        env=_surroundings(), limit=1 << 24, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            raise EngineError(f"{NAMES[name]}：{TOOLS[name].title} CLI 启动失败：{str(e)[:160]}", True) from e
        return Process(name, key, proc)

    def take(self, key: tuple, system: str | None = None) -> Process | None:
        """One that waits for this kind of question. Best is one that has had the same instructions."""
        fit = [p for p in self.idle if p.key == key and p.alive and p.system in (system, None)]
        if not fit:
            return None
        p = max(fit, key=lambda p: p.turns)
        self.idle.remove(p)
        self.busy.add(p)
        return p

    def rest(self, p: Process) -> None:
        self.busy.discard(p)
        p.since = time.monotonic()
        self.idle.append(p)
        asyncio.get_running_loop().call_later(REST + 1, self._expire)

    def drop(self, p: Process) -> None:
        self.busy.discard(p)
        p.end()

    def _expire(self) -> None:
        now = time.monotonic()
        for p in [p for p in self.idle if not p.alive or now - p.since > REST]:
            self.idle.remove(p)
            p.end()

    def ahead(self, key: tuple, make) -> None:
        """Has one ready for the next question of this kind."""
        async def go():
            try:
                self.rest(await asyncio.wait_for(make(), 60))
            except (EngineError, asyncio.TimeoutError) as e:
                log.warning("cannot start ahead: %s", e or "it took too long")

        if not any(p.key == key and p.alive and not p.turns for p in self.idle):
            self._later(go())

    async def close(self) -> None:
        """Ends all of them, and removes the conversations that Antigravity has kept of them."""
        for t in list(self.tasks):
            t.cancel()
        gone, self.idle = [*self.idle, *self.busy], []
        self.busy.clear()
        self.server = None
        for p in gone:
            p.end()
        await asyncio.gather(*(p.proc.wait() for p in gone), return_exceptions=True)
        await tidy()


class Talk:
    """A conversation with Codex: what it was told to do holds for all of its questions."""

    def __init__(self, key: tuple, name: str):
        self.key, self.name, self.turns, self.said = key, name, 0, asyncio.Queue()
        self.seen: set[str] = set()  # what it was told
        self.first = self.now = self.carried = 0  # tokens at the first question, tokens by now, and all that was carried along

    def count(self, used: dict) -> None:
        self.now = (used.get("inputTokens") or 0) + (used.get("outputTokens") or 0)
        self.first = self.first or used.get("inputTokens") or 0
        self.carried += self.now - self.first

    @property
    def dear(self) -> bool:
        """Whether a new conversation costs less from here on. What was said is carried along with every question, for a twentieth of
        the price; a new conversation often has to be told everything again for the full price."""
        return self.turns >= LONG or CARRIED * ((self.now - self.first) * self.turns - self.carried) > AGAIN * self.first


class Server:
    """Codex as one process that answers everything. Lines of JSON go both ways: calls with their answers, and what happens meanwhile."""

    def __init__(self, p: Process):
        self.p, self.calls, self.last = p, 0, time.monotonic()
        self.asked: dict[int, asyncio.Future] = {}
        self.talks: dict[str, Talk] = {}
        self.idle: list[Talk] = []
        self.searches = 0  # how often it has looked something up
        self.may_search = False
        self.searched = lambda n: None  # is told that number
        self.reader = asyncio.create_task(self._read())

    @classmethod
    async def begin(cls, pool: Pool, search: bool = False) -> Server | bool:
        lean = [c.replace("disabled", "live") if search and c.startswith("web_search") else c for c in LEAN]
        args = ["app-server", *(x for f in OFF for x in ("--disable", f)), *(x for c in lean for x in ("-c", c))]
        p = await pool.start("codex", ("codex", "server"), args, FOLDER / "codex")
        pool.busy.add(p)
        server = cls(p)
        server.may_search = search
        try:
            await asyncio.wait_for(server.call("initialize", clientInfo={"name": "livesub", "title": "LiveSub", "version": "3"}), 30)
            await server.say(method="initialized")
        except (EngineError, asyncio.TimeoutError) as e:
            log.warning("Codex cannot be a server, it is started for every question: %s", e or "it took too long")
            pool.drop(p)
            return False
        return server

    async def _read(self) -> None:
        try:
            async for m in self.p.events():
                if "method" not in m:
                    if (f := self.asked.pop(m.get("id"), None)) and not f.done():
                        f.set_result(m)
                elif "id" in m:  # it asks whether it may do something
                    await self.say(id=m["id"], error={"code": -32000, "message": "no"})
                elif talk := self.talks.get((m.get("params") or {}).get("threadId")):
                    talk.said.put_nowait(m)
        finally:
            for f in self.asked.values():
                if not f.done():
                    f.set_result({"error": {"message": " ".join(self.p.errors) or "Codex 已退出"}})
            for talk in self.talks.values():
                talk.said.put_nowait({"method": "gone"})

    async def say(self, **message) -> None:
        await self.p.send(json.dumps(message, ensure_ascii=False) + "\n")

    async def call(self, method: str, **params) -> dict:
        self.calls += 1
        n, f = self.calls, asyncio.get_running_loop().create_future()
        self.asked[n] = f
        if self.reader.done():
            raise _failed("codex", " ".join(self.p.errors))
        await self.say(id=n, method=method, params=params)
        try:
            reply = await f
        finally:
            self.asked.pop(n, None)
        if error := reply.get("error"):
            raise _failed("codex", str(error.get("message")))
        return reply.get("result") or {}

    async def talk(self, model: str, system: str, kind: str) -> Talk:
        """A conversation in which this has been asked before, or a new one."""
        key = (model, system, kind)
        if fit := [t for t in self.idle if t.key == key]:
            talk = max(fit, key=lambda t: t.turns)
            self.idle.remove(talk)
            return talk
        begun = await self.call("thread/start", model=model, cwd=str(FOLDER / "codex"), ephemeral=True, sandbox="read-only", approvalPolicy="never", baseInstructions=system)
        talk = Talk(key, begun["thread"]["id"])
        self.talks[talk.name] = talk
        return talk

    def part(self, talk: Talk, well: bool) -> None:
        """After a question. A conversation that went wrong or has become long is forgotten."""
        self.rested()
        if well and not talk.dear:
            self.idle.append(talk)
        else:
            self.talks.pop(talk.name, None)
            if self.p in POOL.busy:
                POOL._later(self._forget(talk.name))

    def rested(self) -> None:
        self.last = time.monotonic()
        asyncio.get_running_loop().call_later(IDLE + 1, self._expire)

    async def _forget(self, name: str) -> None:
        try:
            await self.call("thread/unsubscribe", threadId=name)
        except EngineError:
            pass

    def _expire(self) -> None:
        if time.monotonic() - self.last > IDLE and len(self.idle) == len(self.talks):
            POOL.drop(self.p)

    async def ask(self, model: str, system: str, entry: Callable[[set], list[dict]], effort: str, schema: dict | None, kind: str) -> tuple[str, dict]:
        """The answer, and the tokens it took."""
        talk = await self.talk(model, system, kind)
        reply, problem, used, turn, well = "", "", {}, "", False
        try:
            while not talk.said.empty():
                talk.said.get_nowait()
            begun = await self.call("turn/start", threadId=talk.name, input=entry(talk.seen), effort=offered("codex", model).effort(effort), **({"outputSchema": schema} if schema else {}))
            turn = (begun.get("turn") or {}).get("id") or ""
            talk.turns += 1
            while True:
                m = await talk.said.get()
                what, p = m["method"], m.get("params") or {}
                if what in ("item/started", "item/completed"):
                    item = p.get("item") or {}
                    if self.may_search and item.get("type") == SEARCHES:
                        self.searches += what == "item/completed"
                        self.searched(self.searches)
                        continue
                    if item.get("type") not in SPOKEN:
                        log.warning("Codex wanted to use a tool: %s", str(item)[:300])
                        POOL.drop(self.p)  # with every other question. The next one starts it anew
                        raise EngineError(f"{NAMES['codex']}：检测到未授权工具调用，已拦截")
                    if what == "item/completed" and item["type"] == "agentMessage":
                        reply = item.get("text") or ""
                elif what == "thread/tokenUsage/updated":
                    used = (p.get("tokenUsage") or {}).get("last") or {}
                elif what == "error" and not p.get("willRetry"):
                    problem = str((p.get("error") or {}).get("message") or "")
                elif what == "gone":
                    raise _failed("codex", " ".join(self.p.errors))
                elif what == "turn/completed":
                    turn, end = "", p.get("turn") or {}
                    well = end.get("status") == "completed"
                    if not well:
                        raise _failed("codex", str((end.get("error") or {}).get("message") or problem))
                    talk.count(used)
                    return reply, used
        finally:
            if turn and self.p in POOL.busy:  # given up waiting
                POOL._later(self._stop(talk.name, turn))
            self.part(talk, well)

    async def _stop(self, name: str, turn: str) -> None:
        try:
            await self.call("turn/interrupt", threadId=name, turnId=turn)
        except EngineError:
            pass


POOL = Pool()
KEPT = "conversations.txt"  # the conversations with Antigravity that are still to be removed


async def tidy() -> None:
    """Antigravity stores every conversation. Those that LiveSub has had go again, also when it was cut short the last time."""
    file = FOLDER / KEPT
    try:
        ids = [x for x in file.read_text("utf-8").split() if re.fullmatch(r"[0-9a-f-]{36}", x)]
    except OSError:
        return
    if ids and (exe := find("agy")):
        for some in (ids[i:i + 50] for i in range(0, len(ids), 50)):
            code, said = await _run(exe, "conversations", "clean", "--yes", *some, timeout=30)
            if code:
                log.warning("conversations could not be removed: %s", said[-200:])
                return
        left = [x for x in file.read_text("utf-8").split() if x not in ids]  # begun meanwhile
        file.write_text("".join(f"{x}\n" for x in left), "utf-8")


# --------------------------------------------------------------------------- questions


def _when(said: str, now: datetime | None = None) -> str:
    """When a quota comes back, as somebody here would write it. The tools say "7:23 AM", "Jan 6th, 2027 6:10 AM" or "167h48m7s"."""
    now = now or datetime.now()
    found = re.search(r"(?:try again|resets?|available)\s+(?:at|in|on)\s+(.{2,40})", said, re.I)
    if not found:
        return ""
    text = found[1]
    if left := re.match(r"(?:(\d+)\s*d(?:ays?)?[\s,]*)?(?:(\d+)\s*h(?:(?:ou)?rs?)?[\s,]*)?(?:(\d+)\s*m(?:in(?:ute)?s?)?)?", text):
        days, hours, minutes = (int(x or 0) for x in left.groups())
        if days or hours or minutes:
            at = now + timedelta(days=days, hours=hours, minutes=minutes)
            return f"{'' if at.date() == now.date() else f'{at.month} 月 {at.day} 日 '}{at.hour}:{at.minute:02}"
    clock = re.search(r"\b(\d{1,2}):(\d\d)\s*([AP])\.?M\b", text, re.I)
    if not clock:
        return re.split(r"[.;,|]", text)[0].strip()
    oclock = f"{int(clock[1]) % 12 + (12 if clock[3] in 'pP' else 0)}:{clock[2]}"
    day = re.match(r"([A-Z][a-z]{2})[a-z]*\.? (\d{1,2})", text)
    month = "JanFebMarAprMayJunJulAugSepOctNovDec".find(day[1]) if day else -1
    return oclock if month < 0 else f"{month // 3 + 1} 月 {day[2]} 日 {oclock}"


def _failed(name: str, said: str) -> EngineError:
    """What went wrong, in words that help the viewer."""
    title, said = NAMES[name], " ".join(said.split())
    if re.search(r"usage limit|quota|resource.?exhausted|rate limit|limit reached|out of credits", said, re.I):
        again = _when(said)
        return EngineError(f"{title}：额度已耗尽{f'，{again} 恢复' if again else ''}，可等待恢复或切换其他引擎", True)
    if re.search(r"not (logged|signed) in|log ?in|sign.?in|authenticat|unauthori[sz]ed|401|credential", said, re.I):
        return EngineError(f"{title}：登录态已失效，请在“重新打开引导”中重新登录", True)
    if re.search(r"model.{0,60}(not (found|supported|available|exist)|unknown|invalid)|(unknown|invalid|unsupported).{0,20}model", said, re.I):
        return EngineError(f"{title}：当前模型不可用，请在“引擎”页更换（{said[:160]}）", True)
    return EngineError(f"{title}：无响应（{said[:200] or "未知原因"}）")


def _turns(system: str) -> int:
    return LONG if len(system) > MUCH else TURNS


def _name(model: str) -> str:
    model = model.strip()
    if not re.fullmatch(r"[A-Za-z0-9][\w.:-]{1,80}", model):
        raise EngineError("请填写模型名称", True)
    return model


def _written(text: str, folder: Path, ending: str) -> str:
    """A file with this text, for programs that take it only from a file. Its name follows from what is in it."""
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / (hashlib.sha256(text.encode()).hexdigest()[:16] + ending)
    if not file.exists():
        file.write_text(text, "utf-8")
    return file.as_posix()


async def ask(name: str, usage: Usage, model: str, system: str, user: str | Order, schema: dict, think: bool = False) -> str:
    """One question, answered in JSON."""
    once = schema["json_schema"]["name"] == "terms"  # there will be no other question like it
    asked = _codex(usage, _name(model), system, user, schema, think, once) if name == "codex" else _agy(usage, _name(model), system, user, think)
    return await _in_time(name, asked, 120 if once else 90 if think else 45)


async def research(name: str, model: str, effort: str, system: str, user: str, schema: dict, timeout: float, searched=lambda n: None, search: bool = True) -> str:
    """One long question, for example about a topic, for which Codex may `search` the web. It gets a process of its own: subtitles go on
    meanwhile, and what is allowed here stays forbidden there. Antigravity answers from what it knows."""
    if name != "codex":
        return await _in_time(name, _agy(Usage(), model if _plain(model) else f"{model}-{effort}", system, user, True), timeout)
    server = await Server.begin(POOL, search)
    if not server:
        raise EngineError(f"{NAMES['codex']}：Codex 版本过旧，请更新", True)
    server.searched = searched
    try:
        form = schema["json_schema"]
        reply, used = await _in_time(name, server.ask(model, system, lambda seen: [{"type": "text", "text": user}], effort, form["schema"], form["name"]), timeout)
        log.info("Codex answered (%s) after %d searches, %s", form["name"], server.searches, used)
        return reply
    finally:
        POOL.drop(server.p)


async def hear(name: str, usage: Usage, model: str, wav: bytes, seconds: float, system: str, order: str | Order, think: bool = False, schema: dict | None = None) -> str:
    """What the model hears in a clip. Both take sound only as a file; Antigravity has to open it itself."""
    folder = FOLDER / "ears"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{uuid.uuid4().hex}.wav"
    file.write_bytes(wav)
    try:
        if name == "codex":
            return await _in_time(name, _codex_hears(usage, _name(model), file, seconds, system, order, think, schema), 45 + seconds)
        return await _in_time(name, _agy(usage, _name(model), LISTEN + system, lambda seen: f"{_worded(order, seen)}\nThe clip: {file}", think, file, seconds), 45 + seconds)
    finally:
        try:
            file.unlink(missing_ok=True)
        except OSError:
            pass  # still open in the process that is being ended


def _worded(order: str | Order, seen: set[str] | None) -> str:
    return order if isinstance(order, str) else order(seen)


async def _in_time(name: str, asked, timeout: float) -> str:
    try:
        return await asyncio.wait_for(asked, timeout)
    except asyncio.TimeoutError:
        raise EngineError(f"{NAMES[name]}：响应超时（{timeout:.0f} 秒）") from None


async def _codex_hears(usage: Usage, model: str, file: Path, seconds: float, system: str, order: str | Order, think: bool, schema: dict | None) -> str:
    server = await POOL.served()
    if not server:
        raise EngineError(f"{NAMES['codex']}：当前 Codex 版本不支持音频输入，请更新", True)
    entry = lambda seen: [{"type": "localAudio", "path": str(file)}, {"type": "text", "text": _worded(order, seen)}]  # noqa: E731
    reply, used = await server.ask(model, system, entry, "medium" if think else "low", schema and schema["json_schema"]["schema"], schema["json_schema"]["name"] if schema else "")
    usage.listened(seconds, used.get("inputTokens") or 0, used.get("outputTokens") or 0)
    return reply


async def _codex(usage: Usage, model: str, system: str, user: str | Order, schema: dict, think: bool, once: bool) -> str:
    if server := await POOL.served():
        form = schema["json_schema"]
        reply, used = await server.ask(model, NO_TOOLS + system, lambda seen: [{"type": "text", "text": _worded(user, seen)}], "medium" if think and once else "low", form["schema"], form["name"])
        usage.add(used.get("inputTokens"), used.get("outputTokens"))
        if not reply:
            raise EngineError(f"{NAMES['codex']}：返回空结果")
        return reply
    folder = FOLDER / "codex"
    rules = _written(NO_TOOLS + system, FOLDER / "rules", ".md")
    form = _written(json.dumps(schema["json_schema"]["schema"]), FOLDER / "rules", ".json")
    effort = "medium" if think and once else "low"
    key = ("codex", model, effort, rules, form)
    args = ["exec", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check", "-s", "read-only", "--web-search", "disabled",
            "-m", model, "--effort", effort, "--output-schema", form, "-c", f"model_instructions_file={rules}", "-c", "project_doc_max_bytes=0", "--json",
            *(x for f in OFF for x in ("--disable", f)), "-"]
    make = lambda: POOL.start("codex", key, args, folder)  # noqa: E731
    p = POOL.take(key)
    if not p:
        p = await make()
        POOL.busy.add(p)
    if not once:
        POOL.ahead(key, make)
    reply = problem = ""
    try:
        await p.send(_worded(user, None), True)
        async for e in p.events():
            kind, item = e.get("type", ""), e.get("item") or {}
            if kind.startswith("item.") and item.get("type") not in HARMLESS:
                log.warning("Codex wanted to use a tool: %s", str(item)[:300])
                raise EngineError(f"{NAMES['codex']}：检测到未授权工具调用，已拦截")
            if kind == "item.completed" and item.get("type") == "agent_message":
                reply = item.get("text") or ""
            elif kind == "turn.completed":
                used = e.get("usage") or {}
                usage.add(used.get("input_tokens"), used.get("output_tokens"))
                break
            elif kind in ("turn.failed", "error"):
                problem = str((e.get("error") or {}).get("message") or e.get("message") or "")
                if kind == "turn.failed":
                    break
    finally:
        POOL.drop(p)
    if not reply:
        raise _failed("codex", problem or " ".join(p.errors))
    return reply


def _plain(model: str) -> bool:
    """Whether Antigravity offers it without a choice of the effort."""
    return any(m.name == model and not m.efforts for m in _offered.get("agy", (0, []))[1])


def _slug(model: str, think: bool) -> str:
    """Antigravity has a name of its own for every effort of a model."""
    if SPARED.search(model) or _plain(model):
        return model
    return f"{model}-{offered('agy', model).effort('medium' if think else 'low')}"


async def _open(model: str, ears: bool) -> Process:
    # "strict" refuses every tool, also those that are allowed one by one. With ears it has to open the clip.
    rules = {"toolPermission": "request-review" if ears else "strict",
             "permissions": {"allow": [], "deny": [f"{x}(*)" for x in (*DENIED, *(() if ears else ("read_file",)))]}}
    args = ["--model", model, "--input-format", "stream-json", "--output-format", "stream-json", "--no-server", "--disable-slash-commands",
            "--settings", _written(json.dumps(rules), FOLDER / "rules", ".json")]
    p = await POOL.start("agy", ("agy", model, ears), args, FOLDER / ("ears" if ears else "agy"))
    try:
        async for e in p.events():
            if e.get("event") == "init":
                with open(FOLDER / KEPT, "a", encoding="utf-8") as f:
                    f.write(f"{e.get('conversation_id')}\n")
                return p
            break
        raise _failed("agy", " ".join(p.errors))
    except BaseException:
        p.end()
        raise


async def _agy(usage: Usage, model: str, system: str, user: str | Order, think: bool, file: Path | None = None, seconds: float = 0.0) -> str:
    model = _slug(model, think)
    key = ("agy", model, file is not None)
    p = POOL.take(key, system)
    if not p:
        p = await _open(model, file is not None)
        POOL.busy.add(p)
    if p.turns >= _turns(system) - 1:
        POOL.ahead(key, lambda: _open(model, file is not None))
    reply, keep, user = "", False, _worded(user, p.seen)
    try:
        text = (NEXT if file is None else "The next clip. ") + user if p.system == system else ("" if file else NO_TOOLS) + system + "\n\n" + user
        p.system = system
        await p.send(json.dumps({"event": "user", "message": {"content": text}}) + "\n")
        async for e in p.events():
            step = e.get("step_update") or {}
            if step.get("step_type") == "tool" and not _opens(step, file):
                log.warning("Antigravity wanted to use a tool: %s", str(step.get("tool_info"))[:300])
                raise EngineError(f"{NAMES['agy']}：检测到未授权工具调用，已拦截")
            elif e.get("event") == "result":
                r = e["result"]
                used = r.get("usage") or {}
                now = (used.get("input_tokens") or 0) + (used.get("cache_read_tokens") or 0), used.get("output_tokens") or 0
                new = now[0] - p.spent[0], now[1] - p.spent[1]
                p.spent = now
                usage.listened(seconds, *new) if file else usage.add(*new)
                if r.get("status") != "SUCCESS":
                    raise _failed("agy", str(r.get("error") or r.get("status")))
                reply = str(r.get("response") or "")
                p.turns += 1
                keep = p.turns < _turns(system)
                break
        else:
            raise _failed("agy", " ".join(p.errors))
    finally:
        POOL.rest(p) if keep else POOL.drop(p)
    if not reply.strip() and file is None:
        raise EngineError(f"{NAMES['agy']}：返回空结果")
    return reply


def _opens(step: dict, file: Path | None) -> bool:
    """Whether a tool is used only for opening the clip that is to be heard, or an earlier one of the same conversation. Those
    are gone, but it looks for them now and then."""
    info = step.get("tool_info") or {}
    path = (info.get("parameters") or {}).get("Path") or ""
    there = Path(os.path.abspath(FOLDER / "ears" / str(path)))
    ours = os.path.normcase(there.parent) == os.path.normcase(os.path.abspath(FOLDER / "ears")) and re.fullmatch(r"[0-9a-f]{32}\.wav", there.name)
    return file is not None and info.get("name") == "read_file" and bool(ours)


async def warm(name: str, model: str, ears: bool = False) -> None:
    """For the beginning of a stream: says what is missing, and has the first process ready."""
    await ready(name)
    if name == "codex":
        await POOL.served()
    if name == "agy":
        model = _slug(_name(model), False)
        POOL.ahead(("agy", model, ears), lambda: _open(model, ears))
