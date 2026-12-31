"""Who does the work that is asked for once and not for every line: writing a file about a topic ("make"), and finding the video of a page ("find").

The viewer may name a model of either subscription and how much thought it is to give. Otherwise it is the dearest model of the
account that is in use.
"""
from __future__ import annotations

import asyncio

from . import cli
from .api import EngineError
from .config import DEFAULTS, Config


class Thinker:
    def __init__(self, cfg: Config, job: str):
        self.cfg, self.job = cfg, job

    async def _signed(self) -> list[str]:
        """The subscriptions that can be asked, those in use first."""
        states = await asyncio.gather(*map(cli.look, cli.TOOLS))
        used = [self.cfg["asr"]["provider"], self.cfg.translate_provider()]
        return sorted((name for name, s in zip(cli.TOOLS, states) if s["signed"]), key=lambda x: x not in used)

    async def pick(self) -> tuple[str, str, str]:
        """The subscription, the model and the effort."""
        who, _, name = self.cfg[f"{self.job}_model"].partition("/")
        if who in cli.TOOLS and name:
            await cli.ready(who)
            model = next((m for m in await cli.thinkers(who) if m.name == name), None) or await cli.dearest(who)  # the maker may have taken it back
        elif signed := await self._signed():
            who, model = signed[0], await cli.dearest(signed[0])
        else:
            raise EngineError("请先登录 OpenAI 或 Gemini 订阅账号", True)
        return who, model.name, model.effort(self.cfg[f"{self.job}_effort"])

    async def offers(self) -> dict:
        """What there is to choose from, and what it is now. Asking for that takes nothing from the quota."""
        signed = await self._signed()

        async def rows(name: str) -> list[cli.Model]:
            try:
                return await cli.thinkers(name) if name in signed else []
            except EngineError:
                return []

        found = dict(zip(cli.TOOLS, await asyncio.gather(*map(rows, cli.TOOLS))))
        first = next((name for name in signed if found[name]), "")
        best = await cli.dearest(first) if first else None
        who, _, name = self.cfg[f"{self.job}_model"].partition("/")
        now = next((m for m in found.get(who, []) if m.name == name), None)
        chosen, usual = f"{who}/{name}" if now else "", DEFAULTS[f"{self.job}_effort"]
        now = now or best
        return {"offers": [{"who": k, "signed": k in signed, "models": [m.name for m in v]} for k, v in found.items()], "model": chosen,
                "auto": f"{first}/{best.name}" if best else "", "efforts": now and (now.efforts or [now.effort(usual)]) or [],
                "effort": now.effort(self.cfg[f"{self.job}_effort"]) if now else "", "usual": now.effort(usual) if now else ""}
