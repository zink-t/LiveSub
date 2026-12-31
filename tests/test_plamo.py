"""PLaMo on the viewer's own computer: fetching, starting and ending it. No test loads the real thing."""
import asyncio
import hashlib
import http.server
import re
import struct
import subprocess
import sys
import threading
import types
import zipfile

import pytest

from livesub import mirrors, offline, plamo
from livesub.api import EngineError, Usage
from livesub.config import Config
from livesub.plamo import LocalPlamo
from livesub.translate import Translator
from test_engines import go


@pytest.fixture
def folder(monkeypatch, tmp_path):
    monkeypatch.setattr(plamo, "FOLDER", tmp_path / "plamo")
    monkeypatch.setattr(plamo, "LOG", tmp_path / "plamo.log")
    monkeypatch.setattr(plamo.time, "sleep", lambda s: None)
    (tmp_path / "plamo").mkdir()
    return tmp_path / "plamo"


def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def ready(p):
    """Stands in for fetching and starting."""
    p._check = p._fetch = lambda: None
    p.launched = 0

    def launch():
        p.launched += 1
        p.proc = sleeper()
    p._launch = launch
    return p


def test_it_is_started_once_and_again_after_it_died():
    p = ready(LocalPlamo())

    async def run():
        await asyncio.gather(*(p.ensure() for _ in range(4)))
        assert p.launched == 1 and p.status()["state"] == "ready"
        p.proc.kill(), p.proc.wait()
        assert p.status()["state"] == "idle"
        await p.ensure()
        assert p.launched == 2
        proc = p.proc
        p.stop()
        assert proc.poll() is not None and p.state == "idle" and not p.running()

    asyncio.run(run())


def test_after_a_failure_lines_do_not_try_again_at_once():
    p, tries = LocalPlamo(), []

    def check():
        tries.append(1)
        raise EngineError("没有显卡", True)
    p._check = check

    async def run():
        for again in (False, False, True):
            with pytest.raises(EngineError, match="没有显卡"):
                await p.ensure(again)

    asyncio.run(run())
    assert len(tries) == 2 and p.status()["state"] == "error" and p.detail == "没有显卡"


def test_choosing_another_engine_ends_the_start():
    p = ready(LocalPlamo())

    def launch():
        p.proc = sleeper()
        p.wanted = False
        p._go_on()
    p._launch = launch
    with pytest.raises(EngineError, match="停用"):
        asyncio.run(p.ensure())
    assert p.state == "idle" and p.proc is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_server_ends_with_this_program():
    code = ("import subprocess, sys, os; from livesub.plamo import _tied\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); j = _tied(c); print(c.pid, flush=True); os._exit(1)")
    pid = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout.strip()
    assert pid.isdigit()
    left = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/nh"], capture_output=True, text=True, errors="replace").stdout
    assert not re.search(rf"\b{pid}\b", left)


@pytest.fixture
def web(folder, monkeypatch, tmp_path):
    """A download page whose first answer breaks off half-way."""
    files, asked = {}, []
    for i, name in enumerate(("a.zip", "b.zip")):
        with zipfile.ZipFile(tmp_path / name, "w") as z:
            z.writestr(f"sub/file{i}.bin", bytes(range(256)) * 400)
        files[name] = (tmp_path / name).read_bytes()

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data, start = files[self.path.strip("/")], self.headers.get("Range")
            asked.append((self.path, start))
            begin = int(start[6:-1]) if start else 0
            self.send_response(206 if start else 200)
            self.end_headers()
            self.wfile.write(data[begin:] if len(asked) > 1 else data[:1000])

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(mirrors, "GITHUB", ("",))
    monkeypatch.setattr(plamo, "RELEASE", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setattr(plamo, "PROGRAM", tuple((n, len(d), hashlib.sha256(d).hexdigest()) for n, d in files.items()))
    yield types.SimpleNamespace(files=files, asked=asked)
    server.shutdown()


def fetching():
    p = LocalPlamo()
    p.wanted = True
    p._from_hugging_face = lambda: (plamo.FOLDER / (plamo.MODEL[0] + ".complete")).touch()
    return p


def test_a_download_is_carried_on_with(web, folder):
    p = fetching()
    p._fetch()
    assert web.asked == [("/a.zip", None), ("/a.zip", "bytes=1000-"), ("/b.zip", None)]
    assert p.installed() and {x.name for x in (folder / "program").iterdir()} == {"file0.bin", "file1.bin", ".complete"}
    assert not list(folder.glob("*.zip*"))
    p._fetch()
    assert len(web.asked) == 3


def test_a_wrong_file_is_never_used(web, folder, monkeypatch):
    monkeypatch.setattr(plamo, "PROGRAM", tuple((n, s, "0" * 64) for n, s, _ in plamo.PROGRAM))
    with pytest.raises(EngineError, match="校验失败"):
        fetching()._fetch()
    assert not list(folder.iterdir())


def test_a_full_disk_is_said_beforehand(web, folder, monkeypatch):
    monkeypatch.setattr(plamo.shutil, "disk_usage", lambda f: types.SimpleNamespace(free=10**9))
    with pytest.raises(EngineError, match="空间不足"):
        fetching()._fetch()
    assert not web.asked


def test_translating_with_it(tmp_path, monkeypatch):
    p = LocalPlamo()
    monkeypatch.setattr(offline, "PLAMO", p)
    monkeypatch.setattr(LocalPlamo, "installed", staticmethod(lambda: True))

    async def run(cfg, http, usage):
        async def ensure():
            p.url, p.key = cfg["providers"]["custom"]["base_url"], cfg.key("custom")
        p.ensure = ensure
        t = Translator(cfg, http, usage)
        assert not t.compares
        return await t.translate(["おはよう", "ございます"], [], "ja")

    (zh, _), api = go(tmp_path, run, translate={"provider": "plamo"})
    assert zh == ["译：おはよう", "译：ございます"] and len(api.log) == 1


def test_no_japanese_mark_is_left_in_the_chinese():
    assert offline._drawn("凉快了呢ー。ランジュー") == "凉快了呢～。ランジュー"


def test_it_goes_on_from_the_first_half_of_a_sentence(tmp_path, monkeypatch):
    asked, answers = [], ["，并夺得冠军。", "", "想要夺冠。", "了。", "想要夺冠。"]

    async def request(http, name, method, url, headers, json, timeout):
        asked.append(json["prompt"].split("<|plamo:msg|>translation")[1])
        return {"choices": [{"text": answers.pop(0)}]}

    monkeypatch.setattr(offline, "request", request)
    cfg = Config(tmp_path / "c.json")
    cfg.update({"translate": {"provider": "custom", "models": {"custom": "plamo-translate"}}})
    before = [("こんにちは。", "你好。"), ("でもでも、この大会に", "不过不过 参加这场大赛……")]
    ask = lambda: asyncio.run(offline.translate(cfg, None, Usage(), ["出て優勝したいの！"], before, "ja", "", {}, 1))  # noqa: E731
    assert ask() == ["并夺得冠军。"]
    side = "<|plamo:tag|>{}<|plamo:key|>lang<|plamo:val|>{}<|plamo:msg|>"
    into, out = side.format("input", "ja"), side.format("output", "zh")
    assert asked == [f"{into}こんにちは。{out}你好。{into}でもでも、この大会に出て優勝したいの！{out}不过不过 参加这场大赛"]
    # Where the first half has said it all already, there is nothing to go on with, or too little, and the line is translated by itself.
    assert ask() == ask() == ["想要夺冠。"] and asked[-1] == f"{into}こんにちは。\nでもでも、この大会に{out}你好。\n不过不过 参加这场大赛……{into}出て優勝したいの！{out}"


def test_words_of_the_language_are_no_misheard_names(tmp_path, monkeypatch):
    """セーラー服 was put down as the uniform of ミア・テイラー."""
    text = lambda x: struct.pack("<Q", len(x.encode())) + x.encode()  # noqa: E731
    tokens = ["セーラー", "スタッフ", "の", "服"]
    (tmp_path / plamo.MODEL[0]).write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 3) + text("general.name") + struct.pack("<I", 8) + text("x")
                                            + text("some.numbers") + struct.pack("<IIQ3f", 9, 6, 3, 1, 2, 3)
                                            + text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, len(tokens)) + b"".join(map(text, tokens)))
    monkeypatch.setattr(plamo, "FOLDER", tmp_path)
    plamo.loanwords.cache_clear()
    asked = []

    async def ask(cfg, http, usage, texts, context, lang, about, names, begun=0):
        asked.append(names)
        return [None] * len(texts)

    monkeypatch.setattr(offline, "translate", ask)
    cfg = Config(tmp_path / "c.json")
    cfg.update({"translate": {"provider": "plamo"}})
    translator = Translator(cfg, None, Usage())
    translator.terms.list = [{"name": "ミア・テイラー", "nick": "ミアちゃん", "reading": "", "zh": "米娅·泰勒"}]
    for line in ("セーラー服みたい", "テイラァの服みたい"):
        asyncio.run(translator.translate([line], [], "ja"))
    plamo.loanwords.cache_clear()
    assert asked == [{}, {"テイラァ": "米娅·泰勒"}]
