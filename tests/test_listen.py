"""Chat models that listen, and what becomes of the times they give."""
import asyncio

import aiohttp
import numpy as np
import pytest
from aiohttp.test_utils import TestServer

from livesub.api import EngineError, Tolerant, Usage
from livesub.asr import Recognizer
from livesub.config import Config
from livesub.listen import CAREFUL, doubtful, impatient, listens, utterances
from livesub.segmenter import FRAME_S, Segment
from livesub.text import is_hum, place, tongue
from mock_api import KEY, MockApi
from test_engines import NAMES, go, speech


@pytest.fixture(autouse=True)
def clean():
    Tolerant._dropped.clear()


def odds(*values):
    return [{"logprob": v} for v in values]


@pytest.mark.parametrize("text, logprobs, seconds, hard", [
    ("今日もよろしくお願いします。", odds(-0.001, -0.01), 2.0, False),
    ("今日もよろしくお願いします。", odds(-0.3, -0.01), 2.0, True),
    ("今日もよろしくお願いします。", None, 2.0, True),  # nothing is known about it
    ("今日もよろしくお願いします。", odds(-0.001, -0.01), 5.0, True),  # what was said the rest of the time?
    ("Thank you very much.", odds(-0.001), 1.0, False), ("Thank you very much.", odds(-0.001), 2.0, True),  # as many letters say less
    (" ", odds(-0.001), 2.0, True),
])
def test_which_parts_were_hard_to_make_out(text, logprobs, seconds, hard):
    assert doubtful({"text": text, "logprobs": logprobs}, seconds) == hard


def test_which_models_listen():
    assert [listens(*x) for x in (("openai", CAREFUL), ("gemini", "gemini-4-carbon"), ("openai", "gpt-transcribe"), ("openai", "whisper-1"), ("gemini", "gemini-transcribe-1"),
                                  ("custom", "gpt-6.3-astra"), ("local", ""))] == [True, True, False, False, False, False, False]


@pytest.mark.parametrize("reply, rows", [
    ("[0.3] こんにちは。\n[12.0] はい、どうも", [(0.3, "こんにちは。"), (12.0, "はい、どうも")]),
    ("[0:03.5] a\n[1:02] b\n[3,5s] c\n(4.0 - 5.5) d\n[6.0]: e", [(3.5, "a"), (62.0, "b"), (3.5, "c"), (4.0, "d"), (6.0, "e")]),
    ("[0.3] あっ。 [0.9] いた！[1.4]ほら", [(0.3, "あっ。"), (0.9, "いた！"), (1.4, "ほら")]),
    ("3人で行きました\n「はい」って言った\n「それだけ」", [(None, "3人で行きました"), (None, "「はい」って言った"), (None, "それだけ")]),
    ("[1.0] （拍手）\n[2.0] [音楽]\n[3.0]\n[4.0] ……\n[5.0] （笑）そうだね", [(5.0, "（笑）そうだね")]),
    ("\n".join(f"[{i}.0] はい" for i in range(6)), [(0.0, "はい"), (1.0, "はい")]),
    ("[0.0] じゃ お 願い し ます\n[1.0] はい、 行こう\n[2.0] 네 알겠습니다 지금 갈게요", [(0.0, "じゃお願いします"), (1.0, "はい、 行こう"), (2.0, "네 알겠습니다 지금 갈게요")]),
    ("", []),
])
def test_what_a_reply_says(reply, rows):
    assert utterances(reply) == rows


def segment(seconds, silent=(), start=100.0):
    probs = np.ones(round(seconds / FRAME_S), np.float32)
    for a, b in silent:
        probs[round(a / FRAME_S):round(b / FRAME_S)] = 0
    return Segment(start, start + seconds, np.zeros(0, np.float32), start, probs)


def spans(lines):
    return [(round(x.start - 100, 1), round(x.end - 100, 1), x.text) for x in lines]


def test_what_is_said_in_quick_succession_shares_a_line():
    rows = [(0.5, "あれ。"), (0.7, "いなくなった！"), (1.4, "今？"), (4.0, "そういうこと"), (4.6, "うん、そうだよ"), (9.0, "はい。")]
    assert spans(place(rows, segment(12, [(0, 0.5), (2.5, 4.0), (6.0, 9.0), (9.6, 12)]), "ja")) == [
        (0.5, 2.5, "あれ。いなくなった！今？"), (4.0, 6.0, "そういうこと うん、そうだよ"), (9.0, 9.6, "はい。")]
    long = "これはとても長い文なので、一行には収まりません。"
    assert [x.text for x in place([(0.0, long), (0.5, long)], segment(8), "ja")] == [long, long]  # no room for both


@pytest.mark.parametrize("text, hum", [
    ("うん、うん、うん。", True), ("あー！", True), ("ウンウン", True), ("おおー", True), ("へえ〜。", True), ("ふーん", True), ("はははは", True), ("Mm-hmm.", True), ("Uh-huh", True), ("嗯嗯", True), ("응.", True),
    ("うん？", False), ("え？", False), ("ううん。", False), ("はい。", False), ("そうそう", False), ("ね。", False), ("うんうん、そうだね", False), ("うーん、難しい", False), ("Yeah.", False), ("好", False), ("", False),
])
def test_what_is_a_mere_sound(text, hum):
    assert is_hum(text) == hum


def test_sounds_that_listeners_make_do_not_get_in_the_way():
    rows = [(0.0, "会場に、"), (1.2, "うん。"), (1.5, "来る皆さんは、"), (3.0, "おー。"), (6.0, "楽しみですか？"), (8.0, "うん。"), (8.2, "うんうん。"), (12.0, "ああ。")]
    assert spans(place(rows, segment(13, [(4.0, 6.0), (7.5, 8.0), (9.0, 12.0)]), "ja")) == [
        (0.0, 1.5, "会場に、"), (1.5, 4.0, "来る皆さんは、"), (6.0, 7.5, "楽しみですか？"), (8.0, 9.0, "うん。")]  # one answer is enough
    assert place([(0.0, "うん。"), (1.0, "うん。")], segment(3), "ja")[0].text == "うん。"


def test_somebody_who_talks_at_length_is_not_cut_short_by_others():
    text = "今日は大阪まで来てくださってありがとうございます。" * 4  # a hundred letters, in one go
    rows = [(0.0, text), (2.0, "うん。"), (6.5, "すごいね"), (14.0, "では次の曲です。"), (17.0, "はい。")]
    lines = place(rows, segment(18), "ja")
    assert [x.text for x in lines][-2:] == ["では次の曲です。", "はい。"] and "".join(x.text for x in lines[:-2]).replace("すごいね", "").replace(" ", "") == text
    starts = [round(x.start - 100, 1) for x in lines]
    assert starts[0] == 0 and starts[-2:] == [14.0, 17.0] and max(b - a for a, b in zip(starts, starts[1:])) < 4.5 and all(a.end <= b.start + 0.01 for a, b in zip(lines, lines[1:]))


def test_a_line_begins_with_the_voice_and_ends_with_it():
    seg = segment(20, [(0, 1.0), (4.0, 7.0), (9.0, 20)])
    assert spans(place([(0.8, "これから始めますよ。"), (6.0, "次はこちらの曲です。")], seg, "ja")) == [(1.0, 4.0, "これから始めますよ。"), (7.0, 9.0, "次はこちらの曲です。")]
    noise = segment(20)  # cheers, in which it does not show when somebody has finished
    assert spans(place([(1.0, "はい。"), (15.0, "どうも。")], noise, "ja"))[0] == (1.0, 2.9, "はい。")


def test_a_long_utterance_is_divided():
    text = "今日は大阪まで来てくださってありがとうございます。最後まで楽しんでいってくださいね、お願いします。"
    lines = place([(1.0, text), (9.0, "はい。")], segment(12, [(4.6, 5.2)]), "ja")
    assert [x.text for x in lines] == ["今日は大阪まで来てくださってありがとうございます。", "最後まで楽しんでいってくださいね、お願いします。", "はい。"]
    assert lines[0].start == pytest.approx(101.0, abs=0.05) and lines[0].end == pytest.approx(104.6, abs=0.1) and lines[1].start == pytest.approx(105.2, abs=0.1) and lines[1].end <= lines[2].start


@pytest.mark.parametrize("times", [(None, None, None), (0.0, 0.0, 0.0), (5.0, 3.0, 1.0), (1.0, 5.0, 44.0)])
def test_times_that_cannot_be_right_are_left_aside(times):
    lines = place(list(zip(times, ("一つ目の文です。", "二つ目の文です。", "三つ目の文です。"))), segment(9), "ja")
    assert [round(x.start - 100) for x in lines] == [0, 3, 6] and place([], segment(9), "ja") == []


def test_a_missing_time_is_filled_in():
    lines = place([(1.0, "一つ目の文ですよ。"), (None, "二つ目の文です。"), (4.0, "三つ目の文です。"), (6.0, "四つ目の文です。")], segment(9), "ja")
    assert [round(x.start - 100, 1) for x in lines] == [1.0, 4.0, 6.0] and lines[0].text == "一つ目の文ですよ。二つ目の文です。"


def test_the_language_shows_in_the_script():
    assert [tongue(x) for x in ("東京です", "네, 안녕", "我是中国人", "愛", "Hello", "")] == ["ja", "ko", "zh", "", "", ""]


@pytest.mark.parametrize("careful, leisure, model, sure, asked", [
    ("hard", True, "gpt-transcribe", False, 2), ("hard", True, "gpt-transcribe", True, 1), ("hard", False, "gpt-transcribe", False, 1), ("off", True, "gpt-transcribe", False, 1),
    ("all", True, "gpt-transcribe", True, 1), ("all", False, "gpt-transcribe", False, 1), ("off", False, CAREFUL, False, 1),
])
def test_what_a_better_model_listens_to(tmp_path, careful, leisure, model, sure, asked):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        r.terms.list, r.terms.title = NAMES, "第一回"
        return await r.transcribe(speech(2.0 if sure else 9.0), leisure), usage, r.longest

    reply = {"text": "これは最初に聞いた文です。はい。", "languages": [{"code": "ja"}], "logprobs": odds(-0.001 if sure else -0.4)}
    (lines, usage, longest), api = go(tmp_path, play, replies=[reply], asr={"provider": "openai", "models": {"openai": model}, "careful": careful})
    by_ear = asked == 2 or careful == "all" and leisure or model == CAREFUL
    assert [x.text for x in lines] == (["First line.", "Second line, a bit longer."] if by_ear else ["これは最初に聞いた文です。", "はい。"])
    assert len(api.log) == asked and usage.audio_seconds == (2 if sure else 9) and (usage.close_seconds > 0) == by_ear and longest == (45 if careful == "all" or model == CAREFUL else 0)
    if by_ear:
        assert api.log[-1]["model"] == CAREFUL and "The recording: 第一回\nNames that may be said: Space launch commentary.、みーたあ" in api.log[-1]["instructions"]
        assert (usage.heard_in, usage.heard_out, usage.tokens_in) == (300, 40, 0) and lines[0].start == pytest.approx(100.3, abs=0.1)


@pytest.mark.parametrize("hard, thorough", [((1, 1, 0, 0), False), ((1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0), False), ((1, 0, 1, 1), True)])
def test_a_noisy_recording_is_heard_with_care_throughout(tmp_path, hard, thorough):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        for _ in hard:
            await r.transcribe(speech(25.0), True)
        live = (await r.transcribe(speech(25.0), False))[0].text  # when there is no time, the quick model has to do
        return r, live, (await r.transcribe(speech(25.0), True))[0].text

    text = "これは最初に聞いた文です。" * 12
    replies = [{"text": text, "languages": [{"code": "ja"}], "logprobs": odds(-0.4 if h else -0.001)} for h in (*hard, 1, 0)]
    (r, live, last), api = go(tmp_path, play, replies=replies, asr={"provider": "openai"})
    assert r.thorough == (r.longest == 45) == thorough and r.careful == "hard" and live.startswith("これは") and (last == "First line.") == thorough
    assert sum("form" in x for x in api.log) == len(hard) + 1 + (not thorough) and sum("instructions" in x for x in api.log) == sum(hard) + thorough


def test_the_first_hearing_stands_if_the_better_model_is_of_no_use(tmp_path, monkeypatch):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        out = [(await r.transcribe(speech(9.0), True))[0].text for _ in range(2)]
        monkeypatch.setattr("livesub.asr.CAREFUL", "missing")
        return out + [(await r.transcribe(speech(9.0), True))[0].text for _ in range(2)], r

    monkeypatch.setattr("mock_api.MockApi.utterances", lambda self: "")
    (texts, r), api = go(tmp_path, play, asr={"provider": "openai"})
    assert texts == ["This is the first sentence."] * 4 and r.gone and not r.longest
    assert [b.get("model") for b in api.log if "model" in b] == [CAREFUL, CAREFUL, "missing"]  # and is not asked again


def test_a_refusal_is_asked_again_without_the_names(tmp_path, monkeypatch):
    replies = ["I'm sorry, but I can't identify the people speaking.", "[0.5] 頑張ってね"]
    monkeypatch.setattr("mock_api.MockApi.utterances", lambda self: replies.pop(0))

    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        r.terms.list = NAMES
        return await r.transcribe(speech())

    lines, api = go(tmp_path, play, asr={"provider": "openai", "models": {"openai": CAREFUL}}, prompts={"asr": "", "instructions": ""})
    assert [x.text for x in lines] == ["頑張ってね"] and ["みーた" in b["instructions"] for b in api.log] == [True, False]


def test_gemini_listens(tmp_path):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        return [await r.transcribe(speech()) for _ in range(2)], usage

    (heard, usage), api = go(tmp_path, play, asr={"provider": "gemini"}, translate={"provider": "same"})
    assert [[x.text for x in lines] for lines in heard] == [["First line.", "Second line, a bit longer."]] * 2
    # This model cannot think as little as others, and is told so only once.
    assert [b["generationConfig"]["thinkingConfig"]["thinkingLevel"] for b in api.log] == ["MINIMAL", "LOW", "LOW"] and usage.heard_in == 600


@pytest.mark.parametrize("model, leisure, order, level", [
    ("gemini-helium", True, "This clip is 9.0 seconds long.", "LOW"), ("gemini-helium", False, "This clip is 9.0 seconds long.", "MINIMAL"), ("gemini-4-carbon", True, "Transcribe this", "LOW")])
def test_a_model_that_does_not_find_an_end_is_told_where_it_is(tmp_path, model, leisure, order, level):
    async def play(cfg, http, usage):
        return await Recognizer(cfg, http, usage).transcribe(speech(9.0), leisure)

    lines, api = go(tmp_path, play, asr={"provider": "gemini", "models": {"gemini": model}}, translate={"provider": "same"})
    asked = api.log[-1]
    assert len(lines) == 2 and asked["contents"][0]["parts"][1]["text"].startswith(order) and asked["generationConfig"]["thinkingConfig"]["thinkingLevel"] == level


@pytest.mark.parametrize("provider, model, longest", [("gemini", "gemini-helium", 30), ("gemini", "gemini-4-carbon", 45), ("gemini", "gemini-transcribe-1", 0), ("elevenlabs", "scribe_v3", 30),
                                                      ("openai", "gpt-transcribe", 0), ("deepseek", "tools/asr", 0)])
def test_how_long_the_pieces_of_a_recording_may_be(tmp_path, provider, model, longest):
    cfg = Config(tmp_path / "c.json")
    cfg.update({"asr": {"provider": provider, "models": {provider: model}}})
    assert Recognizer(cfg, None, Usage()).longest == longest


@pytest.mark.parametrize("second, found", [("off", None), ("openai", None), ("nobody", None), ("elevenlabs", "elevenlabs"), ("local", "local")])
def test_a_second_engine(tmp_path, second, found):
    cfg = Config(tmp_path / "c.json")
    cfg.update({"asr": {"provider": "openai", "careful": "all", "second": second}})
    r = Recognizer(cfg, None, Usage())
    other = r.other
    assert (other and other.provider) == found and r.provider == "openai"
    if other:
        assert other is r.other and other.terms is r.terms and other.usage is r.usage and other.other is None and other.careful == "off"
        cfg.update({"asr": {"second": "deepseek", "language": "ja"}})
        assert r.other.provider == "deepseek" and r.other.cfg["asr"]["language"] == "ja"


@pytest.mark.parametrize("size, other", [("large-v3", "large-v3-turbo"), ("large-v3-turbo", "large-v3"), ("medium", "large-v3-turbo")])
def test_two_sizes_of_whisper(tmp_path, monkeypatch, size, other):
    cfg = Config(tmp_path / "c.json")
    cfg.update({"asr": {"provider": "local", "local_model": size, "second": "local"}})
    r = Recognizer(cfg, None, Usage())
    assert r.other.cfg["asr"]["local_model"] == other and r.other.other is None
    assert r.other.whisper is not r.whisper and r.other is r.other and r.other.cfg["asr"]["device"] == "cuda"
    cfg.update({"asr": {"local_model": other}})
    assert r.other.cfg["asr"]["local_model"] != other
    monkeypatch.setattr(r.whisper, "device", "CPU")
    assert r.other is None  # one of them is enough to do for a processor
    cfg.update({"asr": {"provider": "elevenlabs", "local_model": "small"}})
    assert r.other.cfg["asr"]["local_model"] == "small" and r.other.whisper is r.whisper


def test_requests_under_way_at_the_same_time_learn_together(tmp_path):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        return await asyncio.gather(*(r.transcribe(speech()) for _ in range(3)))

    heard, api = go(tmp_path, play, asr={"provider": "gemini"}, translate={"provider": "same"})
    assert [len(lines) for lines in heard] == [2, 2, 2] and len(api.log) == 6  # each was refused once


def test_the_words_of_geminis_transcription_model(tmp_path):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        r.terms.list = NAMES
        api.heard = ["This is the first sentence. And here comes the second one!", "今日は DAY 1 です。みんな、ありがとう。", "はい、どうも。"]
        return [await r.transcribe(speech(6.0)) for _ in range(3)]

    heard, api = [], MockApi()

    async def main():
        server = TestServer(api.app)
        await server.start_server()
        cfg = Config(tmp_path / "config.json")
        cfg.update({"providers": {"gemini": {"key": KEY, "base_url": str(server.make_url("/gem"))}}, "asr": {"provider": "gemini", "models": {"gemini": "gemini-transcribe-1"}},
                    "prompts": {"asr": "スターシップ、ファルコン", "instructions": ""}})
        async with aiohttp.ClientSession() as http:
            heard.extend(await play(cfg, http, Usage()))
        await server.close()

    asyncio.run(main())
    assert [[x.text for x in lines] for lines in heard] == [["This is the first sentence.", "And here comes the second one!"], ["今日は DAY 1 です。", "みんな、ありがとう。"], ["はい、どうも。"]]
    assert heard[0][0].start == pytest.approx(100.1, abs=0.05) and heard[1][0].lang == "ja"
    asked = [b["generation_config"]["transcription_config"] for b in api.log]
    assert asked[0]["custom_vocabulary"][:3] == ["スターシップ", "ファルコン", "みーたあ"] and [x.get("language_codes") for x in asked] == [None, None, None]


def test_a_slow_reply_is_not_waited_for():
    async def main():
        started = []

        async def ask():
            started.append(1)
            if len(started) == 1:
                await asyncio.sleep(5)
            return len(started)

        t = asyncio.get_running_loop().time()
        got = await impatient(ask, 0.05)
        quick = asyncio.get_running_loop().time() - t < 1

        async def fail():
            raise EngineError("no")

        with pytest.raises(EngineError):
            await impatient(fail, 1)
        return got, quick

    assert asyncio.run(main()) == (2, True)
