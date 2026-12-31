"""Which knowledge file a programme is watched with: guessed, chosen by the viewer, or remembered for the channel."""
import asyncio
from pathlib import Path
import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import knowledge, making, server
from livesub.api import EngineError, Usage
from livesub.choice import Choices
from livesub.config import Config
from livesub.server import App
from livesub.session import Session
from livesub.terms import Terms


@pytest.fixture(autouse=True)
def folder():
    knowledge.FOLDER.mkdir()
    for name, match in (("星组", "星組"), ("月组", "月組")):
        (knowledge.FOLDER / f"{name}.json").write_text(json.dumps({"name": name, "match": [match], "entries": [{"kind": "用语", "ja": f"{name}の言葉", "zh": name}]}, ensure_ascii=False), "utf-8")


def programme(cfg, choices, title, channel="ch", address=None):
    t = Terms(cfg, None, Usage())
    t.choices, t.address, t.channel, t.page, t.known = choices, address or title, channel, f"标题：{title}", True
    return t


def used(t):
    topic = t._choose()
    return topic and topic.name


def test_the_viewer_is_asked_once_for_a_channel(tmp_path):
    cfg = Config(tmp_path / "config.json")
    choices = Choices(cfg)
    t = programme(cfg, choices, "星組のラジオ")
    assert t.choice() == {"by": "", "name": "", "likely": "星组", "sure": True, "last": False, "ask": True, "channel": True, "kept": False}
    assert used(t) == "星组", "until there is an answer"
    before = t.key()
    t.pick("月组", True)
    assert used(t) == "月组" and t.key() != before and (t.choice()["by"], t.choice()["name"], t.choice()["ask"]) == ("you", "月组", False)
    # It is known again from then on, after this program was started anew as well, but nobody can read the name of the channel there.
    again = Choices(cfg)
    t = programme(cfg, again, "雑談")
    assert used(t) == "月组" and (t.choice()["by"], t.choice()["ask"]) == ("channel", False)
    assert "ch" not in json.loads((tmp_path / "channels.json").read_text("utf-8"))
    assert programme(cfg, again, "雑談", "another").choice()["ask"]
    t.pick("off", True)
    t = programme(cfg, again, "星組のラジオ 2")
    assert used(t) is None and t.choice()["name"] == "" and not t.choice()["ask"]
    with pytest.raises(EngineError):
        t.pick("没有这份", True)


def test_a_channel_with_all_sorts_of_programmes(tmp_path):
    cfg = Config(tmp_path / "config.json")
    choices = Choices(cfg)
    t = programme(cfg, choices, "雑談")
    assert used(t) is None and t.choice()["likely"] == ""
    t.pick("月组", False)
    assert used(t) == "月组" and used(programme(cfg, choices, "雑談")) == "月组", "the same page again"
    t = programme(cfg, choices, "雑談 2")
    assert used(t) is None and t.choice() == {"by": "", "name": "", "likely": "月组", "sure": False, "last": True, "ask": True, "channel": True, "kept": False}
    assert programme(cfg, choices, "星組のラジオ").choice()["likely"] == "星组", "the title says more than the last time"


def test_a_question_that_was_put_away(tmp_path):
    cfg = Config(tmp_path / "config.json")
    choices = Choices(cfg)
    t = programme(cfg, choices, "星組のラジオ")
    t.put_away()
    assert used(t) == "星组" and not t.choice()["ask"] and choices.of("ch") is None
    assert programme(cfg, choices, "星組のラジオ 2").choice()["ask"]


def test_where_nobody_is_known(tmp_path):
    """A file of the viewer, or a page that does not say whose it is."""
    cfg = Config(tmp_path / "config.json")
    choices = Choices(cfg)
    t = programme(cfg, choices, "雑談", "")
    assert not t.choice()["channel"]
    t.pick("月组", True)
    assert used(t) == "月组" and programme(cfg, choices, "雑談 2", "").choice()["ask"] and not choices.rows


def test_what_the_settings_say(tmp_path):
    cfg = Config(tmp_path / "config.json")
    choices = Choices(cfg)
    programme(cfg, choices, "雑談", "old").pick("月组", True)
    cfg.update({"knowledge": "星组", "knowledge_since": 9e9})
    t = programme(cfg, choices, "雑談 2", "old")
    assert used(t) == "星组" and (t.choice()["by"], t.choice()["name"], t.choice()["ask"]) == ("fixed", "星组", False), "the later word counts"
    cfg.update({"knowledge_since": 1.0})
    assert used(t) == "月组"
    cfg.update({"knowledge": "auto"})
    t = programme(cfg, choices, "星組のラジオ", "new")
    assert used(t) == "星组" and not t.choice()["ask"], "it is not asked, but can be changed"
    cfg.update({"knowledge": "ask"})
    assert t.choice()["ask"]
    for f in knowledge.FOLDER.glob("*.json"):
        f.unlink()
    assert not t.choice()["ask"], "there is nothing to choose from"


def test_nothing_is_written_while_the_viewer_is_being_asked(tmp_path, monkeypatch):
    async def play():
        cfg = Config(tmp_path / "config.json")
        cfg.update({"make_knowledge": True})
        m, ran = making.Maker(cfg), []
        monkeypatch.setattr(m, "_run", lambda *a, **k: ran.append(a))
        t = programme(cfg, Choices(cfg), "雑談")
        t.state = "ready"
        m.by_itself(t)
        assert not ran
        t.put_away()
        m.by_itself(t)
        assert len(ran) == 1
        t.pick("off", True)
        m.by_itself(t)
        assert len(ran) == 1, "the viewer wants none"

    asyncio.run(play())


def test_the_card_in_the_player(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "clean_cache", lambda: None)
    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "config.json"))
    told = []

    async def make(self, wanted, background, page, channel):
        told.append((wanted, background))
        self.then(knowledge.put({"name": "雪组", "match": ["まったく別"], "entries": [{"kind": "用语", "ja": "雪", "zh": "雪"}]})[0])
        self.state = "done"

    monkeypatch.setattr(making.Maker, "_make", make)

    async def play():
        app = App()
        async with TestClient(TestServer(app.build())) as c:
            post = lambda **b: c.post("/api/knowledge", json=b)  # noqa: E731
            assert (await post(pick="月组")).status == 400, "nothing is open"
            s = app.session = Session(app.cfg, app.http, lambda m: told.append(m), url="http://x/1", choices=app.choices, maker=app.maker)
            assert s.terms.choice() is None, "the page is not known yet"
            await s._inform(SimpleNamespace(about="标题：星組のラジオ", name="星組のラジオ", author="ch", poster="", is_live=True, category=""))
            assert told[-1]["type"] == "terms" and told[-1]["terms"]["choice"]["ask"]
            assert (await post(pick="月组", keep=True, sid="old")).status == 400
            assert (await post(pick="月组", keep=True, sid=s.id)).status == 200
            assert used(s.terms) == "月组" and s.background == (s.terms.key(), 0.0) and told[-1]["terms"]["choice"]["name"] == "月组"
            # None of them is right: a new one, for this programme.
            assert (await post(make=" ", here=True, keep=False, sid=s.id)).status == 400, "the page is not guessed from"
            r = await (await post(make="雪组", here=True, keep=False, sid=s.id)).json()
            assert r["here"] == s.id and r["state"] == "working"
            await app.maker.task
            assert used(s.terms) == "雪组" and app.choices.of("ch")["every"] and next(x for x in told if isinstance(x, tuple))[:2] == ("雪组", "")
            # A word in the settings is the latest one.
            await c.post("/api/config", json={"knowledge": "星组"})
            assert used(s.terms) == "星组" and app.cfg["knowledge_since"] > 0
            app.session = None

    asyncio.run(play())


def test_the_box_is_only_ticked_for_a_channel_that_was_kept(tmp_path):
    cfg = Config(tmp_path / "config.json")
    choices = Choices(cfg)
    t = programme(cfg, choices, "雑談")
    assert not t.choice()["kept"]
    t.pick("月组", True)
    assert t.choice()["kept"] and not programme(cfg, choices, "雑談 2").choice()["ask"]
    t.pick("月组", False)
    assert not t.choice()["kept"] and programme(cfg, choices, "雑談 3").choice()["ask"]
    page = (Path(__file__).parents[1] / "extension/pick.js").read_text("utf-8")
    assert "c.every" not in page and page.count("choice.kept") == 1 and "this.keep = c.kept" in page


def test_what_an_export_would_use_is_known_before_it_begins(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "clean_cache", lambda: None)
    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "config.json"))

    async def play():
        app = App()
        async with TestClient(TestServer(app.build())) as c:
            async def ask(name):
                r = await (await c.post("/api/choice", json={"id": name, "name": name, "size": 9})).json()
                return r["by"], r["name"] or r["likely"], r["sure"]

            assert await ask("星組 1.mp4") == ("", "星组", True)
            assert await ask("20261230_1.mp4") == ("", "", False)
            app.choices.pages["20261230_1.mp4"] = "月组"
            assert await ask("20261230_1.mp4") == ("you", "月组", False), "it was chosen while this was watched"
            await c.post("/api/config", json={"knowledge": "月组"})
            assert await ask("星組 1.mp4") == ("fixed", "月组", False)
            await c.post("/api/config", json={"knowledge": "off"})
            assert await ask("星組 1.mp4") == ("fixed", "", False)
            assert app.session is None

    asyncio.run(play())
