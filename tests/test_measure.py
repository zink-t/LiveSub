"""How fast the computer and the connection are is found out before anything is played."""
import asyncio

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from livesub import measure
from livesub.config import Config
from livesub.pace import Memory


def test_all_services_are_asked_even_without_a_key(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "ELEVENLABS_API_KEY", "ELEVENLABS_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY", "GEMINI_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg = Config(tmp_path / "c.json")
    assert set(measure.services(cfg)) == {"openai", "elevenlabs", "deepseek", "gemini"}


def test_a_service_that_does_not_answer_is_named_until_it_does(tmp_path, monkeypatch):
    cfg, memory, away = Config(tmp_path / "c.json"), Memory(tmp_path / "pace.json"), {"openai", "gemini"}
    cfg.data["providers"]["gemini"]["base_url"] = "https://relay.example.com/v1"

    async def reach(http, url):
        return None if next(k for k, v in measure.services(cfg).items() if v == url) in away else 0.2

    monkeypatch.setattr(measure, "reach", reach)
    asyncio.run(measure.network(None, cfg, memory))
    assert memory.view()["lost"] == ["codex", "gemini", "openai"]  # agy does not go by way of the relay
    assert set(memory.view()["trip"]) == {"deepseek", "elevenlabs"}
    away.clear()
    asyncio.run(measure.network(None, cfg, memory))
    assert memory.view()["lost"] == [] and "openai" in memory.view()["trip"]


def test_one_failure_is_not_the_end(tmp_path):
    asked = []

    async def play():
        async def answer(request):
            asked.append(1)
            if len(asked) == 2:
                request.transport.close()
            return web.Response()

        app = web.Application()
        app.router.add_get("/v1", answer)
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            return await measure.reach(http, str(server.make_url("/v1")))

    assert asyncio.run(play()) and len(asked) >= 6


def test_the_way_there_and_back_is_timed_without_a_key(tmp_path, monkeypatch):
    asked = []

    async def play():
        async def answer(request):
            asked.append(dict(request.headers))
            await asyncio.sleep(0.05)
            return web.Response(status=401)

        app = web.Application()
        app.router.add_get("/v1", answer)
        memory = Memory(tmp_path / "pace.json")
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            monkeypatch.setattr(measure, "services", lambda cfg: {"openai": str(server.make_url("/v1")), "gemini": "http://127.0.0.1:9/"})
            await measure.network(http, None, memory)
        return memory

    memory = asyncio.run(play())
    assert 0.04 < memory.probes["openai"] < 0.5 and "gemini" not in memory.probes and memory.probed
    assert len(asked) == 5 and not any("Authorization" in h for h in asked)
