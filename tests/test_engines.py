import asyncio
import json
import types
from pathlib import Path

import aiohttp
import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from livesub import asr, knowledge, server, text
from livesub.api import NAMES as NAMES_OF_ENGINES
from livesub.api import EngineError, Tolerant, Usage, _explain
from livesub.asr import LanguageMemory, LocalWhisper, Recognizer, only_kana, reads_out
from livesub.chat import Held
from livesub.config import Config
from livesub.segmenter import FRAME_S, Segment
from livesub.terms import Terms
from livesub.translate import Translator, list_models
from mock_api import KEY, MockApi

PROMPTS = {"asr": "Space launch commentary.", "instructions": "SpaceX 星舰第十次试飞的直播。语气活泼"}


@pytest.fixture(autouse=True)
def clean():
    Tolerant._dropped.clear()


def go(tmp_path, fn, key=KEY, replies=(), **patch):
    async def main():
        api = MockApi()
        api.replies = list(replies)
        server = TestServer(api.app)
        await server.start_server()
        root = str(server.make_url("")).rstrip("/")
        cfg = Config(tmp_path / "config.json")
        cfg.update({"providers": {p: {"key": key, "base_url": root + path} for p, path in
                                  (("openai", "/v1"), ("elevenlabs", "/el"), ("deepseek", "/ds"), ("gemini", "/gem"), ("custom", "/v1"))}})
        cfg.update({"prompts": PROMPTS, **patch})
        try:
            async with aiohttp.ClientSession() as http:
                return await fn(cfg, http, Usage()), api
        finally:
            await server.close()

    return asyncio.run(main())


def speech(seconds=4.0):
    audio = np.random.default_rng(0).normal(0, 0.1, int(16000 * seconds)).astype(np.float32)
    return Segment(100.0, 100.0 + seconds, audio, 100.0)


def hear(cfg, http, usage):
    return Recognizer(cfg, http, usage).transcribe(speech())


def say(cfg, http, usage):
    return Translator(cfg, http, usage).translate(["Hello.", "The booster is back!"], [("Earlier line", "前一句")], "en")


def check_lines(lines):
    assert len(lines) == 2 and "|" not in lines[0].text  # nothing of the model's own marks
    assert 100 <= lines[0].start < lines[0].end <= lines[1].start < lines[1].end <= 104.01


@pytest.mark.parametrize("provider", ["openai", "elevenlabs", "deepseek", "gemini", "custom"])
def test_recognition(tmp_path, provider):
    lines, api = go(tmp_path, hear, asr={"provider": provider, "language": "en"})
    check_lines(lines)
    if provider == "openai":
        form = api.log[0]["form"]
        assert ("languages[]", "en") in form and ("prompt", PROMPTS["asr"]) in form
    if provider == "custom":
        form = dict(api.log[0]["form"])
        assert form["language"] == "en" and PROMPTS["asr"] in form["prompt"]


@pytest.mark.parametrize("provider", ["openai", "deepseek", "gemini", "custom"])
def test_translation_carries_the_custom_prompts(tmp_path, provider):
    (zh, fixes), api = go(tmp_path, say, translate={"provider": provider, "models": {"custom": "m"}})
    assert fixes == {}
    assert zh == ["译：Hello.", "译：The booster is back!"]
    sent = str(api.log[0])
    for piece in ("SpaceX 星舰第十次试飞的直播。语气活泼", "运用你对它的了解", "前一句"):
        assert piece in sent


NAMES = [{"name": f"名前{i}", "reading": "", "nick": f"みーた{c}", "zh": ""} for i, c in enumerate("あいうえお")]


def test_openai_listens_for_the_names_in_the_language_that_is_spoken(tmp_path):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        r.terms.list = NAMES
        return [await r.transcribe(speech()) for _ in range(3)]

    _, api = go(tmp_path, play, replies=[{"text": "こんにちは。", "languages": [{"code": "ja"}]}] * 3, asr={"provider": "openai"})
    forms = [x["form"] for x in api.log]
    assert [[v for k, v in f if k == "keywords[]"] for f in forms] == [["みーたあ", "みーたい", "みーたう", "みーたえ", "みーたお"]] * 3
    assert [dict(f).get("languages[]") for f in forms] == [None, None, "ja"] and ("include[]", "logprobs") in forms[0]


@pytest.mark.parametrize("reply, asked", [("", 2), ("みーたあ、みーたい、みーたう、みーたえ、みーたお", 2), ("みーたあ、こんにちは。", 1)])
def test_openai_is_asked_again_louder_when_it_gives_up_or_recites_the_names(tmp_path, reply, asked):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        r.terms.list = NAMES
        seg = speech()
        seg.audio /= 20
        return await r.transcribe(seg)

    lines, api = go(tmp_path, play, replies=[{"text": reply}], asr={"provider": "openai"})
    assert len(api.log) == asked and lines[0].text == ("This is the first sentence." if asked == 2 else reply)
    if asked == 2:
        assert "keywords[]" not in dict(api.log[1]["form"]) and api.log[1]["loudest"] > 7 * api.log[0]["loudest"]


def test_whisper_is_told_the_names(monkeypatch):
    heard = {}

    class Model:
        def transcribe(self, audio, **more):
            heard.update(more)
            words = [types.SimpleNamespace(word=w, start=np.float64(i * 0.5), end=np.float64(i * 0.5 + 0.4)) for i, w in enumerate(["やった", "！、", "１", "みーたん", "、", "だ。"])]
            return [types.SimpleNamespace(text="やった！みーたん、だ。", words=words, start=0.0, end=3.0, no_speech_prob=0.0, avg_logprob=-0.1, compression_ratio=1.0)], types.SimpleNamespace(language="ja")

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model())
    lines = local._run(speech(), "m", "auto", "ja", "", LanguageMemory(), "", ["みーたん", "しずく"])
    assert heard["hotwords"] == "みーたん、しずく" and [x.text for x in lines] == ["やった！！みーたん、だ。"] and {type(t) for x in lines for t in (x.start, x.end)} == {float}
    local._run(speech(), "m", "auto", "ja", "", LanguageMemory())
    assert heard["hotwords"] is None


class Mixed:
    """Takes everything for Korean, as Whisper does with music behind the talk, but writes down what is really said."""

    def __init__(self, text, certainty=-0.1, sounds="ko"):
        self.text, self.certainty, self.sounds, self.asked, self.looks = text, certainty, sounds, [], 0

    def detect_language(self, audio):
        self.looks += 1
        return self.sounds, 0.97, []

    def transcribe(self, audio, language, **more):
        self.asked.append(language)
        parts = [self.text] if language == "ko" else [self.text[i:i + 2] for i in range(0, len(self.text), 2)]  # Korean has spaces, Japanese has none
        step = 1.4 if len(parts) == 1 else 0.3
        words = [types.SimpleNamespace(word=w, start=i * step, end=(i + 1) * step) for i, w in enumerate(parts)]
        return [types.SimpleNamespace(text=self.text, words=words, start=0.0, end=words[-1].end, no_speech_prob=0.1, avg_logprob=self.certainty, compression_ratio=1.0)], None


@pytest.mark.parametrize("hurry", [True, False])
def test_what_is_written_says_which_language_is_spoken(monkeypatch, hurry):
    said, local, memory = "今日の生放送はこの5人でお送りしたいと思います。", LocalWhisper(), LanguageMemory()
    model = Mixed(said)
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    memory.heard("ko", 0.9), memory.heard("ko", 0.9)  # the tune at the start
    for _ in range(12):
        words, lang = local._words(speech(), "m", "auto", "auto", "", memory, hurry=hurry)
        assert "".join(w[2] for w in words) == said and lang == "ja"  # as one word of 1.4 s it was too much to be true
    if hurry:  # and it is remembered: hardly anything is heard twice
        assert model.looks <= 2 and len(model.asked) <= 15 and memory.usual == "ja"


def test_music_behind_the_talk_does_not_hold_up_a_live_stream(monkeypatch):
    """Radio was heard up to four times: as Japanese, as Korean, and twice more as Japanese."""
    said, local, memory = "今日の生放送はこの5人でお送りしたいと思います。", LocalWhisper(), LanguageMemory()
    model = Mixed(said, -0.3)  # not sure enough to rely on
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    memory.expect("ja")
    several = []
    for _ in range(40):
        model.asked = []
        words, lang = local._words(speech(), "m", "auto", "auto", "", memory, hurry=1)
        assert "".join(w[2] for w in words) == said and lang == "ja"
        several.append(len(model.asked))
    assert max(several) == 2 and several[8:].count(2) <= 4  # only when it is time to look at the language again
    model.text, model.certainty = "여러분 안녕하세요. 만나서 반갑습니다.", -0.3  # a guest from Korea
    langs = [local._words(speech(), "m", "auto", "auto", "", memory, hurry=1)[1] for _ in range(30)]
    assert langs.count("ko") >= 15 and langs[-3:] == ["ko"] * 3


def test_cheers_do_not_hold_up_a_live_stream(monkeypatch):
    """They sent it into a loop of up to seven seconds. In a recording there is time for that, and for what is really said again and again."""
    asked = []

    class Model(Mixed):
        def transcribe(self, audio, language, **more):
            asked.append(more["no_repeat_ngram_size"])
            return super().transcribe(audio, language, **more)

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model("次が最後の曲です。"))
    for hurry in (0, 1, 2):
        local._words(speech(), "m", "auto", "ja", "", LanguageMemory(), hurry=hurry)
    assert asked[0] == 0 and min(asked[1:]) > 6


def test_an_invention_neither_shows_nor_settles_the_language(monkeypatch):
    local, memory = LocalWhisper(), LanguageMemory()
    model = Mixed("여러분 안녕하세요.", -0.9)
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    for _ in range(5):
        assert local._words(speech(), "m", "auto", "auto", "", memory, hurry=True)[0] == []
    assert not memory.counts and model.looks == 5  # nothing understood, so every piece is looked at
    model.certainty = -0.2
    for _ in range(5):
        assert local._words(speech(), "m", "auto", "auto", "", memory, hurry=True)[0]
    assert memory.usual == "ko" and model.looks < 10


def test_other_languages_are_left_alone(monkeypatch):
    local, memory = LocalWhisper(), LanguageMemory()
    model = Mixed("今日は直播，大家好。我们开始吧の", sounds="zh")
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    assert local._words(speech(), "m", "auto", "auto", "", memory)[1] == "zh" and model.asked == ["zh"]
    model.sounds = "en"
    assert local._words(speech(), "m", "auto", "ja", "", LanguageMemory())[1] == "ja" and model.asked[1:] == ["ja"]  # chosen by the user


@pytest.mark.parametrize("model,calls", [("picky", 2), ("flaky", 3), ("chatty", 1), ("lazy", 2)])
def test_awkward_models(tmp_path, model, calls):
    (zh, _), api = go(tmp_path, say, translate={"provider": "custom", "models": {"custom": model}})
    assert zh == ["译：Hello.", "译：The booster is back!"] and len(api.log) == calls


def test_rejected_fields_are_dropped_once(tmp_path):
    lines, api = go(tmp_path, hear, asr={"provider": "custom", "models": {"custom": "old"}})
    check_lines(lines)
    assert len(api.log) == 2

    (zh, _), api = go(tmp_path, say, translate={"provider": "gemini", "models": {"gemini": "nothink"}})
    assert zh[0] == "译：Hello." and "thinkingConfig" not in api.log[-1]["generationConfig"] and len(api.log) == 3


def test_a_model_that_must_think_thinks_as_little_as_it_can(tmp_path):
    async def twice(cfg, http, usage):
        return await asyncio.gather(say(cfg, http, usage), say(cfg, http, usage)), await say(cfg, http, usage)

    ((first, second), third), api = go(tmp_path, twice, translate={"provider": "openai", "models": {"openai": "deep"}})
    assert first[0] == second[0] == third[0] == ["译：Hello.", "译：The booster is back!"]
    assert [(b["reasoning_effort"], "temperature" in b) for b in api.log] == [("none", True)] * 2 + [("low", True)] * 2 + [("low", False)] * 3


@pytest.mark.parametrize("provider", ["openai", "deepseek", "gemini"])
def test_wrong_and_missing_keys(tmp_path, provider):
    for key, words in (("wrong-key-000000", "API Key 无效"), ("", "未填写")):
        with pytest.raises(EngineError, match=words) as e:
            go(tmp_path, say, key=key, translate={"provider": provider})
        assert e.value.fatal and "abcdefghijk" not in str(e.value)


@pytest.mark.parametrize("key, model, words", [("wrong-key-000000", "scribe_v3", "API Key 无效"), ("", "scribe_v3", "未填写"), (KEY, "broke", "余额或额度不足")])
def test_problems_with_elevenlabs(tmp_path, key, model, words):
    with pytest.raises(EngineError, match=words) as e:
        go(tmp_path, hear, key=key, asr={"provider": "elevenlabs", "models": {"elevenlabs": model}})
    assert e.value.fatal and "abcdefghijk" not in str(e.value)


def test_elevenlabs_listens_for_the_names(tmp_path):
    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        r.terms.list = [{"name": "高橋めぐみ", "reading": "", "nick": "めぐみん、めぐみちゃん", "zh": ""}, {"name": "A[b]", "reading": "", "zh": ""},
                        *({"name": f"名前{i}", "reading": "", "zh": ""} for i in range(120))]
        return await r.transcribe(speech()), await r.transcribe(speech())

    settings = {"asr": {"provider": "elevenlabs", "models": {"elevenlabs": "old"}}, "prompts": {"asr": "スターシップ、これは一つの名前ではなくてとても長い文章なので、聞き取りの役には立ちませんから送らずに捨ててしまいましょう", "instructions": ""}}
    (first, second), api = go(tmp_path, play, **settings)
    check_lines(first)
    assert api.log[0]["terms"][:5] == ["スターシップ", "これは一つの名前ではなくてとても長い文章なので", "聞き取りの役には立ちませんから送らずに捨ててしまいましょう", "めぐみん", "めぐみちゃん"]
    assert len(api.log[0]["terms"]) == 100 and "A[b]" not in api.log[0]["terms"]
    assert [bool(x["terms"]) for x in api.log] == [True, False, False] and second == first  # this model does not take them


def test_elevenlabs_words_become_lines(tmp_path, monkeypatch):
    def words(text, *times):
        return [{"text": c, "start": a, "end": b, "type": "word"} if c != " " else {"text": " ", "start": a, "end": b, "type": "spacing"} for c, (a, b) in zip(text, times)]

    replies = [
        {"language_code": "jpn", "language_probability": 1.0, "words": words("はーい。 次", (0.1, 0.3), (1.4, 1.6), (1.6, 1.8), (1.8, 1.8), (1.8, 2.9), (2.9, 3.4))},
        {"language_code": "zho", "language_probability": 0.97, "words": words("以来。", (0.1, 0.5), (0.5, 0.9), (0.9, 0.9))},
        {"language_code": "eng", "language_probability": 0.12, "text": "", "words": []},
    ]

    async def reply(*a, **kw):
        return replies.pop(0)

    monkeypatch.setattr("livesub.asr.request", reply)

    async def play(cfg, http, usage):
        r = Recognizer(cfg, http, usage)
        return [[(x.text, x.lang) for x in await r.transcribe(speech(s))] for s in (4.0, 1.0, 4.0)]

    lines, _ = go(tmp_path, play, asr={"provider": "elevenlabs"})
    assert lines == [[("はーい。", "ja"), ("次", "ja")], [("以来。", "ja")], []]


def test_a_key_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setattr("livesub.config.environment", lambda: {"ELEVEBLABS_KEY": " a-key ", "OPENAI_API_KEY": "another"})
    cfg = Config(tmp_path / "c.json")
    assert (cfg.key("elevenlabs"), cfg.key("openai"), cfg.key("gemini")) == ("a-key", "another", "")
    cfg.update({"providers": {"elevenlabs": {"key": "typed in"}}, "asr": {"provider": "elevenlabs"}, "translate": {"provider": "same"}})
    assert cfg.key("elevenlabs") == "typed in" and cfg.translate_provider() == "none"
    monkeypatch.setattr("livesub.config.environment", lambda: {"GEMINI_KEY": "short name"})
    assert cfg.key("gemini") == "short name"


@pytest.mark.parametrize("job, provider, old, new, other, last", [
    ("asr", "gemini", "gemini-3.5-flash-lite", "gemini-4-carbon", "gemini-helium", 1),
    ("translate", "openai", "gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", 1),
    ("translate", "gemini", "gemini-3.5-flash-lite", "gemini-helium", "gemini-4-carbon", 4),
])
def test_an_old_default_gives_way_to_the_new_one(tmp_path, job, provider, old, new, other, last):
    def model(saved):
        (tmp_path / "c.json").write_text(json.dumps(saved), "utf-8")
        return Config(tmp_path / "c.json")[job]["models"][provider]

    assert model({}) == new
    assert model({job: {"models": {provider: old}}}) == new  # the default when it was saved
    assert model({"version": last, job: {"models": {provider: old}}}) == new
    assert model({"version": last + 1, job: {"models": {provider: old}}}) == old  # chosen since
    assert model({job: {"models": {provider: other}}}) == other


def test_engines_have_the_same_names_everywhere():
    page = {f: (Path(__file__).parent.parent / "extension" / f).read_text("utf-8") for f in ("panel.js", "setup.js")}
    for name, title in NAMES_OF_ENGINES.items():
        assert title.endswith((" API", " 订阅")) == (name not in ("custom", "plamo")), title
        if name not in ("custom", "plamo"):
            assert f"{name}: '{title}'" in page["panel.js"] and f"['{name}', '{title}', " in page["setup.js"], title


def test_the_defaults_of_the_sync_and_the_subtitles(tmp_path):
    def now(saved):
        (tmp_path / "c.json").write_text(json.dumps(saved), "utf-8")
        cfg = Config(tmp_path / "c.json")
        return cfg["version"], cfg["sync"], cfg["ui"].get("mode")

    page = (Path(__file__).parent.parent / "extension" / "draw.js").read_text("utf-8")
    calm = {"mode": "calm", "total": 15}
    assert now({}) == (8, calm, None) and "mode: 'both'" in page  # the page fills in what is not saved
    # Until 3.1.1 the defaults were saved along with everything else, as soon as anything was changed.
    old = {"version": 2, "sync": {"mode": "auto", "delay": 20, "lookahead": 8}, "ui": {"mode": "zh", "size": 7}}
    assert now(old) == now({"sync": {"lookahead": 8}, "ui": {"mode": "zh"}}) == (8, calm, "both")
    assert now(old | {"version": 3}) == now(old | {"version": "?"}) == (8, calm, "zh")  # chosen since
    # Until 3.1.4 there were three ways of being late.
    assert now({"version": 3, "sync": {"mode": "fast", "near": 3.0}})[1] == {"mode": "near", "total": 15}
    assert [now({"version": 3, "sync": {"mode": "manual", "delay": x}})[1]["total"] for x in (5, 22, 90)] == [10, 22, 30]
    assert now({"version": 4, "sync": {"mode": "near", "total": 12}})[1] == {"mode": "near", "total": 12}


def test_the_defaults_for_songs_and_files_about_topics(tmp_path, as_shipped):
    def now(saved):
        (tmp_path / "c.json").write_text(json.dumps(saved), "utf-8")
        cfg = Config(tmp_path / "c.json")
        return cfg["songs"], cfg["make_knowledge"]

    new = Config(tmp_path / "none.json")
    assert (new["songs"], new["make_knowledge"], new["knowledge"], new["asr"]["second"], new.fresh) == ("lyrics", False, "ask", "off", True)
    old = {"version": 5, "songs": "heard", "make_knowledge": False}
    assert now(old) == now(old | {"configured": False}) == ("lyrics", False)
    # It was on by default until 3.8.0. Who has seen that in the guide and left it on keeps it.
    assert now({"version": 7, "make_knowledge": True}) == ("lyrics", False) and now({"version": 7, "configured": True, "make_knowledge": True}) == ("lyrics", True)
    (tmp_path / "c.json").write_text('{"version": 7, "configured": true, "knowledge": "auto"}', "utf-8")
    assert Config(tmp_path / "c.json")["knowledge"] == "ask"
    (tmp_path / "c.json").write_text('{"version": 8, "configured": true, "knowledge": "auto"}', "utf-8")
    assert Config(tmp_path / "c.json")["knowledge"] == "auto", "chosen since"
    # Who has been through the guide was not asked, so their quota is not used. What they chose stays.
    assert now(old | {"configured": True}) == now({"version": 4, "configured": True}) == ("lyrics", False)
    assert now(old | {"configured": True, "make_knowledge": True, "songs": "quiet"}) == ("quiet", True)
    assert now(old | {"version": 6}) == ("heard", False)


def test_the_effort_for_files_about_topics(tmp_path):
    def now(saved):
        (tmp_path / "c.json").write_text(json.dumps(saved), "utf-8")
        return Config(tmp_path / "c.json")["make_effort"]

    # Until 3.6.1 it was "high", which was saved along with everything else.
    assert Config(tmp_path / "none.json")["make_effort"] == now({"version": 6, "make_effort": "high"}) == "medium"
    assert now({"version": 6, "make_effort": "max"}) == "max" and now({"version": 7, "make_effort": "high"}) == "high"


@pytest.mark.parametrize("gb, model", [(0, "large-v3-turbo"), (8, "large-v3-turbo"), (10, "large-v3-turbo"), (12, "large-v3"), (24, "large-v3")])
def test_the_local_model_goes_by_the_graphics_card(tmp_path, monkeypatch, gb, model):
    async def begin():
        app = server.App()
        runner = web.AppRunner(app.build())
        await runner.setup()
        await runner.cleanup()
        return app.cfg["asr"]["local_model"]

    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "c.json"))
    monkeypatch.setattr(server, "graphics_card", lambda patience=0: {"name": "x", "gb": gb} if gb else None)
    assert asyncio.run(begin()) == model
    Config(tmp_path / "c.json").update({"asr": {"local_model": "small"}})
    assert asyncio.run(begin()) == "small", "a choice stays"
    code = (Path(__file__).parent.parent / "extension" / "picks.js").read_text("utf-8")
    assert f"(gpu?.gb ?? 0) > {server.LARGE} ? 'large-v3' : 'large-v3-turbo', second: 'off'" in code


def test_missing_model_is_explained(tmp_path):
    with pytest.raises(EngineError, match="接口或模型不存在"):
        go(tmp_path, say, translate={"provider": "openai", "models": {"openai": "missing"}})


def test_a_spending_cap_is_explained():
    text = ('{"error": {"code": 429, "message": "Your project is temporarily rate-limited to prevent exceeding its monthly spending cap. '
            'Please raise your project spend cap or wait before retrying.", "status": "RESOURCE_EXHAUSTED"}}')
    e = _explain("gemini", 429, text)
    assert e.fatal and "消费上限" in str(e)
    assert not _explain("gemini", 429, "{}").fatal


def test_model_lists(tmp_path):
    names, _ = go(tmp_path, lambda c, h, u: list_models(c, h, "openai"))
    assert names == ["a", "b"]
    names, _ = go(tmp_path, lambda c, h, u: list_models(c, h, "gemini"))
    assert names == ["g1"]
    names, _ = go(tmp_path, lambda c, h, u: list_models(c, h, "elevenlabs"))
    assert names == ["scribe_v3", "scribe_v2"]


def test_keys_are_not_stored_or_shown_in_the_clear(tmp_path):
    def look(cfg, http, usage):
        async def run():
            return cfg.path.read_text("utf-8"), str(cfg.public())
        return run()

    (disk, page), _ = go(tmp_path, look)
    assert KEY not in disk and KEY not in page
    assert Config(tmp_path / "config.json").key("openai") == KEY


def test_a_short_sentence_before_a_pause_gets_its_own_line(tmp_path, monkeypatch):
    seg = speech(11.0)
    probs = np.ones(int(11 / FRAME_S), np.float32)
    probs[int(1.2 / FRAME_S):int(2.8 / FRAME_S)] = 0  # says two words, waits, goes on
    seg.probs = probs

    async def reply(self, *a):
        return "ここ溝。雪に覆われた側溝に気づかなかったという。"

    monkeypatch.setattr(Recognizer, "_deepseek", reply)
    lines, _ = go(tmp_path, lambda c, h, u: Recognizer(c, h, u).transcribe(seg), asr={"provider": "deepseek"})
    assert [x.text for x in lines] == ["ここ溝。", "雪に覆われた側溝に気づかなかったという。"]
    assert lines[0].end <= 101.4 and lines[1].start >= 102.6


def test_misheard_words_are_reported_and_remembered(tmp_path):
    async def twice(cfg, http, usage):
        t = Translator(cfg, http, usage)
        return await t.translate(["The rocked is on the pad."], [], "en"), await t.translate(["Go."], [], "en"), await t.translate(["A rocked!"], [], "en")

    ((zh, fixes), *_), api = go(tmp_path, twice, translate={"provider": "openai"})
    assert fixes == {"rocked": "rocket"}  # and not the word that was never said
    assert "known_fixes" not in api.log[0]["messages"][1]["content"]
    assert "known_fixes" not in api.log[1]["messages"][1]["content"]  # it has nothing to do with this line
    assert '"known_fixes": [{"heard": "rocked", "meant": "rocket"}]' in api.log[2]["messages"][1]["content"]


@pytest.mark.parametrize("provider", ["openai", "deepseek", "gemini", "custom"])
def test_names_from_the_background_reach_every_translation(tmp_path, provider):
    async def play(cfg, http, usage):
        terms = Terms(cfg, http, usage)
        terms.page = "标题：Starship 第 12 次试飞"
        await terms.study()
        again = Terms(cfg, http, usage)
        again.channel, again.page = "SpaceX", terms.page
        await again.study()  # from the file, without a second request
        await Translator(cfg, http, usage, again).translate(["Hello."], [], "en")
        return terms, again

    (terms, again), api = go(tmp_path, play, translate={"provider": provider, "models": {"custom": "m"}})
    assert terms.list == again.list == [{"name": "Starship", "reading": "", "zh": "星舰"}, {"name": "ひなた", "reading": "", "zh": "ヒナタ", "nick": "ひなちゃん"}, {"name": "スマブラ", "reading": "すまぶら", "zh": "スマブラ"}]
    assert terms.state == again.state == "ready" and len(api.log) == 2
    asked, line = api.log
    if provider == "gemini":
        assert asked["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"} and line["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
        system = line["systemInstruction"]["parts"][0]["text"]
    else:
        assert asked["messages"][1]["content"] == f"【自定义要求】\n{PROMPTS['instructions']}\n\n【节目页面】\n标题：Starship 第 12 次试飞"
        system = line["messages"][0]["content"]
    assert "Starship｜Starship｜星舰\nひなた｜ひなた（也叫ひなちゃん）｜ヒナタ\nすまぶら｜スマブラ｜スマブラ" in system and "频道：SpaceX\n内容：星舰的 发射直播\n" in system
    if provider == "openai":
        assert asked["reasoning_effort"] == "low" and line["reasoning_effort"] == "none" and "temperature" in line


def test_geminis_api_is_asked_in_one_conversation(tmp_path, monkeypatch):
    """It charged the full price for the instructions with every question that stood alone: 4 dollars an hour instead of 2."""
    monkeypatch.setattr(Held, "idle", [])

    async def play(cfg, http, usage):
        t = Translator(cfg, http, usage)
        ask = lambda line, before=(): t.translate([line], before, "en")  # noqa: E731
        await ask("The first sentence.")
        await ask("The second sentence.", [("The first sentence.", "第一句"), ("Something unheard of.", "没听过")])
        await asyncio.gather(ask("Two at once."), ask("Each by itself."))  # one of them has to begin anew
        Held.idle[0].since -= Held.LASTS
        Held.idle[1].since -= Held.LASTS
        await ask("Much later.")  # nothing of it is in the cache any more
        cfg.data["providers"]["gemini"]["key"] = "wrong-key-000000"
        with pytest.raises(EngineError):
            await ask("In vain.")
        return len(Held.idle)

    left, api = go(tmp_path, play, translate={"provider": "gemini"})
    first, second, third, fourth, later, vain = ([[p["parts"][0]["text"] for p in b["contents"]] for b in api.log])
    assert [len(x) for x in (first, second, later, vain)] == [1, 3, 1, 1] and sorted((len(third), len(fourth))) == [1, 5] and left == 1
    assert second[0] == first[0] and [p["role"] for p in api.log[1]["contents"]] == ["user", "model", "user"]
    assert "Something unheard of." in second[-1] and "The first sentence." not in second[-1], "it knows that already"


def test_a_long_conversation_with_gemini_ends(monkeypatch):
    monkeypatch.setattr(Held, "idle", [])
    for n in range(60):
        talk = Held.take(("a",))
        if n and not talk.turns:
            break
        talk.rest(5000 + 300 * talk.turns, 50)
    assert 8 < n <= 41 and not Held.idle


def test_gemini_listens_with_the_names(tmp_path):
    async def play(cfg, http, usage):
        terms = Terms(cfg, http, usage)
        await terms.study()
        return await Recognizer(cfg, http, usage, terms).transcribe(speech())

    lines, api = go(tmp_path, play, asr={"provider": "gemini"}, translate={"provider": "same"})
    check_lines(lines)
    heard = next(b for b in api.log[1:] if "systemInstruction" in b)
    assert "Starship、ひなちゃん、スマブラ" in heard["systemInstruction"]["parts"][0]["text"]


@pytest.mark.parametrize("change, state, calls", [
    ({"prompts": {"instructions": "语气活泼"}}, "ready", 1),  # nothing to look up in there
    ({"prompts": {"instructions": " "}}, "", 0),
    ({"translate": {"provider": "none"}}, "", 0),
    ({"translate": {"provider": "openai", "models": {"openai": "missing"}}}, "failed", 1),
])
def test_doing_without_names(tmp_path, change, state, calls):
    async def play(cfg, http, usage):
        terms = Terms(cfg, http, usage)
        await terms.study()
        return terms

    terms, api = go(tmp_path, play, **({"translate": {"provider": "openai"}} | change))
    assert (terms.state, terms.list, len(api.log)) == (state, [], calls) and bool(terms.note) == (state == "failed")


def test_names_nobody_translated_are_shown_in_katakana():
    rows = [("えいがさき最終章", "えいがさき最终章"), ("ほーみん", ""), ("トキメキ総まとめ", ""), ("矢野妃菜喜のGAME", ""), ("虹ヶ咲", "虹咲")]
    found = Terms._parse({"terms": [{"name": a, "zh": b} for a, b in rows]})["terms"]
    assert [x["zh"] for x in found] == ["エイガサキ最终章", "ホーミン", "トキメキ総まとめ", "矢野妃菜喜のGAME", "虹咲"]


def test_a_nearly_called_name_is_pointed_out(tmp_path):
    async def play(cfg, http, usage):
        terms = Terms(cfg, http, usage)
        terms.list = [{"name": "中須かすみ", "reading": "なかすかすみ", "nick": "かすみん", "zh": "中须霞"}]
        t = Translator(cfg, http, usage, terms)
        first = await t.translate(["やすみちゃん、来た。"], [], "ja")
        t.known["やすみちゃん"] = "かすみちゃん"
        await t.translate(["やすみちゃん、帰った。"], [], "ja")
        terms.list = []
        await t.translate(["やすみちゃん。"], [], "ja")
        return first

    (zh, _), api = go(tmp_path, play, translate={"provider": "openai"})
    assert zh == ["译：ヤスミ酱、来た。"]
    asked = [json.loads(b["messages"][1]["content"]) for b in api.log]
    assert [b.get("maybe") for b in asked] == [[{"heard": "やすみちゃん", "meant": "かすみちゃん"}], None, None]
    assert ["maybe 是程序" in b["messages"][0]["content"] for b in api.log] == [True, True, False]


@pytest.mark.parametrize("names, meant, zh", [
    ([{"name": "桜坂しずく", "reading": "おうさか しずく", "nick": "しずくちゃん", "zh": "樱坂雫"}], "桜坂しずくさん", "雫"),
    ([], None, "大阪"),
])
def test_a_correction_that_sounds_different_is_refused(tmp_path, names, meant, zh):
    async def play(cfg, http, usage):
        t = Translator(cfg, http, usage)
        t.terms.list = names
        return await t.translate(["次です。", "大阪さんはね、今日はいない。"], [], "ja"), t.known

    ((out, fixes), known), api = go(tmp_path, play, translate={"provider": "openai"})
    assert out == ["爱次です。", zh + "大阪さんはね、今日はいない。"] and fixes == known == ({"大阪さん": meant} if meant else {})
    first, second = (json.loads(b["messages"][1]["content"]) for b in api.log)
    assert "rejected_fixes" not in first and second["rejected_fixes"] == [{"heard": "大阪さん", "meant": "愛さん"}]
    assert [x["id"] for x in second["lines"]] == [2] and second.get("maybe") == ([{"heard": "大阪さん", "meant": meant}] if meant else None)


@pytest.mark.parametrize("second, right", [("次です。愛さんはね、今日はいない。", True), ("大阪さんは今日いない。愛さんは？", False), ("今日はいない。", False), ("", False)])
def test_unless_the_second_engine_heard_the_very_word(tmp_path, second, right):
    async def play(cfg, http, usage):
        return await Translator(cfg, http, usage).translate(["次です。", "大阪さんはね、今日はいない。"], [], "ja", second=second)

    (_, fixes), api = go(tmp_path, play, translate={"provider": "openai"})
    assert fixes == ({"大阪さん": "愛さん"} if right else {}) and len(api.log) == 2 - right
    assert [json.loads(b["messages"][1]["content"]).get("second_hearing", "") for b in api.log] == [second, ""][:len(api.log)]  # it goes along once, with all the lines


@pytest.mark.parametrize("page, found", [("标题：三人组", "ABCS"), ("标题：三人组，再问就错", "AS")])
def test_missing_characters_are_asked_for(tmp_path, page, found):
    async def play(cfg, http, usage):
        terms = Terms(cfg, http, usage)
        terms.page = page
        await terms.study()
        return terms

    terms, api = go(tmp_path, play, translate={"provider": "openai"})
    assert "".join(x["name"] for x in terms.list) == found and terms.about == "三人组的节目" and len(api.log) == 2


def test_a_line_with_the_whole_passage_in_it_is_translated_again(tmp_path):
    async def run(cfg, http, usage):
        return await Translator(cfg, http, usage).translate(["詰め込みです。", "そうです。"], [], "ja", second="ぜんぶ" * 20)

    (zh, _), api = go(tmp_path, run, translate={"provider": "openai"})
    assert zh == ["译：詰め込みです。", "译"] and len(api.log) == 2
    again = json.loads(api.log[1]["messages"][1]["content"])
    assert [x["text"] for x in again["lines"]] == ["詰め込みです。"] and "second_hearing" not in again


PLAMO = {"provider": "custom", "models": {"custom": "plamo-3-translate-8b-Q4_K_M.gguf"}}


FILED = {"name": "虹咲", "match": ["虹咲"], "entries": [
    {"kind": "角色", "ja": "三船栞子", "read": "みふねしおりこ", "zh": "三船栞子"}, {"kind": "昵称", "ja": "かすみん", "zh": "小霞霞", "who": "中须霞"},
    {"kind": "昵称", "ja": "ランジュちゃん", "zh": "岚珠", "who": "钟岚珠"}, {"kind": "歌曲", "ja": "きた", "zh": "来了"}]}


def test_a_model_that_only_translates(tmp_path):
    knowledge.FOLDER.mkdir()
    (knowledge.FOLDER / "虹咲.json").write_text(json.dumps(FILED, ensure_ascii=False), "utf-8")

    async def run(cfg, http, usage):
        cfg.update({"knowledge": "auto", "prompts": {"asr": "", "instructions": "虹咲的广播"}})
        terms = Terms(cfg, http, usage)
        terms.title = "放送室"
        await terms.study()
        t = Translator(cfg, http, usage, terms)
        assert not t.compares and terms.state == "ready" and terms.topic
        lines = ["かすみんだよ", "らんじゅが\nきた", "三船栞子"]
        return await t.translate(lines, [("前", "之前"), ("まだ", "")], "ja", second="x"), await t.translate(["……"], [])

    ((zh, fixes), (nothing, _)), api = go(tmp_path, run, translate=PLAMO)
    assert zh == ["译：かすみんだよ", "译：らんじゅが きた", "译：三船栞子"] and fixes == {} and nothing == [None]
    assert not any("messages" in b for b in api.log)  # it is not asked to think of names
    first = api.log[0]["prompt"]
    assert "<|plamo:tag|>context<|plamo:msg|>放送室<|plamo:tag|>input<|plamo:key|>lang<|plamo:val|>ja<|plamo:msg|>前<|plamo:tag|>output<|plamo:key|>lang<|plamo:val|>zh<|plamo:msg|>之前<|plamo:tag|>glossary" in first
    for pair in ("かすみん<|plamo:item|>小霞霞", "らんじゅ<|plamo:item|>岚珠", "三船栞子<|plamo:item|>三船栞子"):
        assert f"<|plamo:index|>{pair}" in first
    assert first.count("<|plamo:item|>") == 3  # きた is a song, but in hiragana it is just a word
    assert "まだ" not in first and len(api.log) == 4  # three lines, then one and two of them, then the silent one


def test_another_custom_model_is_asked_as_usual(tmp_path):
    (zh, _), api = go(tmp_path, say, translate={"provider": "custom", "models": {"custom": "gemma-4-12b-it"}})
    assert zh == ["译：Hello.", "译：The booster is back!"] and "messages" in api.log[0]


@pytest.mark.parametrize("text, kana", [
    ("わたしたちはすごくしあわせだよ！こんなにしあわせだから、みんなのゆめをせかいじゅうにはこべたらいいのに！でもきっとおもいよね。", True),
    ("わたしたちはすごく幸せだよ！こんなに幸せだから、みんなの夢を世界中に運べたらいいのに！でもきっと重いよね。", False),
    ("かわいい!かわいい!もこもこだね。かわいい!かわいい!もこもこだね。かわいい!かわいい!かわいい!かわいい!", False), ("ありがとうございました！", False),
])
def test_a_text_all_in_kana(text, kana):
    assert only_kana(text) == kana


def test_whisper_listens_without_the_names_when_they_spoil_its_writing(monkeypatch):
    asked = []

    class Model(Mixed):
        def transcribe(self, audio, hotwords, **more):
            asked.append(hotwords)
            self.text = "わたしたちはすごくしあわせだからみんなのゆめをせかいじゅうにはこべたらいいのにでもきっとおもいよね" if hotwords else "幸せだから夢を世界中に運べたらいいのに。"
            return super().transcribe(audio, **more)

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model(""))
    lines = local._run(speech(20.0), "m", "auto", "ja", "", LanguageMemory(), "", ["みーたん"])
    assert "".join(x.text for x in lines) == "幸せだから夢を世界中に運べたらいいのに。" and asked == ["みーたん", None]


def test_whisper_takes_half_the_space_once_the_graphics_card_is_full(monkeypatch):
    local, loaded, left = LocalWhisper(), [], [5000]

    def load(name, device):
        if local.model is None:
            loaded.append(local.tight)
            local.model = Model("次が最後の曲です。")
        return local.model

    Model = Mixed
    local.device = "GPU"
    monkeypatch.setattr(local, "_load", load)
    monkeypatch.setattr(asr, "room", lambda: left[0])
    hear = lambda: local._run(speech(20.0), "m", "auto", "ja", "", LanguageMemory())  # noqa: E731
    assert hear() and hear() and loaded == [False]
    left[0] = 300  # a game was started, and the card was full for a moment in the middle of the work
    local.watch()
    left[0] = 1500
    assert hear() and hear() and loaded == [False, True]  # and it stays like that
    assert not local.crowded()
    left[0] = 300
    assert local.crowded()  # nothing more can be saved
    left[0] = None  # nobody can tell
    assert hear() and loaded == [False, True]


def test_whisper_leaves_room_for_plamo_from_the_start(tmp_path, monkeypatch):
    import ctranslate2
    import faster_whisper

    loaded = []
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    monkeypatch.setattr(faster_whisper, "WhisperModel", lambda path, device, compute_type: loaded.append(compute_type) or types.SimpleNamespace(transcribe=lambda *a, **k: None, model=types.SimpleNamespace(compute_type=compute_type)))
    monkeypatch.setattr(asr, "room", lambda: 6000)
    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda device: able)
    able = {"float16", "int8_float16", "int8_float32", "float32"}
    (tmp_path / "model.bin").write_bytes(b"x")
    for wanted, state, kind in ((False, "idle", "float16"), (True, "loading", "int8_float16"), (True, "error", "float16")):
        monkeypatch.setattr(asr.PLAMO, "wanted", wanted)  # it is loading as well, and has not taken its part yet
        monkeypatch.setattr(asr.PLAMO, "state", state)
        LocalWhisper()._load(str(tmp_path), "auto")
        assert loaded.pop() == kind and not loaded
    able = {"int8", "int8_float32", "float32"}  # a GTX 1060
    local = LocalWhisper()
    local._load(str(tmp_path), "auto")
    assert loaded == ["int8_float32"] and local.device == "GPU" and local.tight, "there is nothing smaller to change to later"


def test_the_same_word_over_and_over_is_no_talk(monkeypatch):
    class Model(Mixed):
        def transcribe(self, audio, **more):
            (part,), info = super().transcribe(audio, **more)
            self.text = "ケロ" * 60
            (loop,), _ = super().transcribe(audio, **more)
            loop.compression_ratio = part.compression_ratio = 20.0  # its own figure is for both together
            self.text = "次が最後の曲です。"
            return [part, loop], info

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model("次が最後の曲です。"))
    assert [x.text for x in local._run(speech(20.0), "m", "auto", "ja", "", LanguageMemory())] == ["次が最後の曲です。"]


def test_a_song_at_the_start_does_not_settle_the_language(monkeypatch):
    class Model(Mixed):
        def transcribe(self, audio, language, **more):
            self.text, self.certainty = ("ミツバチの皆さん、最高だったね。", -0.2) if language == "ja" else ("Oh, the bees over there!", -0.6)
            return super().transcribe(audio, language, **more)

    local, memory = LocalWhisper(), LanguageMemory()
    memory.heard("en", 0.9), memory.heard("en", 0.95)
    model = Model("", sounds="ja")
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    memory.rely()  # the next pieces are taken for English without another look
    words, lang = local._words(speech(), "m", "auto", "auto", "", memory, hurry=1)
    assert lang == "ja" and "".join(w[2] for w in words).startswith("ミツバチ") and model.asked[0] == "en"


def test_what_it_was_told_is_not_taken_for_talk(monkeypatch):
    names, style = ["せつ菜", "A・ZU・NA", "QU4RTZ", "DiverDiva"], "はい、皆さんこんばんは。今日は、よろしくお願いします！"

    class Model(Mixed):
        def transcribe(self, audio, hotwords, **more):
            self.text = "、".join(names) + " " + style if hotwords else "次が最後の曲です。"
            return super().transcribe(audio, hotwords=hotwords, **more)

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model(""))
    assert "".join(x.text for x in local._run(speech(20.0), "m", "auto", "ja", "", LanguageMemory(), "", names)) == "次が最後の曲です。"
    assert not reads_out(style, names, style) and not reads_out("A・ZU・NA、QU4RTZ、DiverDivaの皆さん、こんばんは。", names, style)  # really said


def test_what_was_said_before_it_got_stuck_is_kept(monkeypatch):
    good, asked = ["嬉しい、", "また", "会いに", "来てよね、", "絶対", "だよ、"], []

    class Model(Mixed):
        better = False

        def transcribe(self, audio, hotwords, **more):
            asked.append(hotwords)
            parts = ["白の方", "もありがとう。"] if self.better and not hotwords else good + ["ありがとう、"] * 60
            words = [types.SimpleNamespace(word=w, start=i * 0.3, end=(i + 1) * 0.3) for i, w in enumerate(parts)]
            return [types.SimpleNamespace(text="".join(parts), words=words, start=0.0, end=words[-1].end, no_speech_prob=0.1, avg_logprob=-0.2, compression_ratio=1.0)], None

    local, model, seg = LocalWhisper(), Model(""), speech(20.0)
    seg.probs = np.ones(int(20 / FRAME_S), np.float32)
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    assert "".join(x.text for x in local._run(seg, "m", "auto", "ja", "", LanguageMemory(), "", ["みーたん"])) == "嬉しい、また会いに来てよね、絶対だよ、"
    model.better = True  # without the names it does not get stuck at all
    assert "".join(x.text for x in local._run(seg, "m", "auto", "ja", "", LanguageMemory(), "", ["みーたん"])) == "白の方もありがとう。" and asked == ["みーたん", None] * 2


def test_odd_signs_are_read_as_what_they_stand_for(monkeypatch):
    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Mixed("お花なのは\ufe51褒めてくれていいんですよ\uf970うん、そうだね。"))
    lines = local._run(speech(20.0), "m", "auto", "ja", "", LanguageMemory())
    assert "".join(x.text for x in lines) == "お花なのは、褒めてくれていいんですよ。うん、そうだね。"


@pytest.mark.parametrize("hurry", [0, 1])
def test_what_a_topic_is_spoken_in_is_tried_before_another_language_is_believed(monkeypatch, hurry):
    class Model(Mixed):
        """Takes Japanese over loud music for Russian, and then translates."""
        sure = {"ja": -0.35, "ru": -0.5}

        def transcribe(self, audio, language, **more):
            self.text, self.certainty = {"ja": "そこのミツバチさんたち。"}.get(language, "Эй, пчёлки!"), self.sure[language]
            return super().transcribe(audio, language, **more)

    local, memory = LocalWhisper(), LanguageMemory()
    memory.expect("ja")
    model = Model("", sounds="ru")
    monkeypatch.setattr(local, "_load", lambda name, device: model)
    for _ in range(9):
        assert local._words(speech(), "m", "auto", "auto", "", memory, hurry=hurry)[1] == "ja"
    model.sure = {"ja": -0.9, "ru": -0.2}  # a guest who does speak it
    memory.doubt()
    assert [local._words(speech(), "m", "auto", "auto", "", memory, hurry=0)[1] for _ in range(15)] == ["ru"] * 15 and memory.usual == "ru"
    assert text.is_junk("Субтитры сделал DimaTorzok", True)
