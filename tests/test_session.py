import asyncio
import types

import numpy as np
import pytest

from livesub.config import Config
from livesub.resolver import Source
from livesub.segmenter import FRAME, FRAME_S, Segment
from livesub.session import Cue, Session
from livesub.text import Line


class FakeTranslator:
    provider = "openai"

    def __init__(self, answers):
        self.answers, self.asked, self.said, self.known = answers, [], [], {}

    async def translate(self, texts, context, lang, after=(), think=False, said=(), second="", begun=0):
        self.asked.append(texts)
        self.said.append(said)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def run(tmp_path, answers, playhead, steps):
    async def main():
        s = Session(Config(tmp_path / "c.json"), None, lambda m: None, url="x")
        s.translator, s.playhead = FakeTranslator(answers), playhead
        await steps(s)
        return s

    return asyncio.run(main())


def cue(s, id, start, text, seg):
    s.cues[id] = c = Cue(id, start, start + 2, text, None, "ja", "wait", seg, owed=True)
    s.pending.setdefault(seg, [start, 0])[1] += 1
    return c


async def two_steps(s):
    """A line that cannot be understood alone, then the lines that explain it."""
    await s._translate([cue(s, 1, 15.6, "ここは速攻なわけですよ。", 1)])
    await s._translate([cue(s, 2, 19.4, "ここ溝。", 2), cue(s, 3, 23.0, "雪に覆われた速攻に気づかなかった。", 2)])


ANSWERS = [(["快攻"], {}), (["这里有沟。", "没注意到被雪盖住的边沟。"], {"速攻": "側溝"}), (["这里是边沟。"], {"速攻": "側溝"})]


def test_later_lines_correct_an_earlier_one_that_was_not_shown_yet(tmp_path):
    async def steps(s):
        await two_steps(s)
        assert [c.id for c in s.to_translate] == [1] and s.cues[1].zh == "快攻" and s.cues[1].state == "done" and not s.pending
        await s._translate([s.to_translate.popleft()])
        assert not s.to_translate  # once is enough

    s = run(tmp_path, list(ANSWERS), 14.0, steps)
    assert [c.zh for c in s.cues.values()] == ["这里是边沟。", "这里有沟。", "没注意到被雪盖住的边沟。"]
    assert s.cues[3].src == "雪に覆われた側溝に気づかなかった。" and s.cues[3].heard == "雪に覆われた速攻に気づかなかった。"
    assert s.translator.said == [[], [("ここは速攻なわけですよ。", "快攻")], [("ここ溝。", "这里有沟。"), ("雪に覆われた側溝に気づかなかった。", "没注意到被雪盖住的边沟。")]]


def test_lines_already_on_screen_are_left_alone(tmp_path):
    s = run(tmp_path, list(ANSWERS), 15.0, two_steps)
    assert not s.to_translate and s.cues[1].zh == "快攻"


def test_a_failed_second_look_keeps_the_first_translation(tmp_path):
    async def steps(s):
        await two_steps(s)
        await s._translate([s.to_translate.popleft()])

    s = run(tmp_path, ANSWERS[:2] + [RuntimeError("x")], 14.0, steps)
    assert (s.cues[1].zh, s.cues[1].state) == ("快攻", "done")


def test_lines_translated_before_the_names_arrived_get_another_go(tmp_path):
    names = [{"name": "ニジガク", "reading": "にじがく", "zh": "虹咲"}]

    async def steps(s):
        async def study(again=False):
            s.terms._set("ready", found={"about": "", "terms": names})

        s.terms.study = study
        for i, start in enumerate((10.0, 20.0, 30.0), 1):
            cue(s, i, start, "二次学です。", i)
        await s._translate([s.cues[1], s.cues[2]])

        async def slow(texts, context, lang, after=(), think=False, said=(), second="", begun=0):  # the names arrive while this line is being translated
            await s._study()
            return ["二次学"], {"二次学": "二次会"}

        s.translator.translate = slow
        await s._translate([s.cues[3]])
        assert [c.id for c in s.to_translate] == [2, 3]  # the first one is on screen already
        s.translator.translate = lambda *a: asyncio.sleep(0, (["虹咲。", "虹咲。"], {"二次学": "ニジガク"}))
        await s._translate(list(s.to_translate))

    s = run(tmp_path, [(["二次学", "二次学"], {})], 9.0, steps)
    assert [c.zh for c in s.cues.values()] == ["二次学", "虹咲。", "虹咲。"] and s.cues[3].src == "ニジガクです。"


def test_the_background_is_looked_up_once_it_stays_the_same(tmp_path):
    async def steps(s):
        asked = []

        async def study(again=False):
            asked.append(s.cfg["prompts"]["instructions"])

        async def at(now):
            s._watch_background(now)
            await asyncio.sleep(0.01)
            return list(asked)

        s.terms.study = study
        s.cfg.update({"translate": {"provider": "openai"}})
        assert await at(999) == []  # not before the page is known, or there would be two requests
        await inform(s, Source("t", True, "x"))
        assert await at(1000) == [""] and await at(1006) == [""]  # at once when the stream opens
        s.cfg.update({"prompts": {"instructions": "虹"}})
        assert await at(1007) == [""]
        s.cfg.update({"prompts": {"instructions": "虹咲"}})
        assert await at(1011) == [""] and await at(1015) == [""] and await at(1016.5) == ["", "虹咲"] and await at(1100) == ["", "虹咲"]
        s.terms.note = "x"  # it went wrong
        s.apply_settings()
        assert await at(1101) == ["", "虹咲", "虹咲"]

    run(tmp_path, [], 0.0, steps)


async def inform(s, source):
    s.informed = asyncio.create_task(s._inform(source))
    await s.informed


@pytest.mark.parametrize("source, seen, sent, page", [
    (Source("t", False, "x", author="ch", name="第一回", about="标题：第一回\n简介：長い説明"), "简介：タブ", "简介：もっと長い説明", "频道：ch\n标题：第一回\n简介：長い説明"),
    (Source("t", True, "x", author="ch", name="第一回", category="Minecraft"), "日期：2025-01-26\n简介：タブの説明", "简介：説明", "频道：ch\n标题：第一回\n分类：Minecraft\n简介：タブの説明"),
    (Source("t", True, "x"), "", "简介：説明", "标题：页面标题\n简介：説明"),
])
def test_what_is_known_about_a_programme(tmp_path, monkeypatch, source, seen, sent, page):
    monkeypatch.setattr("livesub.about.fetch", lambda url, ua: sent)

    async def steps(s):
        s.url, s.page, s.page_title = "https://example.com/watch/1", seen, "页面标题"
        await inform(s, source)
        assert s.terms.page == page

    run(tmp_path, [], 0.0, steps)


def test_a_plain_file_is_not_looked_up(tmp_path, monkeypatch):
    monkeypatch.setattr("livesub.about.fetch", None)

    async def steps(s):
        s.url, s.page_title = "https://example.com/v/a.mp4", "a.mp4"
        await inform(s, Source("a.mp4", False, "direct"))
        s.cfg.update({"translate": {"provider": "openai"}})
        assert (s.terms.page, s.terms.title, s.terms.key()) == ("", "", "")

    run(tmp_path, [], 0.0, steps)


def queue_of(tmp_path, starts, playhead, begin):
    async def steps(s):
        s.source, s.state, s.duration, s.edge, s.begin = types.SimpleNamespace(is_live=False), "running", 3000.0, playhead + 150, begin
        s.to_translate.extend(cue(s, i, start, "そうです。", i) for i, start in enumerate(starts, 1))
        s.batch = [c.start for c in s._next_batch()]
        s.left = sorted(c.start for c in s.to_translate)

    s = run(tmp_path, [], playhead, steps)
    return s.batch, s.left


def test_the_lines_just_before_the_place_jumped_to_are_not_put_off(tmp_path):
    """The picture waits for them. Behind lines that are not due for long, they would never have had their turn."""
    batch, _ = queue_of(tmp_path, [697.0, 345.0, 781.0, 785.0], 700.0, 700.0)
    assert batch[0] == 697.0
    assert queue_of(tmp_path, [697.0, 781.0], 703.0, 700.0)[0] == []  # already seen: no hurry


def test_no_line_is_lost_between_two_places(tmp_path):
    batch, left = queue_of(tmp_path, [900.0, 1000.0, 860.0], 880.0, 0.0)
    assert sorted(batch + left) == [860.0, 900.0, 1000.0]


@pytest.mark.parametrize("provider, along, leisure, sung, again", [
    ("local", False, True, False, 1), ("local", False, False, False, 0), ("local", False, True, True, 0), ("codex", True, True, False, 1), ("openai", False, True, False, 0),
])
def test_what_was_passed_over_is_heard_once_more(tmp_path, provider, along, leisure, sung, again):
    async def main():
        cfg = Config(tmp_path / "c.json")
        cfg.update({"asr": {"provider": provider}} | ({"translate": {"provider": "along"}} if along else {}))
        s, asked = Session(cfg, None, lambda m: None, url="x"), []

        async def transcribe(seg, leisure=False, again=False, **said):
            asked.append((round(seg.start), round(seg.end), said))
            return [Line(seg.start + 0.2, seg.end - 0.2, "那里", "ja")] if again else [Line(0.0, 4.0, "一", "ja"), Line(15.0, 20.0, "二", "ja")]

        s.recognizer.transcribe = transcribe
        for t in range(20):
            s.follower.listen(t + 0.5, 2.0 if sung else -2.0)
        n = round(20 / FRAME_S)
        whole = Segment(0.0, n * FRAME_S, np.zeros(n * FRAME, np.float32), 0.0, np.full(n, 0.9), None, True)
        lines = await s._complete(whole, await transcribe(whole), leisure, {"said": []} if along else None)
        return lines, asked[1:]

    lines, asked = asyncio.run(main())
    assert len(asked) == again and [x.text for x in lines] == (["一", "那里", "二"] if again else ["一", "二"])
    if again:
        assert 3 <= asked[0][0] <= 5 and 14 <= asked[0][1] <= 16 and asked[0][2] == ({"said": []} if along else {})


def test_the_second_half_of_a_sentence_is_translated_with_the_first(tmp_path):
    def put(s, id, start, end, text, zh, **more):
        s.cues[id] = Cue(id, start, end, text, zh, "ja", "done" if zh else "wait", 1, **more)
        return s.cues[id]

    async def steps(s):
        put(s, 1, 10, 12, "そうだね。", "是啊")
        put(s, 2, 12.1, 14, "でもでも、この大会に", "不过不过 这场大赛")
        put(s, 3, 14.1, 15, "出て", "参加")
        last = put(s, 4, 15.2, 17, "優勝したいの。", None)
        assert s._begun(last) == 2 and s._begun(s.cues[2]) == 0, "up to the end of the sentence before"
        s.cues[3].zh = None
        assert s._begun(last) == 0, "not translated yet"
        s.cues[3].zh = "参加"
        last.start = 15.6
        assert s._begun(last) == 0, "after a pause"

    run(tmp_path, [], 0.0, steps)
