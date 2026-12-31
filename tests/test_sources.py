import time

import pytest

from livesub import bilibili
from livesub.resolver import ResolveError, clean_url, pick_quality, resolve
from livesub.text import replace_words, split_text


def test_fastest_prefers_the_better_address_unless_it_is_dead_or_slow():
    delays = {"best": 0.1, "second": 0.0, "dead": None, "slow": 3.0}

    def probe(url, headers):
        time.sleep(delays[url] or 0)
        return delays[url] is not None

    assert bilibili.fastest(["best", "second"], {}, probe) == "best"
    assert bilibili.fastest(["dead", "second"], {}, probe) == "second"
    t = time.time()
    assert bilibili.fastest(["slow", "second"], {}, probe) == "second" and time.time() - t < 2
    assert bilibili.fastest(["dead"], {}, probe) == ""


def test_room_numbers():
    assert bilibili.room_id("https://live.bilibili.com/22490788?from=search") == "22490788"
    assert bilibili.room_id("https://www.bilibili.com/video/BV1xx") == ""


def test_offline_room_is_reported_at_once(monkeypatch):
    monkeypatch.setattr(bilibili, "live", lambda *a: {"live": 0, "title": "晚上见"})
    with pytest.raises(ResolveError, match="未开播.*晚上见"):
        resolve("https://live.bilibili.com/1")


def test_quality_choice():
    names = ["1080p60", "720p", "480p", "best", "worst"]
    assert pick_quality(names, "720p") == "720p"
    assert pick_quality(names, "900p") == "720p"
    assert pick_quality(names, "best") == "best"


@pytest.mark.parametrize("url", ["file:///C:/secret.txt", "concat://a", ""])
def test_only_network_addresses_are_accepted(url):
    with pytest.raises(ResolveError):
        clean_url(url)


def test_japanese_lines_do_not_end_on_a_dangling_particle():
    for text in ("焼け跡から性別不明の1人の遺体が見つかったということです。", "警察は連絡が取れていない住人とみて身元確認を急いでいます。"):
        first = split_text(text)[0]
        assert not first.endswith(("の", "と"))


def test_translated_bilibili_pages_are_opened_by_their_plain_address():
    assert clean_url("https://www.bilibili.com/zh-Hans/video/BV1xx/?p=2") == "https://www.bilibili.com/video/BV1xx/?p=2"
    assert clean_url("https://www.bilibili.com/en/bangumi/play/ep1") == "https://www.bilibili.com/bangumi/play/ep1"
    assert clean_url("https://www.bilibili.com/video/BV1xx/") == "https://www.bilibili.com/video/BV1xx/"


def test_only_whole_words_are_replaced():
    assert replace_words("Start the art show.", {"art": "arc"}) == "Start the arc show."
    assert replace_words("雪に覆われた速攻に", {"速攻": "側溝"}) == "雪に覆われた側溝に"
