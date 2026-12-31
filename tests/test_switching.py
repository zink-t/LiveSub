"""Choosing a local model that is not on this computer yet."""
import asyncio
import json
import threading

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import switching
from livesub.api import EngineError, Usage
from livesub.asr import LocalWhisper, Recognizer
from livesub.config import Config
from livesub.plamo import PLAMO as PLAMO_IN_USE
from livesub.plamo import LocalPlamo
from livesub.server import EXTENSION_ORIGIN, App
from livesub.translate import Translator


@pytest.fixture
def disk(monkeypatch):
    """Which models are there, and a download that lasts until it is told to end."""
    class Disk:
        here, go, fail, begun = set(), threading.Event(), False, []

    d = Disk()
    d.here, d.go, d.begun = set(), threading.Event(), []

    def fetch(self, name="plamo"):
        d.begun.append(name)
        self._set("downloading", "1/2 MB", 0.5)
        assert d.go.wait(5)
        if d.fail:
            raise EngineError("网络不通")
        d.here.add(name)

    monkeypatch.setattr(LocalWhisper, "installed", classmethod(lambda cls, name: name in d.here))
    monkeypatch.setattr(LocalPlamo, "installed", staticmethod(lambda: "plamo" in d.here))
    monkeypatch.setattr(PLAMO_IN_USE, "installed", lambda: "plamo" in d.here)
    monkeypatch.setattr(LocalWhisper, "_fetch", fetch)
    monkeypatch.setattr(LocalPlamo, "_fetch", fetch)
    monkeypatch.setattr(LocalPlamo, "_check", lambda self: None)
    return d


def talk(tmp_path, monkeypatch, work):
    async def go():
        cfg = Config(tmp_path / "config.json")
        cfg.update({"asr": {"provider": "elevenlabs", "second": "off"}, "translate": {"provider": "deepseek"}})
        monkeypatch.setattr("livesub.server.Config", lambda: cfg)
        app = App()
        async with TestClient(TestServer(app.build())) as c:
            async def switch(**body):
                r = await c.post("/api/switch", json=body, headers={"Origin": EXTENSION_ORIGIN})
                assert r.status == 200, await r.text()
                return await r.json()

            async def save(patch):
                return await (await c.post("/api/config", json=patch, headers={"Origin": EXTENSION_ORIGIN})).json()

            await work(app, cfg, switch, save)

    asyncio.run(go())


async def until(true):
    for _ in range(200):
        if true():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("did not happen")


LARGE = {"asr": {"provider": "local", "local_model": "large-v3"}}
PLAMO = {"translate": {"provider": "plamo"}}


def test_it_asks_first_and_changes_once_the_model_is_there(disk, tmp_path, monkeypatch):
    async def work(app, cfg, switch, save):
        assert (await switch(patch=LARGE))["missing"] == [{"name": "本地 Whisper large-v3", "gb": 3}]
        assert not disk.begun and cfg["asr"]["provider"] == "elevenlabs", "nothing without the viewer's yes"
        await switch(patch=LARGE, download=True)
        await until(lambda: disk.begun and app.switching.view()[0]["progress"] == 0.5)
        view = await save({"ui": {"size": 7}, "sync": {"mode": "near"}})
        assert view["config"]["asr"]["provider"] == "elevenlabs" and view["switching"] and app.switching.busy
        disk.go.set()
        await until(lambda: cfg["asr"]["provider"] == "local")
        assert not app.switching.view() and cfg["sync"]["mode"] == "near" and cfg["translate"]["provider"] == "deepseek"

    talk(tmp_path, monkeypatch, work)


def test_a_model_that_is_there_is_used_at_once(disk, tmp_path, monkeypatch):
    disk.here |= {"large-v3"}

    async def work(app, cfg, switch, save):
        assert "missing" not in await switch(patch=LARGE) and cfg["asr"]["provider"] == "local" and not disk.begun
        # Heard a second time by the other size, which is not there.
        assert (await switch(patch={"asr": {"second": "local"}}))["missing"][0]["name"].endswith("large-v3-turbo")

    talk(tmp_path, monkeypatch, work)


@pytest.mark.parametrize("how", ["cancel", "another engine"])
def test_a_change_of_mind_holds(disk, tmp_path, monkeypatch, how):
    async def work(app, cfg, switch, save):
        await switch(patch=LARGE, download=True)
        await until(lambda: disk.begun)
        if how == "cancel":
            await switch(cancel=app.switching.view()[0]["id"])
        else:
            await save({"asr": {"provider": "gemini"}})
        assert not app.switching.view()
        disk.go.set()
        await until(lambda: not app.switching.busy)
        await asyncio.sleep(0.05)
        assert cfg["asr"]["provider"] == ("elevenlabs" if how == "cancel" else "gemini")

    talk(tmp_path, monkeypatch, work)


def test_a_failure_leaves_everything_and_can_be_tried_again(disk, tmp_path, monkeypatch):
    disk.fail = True
    disk.go.set()

    async def work(app, cfg, switch, save):
        await switch(patch=PLAMO, download=True)
        await until(lambda: app.switching.view()[0]["error"])
        assert app.switching.view()[0]["error"] == "网络不通" and cfg["translate"]["provider"] == "deepseek"
        disk.fail = False
        await switch(retry=app.switching.view()[0]["id"])
        await until(lambda: cfg["translate"]["provider"] == "plamo")

    talk(tmp_path, monkeypatch, work)


def test_both_kinds_can_wait_at_the_same_time(disk, tmp_path, monkeypatch):
    async def work(app, cfg, switch, save):
        await switch(patch=LARGE, download=True)
        await switch(patch=PLAMO, download=True)
        await until(lambda: len(disk.begun) == 2)
        await save({"asr": {"provider": "codex"}, "translate": {"models": {"deepseek": "x"}}})
        assert [j["name"] for j in app.switching.view()] == ["本地 PLaMo"]
        disk.go.set()
        await until(lambda: cfg["translate"]["provider"] == "plamo")
        assert cfg["asr"]["provider"] == "codex"

    talk(tmp_path, monkeypatch, work)


def test_translating_goes_on_when_the_one_that_did_both_is_replaced(disk, tmp_path, monkeypatch):
    async def work(app, cfg, switch, save):
        await switch(patch=LARGE, download=True)
        cfg.update({"asr": {"provider": "codex"}, "translate": {"provider": "along"}})
        disk.go.set()
        await until(lambda: cfg["asr"]["provider"] == "local")
        assert cfg["translate"]["provider"] == "codex"

    talk(tmp_path, monkeypatch, work)


def test_other_settings_never_ask(disk, tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.update(LARGE)
    assert switching.missing(cfg, {"asr": {"language": "ja"}}) == []


def test_after_the_first_guide_the_chosen_model_is_fetched(disk, tmp_path, monkeypatch):
    async def work(app, cfg, switch, save):
        await save({**LARGE, **PLAMO})
        await switch(adopt=None)
        await until(lambda: len(disk.begun) == 2)
        await switch(adopt=None)  # nothing is fetched twice
        assert [j["lacks"] for j in app.switching.view()] == ["ear", "pen"] and len(disk.begun) == 2
        assert Recognizer(cfg, None, Usage()).absent and Translator(cfg, None, Usage()).provider == "none"
        disk.go.set()
        await until(lambda: not app.switching.view())
        assert not Recognizer(cfg, None, Usage()).absent and Translator(cfg, None, Usage()).provider == "plamo"

    talk(tmp_path, monkeypatch, work)


def test_what_is_no_longer_chosen_is_not_waited_for(disk, tmp_path, monkeypatch):
    async def work(app, cfg, switch, save):
        await save({**LARGE, **PLAMO})
        await switch(adopt=None)
        await save({"asr": {"provider": "codex"}})
        assert [j["lacks"] for j in app.switching.view()] == ["pen"]
        disk.go.set()
        await until(lambda: not app.switching.busy)

    talk(tmp_path, monkeypatch, work)


def test_after_a_later_guide_the_old_engines_go_on(disk, tmp_path, monkeypatch):
    async def work(app, cfg, switch, save):
        before = {"asr": {k: v for k, v in cfg["asr"].items() if k != "language"}, "translate": dict(cfg["translate"])}
        before = json.loads(json.dumps(before))
        await save({"asr": {**LARGE["asr"], "language": "ja"}, "translate": {"provider": "agy"}})
        view = await switch(adopt=before)
        assert view["config"]["asr"]["provider"] == "elevenlabs" and view["config"]["translate"]["provider"] == "deepseek"
        assert view["config"]["asr"]["language"] == "ja" and view["switching"][0]["lacks"] == ""
        disk.go.set()
        await until(lambda: cfg["asr"]["provider"] == "local")
        assert cfg["translate"]["provider"] == "agy" and not app.switching.view()

    talk(tmp_path, monkeypatch, work)


@pytest.mark.parametrize("pen, then", [("codex", "along"), ("agy", "along"), ("same", "along"), ("deepseek", "deepseek"), ("none", "none")])
def test_a_subscription_that_hears_translates_in_one_step(disk, tmp_path, monkeypatch, pen, then):
    async def work(app, cfg, switch, save):
        view = await save({"asr": {"provider": "agy"}, "translate": {"provider": pen}})
        assert view["config"]["translate"]["provider"] == then
        view = await save({"asr": {"provider": "openai"}, "translate": {"provider": "agy"}})
        assert view["config"]["translate"]["provider"] == "agy"

    talk(tmp_path, monkeypatch, work)
