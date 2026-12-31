import re

import pytest

from livesub import config, kana, knowledge, lookup, measure, pace, recall, server
from livesub.sound import hiragana

READ = {"新": "しん", "国府": "こくふ", "遊": "ゆ", "新興": "しんこう", "二次": "にじ", "学": "がく", "会": "かい", "深呼吸": "しんこきゅう", "東京": "とうきょう", "公演": "こうえん",
        "約束": "やくそく", "僕": "ぼく", "歌": "うた", "曲": "きょく", "円陣": "えんじん", "君": "きみ", "組": "く", "社内": "しゃない", "車内": "しゃない", "販売": "はんばい"}


graphics_card = server.graphics_card  # the real one
SHIPPED = {k: config.DEFAULTS[k] for k in ("songs", "make_knowledge")}


@pytest.fixture
def as_shipped(monkeypatch):
    """The defaults as they are for viewers."""
    for k, v in SHIPPED.items():
        monkeypatch.setitem(config.DEFAULTS, k, v)


@pytest.fixture(autouse=True)
def nothing_of_the_viewer(monkeypatch, tmp_path):
    """A test must never find the keys of whoever runs it, nor leave anything in their folder, nor depend on what stands in the files about topics or on the languages of Windows."""
    async def no_release():
        return None

    monkeypatch.setattr("livesub.updates.latest", no_release)
    monkeypatch.setattr(config, "environment", dict)
    monkeypatch.setattr(knowledge, "FOLDER", tmp_path / "knowledge")
    monkeypatch.setattr(kana, "words", lambda text: ())
    monkeypatch.setattr(pace.Memory.__init__, "__defaults__", (tmp_path / "pace.json",))
    monkeypatch.setattr(lookup, "possible", lambda background, lang: False)  # Wikipedia is asked in test_lookup.py only, and not the real one
    monkeypatch.setattr(measure, "FRESH", float("inf"))  # opening the player asks real services how far away they are
    monkeypatch.setattr(server, "graphics_card", lambda patience=0: None)
    # These two ask real services, for lyrics and for a file about the topic. Tests about them turn them on.
    monkeypatch.setitem(config.DEFAULTS, "songs", "heard")
    monkeypatch.setitem(config.DEFAULTS, "make_knowledge", False)
    recall._sound.cache_clear()


@pytest.fixture
def readings(monkeypatch):
    """Takes the place of what Windows knows about how words are read."""
    def words(text):
        out = []
        while text:
            word = next((w for w in sorted(READ, key=len, reverse=True) if text.startswith(w)), re.match("[ァ-ヺー]+|[A-Z]+|.", text)[0])
            out.append((word, READ.get(word, hiragana(word))))
            text = text[len(word):]
        return tuple(out)

    monkeypatch.setattr(kana, "words", words)


@pytest.fixture(autouse=True)
def models_are_there(monkeypatch):
    """Nothing is fetched in tests, and what is not there would not be heard, see test_switching.py."""
    from livesub.asr import LocalWhisper
    from livesub.plamo import PLAMO

    monkeypatch.setattr(LocalWhisper, "installed", classmethod(lambda cls, name: True))
    monkeypatch.setattr(PLAMO, "installed", lambda: True)
