"""The way Chrome starts the backend, and who may talk to it."""
import asyncio
import json
import os
import struct
import subprocess
import sys
import types
import urllib.error
import urllib.request

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import server
from livesub.config import Config
from livesub.server import EXTENSION_ORIGIN, App


def start(home):
    """What Chrome does: runs the host, sends one message, reads one answer."""
    msg = b'{"cmd":"start"}'
    out = subprocess.run([sys.executable, "-m", "livesub.host"], input=struct.pack("=I", len(msg)) + msg, capture_output=True,
                         env={**os.environ, "LIVESUB_HOME": str(home)}, timeout=60).stdout
    assert struct.unpack("=I", out[:4])[0] == len(out) - 4
    return json.loads(out[4:])


def test_host_starts_one_server_and_finds_it_again(tmp_path):
    home = tmp_path / "主页 home"
    first = start(home)
    pid = json.loads((home / "server.json").read_text("utf-8"))["pid"]
    try:
        assert first["port"] and start(home) == first
        with urllib.request.urlopen(f"http://127.0.0.1:{first['port']}/api/ping") as r:
            assert json.load(r)["app"] == "livesub"
    finally:
        os.kill(pid, 9)


OLD = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"app":"livesub","version":"1.0"}')
s = HTTPServer(("127.0.0.1", 0), H)
open(sys.argv[1], "w").write(json.dumps({"port": s.server_port, "pid": os.getpid()}))
print("up", flush=True)
s.serve_forever()
"""


def test_host_replaces_a_server_from_before_an_update(tmp_path):
    old = subprocess.Popen([sys.executable, "-c", OLD, str(tmp_path / "server.json")], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    old.stdout.readline()
    before = json.loads((tmp_path / "server.json").read_text("utf-8"))
    after = start(tmp_path)
    now = json.loads((tmp_path / "server.json").read_text("utf-8"))
    try:
        assert after["port"] == now["port"] != before["port"] and now["pid"] != before["pid"]
        old.wait(5)
    finally:
        os.kill(now["pid"], 9)


def test_all_parts_carry_the_same_version():
    from pathlib import Path

    from livesub import __version__

    extension = Path(server.__file__).parent.parent / "extension"
    assert json.loads((extension / "manifest.json").read_text("utf-8"))["version"] == __version__
    assert f"const VERSION = '{__version__}';" in (extension / "backend.js").read_text("utf-8")


def test_host_reports_why_the_server_did_not_start(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "server.lock").mkdir()  # cannot be opened as a file
    assert "server.lock" in start(home)["error"]


@pytest.mark.parametrize("headers,status", [
    ({"Origin": EXTENSION_ORIGIN}, 200),
    ({}, 200),
    ({"Origin": "https://evil.example"}, 403),
    ({"Origin": "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}, 403),
    ({"Host": "evil.example"}, 403),
])
def test_only_the_extension_may_ask(monkeypatch, tmp_path, headers, status):
    monkeypatch.setattr(server, "clean_cache", lambda: None)
    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "config.json"))

    async def ask():
        async with TestClient(TestServer(App().build())) as c:
            return (await c.get("/api/config", headers=headers)).status

    assert asyncio.run(ask()) == status


def test_the_server_ends_without_a_player_page(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "IDLE_EXIT", 1.5)

    class Fake:
        clients, session, at_work = {1}, None, staticmethod(lambda: False)

    async def run():
        task = asyncio.create_task(server.until_idle(Fake))
        await asyncio.sleep(2.5)
        assert not task.done()
        Fake.clients = set()
        await asyncio.wait_for(task, 4)

    asyncio.run(run())


def test_the_graphics_card_is_named(monkeypatch):
    from conftest import graphics_card
    from livesub import server

    def says(text):
        monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=text))
        return graphics_card()

    assert says("NVIDIA GeForce RTX 3080 Ti, 12288\nNVIDIA T400, 2048\n") == {"name": "NVIDIA GeForce RTX 3080 Ti", "gb": 12}
    assert says("") is None and says("NVIDIA-SMI has failed, sorry\n") is None

    def missing(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(server.subprocess, "run", missing)
    assert graphics_card() is None
