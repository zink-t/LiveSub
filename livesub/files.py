"""Video files on the viewer's computer. Chrome does not tell the page where a file is that was dropped on it, so the page hands it
over piece by piece, as ffmpeg asks for it. Nothing is copied, and any part of a file of any size can be read at once."""
from __future__ import annotations

import asyncio
import itertools
import re
import struct
import uuid
from collections import OrderedDict

from aiohttp import web

from .api import EngineError

PIECE = 1 << 20  # bytes asked for at once
KEPT = 32  # pieces that stay at hand: pictures and sound often lie apart, and ffmpeg goes back and forth between them
PATIENCE = 45.0  # seconds to wait for a piece. A disk that sleeps takes some ten
LOST = "文件读取失败，请重新拖入以从断点继续"
HEAD = struct.Struct(">II")  # in front of a piece from the page: for which reader, and which piece


class LocalFile:
    """Reads one file through the page."""

    numbers = itertools.count(1)

    def __init__(self, file: dict, ask, origin: str = ""):
        self.id = str(file.get("id") or "")[:400]  # by which the page knows it, the same whenever that file is dropped
        self.name = str(file.get("name") or "")[:300]
        size = file.get("size")
        if not self.id or not isinstance(size, int) or size <= 0:
            raise EngineError("文件为空或无法读取")
        self.size, self.ask, self.origin = size, ask, origin
        self.number, self.token = next(self.numbers), uuid.uuid4().hex
        self.pieces: OrderedDict[int, asyncio.Future] = OrderedDict()
        self.problem = ""  # why it cannot be read any more

    @property
    def stem(self) -> str:
        return re.sub(r"\.\w{1,5}$", "", self.name) or self.name

    @property
    def title(self) -> str:
        """The name if somebody chose it. One such as 20261230_1 says nothing about what it is."""
        name = self.stem
        return name if re.search(r"[^\W\d_]{2}", re.sub(r"^(?:IMG|VID|MVI?|DSC|PXL|REC|video|录屏|录制)(?![a-z])", "", name, flags=re.I)) else ""

    @property
    def url(self) -> str:
        """Where the server hands it out. The ending helps ffmpeg with a few old formats."""
        ending = re.search(r"\.\w{1,5}$", self.name, re.A)
        return f"{self.origin}/file/{self.token}/video{ending[0].lower() if ending else ''}"

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "size": self.size}

    def _call(self, n: int) -> None:
        self.ask({"type": "read", "file": self.id, "reader": self.number, "piece": n, "from": n * PIECE, "to": min(self.size, (n + 1) * PIECE)})

    def again(self) -> None:
        """Asks once more for what is still missing, because the page has connected anew."""
        for n, f in self.pieces.items():
            if not f.done():
                self._call(n)

    def _want(self, n: int) -> asyncio.Future | None:
        if n * PIECE >= self.size:
            return None
        if n in self.pieces:
            self.pieces.move_to_end(n)
            return self.pieces[n]
        while len(self.pieces) >= KEPT and (old := next((k for k, f in self.pieces.items() if f.done()), None)) is not None:
            del self.pieces[old]
        f = self.pieces[n] = asyncio.get_running_loop().create_future()
        self._call(n)
        return f

    def take(self, data: bytes) -> None:
        """A piece that the page has sent."""
        number, n = HEAD.unpack_from(data)
        f = self.pieces.get(n)
        if number == self.number and f and not f.done():
            if len(data) - HEAD.size == min(PIECE, self.size - n * PIECE):
                f.set_result(memoryview(data)[HEAD.size:])
            else:
                self.lose()

    def lose(self) -> None:
        """The page cannot read it: it was moved, changed or deleted."""
        self.problem = LOST
        for f in self.pieces.values():
            if not f.done():
                f.cancel()
        self.pieces.clear()

    async def _piece(self, n: int) -> memoryview:
        done, _ = await asyncio.wait({self._want(n)}, timeout=PATIENCE)
        if not done and not self.problem:
            self.lose()
        if self.problem:
            raise EOFError
        return done.pop().result()

    async def serve(self, request: web.Request) -> web.StreamResponse:
        """What ffmpeg gets."""
        asked = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("Range", ""))
        at, last = (int(asked[1]), min(int(asked[2] or self.size), self.size - 1)) if asked else (0, self.size - 1)
        if self.problem:
            raise web.HTTPGone()
        if at > last:
            raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range": f"bytes */{self.size}"})
        out = web.StreamResponse(status=206 if asked else 200, headers={"Accept-Ranges": "bytes", "Content-Type": "application/octet-stream", "Cache-Control": "no-store"})
        out.content_length = last + 1 - at
        if asked:
            out.headers["Content-Range"] = f"bytes {at}-{last}/{self.size}"
        await out.prepare(request)
        try:
            while at <= last:
                n = at // PIECE
                self._want(n)
                if (n + 1) * PIECE <= last:
                    self._want(n + 1)  # on its way while this one is handed over
                part = (await self._piece(n))[at - n * PIECE : last + 1 - n * PIECE]
                await out.write(part)
                at += len(part)
            await out.write_eof()
        except ConnectionError:
            pass  # ffmpeg wants another part
        except EOFError:
            if request.transport:
                request.transport.close()  # before the announced length is reached, so that it does not count as the end
        return out
