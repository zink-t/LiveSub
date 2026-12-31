"""Run by Chrome through native messaging: makes sure the server is up and says where it listens."""
from __future__ import annotations

import http.client
import json
import os
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from . import logs
from .config import LOG_FILE, RUNTIME, STATE_FILE

START_WITHIN = 60  # seconds; the first start after installing is slow because nothing is cached yet


def running() -> int | None:
    """The port of the server that is already up, if there is one. One from before an update is ended."""
    try:
        state = json.loads(STATE_FILE.read_text("utf-8"))
        port = int(state["port"])
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        c.request("GET", "/api/ping")
        answer = json.loads(c.getresponse().read())
        if answer.get("app") != "livesub":
            return None
        if answer.get("version") != __version__:
            os.kill(int(state["pid"]), signal.SIGTERM)
            STATE_FILE.unlink(missing_ok=True)
            return None
        return port
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return None


def launch(mode: str = "wb") -> subprocess.Popen:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    # Without leaving Chrome's job object the server would be killed together with this process.
    quiet, own_job = getattr(subprocess, "CREATE_NO_WINDOW", 0), getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    with open(logs.fresh() if mode == "wb" else LOG_FILE, mode) as out:
        for flags in (quiet | own_job, quiet):
            try:
                return subprocess.Popen(
                    [sys.executable, "-m", "livesub"], cwd=Path(__file__).parent.parent, creationflags=flags,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                )
            except PermissionError:
                if flags == quiet:
                    raise
    raise AssertionError


def ensure() -> int:
    port = running()
    if port:
        return port
    proc = launch()
    t0 = time.time()
    while time.time() - t0 < START_WITHIN:
        port = running()
        if port:
            return port
        if proc.poll():
            break
        if proc.poll() == 0:  # another server holds the lock: it is starting, or just about to end
            time.sleep(1)
            if not running():
                proc = launch("ab")
        time.sleep(0.1)
    tail = LOG_FILE.read_text("utf-8", "replace").strip().splitlines()[-3:]
    raise RuntimeError("\n".join(tail) or "后端启动超时")


def main() -> None:
    size = sys.stdin.buffer.read(4)
    if len(size) < 4:
        return
    sys.stdin.buffer.read(struct.unpack("=I", size)[0])  # there is only one request: "start"
    try:
        reply = {"port": ensure()}
    except Exception as e:  # noqa: BLE001 - whatever went wrong has to reach the page
        reply = {"error": str(e) or type(e).__name__}
    data = json.dumps(reply).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
