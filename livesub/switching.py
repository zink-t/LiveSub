"""Changing to a model that is not on this computer yet: it is fetched first, and the settings change once it is there.
A model that the settings want already, because there were none before that worked, is fetched the same way. Until then
there are no subtitles, or untranslated ones.

Fetching has objects of its own, so that the models in use go on working, and it goes on when the page is closed.
"""
from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable

from .api import EngineError
from .asr import LocalWhisper
from .config import CLIS, Config, merge
from .plamo import LocalPlamo

log = logging.getLogger("livesub.switching")

GB = {"tiny": 0.1, "base": 0.2, "small": 0.5, "medium": 1.5, "distil-large-v3.5": 1.5, "large-v3-turbo": 1.6, "large-v3": 3, "plamo": 6}


def title(model: str) -> str:
    return "本地 PLaMo" if model == "plamo" else f"本地 Whisper {model}"


def after(cfg: Config, patch: dict) -> Config:
    """The settings as they would be."""
    new = copy.copy(cfg)
    new.data = copy.deepcopy(cfg.data)
    merge(new.data, patch)
    return new


def models(cfg: Config) -> list[str]:
    """The local models that these settings use."""
    asr, pen, out = cfg["asr"], cfg.translate_provider(), []
    if asr["provider"] == "local":
        out.append(asr["local_model"])
    if asr["second"] == "local" and pen not in ("none", "plamo") and not cfg.along():
        size = asr["local_model"]
        out.append(size if asr["provider"] != "local" else "large-v3-turbo" if size != "large-v3-turbo" else "large-v3")
    return out + (["plamo"] if pen == "plamo" else [])


def installed(model: str) -> bool:
    return LocalPlamo.installed() if model == "plamo" else LocalWhisper.installed(model)


def missing(cfg: Config, patch: dict) -> list[str]:
    """What this change would need and is not here."""
    now = models(cfg)
    return [m for m in models(after(cfg, patch)) if m not in now and not installed(m)]


def leaves(patch: dict, path: tuple = ()) -> set[tuple]:
    return set().union(*(leaves(v, (*path, k)) if isinstance(v, dict) else {(*path, k)} for k, v in patch.items()))


class Switching:
    """The changes that wait for a model. `apply` makes one, `tell` is called whenever there is something new to show."""

    def __init__(self, cfg: Config, apply: Callable, tell: Callable):
        self.cfg, self.apply, self.tell = cfg, apply, tell
        self.jobs: list[dict] = []
        self.fetches: dict[str, tuple] = {}  # by model: what fetches it, and the task

    @property
    def busy(self) -> bool:
        return any(not task.done() for _, task in self.fetches.values())

    def view(self) -> list[dict]:
        out = []
        for j in self.jobs:
            now = next((m for m in j["models"] if not installed(m)), j["models"][-1])
            by = self.fetches[now][0] if now in self.fetches else None
            out.append({"id": j["id"], "name": "、".join(map(title, j["models"])), "error": j["error"], "models": j["models"], "lacks": self.lacks(j),
                        "detail": by.detail if by else "", "progress": round(by.progress, 3) if by else 0})
        return out

    def forget(self, patch: dict) -> None:
        """The viewer has chosen something else in the meantime."""
        self.jobs = [j for j in self.jobs if not leaves(j["patch"]) & leaves(patch)]
        self._prune()

    def settle(self) -> None:
        """The settings have changed: what they no longer use need not be waited for."""
        now = models(self.cfg)
        self.jobs = [j for j in self.jobs if j["patch"] or j["models"][0] in now]
        self._prune()

    def lacks(self, job: dict) -> str:
        """What the viewer goes without until then, if this is for the settings as they are."""
        m, asr = job["models"][0], self.cfg["asr"]
        return "" if job["patch"] else "pen" if m == "plamo" else "ear" if asr["provider"] == "local" and asr["local_model"] == m else "second"

    def complete(self) -> None:
        """Fetches what the settings want and is not here."""
        waited = {m for j in self.jobs for m in j["models"] if not j["patch"]}
        for m in models(self.cfg):
            if m not in waited and not installed(m):
                self.start({}, [m])
        for j in list(self.jobs):
            if j["error"] and not j["patch"]:
                self.retry(j["id"])

    def adopt(self, before: dict | None) -> dict | None:
        """The guide is done. Returns the settings to go back to until everything is here, if there were some that worked."""
        needs = [m for m in models(self.cfg) if not installed(m)]
        if not needs or not before or not all(map(installed, models(after(self.cfg, before)))):
            self.complete()
            return None
        chosen = {job: {k: copy.deepcopy(self.cfg[job][k]) for k in part if k in self.cfg[job]} for job, part in before.items() if job in ("asr", "translate")}
        return {"back": before, "chosen": chosen, "needs": needs}

    def cancel(self, job: int) -> None:
        self.jobs = [j for j in self.jobs if j["id"] != job]
        self._prune()
        self.tell()

    def _prune(self) -> None:
        wanted = {m for j in self.jobs for m in j["models"]}
        for m, (by, _) in self.fetches.items():
            if m == "plamo" and m not in wanted:
                by.wanted = False  # the others cannot be stopped halfway, and are there for the next time

    def start(self, patch: dict, needs: list[str]) -> None:
        self.forget(patch)
        self.count = getattr(self, "count", 0) + 1
        job = {"id": self.count, "patch": patch, "models": needs, "error": ""}
        self.jobs.append(job)
        job["task"] = asyncio.create_task(self._wait(job))
        self.tell()

    def retry(self, job: int) -> None:
        for j in self.jobs:
            if j["id"] == job and j["error"]:
                j["error"] = ""
                j["task"] = asyncio.create_task(self._wait(j))
        self.tell()

    async def _wait(self, job: dict) -> None:
        try:
            for m in job["models"]:
                await self._fetch(m)
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, EngineError):
                log.exception("fetching a model failed")
            job["error"] = str(e) or "下载失败，请重试"
            self.tell()
            return
        if job not in self.jobs:
            return
        lacked = self.lacks(job)
        self.jobs.remove(job)
        patch = job["patch"]
        new = after(self.cfg, patch)
        if new["translate"]["provider"] == "along" and new["asr"]["provider"] not in CLIS:  # chosen while this was being fetched
            patch = {**patch, "translate": {"provider": self.cfg["asr"]["provider"]}}
        await self.apply(patch, "、".join(map(title, job["models"])), lacked)

    async def _fetch(self, model: str) -> None:
        if installed(model):
            return
        by, task = self.fetches.get(model, (None, None))
        if not task or task.done():
            by = LocalPlamo() if model == "plamo" else LocalWhisper()
            loop = asyncio.get_running_loop()
            by.listeners.append(lambda: loop.is_closed() or loop.call_soon_threadsafe(self.tell))
            task = asyncio.ensure_future(loop.run_in_executor(by.pool, self._plamo if model == "plamo" else by._fetch, by if model == "plamo" else model))
            self.fetches[model] = by, task
        if model == "plamo":
            by.wanted = True
        await asyncio.shield(task)

    @staticmethod
    def _plamo(by: LocalPlamo) -> None:
        by.wanted = True
        by._check()
        by._fetch()
