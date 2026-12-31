"""The name of a channel, or of whoever put a video on a site, is not to be written down where nobody said it."""
import json

import pytest

from livesub import about, knowledge, lookup, prompts, resolver
from livesub.asr import LanguageMemory, LocalWhisper, put_in
from livesub.config import Config
from livesub.sound import heard_in
from livesub.terms import Terms
from test_engines import Mixed, speech
from test_recordings import FakeYtdlp


def info(**more):
    return {"title": "2nd day1", "is_live": False, "requested_formats": [{"url": "https://cdn.example/v.mp4"}], "tags": ["AI"]} | more


@pytest.mark.parametrize("site, more, channel, poster", [
    ("BiliBili", {"uploader": "川村玲奈"}, "", "川村玲奈"), ("Youtube", {"channel": "川村玲奈"}, "川村玲奈", ""), ("Niconico", {"uploader": "あきな"}, "あきな", "")])
def test_who_put_it_on_the_site_is_not_the_channel(monkeypatch, site, more, channel, poster):
    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", FakeYtdlp(info(extractor_key=site, **more)))
    s = resolver._ytdlp("https://www.example.com/video/1", "best", [])
    assert (s.author, s.poster) == (channel, poster) and s.title == f"{channel or poster} · 2nd day1"  # the player shows it as before
    assert s.about.splitlines()[0] == (f"投稿者：{poster}" if poster else f"频道：{channel}")


def test_names_from_the_web_are_not_looked_for_by_who_put_it_there():
    page = about.from_ytdlp(info(uploader="川村玲奈"), True)
    assert "川村玲奈" in page and not lookup.named(page)[0].count("川村玲奈") and "川村玲奈" in lookup.named(page.replace("投稿者", "频道"))[0]


def test_names_of_the_same_poster_are_found_again_but_old_lists_are_not(tmp_path):
    t = Terms(Config(tmp_path / "config.json"), None, None)
    t.channel, t.title = "川村玲奈", "p09"
    old = t._marks("频道：川村玲奈")
    t.channel, t.poster = "", "川村玲奈"
    new = t._marks("投稿者：川村玲奈")
    assert old["channel"] == new["channel"] and old["page"] != new["page"] and t.video == ("", "p09", "")


def test_a_list_from_before_does_not_bring_the_poster_back(tmp_path):
    t = Terms(Config(tmp_path / "config.json"), None, None)
    t.poster, t.title = "川村玲奈", "学園アイドルマスター p09"
    rows = [{"name": n, "reading": "", "zh": n, "nick": ""} for n in ("川村玲奈", "学園アイドルマスター")]
    old = {"at": 0, "by": "ai", "about": "", "channel": t._marks("")["channel"]}
    assert t._related({"a": old | {"terms": rows[:1]}}, "投稿者：川村玲奈\n标题：2nd day1") == []  # nothing but the poster in common
    assert [r["name"] for r in t._related({"a": old | {"terms": rows}}, "投稿者：川村玲奈\n标题：学園アイドルマスター p09")] == ["学園アイドルマスター"]


def test_a_fan_who_goes_by_a_name_is_not_that_person():
    knowledge.FOLDER.mkdir()
    for name, match in (("川村玲奈", ["川村玲奈"]), ("虹咲", ["虹咲", "虹之咲"])):
        (knowledge.FOLDER / f"{name}.json").write_text(json.dumps({"name": name, "match": match, "entries": [{"ja": "あ", "zh": "啊"}]}, ensure_ascii=False), "utf-8")
    chosen = lambda text: getattr(knowledge.choose("auto", text), "name", "")
    assert chosen("【节目页面】\n投稿者：川村玲奈\n标题：2nd day1") == "" and chosen("【节目页面】\n投稿者：川村玲奈\n标题：川村玲奈のラジオ") == "川村玲奈"
    assert chosen("【节目页面】\n频道：川村玲奈\n标题：雑談") == "川村玲奈" and chosen("【节目页面】\n投稿者：虹之咲字幕组\n标题：第1回") == "虹咲"


def test_which_names_are_in_doubt():
    names = ["せつ菜", "歩夢"]
    assert put_in("川村玲奈 はい、どうぞ。", names, "川村玲奈") == ["川村玲奈"] and not put_in("はい、どうぞ。", names, "川村玲奈")
    assert put_in("せつ菜ちゃん！ せつ菜ちゃん！", names, "") == ["せつ菜"] and not put_in("せつ菜ちゃん、おはよう。", names, "") and not put_in("", names, "")


def test_a_name_is_known_by_its_sound():
    assert heard_in("あきなさんち", "あきなさんちの配信です") and heard_in("かすみん", "かすみちゃん") and not heard_in("かわむられいな", "かいえんじゃ")
    assert heard_in("かわむられいな", "あ" * 95 + "、" + "い" * 95 + "。かわむらレナです") and not heard_in("川村玲奈", "かわむられいな") and not heard_in("川村玲奈", "")  # no dictionary here
    assert not heard_in("BZnCu", "ありがとう") and heard_in("BZnCu", "bzncuです")


@pytest.mark.parametrize("hurry", [0, 1])
@pytest.mark.parametrize("told, alone, names, kept", [
    ("かわむられいな かいえんじゃ！", "かいえんじゃ！", [], False), ("かわむられいなです、よろしく。", "かわむらレナです、よろしく。", [], True),
    ("かわむられいな", "つぎがさいごのきょくです。", ["かわむられいな", "あゆむ"], False)])
def test_what_nobody_said_is_left_out(monkeypatch, told, alone, names, kept, hurry):
    asked = []

    class Model(Mixed):
        def transcribe(self, audio, initial_prompt, hotwords, **more):
            asked.append((initial_prompt, hotwords))
            self.text = told if "かわむられいな" in f"{initial_prompt}{hotwords}" else alone
            return super().transcribe(audio, **more)

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model(""))
    words, _ = local._words(speech(), "m", "auto", "ja", "", LanguageMemory(), "かわむられいな", names, hurry=hurry)
    assert "".join(w[2] for w in words) == (told if kept else alone)
    assert len(asked) == 2 and asked[1] == (prompts.whisper_prompt("", "ja"), "あゆむ" if names else None)


def test_nothing_is_heard_twice_without_a_reason(monkeypatch):
    looks = []

    class Model(Mixed):
        def transcribe(self, audio, **more):
            looks.append(1)
            return super().transcribe(audio, **more)

    local = LocalWhisper()
    monkeypatch.setattr(local, "_load", lambda name, device: Model("次が最後の曲です。"))
    local._words(speech(), "m", "auto", "ja", "", LanguageMemory(), "川村玲奈", ["あゆむ"])
    assert len(looks) == 1
