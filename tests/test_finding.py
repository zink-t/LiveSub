"""Finding the video of a page with a subscription. The model is a stand-in; the videos are real."""
import asyncio
import json

import pytest

from livesub import finding
from livesub.api import EngineError
from livesub.config import Config
from livesub.finding import Finder, Unplayable, condense, recognise

MODEL = type("Model", (), {"name": "gpt-6-astra", "efforts": ("low", "medium", "high"), "effort": lambda self, x: x})()


def test_the_source_is_cut_down_to_what_matters():
    page = ("<style>a{}</style><svg><path d='M0'/></svg><!-- x --><input type=hidden name=t value=abc><script>var c={csrfToken:'0123456789',\"access_token\": \"abcdefgh\",mail:'me@example.com'}</script>"
            "<p class=\"x y\">hello</p>" + "word " * 30000 + "<script>player.load('https:\\/\\/a.b\\/live.m3u8?sig=keep-this')</script>" + "word " * 30000)
    out = condense(page, 20_000)
    assert len(out) < 22_000 and "live.m3u8?sig=keep-this" in out and "hello" in condense(page, 500_000)
    for gone in ("a{}", "M0", "value=abc", "0123456789", "abcdefgh", "me@example.com"):
        assert gone not in condense(page, 500_000)


def test_what_an_address_leads_to():
    assert recognise(b"\xef\xbb\xbf#EXTM3U\n#EXTINF:2,\na.ts") == "hls"
    assert recognise(b'<?xml version="1.0"?>\n<MPD type="dynamic">') == "dash"
    assert recognise(b"FLV\1") == "flv" and recognise(b"\0\0\0\x20ftypisom") == "file"
    for data, why in ((b"<!doctype html>", "非视频流"), (b"\0\0\0\x18styp", "媒体分片"), (b"G" + b"x" * 187 + b"G", "媒体分片"),
                      (b'#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT="com.apple.streamingkeydelivery"', "DRM"),
                      (b'<MPD><ContentProtection schemeIdUri="urn:uuid:EDEF8BA9-79D6-4ACE-A3C8-27DCD51D21ED"/>', "DRM")):
        with pytest.raises(Unplayable, match=why):
            recognise(data, "text/html")
    assert recognise(b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k"') == "hls"  # that is no DRM, browsers play it without any


@pytest.mark.parametrize("url", ["http://127.0.0.1:47800/api/config", "http://192.168.1.1/", "http://[::1]/", "file:///C:/x", "http://169.254.169.254/latest"])
def test_a_page_cannot_have_things_read_on_this_computer_or_at_home(url):
    with pytest.raises(Unplayable):
        finding.fetch(url, "https://example.com/watch")


@pytest.fixture
def hunt(tmp_path, monkeypatch):
    """Lets the model say these things, one after the other, with a world in which only one address plays."""
    asked, notes = [], []

    def run(replies, seen=None):
        async def research(who, model, effort, system, user, schema, timeout, search=True):
            asked.append((model, effort, user, search))
            return json.dumps(replies[len(asked) - 1], ensure_ascii=False)

        def attempt(item, page, mine):
            if item["url"] != "https://v.example.com/good":
                raise Unplayable("HTTP 403")
            return {"url": item["url"], "headers": {}, "form": "hls", "found": True}

        async def look(name):
            return {"signed": name == "codex"}

        async def dearest(name):
            return MODEL

        monkeypatch.setattr(finding.cli, "research", research)
        monkeypatch.setattr(finding.cli, "dearest", dearest)
        monkeypatch.setattr(finding.cli, "look", look)
        monkeypatch.setattr(finding, "attempt", attempt)
        monkeypatch.setattr(finding, "fetch", lambda url, page, *a: (f"content of {url}".encode(), "text/plain", url))
        finder = Finder(Config(tmp_path / "c.json"), lambda: notes.append(finder.note))
        return asyncio.run(finder.find({"url": "https://example.com/watch", "title": "Show", "frames": [{"url": "https://example.com/watch", "html": "<video>"}],
                                        "requests": [{"url": "https://example.com/api/play?id=7", "type": "application/json"}], "cookies": [{"name": "s", "value": "the-secret-cookie", "domain": "example.com"}]} | (seen or {})))
    return run, asked, notes


def test_an_address_that_plays_is_handed_on(hunt):
    run, asked, notes = hunt
    got = run([{"streams": [{"url": "https://v.example.com/bad", "headers": []}, {"url": "https://v.example.com/good", "headers": []}], "read": [], "note": ""}])
    assert got["media"][0]["url"] == "https://v.example.com/good" and got["media"][0]["found"] and "gpt-6-astra" in got["by"]
    model, effort, user, search = asked[0]
    assert effort == "medium" and not search and "api/play?id=7" in user and "the-secret-cookie" not in user
    assert notes[-1] == "" and any("验证" in n for n in notes)


def test_it_may_read_more_and_hears_what_did_not_play(hunt):
    run, asked, _ = hunt
    got = run([{"streams": [{"url": "https://v.example.com/bad", "headers": []}], "read": ["https://example.com/api/play?id=7"], "note": ""},
               {"streams": [{"url": "https://v.example.com/good", "headers": []}], "read": [], "note": ""}])
    assert got["media"] and len(asked) == 2 and "bad → HTTP 403" in asked[1][2] and "content of https://example.com/api/play?id=7" in asked[1][2]


def test_nobody_is_asked_if_the_page_shows_it_now(hunt):
    run, asked, _ = hunt
    assert run([], {"media": [{"url": "https://v.example.com/good", "headers": {}}]})["by"] == "" and not asked


def test_the_player_of_another_site_in_the_page(monkeypatch):
    seen = []
    film = finding.resolver.Source(title="film", is_live=True, via="test", urls=["https://x/a"])
    monkeypatch.setattr(finding, "fetch", lambda url, page, *a: (b"<!doctype html>", "text/html; charset=utf-8", url))
    monkeypatch.setattr(finding.resolver, "of_site", lambda url, *a: seen.append(url) or film)
    monkeypatch.setattr(finding, "plays", lambda source: seen.append(source.title))
    item = finding.attempt({"url": "https://www.youtube.com/embed/abc"}, "https://example.com/live", None)
    assert item["form"] == "page" and seen == ["https://www.youtube.com/embed/abc", "film"]
    assert finding.resolver.resolve("https://example.com/live", media=[item]).title == "film"
    with pytest.raises(Unplayable):  # the page itself was no use before
        finding.attempt({"url": "https://example.com/live"}, "https://example.com/live", None)


def test_it_says_why_there_is_nothing(hunt):
    run, asked, _ = hunt
    with pytest.raises(EngineError, match="还没开播"):
        run([{"streams": [], "read": [], "note": "还没开播"}])
    assert len(asked) == 1


def test_it_ends_after_a_few_rounds(hunt):
    run, asked, _ = hunt
    with pytest.raises(EngineError):
        run([{"streams": [], "read": [f"https://example.com/{i}"], "note": ""} for i in range(9)])
    assert len(asked) == finding.ROUNDS
