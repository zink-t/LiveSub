"""Hearing and translating in one step, by a subscription's model that can do both."""
import asyncio
import json

import numpy as np
import pytest

from livesub import cli, knowledge
from livesub.api import EngineError, Usage
from livesub.asr import Recognizer
from livesub.config import Config
from livesub.segmenter import RATE, Segment
from livesub.session import Session
from livesub.terms import Terms

LINES = [{"at": 0.2, "said": "今日はいい天気ですね。", "zh": "今天天气真好"}, {"at": 2.5, "said": "傘を持って行きます。", "zh": "我会带伞"}]


def config(provider="codex", translate="along"):
    cfg = Config()
    cfg._save = lambda: None
    cfg.data["asr"].update(provider=provider, language="ja")
    cfg.data["translate"]["provider"] = translate
    return cfg


@pytest.fixture
def heard(monkeypatch):
    """What the command line is asked, and in `reply` what it says."""
    told: set[str] = set()
    seen = {"reply": json.dumps({"lines": ["{at}|{said}|{zh}".format(**x) for x in LINES]}, ensure_ascii=False)}

    async def hear(name, usage, model, wav, seconds, system, order, think=False, schema=None):
        seen.update(name=name, model=model, seconds=seconds, system=system, order=order if isinstance(order, str) else order(told), schema=schema)
        return seen["reply"]

    monkeypatch.setattr(cli, "hear", hear)
    return seen


def piece(start=30.0, seconds=5.0):
    return Segment(start, start + seconds, np.zeros(int(seconds * RATE), np.float32), start)


def recognizer(cfg, topic=None):
    terms = Terms(cfg, None, Usage())
    terms.topic = topic
    return Recognizer(cfg, None, Usage(), terms)


@pytest.mark.parametrize("provider", cli.TOOLS)
def test_both_come_out_of_one_question(heard, provider):
    lines = asyncio.run(recognizer(config(provider)).transcribe(piece(), said=[("こんにちは", "大家好")]))
    assert [(x.text, x.zh) for x in lines] == [(x["said"], x["zh"]) for x in LINES]
    assert [round(x.start, 1) for x in lines] == [30.2, 32.5] and lines[0].end <= lines[1].start and lines[1].end <= 35
    asked = json.loads(heard["order"])
    assert asked["context"] == [{"said": "こんにちは", "zh": "大家好"}] and asked["seconds"] == 5.0
    assert heard["schema"]["json_schema"]["name"] == "along"


def test_a_conversation_is_told_only_what_it_has_not_heard_itself(heard):
    r, said = recognizer(config()), [("今日はよろしくお願いします", "今天请多关照"), *((x["said"], x["zh"]) for x in LINES)]
    asyncio.run(r.transcribe(piece(), said=said[:1]))
    asyncio.run(r.transcribe(piece(35.0), said=said))
    assert all(len(x["said"]) < 6 for x in json.loads(heard["order"]).get("context", []))


def test_an_older_form_of_the_answer_is_understood_too(heard):
    heard["reply"] = json.dumps({"lines": LINES}, ensure_ascii=False)
    assert [x.zh for x in asyncio.run(recognizer(config()).transcribe(piece()))] == [x["zh"] for x in LINES]


def test_the_names_are_sent_along_but_not_the_whole_file(heard):
    """That cost half as much again and was no better."""
    rows = [{"kind": "昵称", "ja": f"昵称{i}ちゃん", "read": f"にっくねーむ{i}", "zh": f"小{i}", "who": f"人{i}"} for i in range(400)]
    r = recognizer(config(), knowledge.Topic({"name": "某个团体", "about": "一个团体", "entries": rows}))
    r.terms.list = [{"name": "上原歩夢", "zh": "上原步梦", "reading": "うえはらあゆむ", "note": ""}]
    asyncio.run(r.transcribe(piece()))
    assert "昵称399" not in heard["system"] and "上原步梦" in heard["system"]
    assert cli._turns("译" * (cli.MUCH + 1)) == cli.LONG > cli._turns("译"), "what was told at length is not told again soon"


def test_times_that_make_no_sense_do_not_tear_the_subtitles(heard):
    heard["reply"] = "```json\n" + json.dumps({"lines": [{"at": 9.9, "said": "一", "zh": "1"}, {"at": 1, "said": "二です", "zh": "2"}]}) + "\n```"
    lines = asyncio.run(recognizer(config()).transcribe(piece()))
    assert all(30 <= x.start < x.end <= 35.6 for x in lines) and lines[0].start <= lines[1].start


def test_an_answer_in_another_form_is_a_failure_that_is_tried_again(heard):
    heard["reply"] = "I'm sorry"
    with pytest.raises(EngineError) as e:
        asyncio.run(recognizer(config()).transcribe(piece()))
    assert not e.value.fatal


def test_only_a_command_line_that_hears_can_do_both():
    assert config().along() and config("agy").along() and not config("local").along() and not config(translate="codex").along()
    assert config("local").translate_provider() == "none" and config("agy").translate_provider() == "agy"


def test_such_lines_are_not_translated_once_more(heard):
    async def work():
        s = Session(config(), None, lambda *a, **k: None, url="x")
        s.pending[1] = [0.0, 0]
        s._publish(1, await s.recognizer.transcribe(piece()))
        return s

    s = asyncio.run(work())
    assert [(c.zh, c.state) for c in s.cues.values()] == [(x["zh"], "done") for x in LINES]
    assert not s.to_translate and not s.pending
    assert s._speed()[1] == 0 and s._engines()[0].startswith("along ")
