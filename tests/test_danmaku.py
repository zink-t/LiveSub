"""What other viewers wrote, from sites that are played here as doubles: found by the address, and put at its moment."""
import asyncio
import json
import time
import zlib

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from livesub import danmaku
from livesub.config import Config
from livesub.danmaku import Danmaku, from_chat, from_list, from_room, packet, packets, where
from livesub.resolver import Source
from livesub.session import Session

XML = """<?xml version="1.0"?><i><d p="12.5,1,25,16711680,1700000000,0,abc,1,10">红色 &amp; 滚动</d><d p="3.0,5,25,16777215,1700000000,0,abc,2,10">顶部</d>
<d p="4.0,4,25,16777215,1700000000,0,abc,3,10">底部</d><d p="5.0,7,25,16777215,1700000000,0,abc,4,10">[0,0,"1-1",4.5,"会飞的"]</d><d p="6.0,1,25,16777215,1700000000,0,abc,5,10"> </d></i>"""
EMOTE = "https://i0.hdslb.com/bfs/live/x.png"
FACE = "https://yt3.ggpht.com/face=w48"


@pytest.mark.parametrize("url, found", [
    ("https://live.bilibili.com/545068?from=x", ("bilibili-live", "545068")),
    ("https://www.bilibili.com/video/BV1GJ411x7h7/?p=2", ("bilibili", "https://www.bilibili.com/video/BV1GJ411x7h7/?p=2")),
    ("https://b23.tv/abc", ("bilibili", "https://b23.tv/abc")),
    ("https://www.bilibili.com/bangumi/play/ep1", ("bilibili", "https://www.bilibili.com/bangumi/play/ep1")),
    ("https://youtu.be/1nOV5h2YssM?t=5", ("youtube", "https://www.youtube.com/watch?v=1nOV5h2YssM")),
    ("https://www.youtube.com/live/1nOV5h2YssM", ("youtube", "https://www.youtube.com/watch?v=1nOV5h2YssM")),
    ("https://m.youtube.com/watch?list=x&v=1nOV5h2YssM", ("youtube", "https://www.youtube.com/watch?v=1nOV5h2YssM")),
    ("https://www.youtube.com/@name/live", ("youtube", "https://www.youtube.com/@name/live")),
    ("https://www.youtube.com/@name", ("", "")), ("https://www.bilibili.com/", ("", "")), ("https://www.twitch.tv/x", ("", "")), ("https://notbilibili.com/video/BV1GJ411x7h7", ("", "")), ("", ("", "")),
])
def test_the_site_is_known_by_the_address(url, found):
    assert where(url) == found


def test_the_list_of_a_video():
    assert from_list(XML) == [{"t": 3.0, "still": True, "color": "#ffffff", "text": ["顶部"]}, {"t": 4.0, "still": True, "color": "#ffffff", "text": ["底部"]},
                              {"t": 12.5, "still": False, "color": "#ff0000", "text": ["红色 & 滚动"]}]


def said(text, color=16777215, sticker="{}", extra="{}", mode=1):
    about = [0, mode, 25, color, 1700000000000] + [0] * 8 + [sticker, "{}", {"extra": extra}]
    return {"cmd": "DANMU_MSG", "info": [about, text, [1, "somebody"]]}


def test_the_messages_of_a_room():
    assert from_room(said("你好", 255)) == {"text": ["你好"], "color": "#0000ff", "still": False}
    small = json.dumps({"emots": {"[心]": {"url": EMOTE}, "[坏]": {"url": "https://example.com/x.png"}}})
    assert from_room(said("a[心][坏]", extra=small))["text"] == ["a", {"url": EMOTE, "alt": "[心]"}, "[坏]"], "pictures come from the site itself only"
    assert from_room(said("贴纸", sticker={"url": EMOTE}))["text"] == [{"url": EMOTE, "alt": "贴纸"}]
    paid = from_room({"cmd": "SUPER_CHAT_MESSAGE", "data": {"message": "加油", "price": 30, "background_bottom_color": "#2A60B2"}})
    assert paid == {"text": ["加油"], "color": "#ffffff", "paid": "¥30", "back": "#2A60B2"}
    assert from_room({"cmd": "SUPER_CHAT_MESSAGE", "data": {"message": "x", "price": 30, "background_bottom_color": "red;x"}})["back"] == "#2a60b2"
    assert from_room({"cmd": "ENTRY_EFFECT"}) is None and from_room(said("  ")) is None
    long = from_room(said("字" * 300))["text"][0]
    assert len(long) == danmaku.LONG


def test_several_messages_in_one_packet():
    one, two = packet(5, {"cmd": "a"}), packet(5, {"cmd": "b"})
    body = zlib.compress(one + two)
    packed = danmaku.struct.pack(">IHHII", 16 + len(body), 16, 2, 5, 0) + body
    assert [(k, json.loads(b)["cmd"]) for k, b in packets(packed + one)] == [(5, "a"), (5, "b"), (5, "a")]
    assert list(packets(b"short")) == [] and list(packets(danmaku.struct.pack(">IHHII", 3, 16, 1, 5, 0))) == []


def chat(at, *runs, offset=None, **paid):
    d = {"message": {"runs": [x if isinstance(x, dict) else {"text": x} for x in runs]}, "timestampUsec": str(round(at * 1e6)), **paid}
    a = {"addChatItemAction": {"item": {"liveChatPaidMessageRenderer" if paid else "liveChatTextMessageRenderer": d}}}
    return {"replayChatItemAction": {"actions": [a], "videoOffsetTimeMsec": str(round(offset * 1000))}} if offset is not None else a


def test_the_chat_of_youtube():
    own = {"emoji": {"isCustomEmoji": True, "shortcuts": [":_x:"], "image": {"thumbnails": [{"url": FACE, "width": 48}, {"url": "https://yt3.ggpht.com/s", "width": 24}]}}}
    rows = from_chat([chat(0, "草", own, own, own, own, offset=12.5), chat(7, "a", {"emoji": {"emojiId": "🎉"}}, "b"), {"markChatItemAsDeletedAction": {}},
                      chat(8, "谢谢", purchaseAmountText={"simpleText": "¥500"}, bodyBackgroundColor=4280191205), chat(9)])
    face = {"url": FACE, "alt": ":_x:"}
    assert rows == [{"text": ["草", face, face, face], "color": "#ffffff", "t": 12.5}, {"text": ["a🎉b"], "color": "#ffffff", "at": 7.0},
                    {"text": ["谢谢"], "color": "#ffffff", "paid": "¥500", "back": "#1e88e5", "at": 8.0}]


@pytest.fixture
def sites(monkeypatch):
    """Requests to the sites end at a server in here. `run` plays something while it is up."""
    app, asked = web.Application(), []

    def run(play):
        async def main():
            async with TestServer(app) as server:
                real = aiohttp.ClientSession._request

                async def here(self, method, url, **more):
                    u = aiohttp.client.URL(str(url).replace("wss:", "https:"))
                    asked.append(str(u))
                    return await real(self, method, server.make_url(f"/{u.host}{u.path_qs}"), **more)

                monkeypatch.setattr(aiohttp.ClientSession, "_request", here)
                return await play()

        return asyncio.run(main())

    def answer(path, data):
        async def handler(request):
            return data(request) if callable(data) else web.Response(text=data) if isinstance(data, str) else web.json_response(data)

        app.router.add_route("*", path, handler)

    return run, answer, app, asked


async def until(true, limit=20.0):
    end = time.time() + limit
    while not true():
        assert time.time() < end, "it takes too long"
        await asyncio.sleep(0.02)


def collect(url, live, playhead=lambda: 0.0, place=None):
    got, views = [], []

    def send(view, rows):
        views.append(view)
        got.extend(d.items if rows is None else rows)

    d = Danmaku(url, live, send, playhead, place)
    return d, got, views


def test_a_part_of_a_video(sites):
    run, answer, _, asked = sites
    answer("/api.bilibili.com/x/player/pagelist", {"code": 0, "data": [{"cid": 11}, {"cid": 22}]})
    answer("/comment.bilibili.com/22.xml", XML)
    answer("/comment.bilibili.com/11.xml", "<i></i>")

    async def play():
        d, got, _ = collect("https://www.bilibili.com/video/BV1GJ411x7h7/?p=2", False)
        empty, nothing, _ = collect("https://www.bilibili.com/video/BV1GJ411x7h7/", False)
        for x in (d, empty):
            x.start()
        await until(lambda: d.state == "ready" and empty.state == "none")
        await d.close()
        return got, d.view(), nothing, empty.view()

    got, view, nothing, empty = run(play)
    assert [x["t"] for x in got] == [3.0, 4.0, 12.5] and view == {"state": "ready", "note": "", "count": 3}
    assert not nothing and "暂无弹幕" in empty["note"]


def test_a_live_room(sites):
    run, answer, app, _ = sites
    greeted = []
    answer("/api.live.bilibili.com/room/v1/Room/room_init", {"code": 0, "data": {"room_id": 777}})
    answer("/api.live.bilibili.com/room/v1/Danmu/getConf", {"code": 0, "data": {"token": "key", "host_server_list": [{"host": "chat.example.com"}]}})
    answer("/api.bilibili.com/x/frontend/finger/spi", {"code": 0, "data": {"b_3": "visitor"}})

    async def room(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for m in ws:
            for kind, body in packets(m.data):
                greeted.append(kind)
                if kind == 7:
                    assert json.loads(body) | {"roomid": 777, "key": "key", "buvid": "visitor", "uid": 0} == json.loads(body)
                    await ws.send_bytes(packet(8, {"code": 0}))
                    await ws.send_bytes(packet(5, said("第一句")) + packet(5, {"cmd": "DANMU_MSG", "info": []}) + packet(5, said("第二句")))
        return ws

    app.router.add_get("/chat.example.com/sub", room)
    known = []

    async def play():
        d, got, _ = collect("https://live.bilibili.com/5", True, place=lambda at: 100 + at - began if known else None)
        began = time.time()
        d.start()
        await until(lambda: d.state == "ready" and d.fresh)
        await asyncio.sleep(0.5)
        assert not got, "not before it is known where the live moment is"
        known.append(1)
        await until(lambda: got)
        began_closing = time.time()
        await d.close()
        return got, time.time() - began_closing

    got, closing = run(play)
    assert [x["text"] for x in got] == [["第一句"], ["第二句"]] and all(set(x) == {"t", "text", "color", "still"} for x in got)
    assert all(98 < x["t"] < 100 for x in got), "that is what the site was showing"
    assert greeted[:2] == [7, 2] and closing < 3


def page(replay, **more):
    chat = {"liveChatRenderer": {"continuations": [{"reloadContinuationData": {"continuation": "first%3D"}}], **({"isReplay": True} if replay else {})}}
    data = {"contents": {"twoColumnWatchNextResults": {"conversationBar": chat if replay is not None else {}}}}
    return f'<script>ytcfg.set({{"INNERTUBE_CONTEXT":{{"client":{{"clientName":"WEB","clientVersion":"2","visitorData":"v","remoteHost":"1.2.3.4"}}}}}});</script><script>var ytInitialData = {json.dumps(data)};</script>'


def menu():
    return {"header": {"liveChatHeaderRenderer": {"viewSelector": {"sortFilterSubMenuRenderer": {"subMenuItems": [{}, {"continuation": {"reloadContinuationData": {"continuation": "all%3D"}}}]}}}}}


def test_the_replay_of_a_chat_goes_with_the_viewer(sites):
    run, answer, app, _ = sites
    asked, where_ = [], [0.0]
    answer("/www.youtube.com/watch", page(True))

    async def replay(request):
        b = await request.json()
        assert set(b["context"]["client"]) == {"clientName", "clientVersion", "visitorData"}
        if b["continuation"] == "first=":
            return web.json_response({"continuationContents": {"liveChatContinuation": menu()}})
        assert b["continuation"] == "all="
        at = int(b["currentPlayerState"]["playerOffsetMs"]) / 1000
        asked.append(at)
        rows = [chat(0, f"{t}", offset=t) for t in range(int(at) - 3, int(at) + 20) if 0 <= t < 5000]
        end = [{"playerSeekContinuationData": {}}] if at >= 5000 else [{"liveChatReplayContinuationData": {"continuation": "next"}}]
        return web.json_response({"continuationContents": {"liveChatContinuation": {"actions": rows, "continuations": end}}})

    app.router.add_post("/www.youtube.com/youtubei/v1/live_chat/get_live_chat_replay", replay)

    async def play():
        d, got, _ = collect("https://youtu.be/1nOV5h2YssM", False, lambda: where_[0])
        d.start()
        times = lambda: [x["t"] for x in got]
        await until(lambda: 45 in times())
        first = len(asked)
        await asyncio.sleep(0.6)
        rest = len(asked) - first
        where_[0] = 3000.0
        await until(lambda: 3040 in times())
        where_[0] = 10.0  # back to what is here
        before = len(asked)
        await asyncio.sleep(1.3)
        again = len(asked) - before
        await d.close()
        return times(), first, rest, again

    times, first, rest, again = run(play)
    assert first <= 4 and rest <= 1 and again <= 1, "it is fetched once"
    assert len(times) == len(set(times)) and set(range(1, 46)) <= set(times) and set(range(3000, 3041)) <= set(times) and 1000 not in times and 0 not in times


def test_a_replay_of_many_hours_does_not_grow_without_end(sites, monkeypatch):
    run, answer, app, _ = sites
    monkeypatch.setattr(danmaku, "KEEP", 200)
    now, asked = [0.0], []
    answer("/www.youtube.com/watch", page(True))

    async def replay(request):
        b = await request.json()
        at = int(b["currentPlayerState"]["playerOffsetMs"]) / 1000
        asked.append(at)
        rows = [chat(0, f"{t}", offset=t) for t in range(int(at), int(at) + 60)]
        return web.json_response({"continuationContents": {"liveChatContinuation": {**menu(), "actions": rows, "continuations": [{"liveChatReplayContinuationData": {"continuation": "next"}}]}}})

    app.router.add_post("/www.youtube.com/youtubei/v1/live_chat/get_live_chat_replay", replay)

    async def play():
        d, _, _ = collect("https://youtu.be/1nOV5h2YssM", False, lambda: now[0])
        d.start()
        there = lambda t: t in [x["t"] for x in d.items]
        await until(lambda: there(40))
        for t in (100.0, 200.0, 300.0, 400.0):
            now[0] = t
            await until(lambda: there(t + 40))
        most, first = len(d.items), min(x["t"] for x in d.items)
        now[0] = 100.0
        await until(lambda: there(100) and there(140))
        times = [x["t"] for x in d.items]
        await d.close()
        return most, first, times

    most, first, times = run(play)
    assert most <= 200 and first >= 240 and len(times) == len(set(times)), "what was dropped comes again, once"


def test_a_chat_that_is_running(sites, monkeypatch):
    run, answer, app, _ = sites
    monkeypatch.setattr(danmaku, "POLL", 0.1)
    calls = []
    answer("/www.youtube.com/watch", page(False))

    async def live(request):
        b = await request.json()
        calls.append(b["continuation"])
        assert "currentPlayerState" not in b
        more = [{"invalidationContinuationData": {"continuation": f"n{len(calls)}", "timeoutMs": 10000}}]
        rows = [chat(time.time() - 900, "很久以前")] if len(calls) == 2 else [chat(time.time() - 1, f"现在{len(calls)}")] if len(calls) > 2 else []
        return web.json_response({"continuationContents": {"liveChatContinuation": {**menu(), "actions": rows, "continuations": more}}})

    app.router.add_post("/www.youtube.com/youtubei/v1/live_chat/get_live_chat", live)

    async def play():
        d, got, _ = collect("https://www.youtube.com/watch?v=1nOV5h2YssM", True, place=lambda at: 100 + at - time.time())
        d.start()
        await until(lambda: len(got) > 1)
        await d.close()
        return got

    got = run(play)
    assert calls[:3] == ["first=", "all=", "n2"] and [x["text"][0][:2] for x in got[:2]] == ["现在", "现在"], "what was written before is left out"
    assert all(94 < x["t"] < 98 for x in got)


@pytest.mark.parametrize("replay, live, note", [(None, False, "仅直播及直播回放"), (None, True, "已关闭聊天"), (True, True, "已关闭聊天"), (False, False, "无聊天回放")])
def test_a_video_without_a_chat_says_so(sites, replay, live, note):
    run, answer, _, asked = sites
    answer("/www.youtube.com/watch", page(replay))

    async def play():
        d, _, _ = collect("https://www.youtube.com/watch?v=1nOV5h2YssM", live)
        d.start()
        await until(lambda: d.state == "none")
        return d.note

    assert note in run(play) and len(asked) == 1


def test_a_site_that_does_not_answer_is_tried_again(sites, monkeypatch):
    run, answer, _, asked = sites
    monkeypatch.setattr(danmaku, "TRIES", (0.01, 0.01))
    answer("/api.bilibili.com/x/player/pagelist", {"code": -412, "message": "no"})

    async def play():
        d, _, _ = collect("https://www.bilibili.com/video/BV1GJ411x7h7/", False)
        d.start()
        await until(lambda: d.state == "failed")
        tried = len(asked)
        d.start()  # the viewer switches it off and on
        await until(lambda: len(asked) == 2 * tried)
        await d.close()
        return tried

    assert run(play) == 3


def test_it_starts_again_while_the_attempt_before_is_still_ending():
    async def play():
        d, _, _ = collect("https://live.bilibili.com/5", True)
        d._run = lambda: asyncio.sleep(30)
        d.start()
        first = d.task
        d.start()
        assert d.task is first, "one is enough"
        d.state = "failed"
        d.start()
        assert d.task is not first and d.state == "loading"
        first.cancel()
        await d.close()

    asyncio.run(play())


@pytest.mark.parametrize("more, setting, wanted", [({}, {}, True), ({}, {"danmaku": True}, True), ({}, {"danmaku": False}, False), ({"aside": True}, {}, False), ({"export": True}, {}, False)])
def test_it_is_fetched_only_for_who_wants_to_see_it_here(tmp_path, monkeypatch, more, setting, wanted):
    """In the page itself the site shows its own, and a file with subtitles has no use for it."""
    started = []
    monkeypatch.setattr(Danmaku, "start", lambda self: started.append((self.site, self.live)))

    async def play():
        cfg = Config(tmp_path / "c.json")
        cfg.update({"ui": setting})
        s = Session(cfg, None, lambda m: None, url="https://live.bilibili.com/5", **more)
        s.want_danmaku()
        assert not started, "not before it is known what this is"
        s.source = Source("x", True, "test")
        s.want_danmaku()
        assert s.remarks() == {"type": "danmaku", "sid": s.id, "all": True, "state": "loading" if wanted else "", "note": "", **({"count": 0} if wanted else {}), "items": []}

    asyncio.run(play())
    assert started == ([("bilibili-live", True)] if wanted else [])


def test_the_moment_a_message_belongs_to(tmp_path):
    async def play():
        s = Session(Config(tmp_path / "c.json"), None, lambda m: None, url="https://live.bilibili.com/5")
        now = time.time()
        s.edge = 200.0
        assert s._moment(now) is None, "what came first when connecting was old, so the live moment is not known yet"
        s.steady_from = 190.0
        s.edge_log.append((now - 1, 201.5 - now))
        return s._moment(now - 4)

    assert abs(asyncio.run(play()) - 197.5) < 0.2


def test_every_setting_of_the_page_has_a_default():
    from pathlib import Path
    code = {name: (Path(__file__).parent.parent / "extension" / name).read_text("utf-8") for name in ("draw.js", "danmaku.js", "panel.js", "player.html")}
    for key in ("danmaku", "dmSize", "dmAlpha", "dmArea", "dmSpeed"):
        assert f"{key}: " in code["draw.js"].split("UI_DEFAULTS = {")[1].split("};")[0] and key in code["danmaku.js"] and f"u.{key}" in code["panel.js"], key
    assert code["player.html"].index('id="danmaku"') < code["player.html"].index('id="sub"'), "the subtitles lie above"
