"""Which knowledge file a programme is watched with: what the viewer said about it, or about its channel.

The words of a title are a poor guide, so the player asks when a video is opened. What it is told about a channel is kept, as a mark from
which the name of the channel cannot be read. What is said about a page is only remembered until the program ends.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time

from .config import Config

log = logging.getLogger("livesub.choice")
KEEP = 1000  # channels
NONE = "off"  # no file at all, as in the settings


def _mark(channel: str) -> str:
    return hashlib.sha256(channel.encode()).hexdigest()[:16]


class Choices:
    def __init__(self, cfg: Config):
        self.file = cfg.path.with_name("channels.json")
        self.rows = self._read()  # mark of a channel -> what was said about it
        self.pages: dict[str, str | None] = {}  # address -> what was chosen there, or None if the question was put away

    def of(self, channel: str) -> dict | None:
        """What was said about a channel: {name, every, at}. `every`: it shows all sorts of things, and the viewer wants to be asked each time."""
        return self.rows.get(_mark(channel)) if channel else None

    def keep(self, channel: str, name: str, every: bool) -> None:
        if not channel:
            return
        rows = self.rows | {_mark(channel): {"name": name, "every": every, "at": time.time()}}
        self.rows = dict(sorted(rows.items(), key=lambda x: x[1]["at"])[-KEEP:])
        try:
            self.file.write_text(json.dumps(self.rows, ensure_ascii=False), "utf-8")
        except OSError as e:
            log.warning("cannot remember the channel: %s", e)

    def _read(self) -> dict[str, dict]:
        try:
            rows = json.loads(self.file.read_text("utf-8"))
            return {k: {"name": str(v["name"]), "every": bool(v.get("every")), "at": float(v.get("at") or 0)} for k, v in rows.items()}
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            return {}
