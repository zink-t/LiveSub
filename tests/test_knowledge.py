"""Files about a topic: which one is taken, what goes to the models all the time, and what only when it is mentioned."""
import asyncio
import json
import os
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import knowledge, server
from livesub.api import Usage
from livesub.config import Config
from livesub.server import App
from livesub.terms import Terms
from livesub.translate import Translator
from conftest import READ

TOPIC = {
    "name": "星组", "about": "一个组合", "match": ["ほしぐみ", "星組"], "hear": ["みーたん", "アストロ", " "],
    "entries": [
        {"kind": "昵称", "ja": "みーたん", "zh": "小美", "who": "高桥美绪"},
        {"kind": "昵称", "ja": "お母さん", "read": "おかあさん", "zh": "老母亲", "who": "高桥美绪", "when": "只在说高桥美绪时"},
        {"kind": "昵称", "ja": "ベイビーちゃん", "zh": "Baby酱", "who": "观众"},
        {"kind": "声优", "ja": "高橋みお", "read": "たかはし みお", "zh": "高桥美绪", "who": "星野光"},
        {"kind": "角色", "ja": "星野ひかり", "read": "ほしの ひかり", "zh": "星野光", "who": "高桥美绪"},
        {"kind": "组合", "ja": "アストロ", "zh": "Astro", "note": "小队"},
        {"kind": "歌曲", "ja": "Cheer Mode", "read": "チアモード", "zh": "Cheer Mode", "who": "星野光"},
        {"kind": "歌曲", "ja": "約束になれ僕らの歌", "read": "やくそくになれぼくらのうた", "zh": "成为约定吧，我们的歌"},
        {"kind": "活动", "ja": "星組 3rd Live", "read": "ほしぐみサードライブ", "also": ["3rdライブ"], "zh": "星组 3rd Live"},
        {"kind": "用语", "ja": "トロッコ", "zh": "花车", "note": "绕场的车"},
        {"kind": "用语", "ja": "没有译文"}, "不是词条",
    ],
}


@pytest.fixture
def folder():
    knowledge.FOLDER.mkdir()
    (knowledge.FOLDER / "星组.json").write_text(json.dumps(TOPIC, ensure_ascii=False), "utf-8")
    return knowledge.FOLDER


def test_people_always_go_along(folder):
    (topic,), bad = knowledge.topics()
    assert (topic.name, topic.count, topic.hear, bad) == ("星组", 10, ["みーたん", "アストロ"], {})
    assert [p["name"] for p in topic.people] == ["高橋みお", "アストロ", "ベイビーちゃん"]
    assert topic.people[0] == {"name": "高橋みお", "reading": "たかはし みお", "zh": "高桥美绪", "note": "饰演 星野光", "nick": "みーたん、お母さん", "calls": [
        {"ja": "みーたん", "zh": "小美", "when": ""}, {"ja": "お母さん", "zh": "老母亲", "when": "只在说高桥美绪时"}]}


@pytest.mark.parametrize("lines, found", [
    (["次はトロッコに乗って", "行きます"], ["トロッコ"]),
    (["アランのチアモーロを裏で聞いてて"], ["Cheer Mode"]),  # known by its sound
    (["約束になる僕らの歌からやばかった"], ["約束になれ僕らの歌"]),  # one letter is wrong
    (["昨日の3rdライブ、サードライブ"], ["星組 3rd Live"]),
    (["cheer mode、星組 3rd LIVE！"], ["Cheer Mode", "星組 3rd Live"]),
    (["ひかりちゃん、星野ひかりです"], ["星野ひかり"]),
    (["みーたんとアストロの皆さん"], []),  # they go along anyway
    (["今日はいい天気ですね", "ステージ、タイトル、パーティー"], []),
])
def test_the_rest_is_looked_up_when_mentioned(folder, lines, found):
    topic = knowledge.topics()[0][0]
    assert sorted(e["name"] for e in topic.mentioned(lines)) == sorted(found)


def test_names_the_model_thought_of_are_taken_from_the_file(folder):
    topic = knowledge.topics()[0][0]
    rows = [{"name": "CHEER MODE", "reading": "", "zh": "打气模式"}, {"name": "星野ヒカリ", "reading": "", "nick": "ひかりん", "zh": "希卡莉"},
            {"name": "たかはしみお", "reading": "", "nick": "", "zh": "?"}, {"name": "新曲", "reading": "しんきょく", "zh": "新歌"}]
    merged = topic.merge(rows)
    assert merged[:3] == topic.people and [(r["name"], r["zh"], r.get("nick")) for r in merged[3:]] == [("Cheer Mode", "Cheer Mode", None), ("星野ひかり", "星野光", "ひかりん"), ("新曲", "新歌", None)]


@pytest.mark.parametrize("wanted, background, found", [
    ("auto", "标题：ほしぐみの生放送", True), ("auto", "标签：高橋みお、别的", False), ("auto", "料理番組", False), ("auto", "", False),
    ("off", "星組", False), ("星组", "", True), ("已经删掉的", "星組", True),
])
def test_which_file_is_taken(folder, wanted, background, found):
    (folder / "空.json").write_text(json.dumps({"name": "空", "entries": []}), "utf-8")
    topic = knowledge.choose(wanted, background)
    assert (topic.name if topic else None) == ("星组" if found else None)


def test_a_file_that_cannot_be_read_is_reported_until_it_is_repaired(folder):
    broken = folder / "坏.json"
    broken.write_text('{"name": "坏",\n "entries": [,]}', "utf-8")
    (folder / "缺.json").write_text("[]", "utf-8")
    assert knowledge.topics()[1] == {"坏.json": "第 2 行附近 JSON 格式有误", "缺.json": "缺少 name 或 entries"}
    broken.write_text('\ufeff{"name": "坏", "entries": []}', "utf-8")
    os.utime(broken, (1, 1))
    assert [t.name for t in knowledge.topics()[0]] == ["坏", "星组"]


@pytest.mark.parametrize("heard, meant, different", [
    ("トロッコ", "トロフィー", True), ("アストロライブは", "アトムのライブは", True), ("チアモードの曲", "あの曲", True), ("みーたん", "高橋みお", True),
    ("チアモード", "Cheer Mode", False), ("みーたん", "小美", False), ("約束になる", "約束になれ", False), ("ライブ", "ドライブ", False),
])
def test_what_is_on_file_was_heard_rightly(folder, heard, meant, different):
    assert knowledge.topics()[0][0].differ(heard, meant) == different


def study(tmp_path, page, **patch):
    async def main():
        cfg = Config(tmp_path / "c.json")
        cfg.update(patch)
        terms = Terms(cfg, None, Usage())
        terms.page = page
        keys = [terms.key()]
        await terms.study()
        cfg.update({"knowledge": "off"})
        return terms, keys + [terms.key()]

    return asyncio.run(main())


def test_names_without_a_model_that_could_think_of_any(folder, tmp_path):
    terms, (key, without) = study(tmp_path, "标题：星組")
    assert key and not without and terms.state == "ready" and [r["name"] for r in terms.list] == ["高橋みお", "アストロ", "ベイビーちゃん"]
    assert terms.calls() == ["みーたん", "アストロ"] == terms.words() and terms.public()["topic"] == {"name": "星组", "count": 10}
    terms.list = terms.list + [{"name": "山田太郎", "reading": "", "nick": "たろちゃん", "zh": ""}, {"name": "番組", "reading": "", "zh": ""}]
    assert terms.calls() == ["たろちゃん", "みーたん", "アストロ", "番組"]  # a guest nobody has on file may be the reason for the programme


def test_words_that_only_some_programmes_use(folder, tmp_path):
    rows = TOPIC["entries"] + [{"kind": "用语", "ja": "アスラジ", "zh": "星广播", "near": ["放送室", "?"]}, {"kind": "用语", "ja": "夜ラジ", "zh": "夜广播", "near": "深夜"}]
    (folder / "星组.json").write_text(json.dumps(TOPIC | {"entries": rows}, ensure_ascii=False), "utf-8")
    usual, special = (study(tmp_path, f"标题：星組{x}", knowledge="auto")[0] for x in ("", " 放送室 第3回"))
    assert special.calls() == ["アスラジ", *usual.calls()] and "アスラジ" not in usual.calls()
    special.list = special.list + [{"name": "山田太郎", "reading": "", "nick": "たろちゃん", "zh": ""}, {"name": "番組", "reading": "", "zh": ""}]
    # Who is no regular guest comes first, what is hardly ever said comes last.
    assert special.many() == ["たろちゃん", "アスラジ", "みーたん", "アストロ", "高橋みお", "ベイビーちゃん", "山田太郎", "番組", "トロッコ", "夜ラジ", "Cheer Mode", "約束になれ僕らの歌", "星組 3rd Live"]


def test_what_only_some_programmes_use_is_also_known_by_its_sound(folder, tmp_path, readings):
    rows = TOPIC["entries"] + [{"kind": "用语", "ja": "京王アリーナ", "read": "けいおうアリーナ", "zh": "京王Arena", "near": ["放送室"]}]
    (folder / "星组.json").write_text(json.dumps(TOPIC | {"entries": rows}, ensure_ascii=False), "utf-8")
    usual, special = (study(tmp_path, f"标题：星組{x}", knowledge="auto")[0] for x in ("", " 放送室 第3回"))
    assert special.garbled(["KOアリーナ東京で開催です。"]) == {"KOアリーナ": "京王アリーナ"} and not usual.garbled(["KOアリーナ東京で開催です。"])


def test_nothing_on_file(tmp_path):
    terms, keys = study(tmp_path, "标题：星組")
    assert keys == ["", ""] and (terms.state, terms.list, terms.mentioned(["トロッコ"]), terms.public()["topic"]) == ("", [], [], None)


def test_the_translator_is_told_how_everything_is_called(folder, tmp_path, monkeypatch):
    asked = []

    async def chat(cfg, http, usage, system, user, schema, think=False):
        asked.append((system, json.loads(user(None))))
        fixes = [{"heard": "トロッコ", "sound": "とろっこ", "meant": "トロフィー", "reading": "とろふぃー"}, {"heard": "チアモーロ", "sound": "ちあもーろ", "meant": "Cheer Mode", "reading": "ちあもーど"}]
        return json.dumps({"fixes": fixes if len(asked) == 1 else fixes[1:], "translations": [{"id": x["id"], "zh": x["text"]} for x in asked[-1][1]["lines"]]})

    monkeypatch.setattr("livesub.translate.chat", chat)

    async def main():
        terms = Terms(Config(tmp_path / "c.json"), None, Usage())
        terms.page = "星組"
        await terms.study()
        return await Translator(terms.cfg, None, Usage(), terms).translate(["みーたん、トロッコで", "チアモーロを歌う"], [], "ja")

    _, fixes = asyncio.run(main())
    (system, first), (_, second) = asked
    assert "たかはし みお｜高橋みお｜高桥美绪（饰演 星野光）｜みーたん＝小美、お母さん＝老母亲（只在说高桥美绪时）\nアストロ｜アストロ｜Astro（小队）" in system
    assert "glossary" in system and first["glossary"] == [{"text": "トロッコ", "zh": "花车", "note": "绕场的车"}, {"text": "Cheer Mode", "zh": "Cheer Mode", "note": "歌曲，星野光"}]
    assert fixes == {"チアモーロ": "Cheer Mode"}  # what is on file was heard rightly
    assert second["rejected_fixes"] == [{"heard": "トロッコ", "meant": "トロフィー"}] and [x["id"] for x in second["lines"]] == [1]


@pytest.mark.parametrize("line, fix, kept", [
    ("約束になる僕らの歌から", ("なる", "なる", "なれ", "なれ"), True),  # brings out a song
    ("ついでにたり揃えて", ("たり", "たり", "タオル", "たおる"), False),  # too short to be sure
    ("今まだ新幹線ですか", ("新幹線", "しんかんせん", "ここ", "ここ"), False),
    ("え、成長してんの？", ("成長", "せいちょう", "緊張", "きんちょう"), False),
    ("あの箸を渡って", ("箸", "はし", "橋梁", "はしげた"), False), ("お箸を渡って", ("お箸", "おはし", "大橋", "おおはし"), True),
    ("トロッコが来た", ("トロッコ", "とろっこ", "お母さん", "おかあさん"), False),
])
def test_which_corrections_are_believed(folder, tmp_path, monkeypatch, line, fix, kept):
    async def chat(cfg, http, usage, system, user, schema, think=False):
        return json.dumps({"fixes": [dict(zip(("heard", "sound", "meant", "reading"), fix))], "translations": [{"id": x["id"], "zh": "译"} for x in json.loads(user(None))["lines"]]})

    monkeypatch.setattr("livesub.translate.chat", chat)

    async def main():
        terms = Terms(Config(tmp_path / "c.json"), None, Usage())
        terms.page = "星組"
        await terms.study()
        return await Translator(terms.cfg, None, Usage(), terms).translate([line], [], "ja")

    assert asyncio.run(main()) == (["译"], {fix[0]: fix[2]} if kept else {})


def test_a_single_character_is_not_reinterpreted(tmp_path, monkeypatch):
    requests = []

    async def chat(cfg, http, usage, system, user, schema, think=False):
        requests.append(json.loads(user(None)))
        wrong = len(requests) == 1
        return json.dumps({"fixes": [{"heard": "海", "sound": "うみ", "meant": "うまみ", "reading": "うまみ"}] if wrong else [],
                           "translations": [{"id": x["id"], "zh": "鲜味" if wrong else "大海"} for x in requests[-1]["lines"]]})

    monkeypatch.setattr("livesub.translate.chat", chat)
    out, fixes = asyncio.run(Translator(Config(tmp_path / "c.json"), None, Usage()).translate(["この海です", "うん"], [], "ja"))
    assert [[x["id"] for x in r["lines"]] for r in requests] == [[1, 2], [1]] and fixes == {} and out == ["大海", "鲜味"]


def test_names_that_were_spelled_by_their_sound(folder, tmp_path, readings):
    terms, _ = study(tmp_path, "标题：星組")
    terms.list = terms.list + [{"name": "二次元学会 夏の部", "reading": "にじげんがっかい なつのぶ", "zh": ""}, {"name": "ニジガク", "reading": "にじがく", "zh": "虹咲"}]
    assert terms.garbled(["二次学のチアモーロ、チアモードとトロッコ"]) == {"二次学": "ニジガク", "チアモーロ": "Cheer Mode"}
    # Of a short title one consonant may be wrong, and nothing else.
    terms.list = terms.list + [{"name": "スクスタ", "reading": "すくすた", "zh": "LLAS"}]
    assert terms.garbled(["フクスタでは", "スクフタに"]) == {"フクスタ": "スクスタ", "スクフタ": "スクスタ"} and terms.garbled(["スクスタの", "サクスタ", "スタッフ", "クラスタ"]) == {}


def test_the_page_shows_the_files_and_opens_their_folder(folder, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server, "clean_cache", lambda: None)
    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "config.json"))
    (folder / "坏.json").write_text("{", "utf-8")

    async def ask():
        async with TestClient(TestServer(App().build())) as c:
            assert (await c.post("/api/knowledge", json={})).status == 200
            return await (await c.post("/api/config", json={"knowledge": "星组"})).json()

    view = asyncio.run(ask())
    assert view["topics"] == [{"name": "星组", "about": "一个组合", "count": 10}] and list(view["bad_topics"]) == ["坏.json"]
    assert view["config"]["knowledge"] == "星组" and opened == [folder]


def test_the_file_that_comes_with_it():
    data = json.loads((Path(knowledge.__file__).parent.parent / "knowledge" / "虹咲.json").read_text("utf-8"))
    topic = knowledge.Topic(data)
    assert topic.count == len(data["entries"]) > 400 and 20 <= len(topic.hear) <= 40
    people = {e["zh"] for e in data["entries"] if e["kind"] in ("角色", "声优")}
    nicknames = [e for e in data["entries"] if e["kind"] == "昵称"]
    assert len(nicknames) > 80 and all(e["who"] in people or "你" in e["who"] for e in nicknames) and all(e.get("from") for e in data["entries"])
    calls = {c["ja"]: c["zh"] for p in topic.people for c in p.get("calls", [])}
    assert (calls["かすみん"], calls["みゆたん"], calls["ちゅんるん"], calls["あかりん"]) == ("小霞霞", "未梦碳", "麻圆", "阿卡林")


def test_a_title_is_known_by_its_latin_spelling_as_well():
    topic = knowledge.Topic({"name": "x", "entries": [{"kind": "歌曲", "ja": "バブルオーバー！", "zh": "Bubble Over!"}, {"kind": "用语", "ja": "見切れ席", "zh": "死角席"}]})
    line = "最近あの、『bubble over』のね、"
    assert [e["zh"] for e in topic.mentioned([line])] == ["Bubble Over!"] and topic.spelt([line]) == [("bubble over", "Bubble Over!")]


def test_what_an_agent_is_asked_for_is_what_the_program_reads(folder):
    text = knowledge.request()
    assert "【主题】" in text and str(folder) in text and "-m livesub.knowledge" in text and "{" + "folder}" not in text
    path = folder / "例.json"
    path.write_text(knowledge.EXAMPLE.replace("星组", "例子", 1), "utf-8")
    assert knowledge.check(path)[0] == [] and knowledge.check(path)[2] == 4
    kinds = text.split("只能是 ")[1].split(" 之一")[0].split("、")
    assert set(kinds) == {*knowledge.PEOPLE, "组合", *knowledge.RARE, knowledge.SET}


@pytest.mark.parametrize("change, said", [
    ({"entries": [{"kind": "昵称", "ja": "みーたん"}]}, "缺少 ja 或 zh"), ({"entries": [{"kind": "人名", "ja": "あい", "zh": "爱"}]}, "kind 只能是"),
    ({"entries": [{"kind": "用语", "ja": "あい", "zh": "爱", "also": "アイ"}]}, "also 要写成列表"), ({"entries": []}, "一条词条也没有"),
    ({"match": "星組"}, "match 要写成列表"), ({"name": "星组"}, "和 星组.json 重复"), ({"name": ""}, "最外层"),
])
def test_an_agent_is_told_what_is_wrong(folder, change, said):
    path = folder / "新.json"
    path.write_text(json.dumps(json.loads(knowledge.EXAMPLE) | {"name": "新"} | change, ensure_ascii=False), "utf-8")
    bad, _, count = knowledge.check(path)
    assert any(said in x for x in bad), bad


def test_the_file_that_comes_with_it_passes():
    bad, better, count = knowledge.check(Path(knowledge.__file__).parent.parent / "knowledge" / "虹咲.json")
    assert not bad and count > 400, better


def test_a_new_file_is_told_to_the_page(folder, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "WATCH", 0.05)
    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "config.json"))
    said = []
    monkeypatch.setattr(App, "broadcast", lambda self, m: said.append(m))

    async def main():
        async with TestClient(TestServer(App().build())) as c:
            assert "【主题】" in (await (await c.get("/api/knowledge")).json())["prompt"]
            await asyncio.sleep(0.3)
            assert not [m for m in said if m["type"] == "topics"]
            (folder / "新.json").write_text(json.dumps({"name": "新", "entries": [{"ja": "あい", "zh": "爱"}]}), "utf-8")
            for _ in range(60):
                await asyncio.sleep(0.05)
                if found := [m for m in said if m["type"] == "topics"]:
                    return found

    (told,) = asyncio.run(main())
    assert told["fresh"] == [{"name": "新", "about": "", "count": 1, "new": True}] and len(told["topics"]) == 2


INTRODUCED = {"name": "星组", "match": ["星組"], "entries": [
    {"kind": "角色", "ja": "星野ひかり", "read": "ほしの ひかり", "zh": "星野光", "who": "高桥美绪"},
    {"kind": "声优", "ja": "高橋みお", "read": "たかはし みお", "zh": "高桥美绪", "who": "星野光"},
    {"kind": "用语", "ja": "星空放出タイム", "read": "ほしぞらほうしゅつタイム", "zh": "星空放送时间"},
    {"kind": "昵称", "ja": "あなたちゃん", "zh": "你酱", "who": "观众"},
]}


@pytest.fixture
def introduced(folder):
    (folder / "星组.json").write_text(json.dumps(INTRODUCED, ensure_ascii=False), "utf-8")


@pytest.mark.parametrize("line, right", [
    ("ほしのひかる訳の、たかなしみおです。", "星野ひかり役の高橋みおです。"), ("星野ひかり役の高橋みおです。", ""), ("ほしのひかりちゃん、SRたかはしみおちゃんです。", ""),
    ("これから、ほしぞらほうしつタイム!", "これから、星空放出タイム!"), ("ほしぞらがきれい。", ""),
])
def test_introductions_and_set_phrases_are_known_by_their_sound(introduced, tmp_path, monkeypatch, readings, line, right):
    terms = study(tmp_path, "标题：星組")[0]
    monkeypatch.setitem(READ, "訳", "やく")
    monkeypatch.setitem(READ, "役", "やく")
    fixes = terms.meant([line])
    for a, b in fixes.items():
        line = line.replace(a, b)
    assert line == right if right else not fixes


@pytest.fixture
def lines(folder):
    """What is said at every concert, and not always word for word."""
    said = {"わたしのねらいはきみにきめた": "目标就决定是你了", "ぜんりょくでたのしむてきせいです": "尽情享受的资质", "てんしてんさいみふねさん": "天使天才三船"}
    entries = [{"kind": "台词", "ja": a, "zh": b} for a, b in said.items()] + [{"kind": "台词", "ja": "君に笑顔を届けます", "read": "きみにえがおをとどけます", "zh": "把笑容带给你"}]
    (folder / "星组.json").write_text(json.dumps({"name": "星组", "match": ["星組"], "entries": entries}, ensure_ascii=False), "utf-8")


@pytest.mark.parametrize("line, right", [
    ("わたしのねらいわきみにきめたー!", "わたしのねらいはきみにきめたー!"), ("てんしでんさいみふねさん", "てんしてんさいみふねさん"),
    ("わたしのねらいはあゆむにきめた!", ""), ("きょうのねらいはきみにきめた!", ""), ("ぜんりょくでミツバチになれるてきせいです。", ""), ("てんしてんさいあゆむさん", ""),
])
def test_a_set_line_is_put_right_but_not_what_was_changed_on_purpose(lines, tmp_path, readings, line, right):
    fixes = study(tmp_path, "标题：星組")[0].meant([line])
    for a, b in fixes.items():
        line = line.replace(a, b)
    assert line == right if right else not fixes


def test_a_topic_tells_what_language_is_spoken(lines):
    assert knowledge.topics()[0][0].language == "ja"
    assert knowledge.Topic({"name": "x", "entries": [{"kind": "人物", "ja": "John Smith", "zh": "约翰"}, {"kind": "人物", "ja": "王明", "zh": "王明"}]}).language == ""


def test_the_usual_line_is_only_a_reference_for_one_that_was_changed(lines, tmp_path):
    topic = knowledge.topics()[0][0]
    assert topic.spelt(["今夜も君に笑顔を届けます!"]) == [("君に笑顔を届けます", "把笑容带给你")] and not topic.spelt(["君に元気を届けます!"])
    assert [r["zh"] for r in topic.mentioned(["みんなに笑顔を届けます!"])] == ["把笑容带给你"]
    assert not topic.readings and not topic.rare  # nothing the recogniser is told to listen for


def test_what_was_put_right_at_once_is_translated_and_shown(introduced, tmp_path, monkeypatch, readings):
    terms, asked = study(tmp_path, "标题：星組")[0], []

    async def chat(cfg, http, usage, system, user, schema, think=False):
        asked.extend(x["ja"] if "ja" in x else x for x in json.loads(user(None))["lines"])
        return json.dumps({"fixes": [], "translations": [{"id": 1, "zh": "我是饰演星野光的高桥美绪。"}]})

    monkeypatch.setattr("livesub.translate.chat", chat)
    monkeypatch.setitem(READ, "役", "やく")
    out, fixes = asyncio.run(Translator(Config(tmp_path / "c.json"), None, Usage(), terms).translate(["ほしのひかる役の、たかなしみおです。"], [], "ja"))
    assert "星野ひかり役の高橋みおです。" in str(asked) and "たかなし" not in str(asked)
    assert out == ["我是饰演星野光的高桥美绪。"] and fixes == {"ほしのひかる役の、たかなしみお": "星野ひかり役の高橋みお"}


def test_a_name_of_two_letters_counts_by_itself():
    topic = knowledge.Topic(json.loads((Path(knowledge.__file__).parent.parent / "knowledge" / "虹咲.json").read_text("utf-8")))
    assert topic.spelt(["ユウ、みんな、"]) == [("ユウ", "侑")] and topic.spelt(["ユウちゃん"]) == [("ユウちゃん", "小侑")]
    assert not topic.spelt(["ユウキさん、ゆうべはありがとう。言うよ"])


def test_you_is_not_a_name(introduced):
    topic = knowledge.topics()[0][0]
    assert topic.spelt(["次はあなたよ。"]) == [] and topic.spelt(["あなたちゃん、聞いて。"])[0][1] == "你酱"
