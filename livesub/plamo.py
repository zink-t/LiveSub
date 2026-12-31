"""PLaMo Translate on the viewer's own graphics card: fetched when it is first wanted, started when it is needed, ended with this program.

llama.cpp's server runs the model as a separate process. It listens on this computer only, on a free port, and wants a password
that is made up at every start, since any web page could knock at that port.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import aiohttp

from .api import EngineError, auth, request
from .config import MODELS_DIR, RUNTIME
from .mirrors import fetch, github, hugging_face

log = logging.getLogger("livesub.plamo")

FOLDER = MODELS_DIR / "plamo-translate"
LOG = RUNTIME / "plamo.log"
RELEASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13759/"
# What was tested, by name, size and checksum. The build for CUDA 12.4 also runs with drivers that are a few years old.
PROGRAM = (("llama-b13759-bin-win-cuda-12.4-x64.zip", 392623636, "d6f69089d0e50ac900353c24c66777c274445cf5846e007a1b9b5821a2772d40"),
           ("cudart-llama-bin-win-cuda-12.4-x64.zip", 391443627, "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"))
REPO, REVISION = "pfnet/plamo-3-translate-8b-GGUF", "ac627e5679d01c716bddea731fa310a1b57f1d43"
MODEL = ("plamo-3-translate-8b-Q4_K_M.gguf", 5280445728, "94e5d3f91b421f7c8900ddaac27b11a19f7441426c954bbb25a2fd60a1640187")
TOTAL = MODEL[1] + sum(p[1] for p in PROGRAM)
ROOM = 8.5e9  # bytes on the disk, with what is unpacked
SPACE = 5800  # MB of the graphics card
START_WITHIN = 180  # seconds
REST = 20  # seconds after a failure before the next line tries again


def _tied(proc: subprocess.Popen):
    """A Windows job that ends `proc` as soon as this program is gone, however that happens. To be kept as long as `proc` runs."""
    class Limits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("sizes", ctypes.c_size_t * 2), ("active", ctypes.c_uint32),
                    ("affinity", ctypes.c_size_t), ("classes", ctypes.c_uint32 * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = k.CreateJobObjectW(None, None)
    limits = Limits(flags=0x2000)  # kill on job close
    if not (job and k.SetInformationJobObject(ctypes.c_void_p(job), 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and k.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(proc._handle)))):
        log.warning("the translation server is not tied to this program: error %s", ctypes.get_last_error())
    return job


def _release(job) -> None:
    """Ends whatever still runs in such a job."""
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(job))


@lru_cache(1)
def loanwords() -> frozenset[str]:
    """The words in katakana that the model knows as one: セーラー and スタッフ, but not フクスタ. They are not a name that was misheard."""
    simple = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
    try:
        with open(FOLDER / MODEL[0], "rb") as f:
            def number(kind: str):
                return struct.unpack("<" + kind, f.read(struct.calcsize("<" + kind)))[0]

            def value(kind: int):
                if kind == 8:
                    return f.read(number("Q"))
                if kind == 9:
                    kind, count = number("I"), number("Q")
                    return [value(kind) for _ in range(count)]
                return number(simple[kind])

            if f.read(4) != b"GGUF":
                return frozenset()
            _, _, count = number("I"), number("Q"), number("Q")
            for _ in range(count):
                name, content = value(8), value(number("I"))
                if name == b"tokenizer.ggml.tokens":
                    return frozenset(x for t in content if re.fullmatch("[ァ-ヺー]{4,}", x := t.decode("utf-8", "replace")))
    except (OSError, struct.error, KeyError, MemoryError) as e:
        log.info("the words of PLaMo cannot be read: %r", e)
    return frozenset()


EFFORT = 0.35  # seconds for the sentences in `effort` on the computer of our tests


class LocalPlamo:
    """The model and the process that runs it. Fetching and starting happen on one worker thread."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1, "plamo")
        self.state, self.detail, self.progress = "idle", "", 0.0  # idle | downloading | loading | ready | error
        self.listeners: list = []
        self.proc: subprocess.Popen | None = None
        self.timed: subprocess.Popen | None = None  # the one whose speed is known
        self.job = None
        self.url = self.key = ""
        self.wanted = False
        self.failed = 0.0  # when

    def _set(self, state: str, detail: str = "", progress: float = 0.0):
        self.state, self.detail, self.progress = state, detail, progress
        for fn in list(self.listeners):
            fn()

    def status(self) -> dict:
        state = "idle" if self.state == "ready" and not self.running() else self.state
        return {"state": state, "detail": self.detail, "progress": round(self.progress, 3), "installed": self.installed()}

    @staticmethod
    def installed() -> bool:
        return (FOLDER / "program" / ".complete").exists() and (FOLDER / (MODEL[0] + ".complete")).exists()

    def running(self) -> bool:
        return self.state == "ready" and self.proc is not None and self.proc.poll() is None

    def coming(self) -> bool:
        """Whether it is about to take its part of the graphics card."""
        return self.wanted and self.installed() and self.state != "error" and not self.running()

    async def ensure(self, again: bool = False) -> None:
        """Returns once it can be asked. After a failure lines give up at once for a while, unless the viewer tries `again`."""
        if self.running():
            return
        if self.state == "error" and not again and time.time() - self.failed < REST:
            raise EngineError(self.detail, True)
        self.wanted = True
        await asyncio.get_running_loop().run_in_executor(self.pool, self._start)

    async def effort(self, again: bool = False) -> float | None:
        """How much longer than on the computer of our tests it takes for some sentences. Done once for every start, unless asked for `again`."""
        if not self.running() or self.timed is self.proc and not again:
            return None
        self.timed, took = self.proc, []
        said = "今日は東京から生放送でお届けします。" * 3
        body = {"prompt": f"<|plamo:tag|>dataset<|plamo:msg|>translation<|plamo:tag|>input<|plamo:key|>lang<|plamo:val|>ja<|plamo:msg|>{said}"
                          "<|plamo:tag|>output<|plamo:key|>lang<|plamo:val|>zh<|plamo:msg|>", "max_tokens": 40, "temperature": 0, "ignore_eos": True, "cache_prompt": False}
        async with aiohttp.ClientSession() as direct:
            for _ in range(3):
                t = time.perf_counter()
                await request(direct, "plamo", "POST", f"{self.url}/completions", headers=auth("plamo", self.key), json=body, timeout=30)
                took.append(time.perf_counter() - t)
        return min(took) / EFFORT

    def stop(self) -> None:
        """Gives the memory of the graphics card back. What is being fetched stays, and is carried on with the next time."""
        self.wanted = False
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait(10)
        if self.state == "ready":
            self._set("idle")

    # ------------------------------------------------------------------ worker thread

    def _start(self) -> None:
        if self.running():
            return
        try:
            self._check()
            self._fetch()
            self._launch()
            self._set("ready", "", 1.0)
        except Exception as e:  # noqa: BLE001
            proc, self.proc = self.proc, None
            if proc and proc.poll() is None:
                proc.kill()
            if not self.wanted:
                self._set("idle")
                raise EngineError("已停用本地 PLaMo") from e
            if not isinstance(e, EngineError):
                log.exception("PLaMo cannot be used")
                e = EngineError(f"本地 PLaMo 启动失败：{str(e)[:200]}", True)
            self.failed = time.time()
            self._set("error", str(e))
            raise e

    def _check(self) -> None:
        if sys.platform != "win32":
            raise EngineError("本地 PLaMo 仅支持 Windows，其他系统请使用“自定义接口”", True)
        import ctranslate2

        if not ctranslate2.get_cuda_device_count():
            raise EngineError("本地 PLaMo 需要 NVIDIA 显卡，未检测到可用设备", True)

    def _go_on(self) -> None:
        if not self.wanted:
            raise EngineError("已停用本地 PLaMo")

    def _fetch(self) -> None:
        if self.installed():
            return
        FOLDER.mkdir(parents=True, exist_ok=True)
        have = sum(f.stat().st_size for f in FOLDER.rglob("*") if f.is_file())
        if shutil.disk_usage(FOLDER).free < ROOM - have:
            raise EngineError(f"磁盘空间不足：本地 PLaMo 约需 {ROOM / 1e9:.1f} GB（目标目录：{FOLDER}）", True)
        program = FOLDER / "program"
        if not (program / ".complete").exists():
            zips = [self._from_github(*p) for p in PROGRAM]
            shutil.rmtree(program, ignore_errors=True)
            program.mkdir()
            for z in zips:
                with zipfile.ZipFile(z) as f:
                    for x in f.infolist():
                        if not x.is_dir():
                            with f.open(x) as a, open(program / Path(x.filename).name, "wb") as b:
                                shutil.copyfileobj(a, b, 1 << 20)
            (program / ".complete").touch()
            for z in zips:
                z.unlink()
        self._go_on()
        self._from_hugging_face()

    def _tell(self, done: float) -> None:
        self._set("downloading", f"正在下载本地 PLaMo（{done / 1e6:.0f}/{TOTAL / 1e6:.0f} MB）", min(done / TOTAL, 0.99))

    def _from_github(self, name: str, size: int, checksum: str) -> Path:
        before = 0 if name == PROGRAM[0][0] else PROGRAM[0][1]
        try:
            fetch(github(RELEASE + name), FOLDER / name, size, checksum, lambda have: self._tell(before + have), self._go_on)
        except ValueError as e:
            raise EngineError("llama.cpp 文件校验失败，请重试", True) from e
        except OSError as e:
            raise EngineError(f"llama.cpp 下载失败（支持断点续传），请检查网络后重试：{str(e)[:120]}", True) from e
        return FOLDER / name

    def _from_hugging_face(self) -> None:
        name, size, checksum = MODEL
        done = sum(p[1] for p in PROGRAM)
        try:
            fetch(hugging_face(REPO, REVISION, name), FOLDER / name, size, checksum, lambda have: self._tell(done + have), self._go_on)
        except ValueError as e:
            raise EngineError("PLaMo 模型校验失败，请重试", True) from e
        except OSError as e:
            raise EngineError(f"PLaMo 模型下载失败（支持断点续传），请检查网络后重试：{str(e)[:120]}", True) from e
        shutil.rmtree(FOLDER / ".cache", ignore_errors=True)  # what versions before 3.9.4 left half done
        (FOLDER / (name + ".complete")).touch()

    def _launch(self) -> None:
        self._go_on()
        self._set("loading", "正在启动本地 PLaMo")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.key, self.url = secrets.token_hex(16), f"http://127.0.0.1:{port}/v1"
        with open(LOG, "wb") as out:
            self.proc = proc = subprocess.Popen(
                [str(FOLDER / "program" / "llama-server.exe"), "-m", str(FOLDER / MODEL[0]), "-c", "8192", "-np", "2", "-ngl", "99", "--host", "127.0.0.1", "--port", str(port)],
                cwd=FOLDER / "program", env=os.environ | {"LLAMA_API_KEY": self.key}, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW)
        self.job = _tied(proc)
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        t0 = time.time()
        while time.time() - t0 < START_WITHIN:
            self._go_on()
            if proc.poll() is not None:
                said = LOG.read_text("utf-8", "replace")
                log.warning("llama-server ended: %s", said[-1500:])
                if any(x in said.lower() for x in ("out of memory", "failed to allocate", "unable to allocate")):
                    raise EngineError("显存不足：本地 PLaMo 约需 5.5 GB，请关闭其他占显存程序或换用更小的 Whisper 模型", True)
                raise EngineError(f"本地 PLaMo 启动失败，请更新显卡驱动后重试（详见 {LOG}）", True)
            try:
                with direct.open(f"http://127.0.0.1:{port}/health", timeout=2):
                    log.info("PLaMo is ready after %.0f s", time.time() - t0)
                    return
            except OSError:  # not listening yet, or still loading
                time.sleep(0.3)
        raise EngineError("本地 PLaMo 启动超时", True)


@contextmanager
def growing(folder: Path, tell, but: str = ""):
    """Reports every moment how many bytes there are in `folder`, apart from what is in its folder `but`."""
    done = threading.Event()

    def watch():
        while not done.wait(0.7):
            size = 0
            for f in folder.rglob("*"):
                try:
                    size += f.stat().st_size if f.is_file() and f.relative_to(folder).parts[0] != but else 0
                except OSError:
                    pass
            if not done.is_set():
                tell(size)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


PLAMO = LocalPlamo()
