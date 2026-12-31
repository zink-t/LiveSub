"""Names without any model: what is taken from a page, what is asked of Wikipedia, and what becomes of it when that does not answer."""
import asyncio
import json
import types
from urllib.parse import urlsplit

import pytest

from livesub import lookup
from livesub.api import Usage
from livesub.config import Config
from livesub.terms import STALE, Terms

PAGE = """频道：ほしぐみちゃんねる
标题：【生放送】星組スクールアイドル部 8th Live 直前スペシャル
标签：星組、高橋みお
简介：出演：高橋みお、佐藤花（さとう はな）
翻译：某某字幕组"""
WORK = "星組スクールアイドル部"
ARTICLES = {
    "ja": {
        WORK: {"description": "日本のアニメ作品", "extract": "星組スクールアイドル部（ほしぐみスクールアイドルぶ）は、架空のアニメ作品。", "langlinks": [{"title": "星组学园"}],
               "text": "登場人物\n星野 ひかり（ほしの ひかり）\n声 - 高橋みお\n星野 ひかり（ほしの ひかり） - 声：高橋みお\n月島 凛（つきしま りん） - 声：佐藤花\n第1話（だいいちわ）"},
        "高橋みお": {"description": "日本の声優", "extract": "高橋 みお（たかはし みお、1月1日 - ）は、日本の女性声優。", "langlinks": [{"title": "高桥美绪"}]},
        "直前": {"description": "曖昧さ回避", "extract": "直前"},
    },
    "zh": {
        "星组学园": {"extract": "《星组学园》是虚构的动画作品。后面还有别的。", "text": "星野光（星野 ひかり，声：高桥美绪）是主角。"},
        "高桥美绪": {"description": "日本女性配音员", "extract": "高桥美绪，日本女性声优。"},
    },
}


class Wiki:
    """Stands in for both Wikipedias. `quiet` is after how many questions it stops answering."""

    def __init__(self, quiet=99):
        self.asked, self.quiet, self.after = [], quiet, "0"

    def get(self, url, params, headers, timeout):
        assert "@" not in json.dumps(headers) and set(headers) == {"User-Agent", "Accept-Encoding"}
        wiki, site = self, urlsplit(url).netloc[:2]

        class Answer:
            async def __aenter__(self):
                wiki.asked.append((site, params))
                self.status = 429 if len(wiki.asked) > wiki.quiet else 200
                self.headers = {"Retry-After": wiki.after}
                return self

            async def __aexit__(self, *_):
                pass

            async def text(self):
                whole = params["prop"] == "extracts"
                pages = [{"title": t} | {k: v for k, v in a.items() if k != "text"} | ({"extract": a.get("text", "")} if whole else {})
                         for t, a in ARTICLES[site].items() if t in params.get("titles", "").split("|")]
                return json.dumps({"query": {"pages": pages + [{"title": "x", "missing": True}]}})

        return Answer()


@pytest.fixture(autouse=True)
def asks(monkeypatch):
    monkeypatch.undo()  # what conftest.py does so that no other test asks


def test_what_may_be_a_name():
    names, spelt = lookup.named(PAGE)
    assert {WORK, "星組", "高橋みお", "佐藤花"} <= set(names) and spelt == [("佐藤花", "さとう はな")]
    assert not any("字幕组" in x or x == "生放送 " for x in names)


@pytest.mark.parametrize("page, lang, there", [(PAGE, "auto", True), (PAGE, "ja", True), (PAGE, "ko", False), ("标题：Starship Flight 12", "auto", False), ("", "ja", False)])
def test_when_it_is_worth_asking(page, lang, there):
    assert lookup.possible(page, lang) == there


def test_a_page_gives_its_names():
    wiki = Wiki()
    found = asyncio.run(lookup.study(wiki, PAGE))
    rows = {r["name"]: (r["reading"], r["zh"]) for r in found["terms"]}
    assert rows["高橋みお"] == ("たかはし みお", "高桥美绪") and rows["佐藤花"] == ("さとう はな", "佐藤花")
    assert rows["星野ひかり"] == ("ほしの ひかり", "星野光"), "as the Chinese article writes it"
    assert rows["月島凛"] == ("つきしま りん", "月岛凛") and WORK in rows and "第1話" not in rows and "直前" not in rows
    assert found["about"].startswith("《星组学园》是虚构的动画作品") and not found["part"] and len(wiki.asked) <= 10


def test_what_is_known_when_it_stops_answering():
    found = asyncio.run(lookup.study(Wiki(quiet=2), PAGE))
    assert found["part"] and {"高橋みお", "佐藤花"} <= {r["name"] for r in found["terms"]}
    with pytest.raises(lookup.Silent):
        asyncio.run(lookup.study(Wiki(quiet=0), "标题：アニメ"))
    slow = Wiki(quiet=0)
    slow.after = "600"
    with pytest.raises(lookup.Silent):
        asyncio.run(asyncio.wait_for(lookup.study(slow, "标题：アニメ"), 2))


def terms(tmp_path, http, page=PAGE, **config):
    cfg = Config(tmp_path / "config.json")
    cfg.update({"asr": {"language": "ja"}, "translate": {"provider": "none"}} | config)
    t = Terms(cfg, http, Usage())
    t.page, t.channel, t.title = page, "ほしぐみちゃんねる", page.splitlines()[1]
    return t


@pytest.fixture
def model(monkeypatch):
    """What a model is asked for, and what it answers."""
    asked, state = [], types.SimpleNamespace(fails=False, asked=None)

    async def chat(cfg, http, usage, system, user, schema, think=False):
        asked.append(user)
        if state.fails:
            from livesub.api import EngineError
            raise EngineError("DeepSeek：余额不足")
        return json.dumps({"about": "星组的节目", "terms": [{"name": "高橋みお", "reading": "たかはしみお", "zh": "高桥美绪", "nick": "みーたん"}, {"name": "ほしぐみ", "reading": "ほしぐみ", "zh": "星组"}]})

    monkeypatch.setattr("livesub.terms.chat", chat)
    state.asked = asked
    return state


def test_without_a_model_the_names_come_from_the_page(tmp_path, model):
    wiki = Wiki()
    first, again = terms(tmp_path, wiki), terms(tmp_path, wiki)
    asyncio.run(first.study())
    n = len(wiki.asked)
    asyncio.run(again.study())
    assert first.public()["by"] == "web" and first.state == "ready" and not first.old and "星野光" in {x["zh"] for x in first.list}
    assert again.old and len(wiki.asked) == n and not model.asked, "it is on this computer now"


def test_a_model_that_fails_is_replaced(tmp_path, model):
    model.fails = True
    t = terms(tmp_path, Wiki(), translate={"provider": "deepseek"})
    asyncio.run(t.study())
    assert (t.state, t.by, t.note) == ("ready", "web", "DeepSeek：余额不足") and t.list
    model.fails = False
    asyncio.run(t.study())
    assert (t.by, t.note) == ("ai", "") and len(model.asked) == 2, "the model is asked again and comes first"
    without = terms(tmp_path, Wiki())
    asyncio.run(without.study())
    assert without.by == "ai" and without.old, "what it found stays of use when there is none any more"


def test_the_same_page_is_asked_about_once(tmp_path, model):
    t = terms(tmp_path, Wiki(), translate={"provider": "deepseek"})
    asyncio.run(t.study())
    other = terms(tmp_path, Wiki(), translate={"provider": "openai"})  # another engine
    asyncio.run(other.study())
    assert other.old and len(model.asked) == 1
    changed = terms(tmp_path, Wiki(), PAGE + "\n" + "\n".join(f"第{n}行" for n in range(12)), translate={"provider": "openai"})
    asyncio.run(changed.study())
    assert not changed.old and len(model.asked) == 2, "the page says much more now"
    asyncio.run(changed.study(again=True))
    assert not changed.old and len(model.asked) == 3, "the viewer wants it anew"


def test_names_of_an_earlier_programme_serve_the_next(tmp_path, model):
    asyncio.run(terms(tmp_path, Wiki(), translate={"provider": "deepseek"}).study())
    after = "频道：ほしぐみちゃんねる\n标题：ほしぐみラジオ 第2回\n简介：高橋みおのラジオです"
    t, seen = terms(tmp_path, Wiki(), after, translate={"provider": "deepseek"}), []
    t.changed = lambda: seen.append((t.state, len(t.list)))
    asyncio.run(t.study())
    assert ("working", 2) in seen, "they are there while the model works"
    assert "【以前同类节目的名词】" in model.asked[1] and "高橋みお｜たかはしみお｜みーたん｜高桥美绪" in model.asked[1] and "【以前" not in model.asked[0]
    strange = terms(tmp_path, Wiki(), "频道：別\n标题：料理の作り方\n简介：カレー", translate={"provider": "deepseek"})
    asyncio.run(strange.study())
    assert "【以前" not in model.asked[2]


def test_what_wikipedia_said_grows_old(tmp_path, model):
    wiki, file = Wiki(), tmp_path / "terms.json"
    asyncio.run(terms(tmp_path, wiki).study())
    n, saved = len(wiki.asked), json.loads(file.read_text("utf-8"))
    assert PAGE.splitlines()[1] not in file.read_text("utf-8"), "what was watched is not written down"
    for row in saved.values():
        row["at"] -= STALE + 1
    file.write_text(json.dumps(saved | {"old": {"about": "", "terms": []}, "bad": 3}), "utf-8")
    asyncio.run(terms(tmp_path, wiki).study())
    assert len(wiki.asked) > n
