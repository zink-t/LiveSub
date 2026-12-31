"""Files about topics that a subscription writes: at the press of a button, by itself for a page, and answers pasted from elsewhere."""
import asyncio
import json
import types

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import cli, knowledge, making
from livesub.api import EngineError
from livesub.config import Config
from livesub.server import App

ROWS = [{"kind": "人物", "ja": f"高橋{x}", "zh": f"高桥{x}", "read": "たかはし", "also": "", "who": "", "note": "", "when": "", "near": "", "guess": False, "from": "官网"} for x in "一二三四五"]
ANSWER = {"name": "星组", "about": "一个组合", "match": ["星組", "ほしぐみ"], "hear": ["みーたん"], "license": "",
          "entries": [*ROWS, ROWS[0] | {"kind": "昵称", "ja": "みーたん", "zh": "小美", "who": "高桥一", "also": "みたん、みーちゃん", "guess": True}, {"kind": "别的", "ja": "x", "zh": "y"}]}


def test_an_answer_is_put_on_file():
    assert knowledge.put(ANSWER) == ("星组", 6)
    path = knowledge.FOLDER / "星组.json"
    data = json.loads(path.read_text("utf-8"))
    assert data["entries"][0] == {"kind": "人物", "ja": "高橋一", "read": "たかはし", "zh": "高桥一", "from": "官网"} and "license" not in data
    assert data["entries"][5]["also"] == ["みたん", "みーちゃん"] and data["entries"][5]["guess"] is True
    assert knowledge.check(path)[0] == [] and knowledge.choose("auto", "星組のライブ").name == "星组"


def test_what_is_on_file_stays_as_it_is():
    knowledge.put(ANSWER)
    path = knowledge.FOLDER / "星组.json"
    data = json.loads(path.read_text("utf-8"))
    data["entries"][0]["zh"], data["mine"] = "我改过的", 1
    path.rename(path.with_name("改了名字.json"))
    path.with_name("改了名字.json").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    more = ANSWER | {"about": "别的说法", "match": ["hoshigumi", "ホシグミ"], "entries": [ROWS[0] | {"ja": "高橋 一"}, ROWS[0] | {"ja": "佐藤", "zh": "佐藤"}]}
    assert knowledge.put(more) == ("星组", 7) and [x.name for x in knowledge.FOLDER.glob("*")] == ["改了名字.json"]
    data = json.loads(path.with_name("改了名字.json").read_text("utf-8"))
    assert data["entries"][0]["zh"] == "我改过的" and data["mine"] == 1 and data["about"] == "一个组合" and data["match"] == ["星組", "ほしぐみ", "hoshigumi"]


@pytest.mark.parametrize("bad", [[], {"name": "x"}, {"name": " ", "entries": ROWS}, {"name": "x", "entries": [{"kind": "人物", "ja": "x"}]}, {"name": "x", "entries": ["x"]}])
def test_what_is_no_file_is_not_kept(bad):
    with pytest.raises(EngineError):
        knowledge.put(bad)
    assert not list(knowledge.FOLDER.glob("*"))


def test_a_name_cannot_leave_the_folder():
    knowledge.put(ANSWER | {"name": "../../x:*"})
    assert [x.name for x in knowledge.FOLDER.iterdir()] == ["x.json"]


def test_the_rules_are_those_of_the_prompt():
    rules, prompt = knowledge.instructions(True), knowledge.request()
    assert rules.endswith(prompt[prompt.index("## 文件格式"):]) and "{" + "research}" not in rules and "上网查资料" in rules
    assert "你不能上网" in knowledge.instructions(False)


@pytest.fixture
def writer(monkeypatch):
    """A subscription that answers at once. Notes what it was asked."""
    state = types.SimpleNamespace(asked=[], answer=ANSWER, signed={"codex"}, wait=0.0, error=None)

    async def look(name):
        return {"signed": name in state.signed}

    async def dearest(name):
        return cli.Model("gpt-7-astra", True, ("low", "medium", "max", "ultra", "new"))

    async def research(name, model, effort, system, user, schema, timeout, searched):
        searched(2)
        state.asked.append((name, model, effort, user))
        await asyncio.sleep(state.wait)
        if state.error:
            raise EngineError(state.error)
        return json.dumps(state.answer, ensure_ascii=False)

    for f in (look, dearest, research):
        monkeypatch.setattr(cli, f.__name__, f)
    return state


def page(text="标题：星組のラジオ 第1回", channel="ch", names=9, **more):
    return types.SimpleNamespace(**{"channel": channel, "title": text, "page": text, "topic": None, "state": "ready", "by": "ai", "list": [{}] * names, "open": True, "asking": False} | more)


def maker(tmp_path, wanted=True):
    cfg = Config(tmp_path / "config.json")
    cfg.update({"make_knowledge": wanted})
    return making.Maker(cfg)


async def done(m):
    while m.busy:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0)


def test_the_button(tmp_path, writer):
    async def play():
        m = maker(tmp_path, False)
        with pytest.raises(EngineError, match="主题"):
            m.start("", "")
        m.start("星组", "标题：无关")
        assert m.view()["state"] == "working"
        with pytest.raises(EngineError, match="已有知识库生成任务"):
            m.start("别的", "")
        await done(m)
        assert (m.state, m.name, m.count, m.view()["searches"]) == ("done", "星组", 6, 2)
        m.start("", "标题：星組のラジオ")  # adds to what there is
        await done(m)
        m.cfg.update({"make_effort": "low"})
        m.start("星组", "")
        await done(m)
        m.cfg.update({"make_effort": "xhigh"})  # which this model does not have
        m.start("星组", "")
        await done(m)
        writer.signed = set()
        m.start("星组", "")
        await done(m)
        assert m.state == "failed" and "登录" in m.note

    asyncio.run(play())
    first, second, *own = writer.asked
    assert [x[2] for x in own] == ["low", "max"]
    assert first == ("codex", "gpt-7-astra", "medium", "【主题】\n星组") and "【节目页面】\n标题：星組のラジオ" in second[3] and "【已有词条】\n人物｜高橋一｜高桥一" in second[3]


def test_a_page_without_a_file_gets_one_by_itself(tmp_path, writer):
    async def play():
        m = maker(tmp_path, False)
        m.by_itself(page())
        assert not m.busy, "only if the viewer wants it"
        m = maker(tmp_path)
        for other in (page(topic=object()), page(names=0), page(state="working"), page(text="")):
            m.by_itself(other)
            assert not m.busy
        m.by_itself(page())
        await done(m)
        assert m.state == "done" and len(writer.asked) == 1
        m.by_itself(page())
        assert not m.busy, "once is enough for a page"

    asyncio.run(play())
    assert "星組" not in (tmp_path / "made.json").read_text("utf-8")


def test_without_a_subscription_nothing_is_said(tmp_path, writer):
    """It is on from the start, also for those who have no account."""
    async def play():
        said = []
        m = maker(tmp_path)
        m.changed = lambda: said.append(m.state)
        writer.signed = set()
        m.by_itself(page())
        await done(m)
        assert set(said) == {""} and not m.rest and not m._made()
        writer.signed = {"codex"}  # and once there is one, it begins
        m.by_itself(page())
        await done(m)
        assert m.state == "done"

    asyncio.run(play())


def test_a_channel_without_a_topic_is_left_alone(tmp_path, writer):
    writer.answer = {"name": "", "entries": []}

    async def play():
        m = maker(tmp_path)
        m.by_itself(page("标题：ニュース"))
        await done(m)
        assert m.state == "" and not list(knowledge.FOLDER.glob("*"))
        m.by_itself(page("标题：別のニュース"))
        assert not m.busy
        writer.error = "OpenAI 订阅：额度已耗尽"
        m.by_itself(page("标题：他", channel="別"))
        await done(m)
        assert m.state == "failed" and "额度" in m.note
        m.by_itself(page("标题：もう一つ", channel="更に別"))
        assert not m.busy, "not again at once after something went wrong"

    asyncio.run(play())


def test_the_next_page_waits_its_turn(tmp_path, writer):
    writer.wait = 0.05

    async def play():
        m = maker(tmp_path)
        m.by_itself(page("标题：月組", channel="a"))
        m.by_itself(page("标题：雪組", channel="b"))
        while len(writer.asked) < 2:
            await asyncio.sleep(0.01)
        m.stop()
        await done(m)
        assert m.state == ""
        m.by_itself(page("标题：雪組", channel="b"))
        assert not m.busy, "the viewer has stopped it"
        await m.close()

    asyncio.run(asyncio.wait_for(play(), 5))
    assert [x[3] for x in writer.asked] == ["【节目页面】\n标题：月組", "【节目页面】\n标题：雪組"]


def test_through_the_server(writer):
    async def play():
        app = App()
        async with TestClient(TestServer(app.build())) as client:
            post = lambda **b: client.post("/api/knowledge", json=b)  # noqa: E731
            r = await post(text=f"好的，写好了：\n```json\n{json.dumps(ANSWER, ensure_ascii=False)}\n```\n请粘贴。")
            assert await r.json() == {"name": "星组", "count": 6}
            r = await post(text="我不会写")
            assert r.status == 400 and "JSON 代码块" in (await r.json())["error"]
            assert (await post(make="")).status == 400
            assert (await (await post(make="月组")).json())["state"] == "working"
            await done(app.maker)
            assert (await post(stop=True)).status == 200 and (await client.post("/api/terms", json={})).status == 400
            assert app.maker.view()["state"] == "done"

    asyncio.run(play())
