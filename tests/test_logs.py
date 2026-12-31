"""What is written down for finding mistakes, and what must never be in there."""
import asyncio
import io
import json
import logging
import os
import re

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import cli, host, logs
from livesub.config import Config
from livesub.server import App


@pytest.fixture
def files(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_FILE", tmp_path / "server.log")
    monkeypatch.setattr(logs, "RUNTIME", tmp_path)
    monkeypatch.setattr(logs, "_keys", set())
    return tmp_path


@pytest.mark.parametrize("said, left", [
    ("Incorrect API key provided: sk-proj-abcdEFGH1234567890xyz.", "Incorrect API key provided: …"),
    ("Authorization: Bearer abc.def-123456", "Authorization: … …"),
    ("https://generativelanguage.googleapis.com/v1/models?key=AIzaSyA1234567890&alt=sse", "https://generativelanguage.googleapis.com/v1/models?key=…&alt=sse"),
    ("https://r1.googlevideo.com/videoplayback/expire/1/ip/203.0.113.9/sig/AAABBB/itag/140", "https://r1.googlevideo.com/videoplayback/expire/1/ip/…/sig/…/itag/140"),
    ("https://x.example/live.m3u8?wsSecret=1a2b3c&ip=1.2.3.4&clip=7", "https://x.example/live.m3u8?wsSecret=…&ip=…&clip=7"),
    ("Logged in as somebody@example.com", "Logged in as …"),
    ("http://me:secret@127.0.0.1:7890", "http://127.0.0.1:7890"),
    (r"C:\Users\somebody\LiveSub\data and C:\\Users\\somebody\\x", r"C:\Users\…\LiveSub\data and C:\\Users\\…\\x"),
    ("opening https://www.youtube.com/watch?v=dQw4w9WgXcQ, 星組のライブ", "opening https://www.youtube.com/watch?v=dQw4w9WgXcQ, 星組のライブ"),
    ("translation failed: KeyError 'token'; 12 tokens: 5", "translation failed: KeyError 'token'; 12 tokens: 5"),
])
def test_what_is_taken_out(said, left):
    assert logs.clean(said) == left


def test_keys_of_any_shape_are_taken_out(files):
    cfg = Config(files / "config.json")
    cfg.update({"providers": {"custom": {"key": "my own words"}, "openai": {"key": "short"}}})
    logs.know(cfg)
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(logs.Clean("%(message)s"))
    logger = logging.Logger("x")
    logger.addHandler(handler)
    try:
        raise ValueError("refused: my own words")
    except ValueError:
        logger.exception("failed with %s", "my own words")
    assert "my own words" not in out.getvalue() and "ValueError: refused: …" in out.getvalue()


def test_the_last_starts_are_kept(files):
    for n in range(9):
        file = logs.fresh()
        assert not file.exists()
        file.write_text(f"start {n}", "utf-8")
        os.utime(file, (1.8e9 + n, 1.8e9 + n))
    assert [x.read_text("utf-8") for x in logs.earlier()] == [f"start {n}" for n in range(7, 2, -1)] and logs.STARTS == 6
    assert logs.fresh() == files / "server.log"


def test_a_long_record_is_cut_in_the_middle(files, monkeypatch):
    monkeypatch.setattr(logs, "MOST", 400)
    (files / "server.log").write_text("first\n" + "x" * 5000 + "\nlast", "utf-8")
    text = logs.collect(Config(files / "config.json"), {})
    assert "first" in text and "last" in text and "中间省略 4 KB" in text and text.count("x") < 500


def test_what_is_exported(files, monkeypatch):
    async def look(name):
        return {"installed": True, "signed": True, "version": "1", "note": "Logged in as somebody@example.com"}

    monkeypatch.setattr(cli, "look", look)
    (files / "server.log").write_text("12-30 10:00:00 I livesub.server: opening https://example.com/live\n", "utf-8")
    (files / "install.log").write_text("安装完成", "utf-8")

    async def play():
        app = App()
        app.cfg.update({"providers": {"openai": {"key": "sk-secret-secret-secret"}}, "prompts": {"instructions": "我写的要求"}})
        async with TestClient(TestServer(app.build())) as client:
            async with client.ws_connect("/ws") as ws:
                await ws.send_json({"type": "note", "text": "提示 没有声音"})
                r = await client.post("/api/log", json={"page": {"browser": "Chrome/150"}, "lines": ["10:00:01 页面出错 x", "key: AIzaSyA1234567890123"]})
                return (await r.json())["text"]

    text = asyncio.run(play())
    for x in ("版本：", "Chrome/150", "页面出错 x", "opening https://example.com/live", "安装完成", "5 字", '"openai": "saved"'):
        assert x in text, x
    for x in ("sk-secret", "somebody@", "我写的要求", "AIzaSy"):
        assert x not in text, x


def test_every_start_has_its_own_file(files, monkeypatch):
    monkeypatch.setattr(host, "LOG_FILE", files / "server.log")
    monkeypatch.setattr(host, "RUNTIME", files)
    monkeypatch.setattr(host.subprocess, "Popen", lambda *a, stdout, **k: stdout.write(b"started") or stdout)
    host.launch()
    host.launch("ab")
    assert (files / "server.log").read_bytes() == b"startedstarted"
    host.launch()
    assert (files / "server.log").read_bytes() == b"started" and len(logs.earlier()) == 1
