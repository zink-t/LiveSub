"""Which model of which subscription writes files about topics and finds videos, as the viewer chose it."""
import asyncio

import pytest

from livesub import cli
from livesub.api import EngineError
from livesub.config import Config
from livesub.thinker import Thinker

MODELS = {"codex": [cli.Model("gpt-7-luna", False, ("medium", "high")), cli.Model("gpt-7-astra", True, ("low", "medium", "high", "max"))],
          "agy": [cli.Model("gemini-helium", True, ("low", "medium", "high")), cli.Model("gemini-4-hydrogen", True, ()), cli.Model("other-1", False, ("low",))]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    signed = {"codex", "agy"}

    async def look(name):
        return {"installed": True, "signed": name in signed}

    async def models(name):
        await cli.ready(name)
        return MODELS[name]

    monkeypatch.setattr(cli, "look", look)
    monkeypatch.setattr(cli, "models", models)
    cfg = Config(tmp_path / "c.json")
    return cfg, signed


def ask(cfg, job="make"):
    t = Thinker(cfg, job)
    return asyncio.run(t.pick())


def test_without_a_choice_it_is_the_dearest_model_of_the_account_in_use(world):
    cfg, signed = world
    assert ask(cfg) == ask(cfg, "find") == ("codex", "gpt-7-astra", "medium")
    cfg.update({"translate": {"provider": "agy"}})
    assert ask(cfg) == ("agy", "gemini-helium", "medium")
    signed.remove("agy")
    assert ask(cfg) == ("codex", "gpt-7-astra", "medium")
    signed.clear()
    with pytest.raises(EngineError, match="登录"):
        ask(cfg)


def test_what_the_viewer_chooses_counts_for_that_job_only(world):
    cfg, signed = world
    cfg.update({"make_model": "agy/gemini-helium", "make_effort": "max", "find_model": "codex/gpt-7-luna", "find_effort": "low"})
    assert ask(cfg) == ("agy", "gemini-helium", "high"), "the nearest that this model has"
    assert ask(cfg, "find") == ("codex", "gpt-7-luna", "medium")
    cfg.update({"make_model": "codex/gone"})
    assert ask(cfg)[:2] == ("codex", "gpt-7-astra"), "the maker has taken it back"
    signed.remove("codex")
    with pytest.raises(EngineError, match="OpenAI 订阅：尚未登录") as e:  # and not with the other account, which was not asked for
        ask(cfg)
    assert e.value.fatal


def test_what_there_is_to_choose_from(world):
    cfg, signed = world

    def offers():
        return asyncio.run(Thinker(cfg, "make").offers())

    x = offers()
    assert x["offers"] == [{"who": "codex", "signed": True, "models": ["gpt-7-luna", "gpt-7-astra"]}, {"who": "agy", "signed": True, "models": ["gemini-helium", "gemini-4-hydrogen"]}]
    assert (x["model"], x["auto"], x["efforts"], x["effort"], x["usual"]) == ("", "codex/gpt-7-astra", ("low", "medium", "high", "max"), "medium", "medium")
    cfg.update({"make_model": "agy/gemini-helium", "make_effort": "high"})
    x = offers()
    assert (x["model"], x["efforts"], x["effort"], x["usual"]) == ("agy/gemini-helium", ("low", "medium", "high"), "high", "medium")
    signed.remove("agy")
    x = offers()
    assert x["offers"][1] == {"who": "agy", "signed": False, "models": []} and (x["model"], x["auto"]) == ("", "codex/gpt-7-astra")
    signed.clear()
    x = offers()
    assert (x["auto"], x["efforts"], x["effort"]) == ("", [], "")
