"""The web page goes on playing by itself, with the subtitles laid over it: only the sound is read, and its clock is found by what it plays."""
import asyncio
import base64
import re
import subprocess
from pathlib import Path

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import align, ffmpeg, session
from livesub.align import KEEP, RATE, Tape, find
from livesub.asr import Recognizer
from livesub.config import Config
from livesub.resolver import Source
from livesub.server import EXTENSION_ORIGIN, App
from livesub.session import Session
from livesub.translate import Translator

PAGE = Path(__file__).parent.parent / "extension"


async def until(check, most=20.0):
    for _ in range(int(most / 0.05)):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("it did not happen in time")


def speech(seconds, seed=1):
    """Something as uneven as a voice, at twice the rate."""
    rng = np.random.default_rng(seed)
    n = int(seconds * 2 * RATE)
    loud = np.repeat(rng.random(n // 1600 + 1) ** 3, 1600)[:n]
    return np.convolve(rng.normal(size=n), np.ones(6) / 6, "same") * loud * 0.4


def heard(sound, end, seconds=4.0, volume=1.0, noise=0.0):
    """What the page has played until that second, at its own quality."""
    last = round(end * RATE) * 2
    piece = sound[last - round(seconds * RATE) * 2 : last].reshape(-1, 2).mean(axis=1)
    return (piece + noise * np.random.default_rng(9).normal(size=len(piece)) * np.std(piece)) * volume


def taped(sound, start=0.0, size=1600):
    tape = Tape()
    for i in range(0, len(sound), size):
        tape.add(start + i / (2 * RATE), sound[i : i + size])
    return tape


@pytest.mark.parametrize("volume, noise", [(1, 0), (0.02, 0.3), (1, 0.8)])
def test_a_moment_is_found_by_its_sound(volume, noise):
    sound = speech(60)
    tape = taped(sound, start=1000)
    for end in (4.0, 33.3, 60.0):
        assert tape.when(heard(sound, end, volume=volume, noise=noise)) == pytest.approx(1000 + end, abs=0.01)


def test_what_is_not_there_or_cannot_be_told_is_not_found():
    sound = speech(40)
    tape = taped(sound)
    assert Tape().when(heard(sound, 20)) is None
    assert tape.when(heard(speech(40, seed=2), 20)) is None, "another programme"
    assert tape.when(np.zeros(4 * RATE)) is None, "silence"
    assert tape.when(heard(sound, 20, seconds=1)) is None, "too short"
    assert taped(np.tile(speech(10), 4)).when(heard(speech(10), 9)) is None, "music that is played again and again"
    assert find(sound[:100], sound[:4 * RATE]) is None


def test_a_gap_in_the_stream_does_not_move_what_comes_after_it():
    sound = speech(40)
    tape = taped(sound[: 20 * 2 * RATE])
    for i in range(20 * 2 * RATE, len(sound), 1600):
        tape.add(i / (2 * RATE) + 7, sound[i : i + 1600])
    assert tape.when(heard(sound, 15)) == pytest.approx(15, abs=0.01)
    assert tape.when(heard(sound, 30)) == pytest.approx(37, abs=0.01)


def test_only_the_last_minutes_are_kept():
    tape = Tape()
    for i in range(int(KEEP) + 100):
        tape.add(float(i), np.zeros(2 * RATE))
    assert KEEP <= len(tape.parts) <= KEEP + 2 and tape.parts[0][0] == 99
    tape.clear()
    assert tape.when(np.ones(4 * RATE)) is None


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """Some minutes of noise that never repeats itself."""
    path = tmp_path_factory.mktemp("video") / "v.mp4"
    subprocess.run([ffmpeg.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10", "-f", "lavfi", "-i", "anoisesrc=a=0.3:r=48000:c=pink:seed=5",
                    "-t", "400", "-c:v", "libx264", "-g", "20", "-c:a", "aac", str(path)], check=True)
    return path


def played(path, end, seconds=4.0):
    """What a web page sends that has just played this."""
    raw = subprocess.run([ffmpeg.FFMPEG, "-loglevel", "error", "-ss", str(end - seconds), "-t", str(seconds), "-i", str(path), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                         check=True, capture_output=True).stdout
    return raw


@pytest.fixture
def quiet(monkeypatch, tmp_path, video):
    """Engines that find nothing, and a page that leads to the video."""
    async def nothing(self, *a, **k):
        return []

    async def ready(self):
        pass

    monkeypatch.setattr(session, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(Config.__init__, "__defaults__", (tmp_path / "c.json",))
    monkeypatch.setattr(Recognizer, "transcribe", nothing)
    monkeypatch.setattr(Recognizer, "prepare", ready)
    monkeypatch.setattr(Translator, "prepare", ready)
    monkeypatch.setattr(session, "resolve", lambda *a: Source(title="t", is_live=False, via="test", urls=[str(video)]))


def test_only_the_sound_is_read_and_the_page_may_go_anywhere(quiet, video, tmp_path):
    async def main():
        s = Session(Config(tmp_path / "c.json"), None, lambda m: None, url="x", caps={}, aside=True)
        s.start()
        try:
            await until(lambda: s.playable > 12)
            st = s.status()
            assert st["aside"] and not s.segments, "there is no picture"
            assert await s.align(np.frombuffer(played(video, 9.0), "<i2") / 32768, 0) == pytest.approx(9, abs=0.05)
            s.seek(70)
            assert s.status()["epoch"] == 1
            s.on_playhead(70, 1)
            await until(lambda: s.edge > 82 and s.epoch == 1)
            assert await s.align(np.frombuffer(played(video, 78.0), "<i2") / 32768, 0) == pytest.approx(78, abs=0.05)
            assert await s.align(np.frombuffer(played(video, 9.0), "<i2") / 32768, 0) is None, "what was read before the jump has gone"
        finally:
            await s.close()

    asyncio.run(main())


def test_a_live_stream_is_not_read_on_when_the_page_has_gone(quiet, video, tmp_path, monkeypatch):
    monkeypatch.setattr(session, "PAGE_STOP", 0.0)
    monkeypatch.setattr(session, "resolve", lambda *a: Source(title="t", is_live=True, via="test", urls=[str(video)]))

    async def main():
        s = Session(Config(tmp_path / "c.json"), None, lambda m: None, url="x", caps={}, aside=True)
        s.start()
        try:
            await until(lambda: s.state == "ended")
            assert "原网页" in s.note
        finally:
            await s.close()

    asyncio.run(main())


def test_the_page_asks_the_backend_where_it_is(quiet, video):
    async def main():
        app = App()
        async with TestClient(TestServer(app.build()), headers={"Origin": EXTENSION_ORIGIN}) as http:
            async def ask(sid, end):
                body = {"sid": sid, "sound": base64.b64encode(played(video, end)).decode(), "patience": 0}
                async with http.post("/api/align", json=body) as r:
                    return r.status, await r.json()

            async with http.post("/api/open", json={"url": "https://example.com/watch", "caps": {}, "aside": True}) as r:
                assert r.status == 200, await r.text()
            s = app.session
            assert s.aside and s.quality == "360p", "the picture is not needed, so the smallest will do"
            await until(lambda: s.edge > 12)
            assert await ask(s.id, 10.0) == (200, {"t": pytest.approx(10, abs=0.05)})
            status, answer = await ask("another", 10.0)
            assert status != 200 and "t" not in answer
            async with http.post("/api/open", json={"url": "https://example.com/watch", "caps": {}, "at": 10}) as r:  # back into the player
                assert r.status == 200, await r.text()
            assert not app.session.aside and app.session.tape is None
            await until(lambda: app.session.playable > 5)
            await app.session.close()

    asyncio.run(main())


def test_what_runs_inside_web_pages_is_no_module_and_leaves_no_names_behind():
    """Content scripts cannot import anything. A second visit to the same page runs them again, so they must not declare anything outside."""
    for name in ("draw.js", "overlay.js"):
        code = (PAGE / name).read_text("utf-8")
        body = re.sub(r"^//.*\n", "", code, flags=re.M).strip()
        assert body.startswith("(() => {\n  if (globalThis.livesub") and body.endswith("})();"), name
        assert not re.search(r"^\s*(import|export) ", code, re.M), name


def test_both_ends_of_the_line_know_the_same_words():
    here, there = (PAGE / "onpage.js").read_text("utf-8"), (PAGE / "overlay.js").read_text("utf-8")
    said = lambda code: set(re.findall(r"cmd: '(\w+)'", code))  # noqa: E731
    known = lambda code: set(re.findall(r"m\.cmd === '(\w+)'", code))  # noqa: E731
    assert said(here) - {"overlay"} == known(there) and said(there) == known(here)
    assert int(re.search(r"RATE = (\d+)", there)[1]) == align.RATE


def test_every_page_goes_on_playing_unless_the_subtitles_cannot_follow_it():
    onpage, overlay, app, back = ((PAGE / f"{f}.js").read_text("utf-8") for f in ("onpage", "overlay", "app", "background"))
    assert "there = true," in app and "STAYS" not in onpage + back
    known = set(re.findall(r"(\w+): '", re.search(r"const REFUSED = \{(.+)\};", onpage)[1]))
    assert known == {"forbidden", "lost", "other"} and all(f"'{x}'" in overlay for x in known)
    assert "refused: why => backHere(why)" in app and "there: false" in app.split("async function backHere")[1].split("\n}")[0]
