"""What was said before helps with a line that sounds like it."""
import asyncio
import json

import pytest

from livesub.api import Usage
from livesub.config import Config
from livesub.recall import recall
from livesub.translate import Translator

ROUND = ("円陣を組みましょう、みんなで！", "大家来围个圈吧！")
CART = ("車内販売のお時間です", "车内贩卖的时间到了")


@pytest.mark.parametrize("text, said, found", [
    ("円陣を君ましょう、みんなで", [("今日は楽しかったですね、本当に", "今天真开心"), ROUND, ("円陣を組みました、みんなで", "大家围了个圈")], ROUND),  # the one that is closest
    ("円陣を君ましょう、みんなで", [ROUND, (ROUND[0], "大家围成一圈！")], (ROUND[0], "大家围成一圈！")),  # of two alike the latest
    ("社内販売", [ROUND, CART], CART),  # one long word is enough
    ("車内販売をしています", [CART], None),  # written the same
    ("円陣を組みましょう、みんなで。", [ROUND], None),
    ("はい、どうぞ", [("はい、どうも", "好，谢谢")], None),  # too short to tell anything
    ("僕の歌を聞いてくださいね、皆さん", [ROUND, CART], None),
])
def test_what_sounds_alike(readings, text, said, found):
    assert recall([text, "うん"], said) == [found, None]


def test_without_readings_only_the_letters_are_compared():
    assert recall(["ときめいちゃんかもしれないですね", "社内販売"], [("ときめいちゃうかもしれないですね", "可能会心动呢"), CART]) == [("ときめいちゃうかもしれないですね", "可能会心动呢"), None]


def test_the_translator_is_shown_the_other_line(tmp_path, monkeypatch, readings):
    asked = []

    async def chat(cfg, http, usage, system, user, schema, think=False):
        asked.append((system, json.loads(user(None))))
        return json.dumps({"fixes": [], "translations": [f"{x['id']}|译" for x in asked[-1][1]["lines"]]})

    monkeypatch.setattr("livesub.translate.chat", chat)
    asyncio.run(Translator(Config(tmp_path / "c.json"), None, Usage()).translate(["うん", "社内販売です"], [], "ja", said=[CART]))
    [(system, user)] = asked
    assert user["lines"] == [{"id": 1, "text": "うん"}, {"id": 2, "text": "社内販売です", "earlier": {"text": CART[0], "zh": CART[1]}}] and "earlier" in system
