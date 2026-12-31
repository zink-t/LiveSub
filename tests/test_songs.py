import asyncio
import json
import random
import time
import types
from pathlib import Path

import numpy as np
import pytest

from livesub import lyrics, prompts, songs
from livesub.config import Config
from livesub.knowledge import Topic
from livesub.lyrics import FOUND, Lyrics
from livesub.segmenter import Segment
from livesub.session import LAID, Cue, Session
from livesub.songs import TALK, UNKNOWN, Follower, Library, Row, Song, Span, letters
from livesub.text import Line

KANA = "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわん"


def words(seed, n=14):
    r = random.Random(seed)
    return "".join(r.choice(KANA) for _ in range(n))


def song(name, seed, count=20, first=10.0, zh=True):
    """One line every five seconds."""
    return Song(name, name, [Row(first + 5 * i, first + 5 * i + 5, t := words(seed * 100 + i), f"{name}{i}" if zh else "", letters(t)) for i in range(count)])


def sing(f, s, begun, lines, slow=2.6):
    for i in lines:
        a = begun + s.rows[i].start
        f.hear(a, a + 4, [(a, a + slow, s.rows[i].text)])


# ------------------------------------------------------------------ letters and votes


def test_words_that_sound_alike_are_spelt_alike(readings):
    assert letters("ラブ") == letters("らぶ") == "rabu"
    assert letters("おおきい") == letters("おきい") and letters("かって") == letters("かて") and letters("がっこう") == "gakou"
    assert letters("シャシン") == "sasin"  # small letters change the vowel
    assert letters("約束") == letters("やくそく")
    assert letters("は") == "wa" and letters("！？ ♪") == ""


def test_without_readings_kanji_stand_for_themselves():
    assert letters("約束の空") == "約束no空"


def test_a_song_is_followed_by_the_second(readings):
    s, other = song("甲", 1), song("乙", 2)
    f = Follower(Library([other, s]))
    sing(f, s, 100.0, (0, 1, 3, 4, 7))
    f.follow(150)
    last = f.spans[-1]
    assert f.library.songs[last.song] is s and abs(last.begun - 100) < 1
    lines = f.lyrics(130, 15)
    assert [k for (_, k), *_ in lines] == [4, 5, 6, 7, 8, 9, 10, 11][:len(lines)] and len(lines) >= 7 and all(abs(a - (100 + s.rows[k].start + songs.LATE)) < 1 for (_, k), a, _, _ in lines)


def test_a_song_that_is_known_need_not_be_heard_all_the_time(readings):
    s = song("甲", 1)
    s.rows[10:] = [Row(r.start + 20, r.end + 20, r.text, r.zh, r.sound) for r in s.rows[10:]]  # they only play there
    f = Follower(Library([song("乙", 2), s]))
    for t in range(100, 260):
        f.listen(t, 2.0)
    assert not f.by_heart(115, 120)
    sing(f, s, 100.0, (0, 1, 3, 4))
    f.follow(135)
    assert f.by_heart(135, 141) and f.by_heart(140, 146)
    assert not f.by_heart(157, 163), "after a while something of it has to be understood again"
    f.hear(135, 140, [(135, 138, words(990))])
    f.follow(140)
    assert not f.by_heart(140, 146), "what was heard last was something else"
    sing(f, s, 100.0, (7, 8, 9))
    f.follow(160)
    assert not f.by_heart(161, 170), "somebody may talk where there are no words"
    for t in range(135, 160):
        f.listen(t, -6.0)
    assert not f.by_heart(140, 146), "that does not sound like singing"


def test_one_line_is_not_enough(readings):
    """A greeting stands in many a song."""
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 100.0, (4,))
    f.follow(130)
    assert not [x for x in f.spans if x.song >= 0] and not f.lyrics(0, 15)


def test_thanks_said_three_times_are_no_song(readings):
    thanks = "ありがとうございます"
    s = Song("甲", "", [Row(10 + i, 11 + i, thanks, "", letters(thanks)) for i in range(3)] + song("乙", 1, first=20.0).rows)
    f = Follower(Library([s]))
    for i in range(3):
        f.hear(100 + i, 101 + i, [(100 + i, 100.9 + i, thanks)])
    f.follow(110)
    assert not [x for x in f.spans if x.song >= 0]


def test_greetings_do_not_speak_for_the_only_song_that_has_them(readings):
    said = ["おめでとうございます", "ありがとうございます"]
    s = Song("甲", "", [Row(10 + 3 * i, 13 + 3 * i, x, "", letters(x)) for i, x in enumerate(said)] + song("乙", 1, first=30.0).rows)
    f = Follower(Library([s]))
    for i, x in enumerate(said):
        f.hear(100 + 3 * i, 103 + 3 * i, [(100 + 3 * i, 102.5 + 3 * i, x)])
        f.follow(103 + 3 * i)
        assert not [x for x in f.spans if x.song >= 0]


def test_the_first_lines_belong_to_a_song_also_if_nothing_of_them_was_understood(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    for t in range(60):
        f.listen(t + 0.5, 1.0)
    f.hear(10, 24, [(11, 14.5, words(501, 9)), (16, 19.5, words(502, 9)), (20, 23.5, words(503, 9))])
    sing(f, s, 0.0, range(3, 10))
    f.follow(60)
    assert f.library.songs[next(x for x in f.spans if x.song >= 0).song] is s and next(x for x in f.spans if x.song >= 0).start <= 10


def test_a_song_ends_when_there_is_talk_again(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 0.0, range(8))
    f.follow(50)
    assert f.spans[-1].song == 0
    for i in range(12):
        f.hear(52 + 3 * i, 55 + 3 * i, [(52 + 3 * i, 53.5 + 3 * i, words(900 + i, 20))])
        f.follow(55 + 3 * i)
    assert f.spans[-1].song == TALK and 45 <= f.spans[-1].start <= 60 and f.at(30).song == 0


def test_what_is_said_between_the_lines_is_no_part_of_the_song(readings):
    early, late = song("甲", 1, 7).rows, song("甲", 2, 8, first=60.0).rows
    f = Follower(Library([Song("甲", "", early + late)]))
    f.spans, room = [Span(0.0, 100.0, 0, 0.0), Span(100.0, 130.0, TALK, 100.0)], early[-1].end + 1
    talk = "みなさんアンコールありがとうございます"
    assert room < 50 and f.aside(room, room + 4, talk) and f.aside(1, 5, talk)
    assert not f.aside(early[2].start, early[2].end, talk)  # over the singing: the lyrics are of more use
    assert not f.aside(room, room + 4, early[3].text) and not f.aside(room, room + 1, "はい！") and not f.aside(110, 114, talk)
    thanks = "これからも私たちと一緒に、ときめきを咲かせていきましょう！"  # over the singing after all, by an engine that hears well
    assert f.aside(early[2].start, early[2].end, thanks[:13], thanks) and not f.aside(early[2].start, early[2].end, "どこまでも手を伸ばそう", "どこまでも手を伸ばそう")
    for said, shown in ((thanks, True), ("今日は本当にありがとうございました。", True), ("ありがとうございました。", False), ("字幕視聴ありがとうございました。", False), ("ごきげんよう、またお会いしましょう。", False)):
        assert f.aside(early[2].start, early[2].end, said, said, sure=False) is shown  # Whisper makes the last ones up over music


def test_a_cut_in_the_middle_of_a_song_is_noticed(readings):
    s = song("甲", 1, 40)
    f = Follower(Library([s]))
    sing(f, s, 0.0, range(6))
    sing(f, s, -60.0, range(18, 26))  # a verse is left out
    f.follow(75)
    assert [x.begun for x in f.spans if x.song == 0] == pytest.approx([0, -60], abs=1)


def placed(f, number=0):
    """When the song would have begun, going by where each of its lines is put."""
    return {k: a - songs.LATE - row.start for (n, k), a, _, row in f.lyrics(0, 0) if n == number}


def near(found, begun):
    return len(found) > 0 and all(abs(b - begun) < 1 for b in found)


def test_a_song_with_more_seconds_in_the_middle_than_on_the_disc_is_right_before_and_after(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 100.0, (1, 2, 3))
    f.follow(130)
    assert near(placed(f).values(), 100)
    sing(f, s, 106.0, (6, 7))
    f.follow(148)
    sing(f, s, 106.0, (8, 9, 10, 12))
    f.follow(180)
    found = placed(f)
    assert near([found[k] for k in range(4)], 100) and near([found[k] for k in range(6, 13)], 106) and len(f.lyrics(0, 0)) == len(found)
    assert len([x for x in f.spans if x.song == 0]) == 1  # it is one and the same performance
    sing(f, s, 106.0, range(13, 20))
    f.follow(210)
    f.follow(400)  # the beginning is out of sight by now
    found = placed(f)
    assert near([found[k] for k in range(4)], 100) and near([b for k, b in found.items() if k > 5], 106)


def test_a_part_that_is_left_out_is_not_shown(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 100.0, (0, 1, 2, 3, 4))
    sing(f, s, 90.0, (7, 8, 9, 10, 11, 12))
    f.follow(170)
    found, times = placed(f), [a for _, a, _, _ in f.lyrics(0, 0)]
    assert near([found[k] for k in range(5)], 100) and near([found[k] for k in range(7, 13)], 90) and times == sorted(times) and all(b - a > 3 for a, b in zip(times, times[1:]))


def test_a_single_line_somewhere_else_moves_nothing(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 100.0, (0, 1, 2, 4, 5, 6, 7))
    a = 105.0 + s.rows[3].start
    f.hear(a, a + 1, [(a, a + 2.6, s.rows[3].text)])
    f.lay(0, 100, 110, 137, [(3, 105.0 + s.rows[3].start, 0.9)])
    f.follow(150)
    assert near(placed(f).values(), 100)


def test_lines_that_nobody_made_out_are_put_where_their_words_are_in_the_sound(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 106.0, (5, 6, 7, 8))
    f.follow(155)
    assert near(placed(f).values(), 106)
    [(song_, rows, begun)] = f.due(110, 137)
    assert (song_, rows) == (0, [0, 1, 2, 3, 4]) and near([begun], 106) and f.due(400, 420) == []
    f.lay(0, begun, 110, 137, [(k, 100 + s.rows[k].start, 0.3) for k in range(5)])
    f.follow(155)
    assert near(placed(f).values(), 106)  # it was not sure of that
    f.lay(0, begun, 110, 137, [(k, 100 + s.rows[k].start, 0.7) for k in range(5)])
    f.follow(155)
    found = placed(f)
    assert near([found[k] for k in range(5)], 100) and near([found[k] for k in range(5, 9)], 106)
    assert near([f.due(112, 137)[0][2]], 100)


def test_the_sound_tells_which_of_two_places_with_the_same_words_it_is(readings):
    """The first words that are understood of a song are often those of the refrain."""
    s = song("甲", 1, 30)
    for k in range(3):  # lines 2 to 4 come again as lines 17 to 19
        s.rows[17 + k] = Row(s.rows[17 + k].start, s.rows[17 + k].end, s.rows[2 + k].text, "", s.rows[2 + k].sound)
    for right in (100.0, 100.0 - 75):
        f = Follower(Library([s]))
        sing(f, s, 100.0, (2, 3, 4))
        f.follow(138)
        found = f.due(112, 139)
        assert len(found) == 2 and {round((b - 99.5) / 75) for _, _, b in found} == {0, -1}
        for number, rows, begun in found:
            f.lay(number, begun, 112, 139, [(k, begun + s.rows[k].start, 0.65 if abs(begun - right) < 5 else 0.25) for k in rows])
        f.follow(138)
        assert near([f.spans[-1].begun], right)


def test_a_song_of_which_only_a_part_is_sung_ends_there(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 100.0, (0, 1, 2, 3))
    for t in range(100, 190):
        f.listen(t + 0.5, 2.5)
    f.follow(175)
    assert max(placed(f)) > 11  # it might go on
    begun = f.spans[-1].begun
    f.lay(0, begun, 105, 132, [(k, begun + s.rows[k].start, 0.7) for k in range(5)])
    f.lay(0, begun, 129, 156, [(k, begun + s.rows[k].start, 0.7 if k < 6 else 0.15) for k in range(4, 10)])
    f.lay(0, begun, 153, 175, [(k, begun + s.rows[k].start, 0.4 if k == 10 else 0.15) for k in range(9, 13)])
    f.follow(175)
    assert max(placed(f)) == 5 and f.spans[-1].song == UNKNOWN
    sing(f, s, 100.0, (8, 9, 10))
    f.follow(175)
    assert max(placed(f)) > 11  # the words were understood, whatever the sound says


@pytest.mark.parametrize("sure, goes_on", [((0.1, 0.2, 0.1, 0.2, 0.1), False), ((0.1, 0.2, 0.1, 0.8, 0.1), True), ((0.1, 0.2), True)])
def test_a_song_goes_on_while_a_line_is_clearly_sung(readings, sure, goes_on):
    """Singers mumble, hand the microphone to the audience, or change the words for a while."""
    s = song("甲", 1)
    f = Follower(Library([s]))
    sing(f, s, 100.0, (0, 1, 2, 3))
    for t in range(100, 190):
        f.listen(t + 0.5, 2.5)
    f.follow(175)
    begun = f.spans[-1].begun
    f.lay(0, begun, 105, 132, [(k, begun + s.rows[k].start, 0.7) for k in range(5)])
    f.lay(0, begun, 126, 175, [(k, begun + s.rows[k].start, x) for k, x in enumerate(sure, 5)])
    f.follow(175)
    assert (f.spans[-1].song == 0) == goes_on


def test_a_line_that_is_still_being_sung_does_not_count_as_missing(readings):
    s = song("甲", 1)
    f = Follower(Library([s]))
    end = 100.0 + s.rows[4].start + 1.0
    f.lay(0, 100.0, 100, end, [(k, 100.0 + s.rows[k].start, 0.7 if k < 4 else 0.1) for k in range(5)])
    [(_, lines)] = f.proofs.values()
    assert [round(t - 100.0) for t, *_ in lines] == [round(r.start) for r in s.rows[:4]]


def test_a_song_is_known_by_the_sound_when_few_words_were_understood(readings):
    s, other = song("甲", 1), song("乙", 2)
    f = Follower(Library([s, other]))
    sing(f, s, 100.0, (1,))
    f.follow(125)
    assert not [x for x in f.spans if x.song >= 0]  # one line is not enough
    [(number, rows, begun)] = f.due(100, 127)
    f.lay(number, begun, 100, 127, [(k, begun + s.rows[k].start, 0.2) for k in rows])
    f.follow(125)
    assert not [x for x in f.spans if x.song >= 0]
    f.lay(number, begun, 100, 127, [(k, begun + s.rows[k].start, 0.7) for k in rows])
    f.follow(125)
    assert f.spans[-1].song == 0 and near([f.spans[-1].begun], 100)


def test_songs_that_nobody_knows_are_told_by_the_sound_and_the_speed_of_the_words(readings):
    f = Follower()
    for t in range(120):
        f.listen(t + 0.5, 2.0 if 30 <= t < 90 else -2.0)
    for i in range(40):
        a = 3.0 * i
        slow = 30 <= a < 90
        f.hear(a, a + 3, [(a, a + (2.9 if slow else 1.5), words(i, 9))])
    f.follow(120)
    assert [x.song for x in f.spans] == [TALK, UNKNOWN, TALK] and abs(f.spans[1].start - 30) < 7 and abs(f.spans[1].end - 90) < 7


def test_long_programmes_are_decided_a_few_minutes_at_a_time(readings):
    s = song("甲", 1, 12)
    f = Follower(Library([s]))
    for begun in (0.0, 600.0):
        sing(f, s, begun, range(12))
        f.follow(begun + 70)
    known = [x for x in f.spans if x.song == 0]
    assert [x.begun for x in known] == pytest.approx([0, 600], abs=1)
    f.follow(75)  # the viewer went back: what comes later stays known
    assert [x.begun for x in f.spans if x.song == 0] == pytest.approx([0, 600], abs=1)
    assert all(a.end <= b.start for a, b in zip(f.spans, f.spans[1:]))


def test_the_ear_works_the_same_however_the_sound_comes():
    sound = np.random.default_rng(0).normal(0, 0.1, 512 * 200).astype(np.float32).reshape(-1, 512)
    def listen(sizes):
        got, at = [], 0
        ear = songs.Ear(lambda x: np.full(len(x), 0.4, np.float32), 50.0, lambda t, v: got.append((t, round(v, 3))))
        while at < len(sound):
            n = next(sizes)
            assert len(ear(sound[at:at + n])) == len(sound[at:at + n])
            at += n
        return got

    small, large = listen(iter(lambda: 3, 0)), listen(iter(lambda: 77, 0))
    assert small == large and [t for t, _ in small] == [51.0 + i / 2 for i in range(len(small))] and len(small) == 9


# ------------------------------------------------------------------ lyrics from the net

LRC = "[00:00.00]作词：某人\n[00:01.00]作曲 : 某人\n[00:10.50]かえるのうたが\n[00:15.00]きこえてくるよ\n[00:20.00][00:40.00]くわくわくわくわ\n[00:25.00]\n[00:30.00]けろけろけろけろ\n[00:35.00]くわくわくわ"
ZH = "[00:10.50]青蛙的歌声\n[00:15.00]听得见了哦\n[00:20.00]呱呱呱呱"


def test_lines_get_their_times_and_translation():
    out = lyrics.rows(LRC, ZH, 50)
    assert [(r.start, r.end, r.zh) for r in out] == [(10.5, 15, "青蛙的歌声"), (15, 20, "听得见了哦"), (20, 25, "呱呱呱呱"), (30, 35, ""), (35, 40, ""), (40, 50, "")]
    assert out[0].text == "かえるのうたが"


def test_what_is_not_sung_is_left_out():
    text = "\n".join(f"[00:{i + 10}.00]{x}" for i, x in enumerate([*(words(i) for i in range(14)), "步夢：", words(20), "歌：某人"]))
    assert [r.text for r in lyrics.rows(text)] == [*(words(i) for i in range(14)), words(20)]


def test_the_names_of_the_singers_are_left_out():
    text = "\n".join(f"[00:{i + 10}.00]{'步夢' if i % 2 else '霞'}：{words(i)}" for i in range(20))
    assert [r.text for r in lyrics.rows(text)][:14] == [words(i) for i in range(14)]


TOPIC = Topic({"name": "青蛙", "match": ["かえる合唱団"], "entries": [
    {"kind": "人物", "ja": "田中かえる", "zh": "田中蛙"},
    {"kind": "歌曲", "ja": "かえるのうた", "zh": "青蛙之歌", "who": "田中蛙"},
    {"kind": "歌曲", "ja": "だれもしらないうた", "zh": "没人知道的歌", "who": "田中蛙"}]})


class Net:
    """Takes the place of the two sites."""

    def __init__(self, monkeypatch, songs=((1, "かえるのうた (off vocal)", "田中かえる"), (2, "かえるのうた", "だれか"), (3, "かえるのうた", "田中かえる")), code=200, page=()):
        self.asked = []

        async def get(this, url, params):
            self.asked.append((url.rsplit("/", 1)[-1], params.get("s") or params.get("id") or params.get("track_name")))
            if url.startswith(lyrics.LRCLIB):
                return []
            if params.get("type") == 100:
                return {"code": 200, "result": {"artists": [{"id": 8, "name": "だれか"}, {"id": 9, "name": "田中かえる"}]}}
            if "/artist/" in url:
                assert url.endswith("/9")
                return {"hotSongs": page}
            if url.endswith("song/detail"):
                return {"code": code, "songs": [{"id": i, "name": n, "artists": [{"name": by}]} for i, n, by in songs if params["ids"] == f"[{i}]"]}
            if url.endswith("search/get"):
                hit = any(w in params["s"] for w in ("かえるのうた", "きこえて", "くわくわ"))
                return {"code": code, "result": {"songs": [{"id": i, "name": n, "artists": [{"name": by}], "duration": 50000} for i, n, by in songs] if hit else []}}
            return {"code": 200, "lrc": {"lyric": LRC}, "tlyric": {"lyric": ZH if params["id"] == 3 else ""}}

        monkeypatch.setattr(Lyrics, "_get", get)


def run(coro):
    return asyncio.run(coro)


def test_the_songs_of_a_topic_are_fetched_once(tmp_path, monkeypatch):
    net = Net(monkeypatch)

    async def main():
        told = []
        l = Lyrics(lambda: told.append(l.view()), tmp_path)
        l.want(TOPIC)
        l.want(TOPIC)  # it is on its way
        await l.task
        await asyncio.sleep(0)
        assert l.view() == {"topic": "青蛙", "total": 2, "done": 2, "found": 1, "busy": False, "problem": ""} == told[-1]
        assert net.asked[0] == ("get", "かえるのうた 田中かえる") and ("lyric", 1) not in net.asked and ("lyric", 3) in net.asked
        assert [(s.ja, s.zh, s.rows[0].zh, len(s.rows)) for s in l.open("青蛙")] == [("かえるのうた", "青蛙之歌", "青蛙的歌声", 6)]
        l.learn(l.open("青蛙")[0], 3, "咯咯")
        net.asked.clear()
        again = Lyrics(folder=tmp_path)
        again.want(TOPIC)  # also not the one that nobody has
        assert not again.busy and not net.asked and again.open("青蛙")[0].rows[3].zh == "咯咯" and again.view()["found"] == 1

    run(main())


def test_brackets_behind_a_title_do_not_hide_a_song():
    like = lyrics.alike
    assert like("かえるのうた", "かえるのうた（カエルノウタ）") > 0.9 and like("かえるのうた (かえる合唱団 Ver.)", "かえるのうた（合唱 Ver.）") > 0.9
    assert like("かえるのうた (夏)", "かえるのうた（夏）") > like("かえるのうた (冬)", "かえるのうた（夏）")  # the very same one first
    assert like("かえるのうた (冬)", "かえるのうた") == 1 and like("うさぎのダンス（夏）", "かえるのうた（夏）") < 0.75


def test_a_song_of_the_same_name_by_others_is_not_taken(tmp_path, monkeypatch):
    Net(monkeypatch, songs=((3, "かえるのうた", "だれか"),))
    nobody = Topic({"name": "歌", "entries": [{"kind": "歌曲", "ja": "かえるのうた", "zh": "青蛙之歌"}]})
    assert TOPIC.performers and not nobody.performers

    async def main():
        l = Lyrics(folder=tmp_path)
        assert await l._look_up(TOPIC, TOPIC.songs[0]) == ([], "")
        assert len((await l._look_up(nobody, nobody.songs[0]))[0]) == 6  # nothing else to go by

    run(main())


def test_the_page_of_the_singer_has_what_the_search_leaves_out(tmp_path, monkeypatch):
    on_page = [{"id": 3, "name": "だれもしらないうた", "ar": [{"name": "田中かえる"}], "dt": 50000}]
    net = Net(monkeypatch, page=on_page)

    async def main():
        l = Lyrics(folder=tmp_path)
        l.want(TOPIC)
        await l.task
        got = {s.ja: s for s in l.open("青蛙")}
        assert set(got) == {"かえるのうた", "だれもしらないうた"} and got["だれもしらないうた"].rows[0].zh == "青蛙的歌声"
        assert sum(what == "9" for what, _ in net.asked) == 1  # one page serves for all songs

    run(main())


def test_better_lyrics_take_the_place_of_untranslated_ones(tmp_path, monkeypatch):
    Net(monkeypatch)

    async def main():
        l = Lyrics(folder=tmp_path)
        l.open("青蛙")
        l._keep("青蛙", "かえるのうた", "青蛙之歌", [Row(1, 5, words(1), "", letters(words(1)))], "LRCLIB 5")
        l._keep("青蛙", "だれもしらないうた", "没人知道的歌", [Row(1, 5, words(2), "译文", letters(words(2)))], "LRCLIB 6")
        for s in l.files["青蛙"]["songs"].values():
            s["rules"] = 1
        in_use = l.open("青蛙")[0]
        l.want(TOPIC)
        await l.task
        assert [len(s.rows) for s in l.open("青蛙")] == [1, 1]  # those in use stay as they are
        l.learn(in_use, 0, "译")
        again = Lyrics(folder=tmp_path)
        a, b = sorted(again.open("青蛙"), key=lambda s: len(s.rows))
        assert (a.rows[0].zh, len(b.rows), b.rows[0].zh) == ("译文", 6, "青蛙的歌声")  # nothing better was found for the first
        again.want(TOPIC)
        assert not again.busy

    run(main())


def test_what_was_not_found_is_looked_for_again_with_new_rules(tmp_path, monkeypatch):
    net = Net(monkeypatch)

    async def main():
        l = Lyrics(folder=tmp_path)
        l.want(TOPIC)
        await l.task
        for s in l.files["青蛙"]["songs"].values():
            del s["rules"]  # as an earlier version left them
        l._save("青蛙")
        net.asked.clear()
        again = Lyrics(folder=tmp_path)
        again.want(TOPIC)
        await again.task
        assert net.asked and all("かえるのうた" not in str(x) for _, x in net.asked) and again.view()["found"] == 1

    run(main())


def test_when_the_site_refuses_it_is_left_alone_for_a_while(tmp_path, monkeypatch):
    Net(monkeypatch, code=-460)

    async def main():
        l = Lyrics(folder=tmp_path)
        l.want(TOPIC)
        await l.task
        assert "分钟后重试" in l.view()["problem"] and l.view()["done"] == 0
        l.want(TOPIC)
        assert not l.busy

    run(main())


def test_an_unknown_song_is_found_by_its_words(tmp_path, monkeypatch):
    net = Net(monkeypatch, songs=((3, "かえるのうた", "田中かえる"),))

    async def main():
        l = Lyrics(folder=tmp_path)
        heard = [(110.0 + t, 113.0 + t, letters(x), x) for t, x in ((0.5, "かえるのうたが"), (5, "きこえてくるよ"), (10, "くわくわくわくわ"))]
        assert await l.find([(a, b, s, x * 2) for a, b, s, x in heard]) and [s.ja for s in l.open(FOUND)] == ["かえるのうた"]
        assert not await l.find([(a, b, s, x * 2) for a, b, s, x in heard])  # it is known now
        other = Lyrics(folder=tmp_path / "other")
        lies = [(110.0 + 5 * i, 113.0 + 5 * i, letters(words(i)), "きこえて" + words(i)) for i in range(3)]
        assert not await other.find(lies) and not other.open(FOUND)  # the words do not agree with it
        assert net.asked

    run(main())


# ------------------------------------------------------------------ while playing


def play(tmp_path, way, steps, known=(), pen="none"):
    async def main():
        sent = []
        store = Lyrics(folder=tmp_path / "lyrics")
        store.open("青蛙").extend(known)
        store.files["青蛙"]["songs"] = {s.ja: {"rows": [[r.start, r.end, r.text, r.zh, r.sound] for r in s.rows]} for s in known}
        store.want = lambda topic: None
        s = Session(Config(tmp_path / "c.json"), None, sent.append, url="x", lyrics=store)
        s.wanted = s.cfg.data["songs"] = way
        s.terms.topic = types.SimpleNamespace(name="青蛙", known={})
        s.translator = types.SimpleNamespace(provider=pen, known={}, compares=False)
        s.source = types.SimpleNamespace(is_live=False, piece=0.0)
        s.state = "running"
        await steps(s, sent)

    asyncio.run(main())


async def heard(s, sid, start, *texts, slow=2.6):
    lines = [Line(start + 5 * i, start + 5 * i + slow, t, "ja") for i, t in enumerate(texts)]
    s.edge = max(s.edge, start + 5 * len(texts))
    await s._take(sid, start, start + 5 * len(texts), lines)


def shown(s):
    return [c.src for c in sorted(s.cues.values(), key=lambda c: c.start)]


@pytest.mark.parametrize("provider,way,times", [("openai", "lyrics", 1), ("local", "lyrics", 2), ("openai", "quiet", 2)])
def test_an_engine_that_costs_something_is_not_sent_known_singing(tmp_path, readings, provider, way, times):
    a = song("甲", 1)

    async def steps(s, sent):
        s.cfg.data["asr"]["provider"] = provider
        asked = []

        async def transcribe(seg, *_, **__):
            asked.append(seg.start)
            return []

        s.recognizer = types.SimpleNamespace(transcribe=transcribe, absent=False, provider=provider, other=None, leaves=0, follows=False)
        for t in range(100):
            s.follower.listen(t, 2.0)
        await heard(s, 1, 10, *(r.text for r in a.rows[:4]))
        for start in (30.0, 60.0):  # half a minute later it has to be understood again
            await s._hear(Segment(start, start + 6, np.zeros(6 * 16000, np.float32), start))
        assert asked == [30.0, 60.0][-times:]

    play(tmp_path, way, steps, [a])


def test_as_heard_everything_is_shown(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        await heard(s, 1, 10, *(r.text for r in a.rows[:6]))
        assert shown(s) == [r.text for r in a.rows[:6]] and not s.follower.spans

    play(tmp_path, "heard", steps, [a])


def test_subtitles_go_on_if_following_songs_fails(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        s.follower.follow = lambda upto: 1 / 0
        await heard(s, 1, 10, *(r.text for r in a.rows[:6]))
        assert shown(s) == [r.text for r in a.rows[:6]]

    play(tmp_path, "lyrics", steps, [a])


def test_songs_that_come_in_meanwhile_are_added_once(tmp_path, readings):
    a, b = song("甲", 1), song("乙", 2)

    async def steps(s, sent):
        await heard(s, 1, 10, words(900))
        s.lyrics.open("青蛙").append(b)
        for i in range(3):
            await heard(s, 2 + i, 20 + 10 * i, words(901 + i))
        assert [x.ja for x in s.follower.library.songs] == ["甲", "乙"]

    play(tmp_path, "lyrics", steps, [a])


def test_lyrics_take_the_place_of_what_was_heard(tmp_path, readings):
    a = song("甲", 1)
    b = ["なんとか" + str(i) if i % 2 else r.text for i, r in enumerate(a.rows)]  # every other line is misheard

    async def steps(s, sent):
        await heard(s, 1, 110, *b[:2])
        assert shown(s) == b[:2]  # not known yet
        await heard(s, 2, 120, *b[2:9])
        assert shown(s)[:12] == [r.text for r in a.rows[:12]] and not set(shown(s)) & {b[1], b[3], b[5]}
        first = min(s.cues.values(), key=lambda c: c.start)
        assert first.zh is None and first.state == "done" and abs(first.start - 110.3) < 1 and s.song() == ""
        s.playhead = 150.0
        assert s.song() == "甲"
        ids = {c.id for c in s.cues.values()}
        await heard(s, 3, 155, *b[9:12])
        assert ids <= {c.id for c in s.cues.values()}  # what stands stays as it is
        said = [m for m in sent if m["type"] == "cues"]
        assert {i for m in said for i in m["gone"]} >= {1, 2}

    play(tmp_path, "lyrics", steps, [a])


def test_lyrics_that_are_not_sung_any_more_are_taken_back(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        await heard(s, 1, 10, *(r.text for r in a.rows[:6]))
        assert a.rows[8].text in shown(s)  # given out ahead
        s.playhead = 38.0
        for i in range(8):
            s.playhead += 3
            await s._take(2 + i, 40 + 3 * i, 43 + 3 * i, [Line(40 + 3 * i, 41.5 + 3 * i, words(700 + i, 20), "ja")])
        rest = shown(s)
        assert a.rows[12].text not in rest and words(707, 20) in rest and a.rows[5].text in rest

    play(tmp_path, "lyrics", steps, [a])


def test_a_line_without_translation_is_translated_and_kept(tmp_path, readings):
    a = song("甲", 1, zh=False)

    async def steps(s, sent):
        async def translate(texts, *rest):
            return [f"译{t[:2]}" for t in texts], {a.rows[2].text[:4]: "别的"}

        s.translator.translate = translate
        await heard(s, 1, 10, *(r.text for r in a.rows[:4]))
        waiting = [c for c in s.to_translate if c.id in s.cues]
        assert waiting and all(c.lyric and c.state == "wait" for c in waiting)
        s.to_translate.clear()
        await s._translate(waiting)
        assert all(c.state == "done" and c.zh for c in waiting) and waiting[2].src == a.rows[2].text and a.rows[2].zh == waiting[2].zh
        assert json.loads((tmp_path / "lyrics" / "青蛙.json").read_text("utf-8"))["songs"]["甲"]["rows"][2][3] == a.rows[2].zh
        s._renew(list(s.cues.values()))
        assert not [c for c in s.to_translate if c.state == "done"]  # nobody corrects the lyrics

    play(tmp_path, "lyrics", steps, [a], pen="openai")


def test_no_subtitles_while_somebody_sings(tmp_path, readings):
    async def steps(s, sent):
        def sound(start, end, evidence):
            for t in range(start, end):
                s.follower.listen(t + 0.5, evidence)

        sound(0, 30, -2.0)
        await heard(s, 1, 0, *(words(i, 24) for i in range(6)), slow=2.0)
        assert len(s.cues) == 6
        sound(30, 80, 2.0)
        await heard(s, 2, 30, *(words(50 + i, 9) for i in range(10)), slow=4.0)
        assert len(s.cues) <= 7  # the first line of a song may slip through
        sound(80, 110, -2.0)
        await heard(s, 3, 80, *(words(80 + i, 24) for i in range(6)), slow=2.0)
        assert words(85, 24) in shown(s) and words(55, 9) not in shown(s)
        s.cfg.data["songs"] = "heard"  # and back again
        await s._listen_on()
        assert words(55, 9) in shown(s)

    play(tmp_path, "quiet", steps)


def test_an_unknown_song_is_heard_again_as_a_whole(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        heard_again = []

        async def follow(seg, once):
            heard_again.append((round(seg.start, 1), round(seg.end, 1), once))
            return [] if once != "en" else [(11 + 5 * i, 13.6 + 5 * i, r.text) for i, r in enumerate(a.rows[:4])], "ja"

        s.source.is_live = True
        s.recognizer.follow = follow
        s.cfg.data["asr"]["provider"] = "local"
        s.ear = songs.Ear(lambda x: np.full(len(x), 0.9, np.float32), 0.0, lambda *_: None)
        s.ear(np.zeros((round(32 * 16000 / 512), 512), np.float32))
        s.hearing.extend([0.3] * 5)
        for t in range(32):
            s.follower.listen(t + 0.5, 2.5)
        for i in range(6):
            await heard(s, i + 1, 2 + 5 * i, words(300 + i, 9), slow=4.0)
        assert s.follower.spans[-1].song == UNKNOWN and s.song() == ""
        s.hearing.extend([3.0] * 20)
        s._hear_whole()
        assert not s.whole  # a slow computer has enough to do
        s.hearing.extend([0.3] * 20)
        s._hear_whole()
        await s.whole
        assert heard_again == [(4.0, 32.0, "auto"), (4.0, 32.0, "en")] and s.follower.spans[-1].song == 0 and a.rows[6].text in shown(s)
        s._hear_whole()
        assert len(heard_again) == 2  # it is known now

    play(tmp_path, "lyrics", steps, [a])


def sound_of(start, end):
    """Sound that tells what time it is."""
    return (np.arange(round((end - start) * 16000)) / 16000 + start).astype(np.float32)


def looking(s, when):
    """An engine that finds the lines of a song in the sound, where `when` says that they are sung."""
    asked = []

    async def lay(sound, several):
        rows = [r.text for r in s.follower.library.songs[0].rows]
        asked.append((round(float(sound[0])), round(len(sound) / 16000)))
        return [[(when(rows.index(t)) - float(sound[0]), 0.8) for t in texts] for texts in several]

    s.recognizer.lay = lay
    s.cfg.data["asr"]["provider"] = "local"
    s.recognizer.whisper = types.SimpleNamespace(device="GPU")
    return asked


def test_the_lyrics_are_looked_for_in_the_sound_of_a_recording(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        asked = looking(s, lambda k: a.rows[k].start + (6 if k > 3 else 0))
        for i in (4, 5, 6, 7):  # six seconds later than the beginning, of which nothing is understood
            await heard(s, i + 1, 16 + 5 * i, a.rows[i].text)
        assert not s.laying and near(placed(s.follower).values(), 6)
        s.pieces.append(Segment(0, 20, sound_of(0, 20), 0.0))
        s.pieces.append(Segment(20.5, 40, sound_of(20, 40), 20.0))
        s._fit()
        await s.laying
        found = placed(s.follower)
        assert near([found[k] for k in range(4)], 0) and near([found[k] for k in range(4, 8)], 6)
        assert [c.start for c in s.cues.values() if c.src == a.rows[1].text] == [pytest.approx(15 + songs.LATE, abs=0.6)]
        assert set(asked) == {(0, 27), (24, 16)} and len(asked) < 6
        before = len(asked)
        s._fit()
        assert s.laying.done() and len(asked) == before  # nothing more before there is new sound
        s.pieces.append(Segment(40, 60, sound_of(40, 60), 40.0))
        s._fit()
        await s.laying
        assert asked[before:] == [(24, 27), (48, 12)]
        s.on_playhead(55.0, s.epoch)
        s.laid.clear()
        s._fit()
        await s.laying
        assert asked[before + 2:] == [(48, 12)]  # what is over by now does not matter any more
        s.cfg.data["asr"]["provider"] = "openai"
        s.laid.clear()
        s.laying = None
        s._fit()
        assert not s.laying  # there is no model for that

    play(tmp_path, "lyrics", steps, [a])


def test_the_lyrics_are_looked_for_in_a_live_stream_now_and_then(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        s.source.is_live = True
        asked = looking(s, lambda k: a.rows[k].start)
        s.ear = songs.Ear(lambda x: np.full(len(x), 0.9, np.float32), 0.0, lambda *_: None)
        s.ear(np.zeros((round(32 * 16000 / 512), 512), np.float32))
        s.edge = 32.0
        for i in range(4):
            await heard(s, i + 1, 10 + 5 * i, a.rows[i].text)
        assert not s.laying  # nobody knows yet how fast this computer is
        s.hearing.extend([0.3] * 5)
        s._fit()
        await s.laying
        assert [n for _, n in asked] == [round(LAID)]
        s._fit()
        assert s.laying.done() and len(asked) == 1
        s.edge = 43.0
        s._fit()
        await s.laying
        assert len(asked) == 2

    play(tmp_path, "lyrics", steps, [a])


def trying(s, sung):
    """An engine that tells how well texts fit the sound: `sung` lists song, from, to and when it would have begun."""
    asked = []

    def here(a, b):
        return [(n, row, begun) for n, x, y, begun in sung for row in s.follower.library.songs[n].rows if x <= begun + row.start < y and a <= begun + row.start < b]

    async def fits(sound, texts):
        a, b = float(sound[0]), float(sound[0]) + len(sound) / 16000
        asked.append((round(a), len(texts)))
        there = {row.text for _, row, _ in here(a, b)}
        rows = [r for x in s.follower.library.songs for r in x.rows]
        return [3.0 * sum(r.text in there for r in rows if r.text in t) / max(1, sum(r.text in t for r in rows)) for t in texts]

    async def lay(sound, several):
        a, b = float(sound[0]), float(sound[0]) + len(sound) / 16000
        when = {row.text: begun + row.start - a for _, row, begun in here(a, b)}
        return [[(when[t], 0.8) if t in when else (0.1, 0.1) for t in texts] for texts in several]

    s.recognizer.fits, s.recognizer.lay = fits, lay
    s.cfg.data["asr"]["provider"] = "local"
    s.recognizer.whisper = types.SimpleNamespace(device="GPU")
    return asked


def test_the_parts_of_a_song_that_tell_which_it_is():
    a = song("甲", 1, 12)
    for k in range(3):  # lines 4 to 6 come again
        a.rows[8 + k] = Row(a.rows[8 + k].start, a.rows[8 + k].end, a.rows[4 + k].text, "", a.rows[4 + k].sound)
    library = Library([a, song("乙", 2, 2)])
    assert library.parts(0) == [(0, 3), (4, 7)] and library.parts(1) == [(0, 2)]
    assert library.parts(0, True) == [(0, 3), (3, 6), (6, 9), (9, 12)]


def test_a_medley_is_followed_without_a_word_being_understood(tmp_path, readings):
    a, b, c = song("甲", 1), song("乙", 2), song("丙", 3)

    async def steps(s, sent):
        # a minute of the first song, of which something is understood, then the second, of which nothing is, and in it a leap
        asked = trying(s, [(0, 0, 60, 0.0), (1, 60, 95, 55.0), (1, 95, 140, 25.0)])
        for t in range(140):
            s.follower.listen(t + 0.5, 2.5)
        s.pieces.extend(Segment(t, t + 20, sound_of(t, t + 20), t) for t in range(0, 140, 20))
        await heard(s, 1, 10, *[r.text for r in a.rows[:8]])
        await s._take(2, 60, 100, [])
        await s._take(3, 100, 140, [])
        for _ in range(9):
            s._fit()
            await s.laying
        found = placed(s.follower, 1)
        assert near([found[k] for k in range(5)], 55) and near([b for k, b in found.items() if k > 14], 25)
        assert not placed(s.follower, 2) and max(placed(s.follower, 0)) < 11
        assert any(n > 5 for _, n in asked) and len(asked) < 12
        before = len(asked)
        s._fit()
        assert s.laying.done() and len(asked) == before

    play(tmp_path, "lyrics", steps, [a, b, c])


def test_a_song_of_another_topic_is_known_already(tmp_path, monkeypatch):
    """Its lyrics are on this computer, so nobody has to be asked for them."""
    async def none(*a):
        raise AssertionError("nothing is to be asked")

    async def play():
        one = Lyrics(folder=tmp_path)
        one.open("别的主题")
        one._keep("别的主题", "かえるのうた", "青蛙之歌", rows, "x")
        one._save("别的主题")
        two = Lyrics(folder=tmp_path)
        monkeypatch.setattr(two, "_search", none)
        two.rest = 1e12
        assert not await two.find([(0.0, 3.0, "tomodachi", "友達")])
        assert await two.find(heard) and [(s.ja, s.zh) for s in two.open(FOUND)] == [("かえるのうた", "青蛙之歌")]
        assert not await two.find(heard), "it is among those that were found, once"

    words_ = ("かえるのうたが", "きこえてくるよ", "くわくわくわくわ")
    rows = [Row(5.0 * k, 5.0 * k + 3, x, "", letters(x)) for k, x in enumerate(words_)]
    heard = [(110.0 + 5 * k, 113.0 + 5 * k, letters(x), x) for k, x in enumerate(words_)]
    asyncio.run(play())


def test_the_times_found_in_a_search_are_used_at_once(tmp_path, readings):
    """The live version has six seconds more after its opening, and when it is found the viewer is past that already."""
    a, b = song("甲", 1), song("乙", 2)
    more = a.rows[5].start

    async def steps(s, sent):
        trying(s, [(0, 0, 50 + more - 1, 50.0), (0, 50 + more - 1, 200, 56.0)])
        for t in range(130):
            s.follower.listen(t + 0.5, 2.5 if t > 48 else -2.5)
        s.pieces.extend(Segment(t, t + 20, sound_of(t, t + 20), t) for t in range(0, 120, 20))
        await s._take(1, 0, 40, [])
        s.on_playhead(78, s.epoch)
        await s._seek(50, UNKNOWN)
        await s._take(2, 60, 120, [])
        await s.laying
        found = placed(s.follower)
        assert near([found[k] for k in range(4)], 50) and near([x for k, x in found.items() if k > 6], 56)

    play(tmp_path, "lyrics", steps, [a, b])


def test_songs_that_are_not_in_the_list_stay_unknown(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        asked = trying(s, [])
        for t in range(100):
            s.follower.listen(t + 0.5, 2.5 if t > 20 else -2.5)
        s.pieces.extend(Segment(t, t + 20, sound_of(t, t + 20), t) for t in range(0, 100, 20))
        await s._take(1, 0, 100, [])
        await s.laying
        assert [round(a_, -1) for a_, _ in asked] == [20, 40, 60, 80] or 2 < len(asked) < 6
        assert not placed(s.follower) and s.follower.spans[-1].song == UNKNOWN
        s.follower.sound.clear()
        s.sought.clear()
        s._fit()
        assert s.laying.done()  # nobody sings

    play(tmp_path, "lyrics", steps, [a])


def test_songs_go_on_if_the_lyrics_cannot_be_looked_for(tmp_path, readings):
    a = song("甲", 1)

    async def steps(s, sent):
        looking(s, lambda k: 0.0)

        async def fails(*_):
            raise RuntimeError("out of memory")

        s.recognizer.lay = fails
        s.pieces.append(Segment(0, 24, np.zeros(24 * 16000, np.float32), 0.0))
        for i in range(4):
            await heard(s, i + 1, 10 + 5 * i, a.rows[i].text)
        await s.laying
        assert a.rows[6].text in shown(s)

    play(tmp_path, "lyrics", steps, [a])


def test_a_line_begins_where_its_second_sound_tells(monkeypatch):
    """The pause before it is counted to the first one."""
    import sys

    from livesub.asr import LocalWhisper

    said = {}

    class Spelt:
        eot, sot_sequence = 1000, (1, 2)

        def __init__(self, *_, language, **__):
            said.setdefault("language", language)

        def encode(self, text):
            return [ord(c) % 900 for c in text]

    def align(encoded, start, texts, frames, **_):
        said["texts"], said["frames"] = texts, frames
        return [types.SimpleNamespace(text_token_probs=[0.5] * 4 + [0.9] * 4 + [0.7], alignments=[(0, 50), (0, 90), (1, 100), (2, 110), (3, 120), (4, 130), (5, 400), (6, 410), (7, 420), (8, 430)])]

    inner = types.SimpleNamespace(is_multilingual=True, align=align)
    model = types.SimpleNamespace(hf_tokenizer=None, model=inner, feature_extractor=lambda x: np.zeros((128, 900)), encode=lambda x: x)
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "faster_whisper.audio", types.SimpleNamespace(pad_or_trim=lambda x, n: x))
    monkeypatch.setitem(sys.modules, "faster_whisper.tokenizer", types.SimpleNamespace(Tokenizer=Spelt))
    whisper = LocalWhisper()
    monkeypatch.setattr(whisper, "_load", lambda *_: model)
    [found, none] = whisper._lay(np.zeros(16000 * 9, np.float32), [["あいうえ", "かきくけ", "さ"], ["", ""]], "m", "auto")
    assert said["language"] == "ja" and said["frames"] == 900 and len(said["texts"][0]) == 9
    assert found[0] == (pytest.approx(1.8), pytest.approx(0.5)) and found[1] == (pytest.approx(7.8), pytest.approx(0.9)) and found[2] is None
    assert none == [None, None]


def test_texts_are_measured_against_noise_in_small_steps(monkeypatch):
    """Some texts fit everything. What counts is how much better they fit than noise, which is only found out once."""
    import sys

    from livesub.api import EngineError
    from livesub.asr import MOST_FITTED, LocalWhisper

    asked = []

    class Spelt:
        eot, sot_sequence = 1000, (1, 2)

        def __init__(self, *_, language, **__):
            self.language = language

        def encode(self, text):
            asked.append(self.language)
            return [ord(c) % 900 for c in text]

    def align(encoded, start, texts, frames, **_):
        assert len(encoded) == len(texts) <= 4 and max(map(len, texts)) <= MOST_FITTED
        real = float(encoded[0].mean()) == 1
        return [types.SimpleNamespace(text_token_probs=[0.8 if real and t[0] == ord("あ") % 900 else 0.1 * (1 + t[0] % 2)] * len(t)) for t in texts]

    class View(np.ndarray):
        def to_device(self, _):
            return self

    inner = types.SimpleNamespace(is_multilingual=True, align=align)
    model = types.SimpleNamespace(hf_tokenizer=None, model=inner, feature_extractor=lambda x: np.full((1, 900), float(x[0])), encode=lambda x: x[None].view(View))
    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(Device=types.SimpleNamespace(cpu=0), StorageView=types.SimpleNamespace(from_array=lambda x: x)))
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "faster_whisper.audio", types.SimpleNamespace(pad_or_trim=lambda x, n: x))
    monkeypatch.setitem(sys.modules, "faster_whisper.tokenizer", types.SimpleNamespace(Tokenizer=Spelt))
    whisper = LocalWhisper()
    whisper.model = model
    monkeypatch.setattr(whisper, "_load", lambda *_: model)
    texts = ["かきく" * 90, "さしす", "あいう", "love you", ""] + [chr(ord("か") + k) * 3 for k in range(30)]

    async def main():
        sound = np.ones(16000 * 9, np.float32)
        first = await whisper.fits(sound, texts, "m", "auto")
        n = len(asked)
        assert first == await whisper.fits(sound, texts, "m", "auto")
        assert n == 2 * len(texts) and len(asked) == 3 * len(texts) and {"ja", "en"} <= set(asked)
        assert first[2] > 1 and all(abs(x) < 0.01 for k, x in enumerate(first) if k != 2)
        whisper.key = "another"
        with pytest.raises(EngineError):
            whisper._fits(("m", None, 900), ["a"], "en")

    asyncio.run(main())


def test_the_newest_sound_is_kept_as_one_piece():
    ear = songs.Ear(lambda x: np.full(len(x), 0.1, np.float32), 100.0, lambda *_: None)
    assert ear.last(5) is None
    for i in range(50):
        ear(np.full((31, 512), i, np.float32))
    seg = ear.last(4.0)
    assert (round(seg.end, 2), round(seg.end - seg.start, 2), len(seg.audio), len(seg.probs)) == (149.6, 4.0, 125 * 512, 125) and seg.audio[-1] == 49 and not seg.sure
    assert ear.last(99).end - ear.last(99).start <= 32


def test_songs_are_looked_for_only_now_and_then(tmp_path, readings):
    async def steps(s, sent):
        asked = []

        async def find(lines):
            asked.append(len(lines))
            return False

        s.lyrics.find = find
        for k in range(30):
            for t in range(5 * k, 5 * k + 5):
                s.follower.listen(t + 0.5, 2.5)
            await heard(s, k + 1, 5 * k, words(k, 9), slow=4.0)
            await asyncio.sleep(0)
        assert len(asked) == 4 and s.follower.spans[-1].song == UNKNOWN

    play(tmp_path, "lyrics", steps)


@pytest.mark.parametrize("way, told", [("heard", prompts.SUNG), ("lyrics", prompts.SUNG), ("quiet", prompts.UNSUNG)])
def test_a_model_that_hears_and_translates_is_told_what_to_do_with_songs(way, told):
    text = prompts.along_system({"instructions": ""}, "x", [], ("", "", ""), way != "quiet")
    assert told in text and "{songs}" not in text


# ------------------------------------------------------------------ what is told about a song when it begins


def test_who_made_a_song_stands_above_its_lyrics():
    head = "[00:00.00]作词 : 甲/乙\n[00:01.00]作曲：丙\n[00:02.00] 编曲 : 无\n[00:03.00]歌：丁（CV：戊）\n[00:09.00]かえるのうたが：きこえてくるよ\n"
    assert lyrics.makers(head) == {"作词": "甲 / 乙", "作曲": "丙", "歌手": "丁（CV：戊）"}
    assert lyrics.makers("[00:00.00]词曲：甲\n[00:00.50]作曲 & 编曲：乙") == {"作词": "甲", "作曲": "甲", "编曲": "乙"}
    assert lyrics.makers("[00:00.00]Lyrics: A\n[00:00.10]Music: B\n[00:00.20]Arrangement: C") == {"作词": "A", "作曲": "B", "编曲": "C"}
    assert lyrics.makers("\n".join(f"[00:{i:02}.00]{words(i)}" for i in range(20)) + "\n[00:30.00]作词：甲") == {} == lyrics.makers("")


def test_composers_among_the_singers_are_left_out(tmp_path):
    l = Lyrics(folder=tmp_path)
    found = [{"id": 1, "name": "一", "artists": [{"name": "学園"}, {"name": "Giga"}, {"name": "花子"}]}, {"id": 2, "name": "二", "artists": [{"name": "太郎"}, {"name": "花子"}]},
             {"id": 3, "name": "三", "ar": [{"name": "学園, 花子"}]}]
    assert l._songs(found)[0]["by"] == "学園 Giga 花子"
    l.heads = {"网易云音乐 1": {"作曲": "giga / だれか"}, "网易云音乐 2": {"作词": "太郎", "作曲": "太郎"}}
    assert l._made("网易云音乐 1，学園") == {"歌手": "学園 / 花子", "作曲": "giga / だれか"}
    assert l._made("网易云音乐 2")["歌手"] == "太郎 / 花子", "whoever stands first sings"
    assert l._made("网易云音乐 3") == {"歌手": "学園 / 花子"} and l._made("网易云音乐 4") is None is l._made("")


def test_the_makers_are_kept_with_the_lyrics(tmp_path, monkeypatch):
    net = Net(monkeypatch)
    made = {"歌手": "田中かえる", "作词": "某人", "作曲": "某人"}

    async def main():
        l = Lyrics(folder=tmp_path)
        l.want(TOPIC)
        await l.task
        assert l.open("青蛙")[0].made == made
        net.asked.clear()
        [again] = (l := Lyrics(folder=tmp_path)).open("青蛙")
        assert again.made == made and not await l.credits(again) and not net.asked

    run(main())


def old_file(folder, source, made=()):
    """Lyrics as an earlier version has kept them."""
    texts = ("かえるのうたが", "きこえてくるよ", "くわくわくわくわ", "けけけけけけけけ")
    song = {"zh": "青蛙之歌", "from": source, "looked": 1, "rules": 3, "rows": [[5.0 * k, 5.0 * k + 4, x, "", letters(x)] for k, x in enumerate(texts)], **dict(made)}
    (folder / "青蛙.json").write_text(json.dumps({"form": lyrics.FORM, "songs": {"かえるのうた": song}}, ensure_ascii=False), "utf-8")


def test_lyrics_from_before_get_their_makers_when_they_are_sung(tmp_path, monkeypatch):
    async def main(source, by, performers, expected, code=200):
        old_file(tmp_path, source)
        net = Net(monkeypatch, songs=((3, "かえるのうた", by),), code=code)
        l = Lyrics(folder=tmp_path)
        l.performers["青蛙"] = performers
        [s] = l.open("青蛙")
        assert s.made is None and await l.credits(s) == bool(expected) and (s.made or {}) == expected
        asked = len(net.asked)
        assert asked and not await l.credits(s) and len(net.asked) == asked, "once is enough, also when nobody knows"
        assert (Lyrics(folder=tmp_path).open("青蛙")[0].made or {}) == expected
        return l, s

    head = {"作词": "某人", "作曲": "某人"}
    run(main("网易云音乐 3，だれか", "だれか", set(), {"歌手": "だれか"} | head))
    run(main("B站 BV1", "だれか", set(), {"歌手": "だれか"} | head))  # the words are the same
    l, s = run(main("B站 BV1", "だれか", set(), {}, code=405))
    assert s.made is None and l.rest > time.time()  # the site refused, so it is tried again later
    run(main("B站 BV1", "だれか", set(), {"歌手": "だれか"} | head))


def test_a_song_of_the_same_title_with_other_words_does_not_tell(tmp_path, monkeypatch):
    async def main(text, performers, expected):
        old_file(tmp_path, "B站 BV1")
        Net(monkeypatch, songs=((3, "かえるのうた", "だれか"),))
        l = Lyrics(folder=tmp_path)
        l.performers["青蛙"] = performers

        async def read(number, length):
            return lyrics.rows(text)

        l._read = read
        [s] = l.open("青蛙")
        await l.credits(s)
        assert s.made == expected

    other = "\n".join(f"[00:{i + 10}.00]{words(i)}" for i in range(9))
    run(main(other, {"だれか"}, {}))
    run(main("", {"だれか"}, {"歌手": "だれか"}))  # nothing to compare, but it is by those who sing here
    run(main("", {"べつのひと"}, {}))


def paused(name, seed, count, *after, made=None):
    """A song with eight seconds of music after some of its lines."""
    s = song(name, seed, count)
    for n in after:
        for r in s.rows[n + 1:]:
            r.start, r.end = r.start + 8, r.end + 8
    s.made = made
    return s


def cards(s):
    return [(c.card["name"], *map(round, c.card["at"])) for c in sorted(s.cues.values(), key=lambda c: c.start) if c.card]


def lay(s, begun, of, *numbers):
    s.follower.certain = lambda *k: True
    for k in numbers:
        r = of.rows[k]
        s.cues[s.next_id] = Cue(s.next_id, begun + r.start, begun + r.end, r.text, r.zh, "", "done", 0, lyric=(of, k))
        s.next_id += 1
    s._announce()


def test_where_a_song_has_a_break():
    s = Song("甲", "甲", [Row(0, 4, "", "", "a" * 14), Row(4, 16, "", "", "a" * 14), Row(16, 28, "", "", "a" * 14), Row(35, 39, "", "", "a" * 14)])
    assert [s.sung(k) for k in range(4)] == [4, 4.5, 12, 4], "only where the lyrics tell when a line ends, a long one is long"
    assert [s.rest(k) for k in range(4)] == [0, 7.5, 7, 0]


def test_a_song_is_told_in_its_first_interlude(tmp_path, readings, monkeypatch):
    a, b = paused("甲", 1, 20, 9, 15, made={"歌手": "某人", "作词": "某人"}), paused("乙", 2, 20, 5)

    async def steps(s, sent):
        asked = []

        async def credits(x):
            asked.append(x.ja)
            await asyncio.sleep(0)
            x.made = {"作曲": "丙"}
            return True

        monkeypatch.setattr(s.lyrics, "credits", credits)
        await heard(s, 1, 110.0, *(r.text for r in a.rows[:5]))
        assert [c for c in s.cues.values() if c.lyric] and not cards(s) and not asked, "it is still to come"
        await heard(s, 2, 135.0, *(r.text for r in a.rows[5:10]))
        assert cards(s) == [("甲", 160, 167)]  # the line begins at 155 and the next one at 168
        [c] = [c for c in s.cues.values() if c.card]
        assert c.public()["card"] == {"at": c.card["at"], "name": "甲", "zh": "甲", "歌手": "某人", "作词": "某人"} and c.lyric == (a, 9)
        await heard(s, 3, 168.0, *(r.text for r in a.rows[10:16]))
        assert len(cards(s)) == 1, "once is enough"
        await heard(s, 4, 310.0, *(r.text for r in b.rows[:6]))
        await asyncio.gather(*s.asking.values())
        assert asked == ["乙"] and cards(s) == [("甲", 160, 167), ("乙", 340, 347)]
        last = [c for m in sent if m["type"] == "cues" for c in m["cues"] if (c.get("card") or {}).get("name") == "乙"]
        assert last[-1]["card"]["作曲"] == "丙", "it is sent once more when more is known"
        assert s._announce() == []

    play(tmp_path, "lyrics", steps, [a, b])


def test_a_song_without_an_interlude_is_told_with_its_first_line(tmp_path):
    a, b, c = song("甲", 1), paused("乙", 2, 20, 15), song("丙", 3)

    async def steps(s, sent):
        lay(s, 100, a, 0, 1, 2)
        assert cards(s) == [("甲", 110, 120)]
        s.follower.library.songs[:] = [a, b, c]
        s.follower.spans = [Span(300, 330, 1, 300.0)]
        lay(s, 300, b, 0, 1, 2)
        assert len(cards(s)) == 1  # its break is still to come
        lay(s, 325, c, 0, 1)  # but it was only a part of a medley
        assert cards(s) == [("甲", 110, 120), ("乙", 310, 320), ("丙", 335, 345)]
        s.duration = 1070.0
        s.follower.spans = [Span(1000, 1020, 1, 1000.0)]
        lay(s, 1000, b, 0, 1)
        assert cards(s)[-1] == ("乙", 1010, 1020), "the recording ends before"

    for x in (a, b, c):
        x.made = {}
    play(tmp_path, "lyrics", steps, [a, b, c])


def test_one_line_that_was_understood_is_too_little_to_name_a_song(readings):
    s, other = song("甲", 1), song("乙", 2)
    f = Follower(Library([other, s]))
    f.spans = [Span(100, 160, 1, 100.0), Span(160, 200, TALK), Span(200, 260, 0, 200.0)]
    sing(f, s, 100.0, (3,))
    assert not f.certain(s, 105, 150)
    sing(f, other, 200.0, (0, 1))
    assert f.certain(other, 210, 250) and not f.certain(s, 105, 150) and not f.certain(song("丙", 3), 105, 150)
    sing(f, s, 100.0, (5,))
    assert f.certain(s, 105, 150) and not f.certain(s, 170, 180)
    f.lines = []
    assert not f.certain(s, 105, 150)
    f.finds[1, 120] = (100.0, 120.0, 130.0)  # by its sound
    assert f.certain(s, 105, 150)
    f.finds.clear()
    for sure, enough in ((0.2, False), (0.7, True)):  # its lines are in the sound one after the other, or not
        f.lay(1, 100.0, 105.0, 140.0, [(k, 100.0 + s.rows[k].start, sure) for k in range(1, 6)])
        assert f.certain(s, 105, 150) == enough


def test_a_refrain_that_is_found_is_the_one_that_was_due(readings):
    """Its words stand in the song three times. Taken for the last of them, the song would be over."""
    s = song("甲", 1)
    for k in (3, 4, 5):
        for other in (k + 6, k + 12):
            s.rows[other].text, s.rows[other].sound = s.rows[k].text, s.rows[k].sound
    f = Follower(Library([s]))
    f.spans = [Span(100, 160, 0, 100.0)]
    last = 100.0 + s.rows[9].start - s.rows[15].start  # when it would have begun if these were the last lines
    assert f.as_due(0, last, [15, 16]) == (100.0, -6) and f.as_due(0, 100.0, [9, 10]) == (100.0, 0)
    assert f.as_due(0, last, [16, 18]) == (last, 0), "other words come after it"
    assert f.as_due(0, 10.0, [15, 16]) == (10.0, 0), "it goes on elsewhere"
    f.spans = [Span(100, 160, TALK)]
    assert f.as_due(0, last, [15, 16]) == (last, 0)


def test_a_line_that_is_about_to_end_stays(tmp_path, readings):
    """What is told about the song hangs on it, and begins when it ends."""
    a = song("甲", 1)

    async def steps(s, sent):
        s.follower.library.add(a)
        s.follower.spans = [Span(0, 90, 0, 0.0)]
        s.on_playhead(12, s.epoch)
        s._arrange()
        line = next(c for c in s.cues.values() if c.lyric[1] == 3)
        s.on_playhead(line.end - 0.3, s.epoch)
        s._arrange()
        assert line.id in s.cues

    play(tmp_path, "lyrics", steps, [a])


def test_a_title_is_no_line(tmp_path):
    lines = [Row(0, 3, "Love & Joy - 学園/花子", "", "x"), Row(3, 5, "Love & joy", "", "lovejoy")]
    assert lyrics.without_title("Love & Joy", lines) == lines[1:] and lyrics.without_title("Love & Joy", lines[1:]) == lines[1:] == lyrics.without_title("Joy", lines)[1:]
    l = Lyrics(folder=tmp_path)
    l.open("青蛙")
    l._keep("青蛙", "Love & Joy", "", lines, "")
    assert len(l.songs["青蛙"][0].rows) == 1 == len(l.files["青蛙"]["songs"]["Love & Joy"]["rows"])


def test_who_made_or_translated_a_song_is_not_sung():
    def row(ja, zh=""):
        return Row(0, 3, ja, zh, "x")

    lines = [row("作曲 & 编曲：某某", "作曲 & 编曲：某某"), row("青い空", "蓝天"), row("la la la", "翻译：某字幕组"), row("Stay…!!", "留下…!!(翻译转载某字幕组)"),
             row("終わりのない夢", "没有终点的梦(梦)"), row("Kingdom", "我的王国（未经许可禁止转载及二改）"), row("制作:XYZ", "填词：某人"), row("-終わり-", "翻译未经作者授权禁止转载")]
    assert [(r.text, r.zh) for r in lyrics.only_sung("歌", lines)] == [("青い空", "蓝天"), ("la la la", ""), ("Stay…!!", "留下…!!"), ("終わりのない夢", "没有终点的梦(梦)"), ("Kingdom", "我的王国")]


def test_only_what_the_viewer_can_still_see_counts(tmp_path):
    a = paused("甲", 1, 20, 3, 9, made={})

    async def steps(s, sent):
        s.playhead = 145.0  # the first break is from 130 to 138
        lay(s, 100, a, *range(0, 8))
        assert not cards(s)
        lay(s, 100, a, 8, 9)
        assert cards(s) == [("甲", 168, 175)]
        s.on_playhead(170.0, s.epoch)
        assert cards(s) == [("甲", 168, 175)]
        s.on_playhead(112.0, s.epoch)  # back to the beginning
        assert cards(s) == [("甲", 130, 137)] and sum(bool(c["card"]) - (c["card"] is None) for c in sent[-1]["cues"]) == 0
        s.on_playhead(136.0, s.epoch)
        assert cards(s) == [("甲", 130, 137)]

    play(tmp_path, "lyrics", steps, [a])


def test_a_break_is_as_long_as_it_is_on_stage(tmp_path):
    a, b = song("甲", 1), paused("乙", 2, 20, 1)

    async def steps(s, sent):
        lay(s, 100, a, 0, 1)
        lay(s, 112, a, 2, 3)  # twelve seconds more than in the lyrics
        assert cards(s) == [("甲", 120, 131)] or cards(s) == [("甲", 110, 120)]
        lay(s, 300, b, 0, 1)
        lay(s, 292, b, 2, 3)  # no break at all
        assert cards(s)[1:] == [("乙", 310, 320)]

    a.made = b.made = {}
    play(tmp_path, "lyrics", steps, [a, b])


def test_the_same_song_once_more_is_told_again_but_no_refrain(tmp_path):
    a, b = song("甲", 1), song("乙", 2)
    a.made = b.made = {}

    async def steps(s, sent):
        lay(s, 0, a, 0, 1)
        lay(s, 20, a, 0, 2)
        lay(s, 100, b, 3)
        lay(s, 200, a, 4)
        lay(s, 400, a, 0)
        assert [x[:2] for x in cards(s)] == [("甲", 10), ("乙", 125)], "it was only recognised anew"
        lay(s, 900, a, 0)
        assert [x[:2] for x in cards(s)] == [("甲", 10), ("乙", 125), ("甲", 910)]

    play(tmp_path, "lyrics", steps, [a, b])


def test_what_was_told_is_remembered_when_its_lines_are_laid_anew(tmp_path):
    a = song("甲", 1)
    a.made = {}

    async def steps(s, sent):
        lay(s, 0, a, 0, 1)
        assert [x[:2] for x in cards(s)] == [("甲", 10)]
        s.on_playhead(12.0, s.epoch)
        s.cues.clear()
        lay(s, 1, a, 0, 1)
        assert [x[:2] for x in cards(s)] == [("甲", 10)], "it stays up although its line is another one"
        s.on_playhead(60.0, s.epoch)
        s.cues.clear()
        lay(s, 70, a, 0, 1)
        assert not cards(s), "after an interlude"
        s.on_playhead(5.0, s.epoch)
        s.cues.clear()
        lay(s, 0, a, 0, 1)
        assert [x[:2] for x in cards(s)] == [("甲", 10)], "who goes back sees it again"
        s.on_playhead(300.0, s.epoch)  # skipped
        s.cues.clear()
        lay(s, 310, a, 0, 1)
        assert [x[:2] for x in cards(s)] == [("甲", 320)], "what nobody saw does not count"

    play(tmp_path, "lyrics", steps, [a])


def test_the_caption_stands_on_both_pages_and_can_be_switched_off():
    code = {name: (Path(__file__).parent.parent / "extension" / name).read_text("utf-8") for name in ("draw.js", "overlay.js", "player.html", "panel.js", "sub.css")}
    assert "songCard: true" in code["draw.js"].split("UI_DEFAULTS = {")[1].split("};")[0] and "ui.songCard" in code["draw.js"] and "songCard" in code["panel.js"]
    assert 'class="card"' in code["player.html"] and "el('div', 'card')" in code["overlay.js"] and ".card.on {" in code["sub.css"]


def test_a_folder_with_its_name_of_before(tmp_path):
    from livesub.config import move_old

    old, new = tmp_path / "歌词", tmp_path / "lyrics"
    move_old(old, new)
    assert not new.exists()
    old.mkdir()
    (old / "a.json").write_text("a")
    (old / "b.json").write_text("b")
    new.mkdir()
    (new / "b.json").write_text("newer")
    move_old(old, new)
    assert (new / "a.json").read_text() == "a" and (new / "b.json").read_text() == "newer" and [x.name for x in old.iterdir()] == ["b.json"]
    (old / "b.json").unlink()
    move_old(old, new)
    assert not old.exists()
