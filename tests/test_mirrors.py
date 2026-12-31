"""Downloads from whichever site answers."""
import hashlib
import http.server
import threading
import time
from time import sleep as nap  # the tests shorten the other one

import pytest

from livesub import asr, mirrors
from livesub.api import EngineError

DATA = bytes(range(256)) * 8000
SUM = hashlib.sha256(DATA).hexdigest()


class Site:
    """Sends `data`: all of it, or only `most` bytes at a time. `down` answers with an error, `mute` not at all."""

    def __init__(self, data=DATA, most=None, down=False, mute=0.0, pause=0.0):
        self.asked, site = [], self

        class Page(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                span = self.headers.get("Range")
                probe = span == "bytes=0-0"
                if not probe:
                    site.asked.append(span)
                nap(mute)
                if down:
                    return self.send_error(503)
                begin = int(span[6:].split("-")[0]) if span else 0
                part = data[begin:begin + (1 if probe else most or len(data))]
                self.send_response(206 if span else 200)
                self.send_header("Content-Length", str(1 if probe else len(data) - begin))
                self.end_headers()
                try:
                    for i in range(0, len(part), 1 << 16):
                        self.wfile.write(part[i:i + (1 << 16)])
                        nap(0 if probe else pause)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/model.bin"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(mirrors, "_answers", {})
    monkeypatch.setattr(mirrors, "ANSWER", 0.6)
    monkeypatch.setattr(mirrors.time, "sleep", lambda s, wait=nap: wait(min(s, 0.05)))


def get(tmp_path, *sites, **more):
    path = tmp_path / "model.bin"
    mirrors.fetch([s.url for s in sites], path, len(DATA), SUM, **more)
    assert path.read_bytes() == DATA and [x.name for x in tmp_path.iterdir()] == ["model.bin"]


def test_the_usual_site_is_used_while_it_answers(tmp_path):
    first, second = Site(), Site()
    get(tmp_path, first, second)
    assert first.asked == [None] and not second.asked


@pytest.mark.parametrize("trouble", [{"down": True}, {"mute": 3.0}])
def test_a_mirror_stands_in(tmp_path, trouble):
    first, second = Site(**trouble), Site()
    t = time.monotonic()
    get(tmp_path, first, second)
    assert not first.asked and second.asked == [None] and time.monotonic() - t < 2


def test_another_site_carries_on_where_one_broke_off(tmp_path):
    first, second = Site(most=700_000), Site()
    get(tmp_path, first, second)
    assert first.asked == [None] and second.asked == ["bytes=700000-"]


def test_a_slow_site_is_left_and_nothing_lost(tmp_path, monkeypatch):
    monkeypatch.setattr(mirrors, "LOOK", 0.2)
    monkeypatch.setattr(mirrors, "SLOW", 10**8)
    first, second = Site(pause=0.05), Site()
    get(tmp_path, first, second)
    assert len(first.asked) == 1 and int(second.asked[0][6:-1]) > 0


def test_what_a_mirror_sends_has_to_be_the_same(tmp_path):
    first, second, third = Site(down=True), Site(data=DATA[::-1]), Site()
    get(tmp_path, first, second, third)
    assert second.asked == [None] and third.asked == [None]
    with pytest.raises(ValueError):
        mirrors.fetch([second.url], tmp_path / "other.bin", len(DATA), SUM)
    assert not (tmp_path / "other.bin").exists()


def test_no_site_at_all(tmp_path, monkeypatch):
    with pytest.raises(OSError):
        get(tmp_path, Site(down=True), Site(down=True))


def test_it_can_be_stopped(tmp_path):
    def stop():
        raise EngineError("x")
    with pytest.raises(EngineError):
        get(tmp_path, Site(), go_on=stop)


def test_every_model_that_is_offered_has_mirrors():
    for name in asr.LOCAL_MODELS:
        files = dict((f[0], f) for f in mirrors.WHISPER[asr.LocalWhisper.repo(name)][1])
        assert {"config.json", "model.bin", "tokenizer.json"} <= set(files) and all(len(f[2]) == 64 for f in files.values())


def test_a_whisper_model_from_a_mirror(tmp_path, monkeypatch):
    site = Site()
    monkeypatch.setattr(asr, "MODELS_DIR", tmp_path)
    monkeypatch.setitem(asr.WHISPER, asr.LocalWhisper.repo("tiny"), ("state", (("config.json", len(DATA), SUM), ("model.bin", len(DATA), SUM))))
    monkeypatch.setattr(asr, "hugging_face", lambda repo, revision, file: [site.url])
    w = asr.LocalWhisper()
    told = []
    w.listeners.append(lambda: told.append(w.progress))
    folder = w._fetch("tiny")
    assert w.installed("tiny") and w._fetch("tiny") == folder and len(site.asked) == 2 and told == sorted(told)


@pytest.mark.parametrize("speeds, asked, order", [
    ([5e6], 1, ["pypi.org"]),  # nobody else is asked
    ([0, 1e6, 3e6, 0, 2e6, 1e5], 2, ["mirrors.aliyun.com", "mirrors.cloud.tencent.com", "pypi.tuna.tsinghua.edu.cn"]),
    ([5e5, 6e5, 0, 0, 0, 0], 2, ["pypi.org", "pypi.tuna.tsinghua.edu.cn"]),  # a slow line, on which a mirror is no better
    ([0] * 6, 2, ["pypi.org", "pypi.tuna.tsinghua.edu.cn", "mirrors.aliyun.com"])])
def test_where_packages_come_from(monkeypatch, speeds, asked, order):
    known, rounds = dict(zip((s[0] for s in (mirrors.PYPI, *mirrors.CHINA)), speeds)), []
    monkeypatch.setattr(mirrors, "_chosen_by_user", lambda: False)
    monkeypatch.setattr(mirrors, "_speeds", lambda sites: rounds.append(1) or {s[0]: known[s[0]] for s in sites})
    assert [mirrors._site(x) for x in mirrors.package_sites()] == order and len(rounds) == asked


def test_the_users_own_site_for_packages_stays(monkeypatch):
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.org/simple")
    monkeypatch.setattr(mirrors, "_speeds", lambda sites: 1 / 0)
    assert mirrors.package_sites() == []
