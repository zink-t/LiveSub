"""Watching a live stream only a few seconds late."""
import asyncio
import random
import subprocess
import time
import types

import numpy as np
import pytest

from livesub import ffmpeg, resolver
from livesub.config import Config
from livesub.pace import EARS, PENS, Memory, Picture, pace
from livesub.resolver import Source
from livesub.rolling import Rolling, bare, fresh, torn, upto
from livesub.segmenter import FRAME, FRAME_S
from livesub.session import CLOSE, HlsSegment, Run, Session

SPEECH = [  # words, and the pause after each
    ("今日", 0), ("は", 0), ("いい", 0), ("天気", 0), ("ですね。", 0.3), ("明日", 0), ("は", 0), ("雨", 0), ("が", 0), ("降る", 0), ("らしい", 0), ("ので、", 0.2),
    ("傘", 0), ("を", 0), ("持って", 0), ("行きます。", 1.2), ("それでは", 0), ("次", 0), ("の", 0), ("コーナー", 0), ("です。", 2.0), ("はい、", 0.1), ("始め", 0), ("ましょう。", 1.5)]


class FakeVad:
    def __call__(self, frames):
        return frames[:, 0]


@pytest.fixture(autouse=True)
def usual(monkeypatch):
    """The usual seconds change with every measurement. These tests are not about them."""
    monkeypatch.setitem(EARS, "local large-v3-turbo", 0.4)
    monkeypatch.setitem(PENS, "plamo", 0.7)


def spoken(times=6):
    """The words with their times, and sound in which every sample says whether somebody talks."""
    t, words = 1.0, []
    for _ in range(times):
        for text, pause in SPEECH:
            words.append((t, t + 0.3, text))
            t += 0.3 + pause
    pcm = np.zeros((round((t + 2) / FRAME_S), FRAME), np.float32)
    for a, b, _ in words:
        pcm[round(a / FRAME_S) : round(b / FRAME_S)] = 0.9
    return words, pcm.reshape(-1)


def test_what_is_settled_is_not_said_again():
    words = [(0.0, 0.4, "昨日は"), (0.4, 0.8, "雨が"), (0.8, 1.3, "降った。"), (1.3, 1.8, "今日は")]
    assert fresh(words, 1.3, "昨日は雨が降った") == words[3:]
    assert fresh(words, 0.9, "昨日は雨が降った") == words[3:]  # timed later than before: the words decide
    assert fresh(words, 1.6, "昨日は雨が降った") == words[3:]  # and earlier
    assert fresh(words, 0.85, "") == words[2:]  # nothing to go by but the time


def test_no_letter_is_lost_where_two_hearings_meet():
    kana = lambda start, text, step=0.3: [(round(start + i * step, 2), round(start + (i + 1) * step, 2), x) for i, x in enumerate(text)]  # noqa: E731
    text = lambda words: "".join(w[2] for w in words)  # noqa: E731
    # Written differently the second time: "サポートも" was settled
    assert text(fresh(kana(10, ["みんなも", "サポート", "100", "点", "待って"]), 10.95, "みんなもサポートも", 10.9)) == "100点待って"
    assert text(fresh(kana(10, ["感じ", "られます", "けど", "ち", "ょっと", "怖い"]), 11.1, "絆が感じられますけども", 11.05)) == "ちょっと怖い"
    assert text(fresh(kana(10, ["ラジオ", "ドラマ", "ー", "を", "お届け"]), 11.0, "スペシャルラジオドラマを", 10.95)) == "お届け"
    # The first sound after a pause is timed too early
    assert text(fresh(kana(3.8, "スクスター"), 4.2, "虹ヶ咲学園放課後放送室", 1.0)) == "スクスター"
    assert text(fresh(kana(3.8, "スクスター"), 4.2, "虹ヶ咲学園放課後放送室", 4.15)) == "クスター"  # but that was said just now
    # Heard by itself, with nothing but the end of what was said
    assert text(fresh(kana(8.6, ["す", "ご", "い", "ですね"], 0.5), 9.4, "プレーですよこれこそが", 9.35, True)) == "すごいですね"
    assert text(fresh(kana(8.6, ["が。", "すご", "い"], 0.5), 9.4, "プレーですよこれこそが", 9.35, True)) == "すごい"


def test_only_whole_phrases_are_settled_while_somebody_talks():
    words = [(0.0, 0.5, "雨が"), (0.5, 1.0, "降った。"), (1.0, 1.5, "今日"), (1.5, 2.0, "は"), (2.0, 2.4, "晴")]
    assert upto(words, 2.5, 0.2) == 2
    assert upto([(0.0, 0.5, "雨が"), (0.5, 1.0, "降")], 1.1, 0.0) in (0, 1)  # the last word may be cut in two


@pytest.mark.parametrize("line, first", [
    ("各地で|主催する|お月見|イベントの|日です|からね", "各地で主催する"),  # not after の
    ("あなたに|もっと|知って|もらう|ための|番組です|よ", "あなたにもっと知ってもらうための"),  # and neither before もらう nor before ため
    ("内緒に|してる|けど|本当に|あの|子|想い|だ", "内緒にしてるけど"),
])
def test_a_line_ends_where_a_speaker_could_be_left(line, first):
    words = [(i * 0.5, i * 0.5 + 0.5, w) for i, w in enumerate(line.split("|"))]
    end = 0.5 * len(words)
    assert "".join(w[2] for w in words[:upto(words, end + 1, -1.0)]) == first


@pytest.mark.parametrize("wait, pause", [(2.0, 0.5), (3.5, 0.5), (9.0, 2.0)])
def test_every_word_comes_out_once_and_in_time(wait, pause):
    """An engine that times the words a little differently at each look, and tears the last one."""
    said, pcm = spoken()
    ear, rnd, got = Rolling(FakeVad(), min_silence=pause), random.Random(3), []
    ear.roll(True)
    for i in range(0, len(pcm), FRAME * 3):
        ear.feed(pcm[i : i + FRAME * 3])
        now = (i / FRAME + 3) * FRAME_S
        if piece := ear.due(now - wait):
            assert piece.seg.audio_start >= 0 and len(piece.seg.audio) / 16000 < ear.MOST + 1
            heard = []
            for a, b, text in said:
                if a >= piece.seg.audio_start - 0.05 and a < piece.edge:
                    off = rnd.uniform(-0.12, 0.12)
                    heard.append((a + off, min(b + off, piece.edge), text if b <= piece.edge else text[:1]))
            for w in ear.settle(piece, heard, now - wait):
                got.append((now - w[0], w[2]))
    assert "".join(x for _, x in got) == "".join(x[2] for x in said)
    assert max(late for late, _ in got) < wait + 1.3


def test_a_word_is_not_cut_in_two_if_it_can_be_helped():
    words = [(0.2, 1.0, "はい、"), (1.0, 1.5, "がんば"), (1.5, 1.9, "ります。"), (1.9, 2.3, "はい")]
    assert [torn(words, k) for k in range(5)] == [False, False, True, False, False]
    ear = Rolling(FakeVad())
    ear.roll(True)
    ear.feed(np.full(FRAME * round(2 / FRAME_S), 0.9, np.float32))
    half = [(0.2, 1.0, "がん"), (1.0, 1.5, "ば"), (1.5, 1.9, "ります")]
    assert ear.settle(ear.due(4), half, 4) == [] and ear.settled < 0.1 and ear.due(4) is None  # a little more first
    ear.feed(np.full(FRAME * round(0.5 / FRAME_S), 0.9, np.float32))
    assert [w[2] for w in ear.settle(ear.due(4), [(0.2, 1.5, "がんば"), (1.5, 1.9, "ります。"), (1.9, 2.4, "はい")], 4)] == ["がんば", "ります。"]
    ear.feed(np.full(FRAME * round(2 / FRAME_S), 0.9, np.float32))
    ear.settle(ear.due(9), [(0.2, 1.5, "がんば"), (1.5, 1.9, "ります。"), (2.0, 3.0, "がん"), (3.0, 3.5, "ば"), (3.5, 4.4, "ります")], 9)
    ear.feed(np.full(FRAME * round(0.5 / FRAME_S), 0.9, np.float32))
    assert ear.settle(ear.due(9), [(0.2, 1.5, "がんば"), (1.5, 1.9, "ります。"), (2.0, 3.0, "がん"), (3.0, 3.5, "ば"), (3.5, 4.9, "ります")], 9)  # but only once


def test_silence_is_not_heard_and_a_pause_ends_a_sentence():
    ear = Rolling(FakeVad())
    ear.roll(True)
    ear.feed(np.zeros(FRAME * 100, np.float32))
    assert ear.due(99) is None and ear.settled > 2
    ear.feed(np.full(FRAME * 40, 0.9, np.float32))
    assert ear.due(0) is None  # there is time to hear more of it
    ear.feed(np.zeros(FRAME * round(ear.PAUSE / FRAME_S + 1), np.float32))
    ear.configure(0.5, 2.0, 10)
    assert ear.due(0) is None  # and a short pause need not be the end
    ear.configure(0.5, ear.PAUSE, 10)
    piece = ear.due(0)
    assert piece.ended and piece.seg.start == pytest.approx(3.2, abs=0.05) and piece.seg.end == pytest.approx(4.5, abs=0.1)
    ear.settle(piece, [(3.3, 4.4, "はい。")], 0)
    assert ear.due(99) is None and ear.said == bare("はい。")


def test_what_could_not_be_made_out_is_heard_again_with_more_of_it():
    ear = Rolling(FakeVad())
    ear.roll(True)
    ear.feed(np.full(FRAME * round(4 / FRAME_S), 0.9, np.float32))
    piece = ear.due(3)
    assert ear.settle(piece, [], 3) == [] and ear.due(3) is None  # at once would be no use
    ear.feed(np.full(FRAME * round(1.5 / FRAME_S), 0.9, np.float32))
    piece = ear.due(4)
    assert piece.seg.start == pytest.approx(0, abs=0.05)
    assert [w[2] for w in ear.settle(piece, [(0.5, 1.5, "みなさん。"), (1.5, 5.2, "どう")], 4)] == ["みなさん。"]


def test_what_is_far_too_late_is_given_up():
    ear = Rolling(FakeVad())
    ear.roll(True)
    ear.feed(np.full(FRAME * round(20 / FRAME_S), 0.9, np.float32))
    ear.forget(12)
    piece = ear.due(99)
    assert piece.seg.start == pytest.approx(12, abs=0.05) and piece.seg.audio_start == pytest.approx(12 - ear.LEAD, abs=0.05)
    ear.forget(5)
    assert ear.settled == pytest.approx(12, abs=0.05)


def test_what_the_model_has_missed_is_heard_by_itself_at_once():
    ear = Rolling(FakeVad())
    ear.roll(True)
    ear.feed(np.full(FRAME * round(9 / FRAME_S), 0.9, np.float32))
    piece = ear.due(4)
    assert [w[2] for w in ear.settle(piece, [(0.2, 1.0, "おはよう"), (1.0, 3.0, "ございます。")], 4)] == ["おはよう", "ございます。"]  # and then six seconds of nothing
    piece = ear.due(-9)
    assert piece.alone and piece.seg.audio_start == pytest.approx(3.05 - ear.PRE_PAD, abs=0.1)
    assert [w[2] for w in ear.settle(piece, [(3.1, 5.0, "今日は"), (5.0, 7.5, "二人です。"), (7.5, 8.9, "それで")], 6)] == ["今日は", "二人です。"]
    ear.feed(np.full(FRAME * round(6 / FRAME_S), 0.9, np.float32))
    piece = ear.due(11)
    assert not piece.alone and ear.settle(piece, [(3.5, 9.0, "ご視聴ありがとうございました"), (9.0, 14.0, "またね")], 11) == []  # it does not go on from there
    assert ear.due(-9).alone


def test_going_back_to_whole_sentences_loses_nothing():
    said, pcm = spoken(1)
    ear = Rolling(FakeVad())
    ear.roll(True)
    half = len(pcm) // 2 // FRAME * FRAME
    ear.feed(pcm[:half])
    ear.roll(False)
    out = ear.feed(pcm[half:]) + ear.flush()
    assert out and out[0].audio_start <= said[0][0] and out[-1].end >= said[-1][1] - 0.1


# ------------------------------------------------------------------ the picture

@pytest.fixture(scope="module")
def pieces(tmp_path_factory):
    """Twelve seconds of a live stream with a key frame every 5 s, cut the way the closest mode does it."""
    folder = tmp_path_factory.mktemp("live")
    source = folder / "s.ts"
    subprocess.run([ffmpeg.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=128x72:r=25", "-f", "lavfi", "-i", "sine=440:r=44100", "-t", "12",
                    "-c:v", "libx264", "-g", "125", "-keyint_min", "125", "-sc_threshold", "0", "-c:a", "aac", str(source)], check=True)
    out = {}
    for quick in (True, False):
        there = folder / str(quick)
        there.mkdir()
        subprocess.run(ffmpeg.build(urls=[str(source)], headers={}, piped=False, live=True, quick=quick), cwd=there, check=True, capture_output=True)
        out[quick] = there
    return out


def test_pieces_are_short_even_where_key_frames_are_rare(pieces):
    def lengths(folder):
        return [float(x[8:].split(",")[0]) for x in (folder / "ffmpeg.m3u8").read_text().splitlines() if x.startswith("#EXTINF")]

    assert max(lengths(pieces[True])) < 1.2 and max(lengths(pieces[False])) > 4.5


def test_where_playing_can_begin(pieces):
    keys = [ffmpeg.key_frame(p.read_bytes()) for p in sorted(pieces[True].glob("*.ts"))]
    found = [k for k in keys if k is not None]
    assert found == [pytest.approx(x, abs=0.15) for x in (0, 5, 10)] and len(keys) >= 11
    assert ffmpeg.key_frame(b"") is None and ffmpeg.key_frame(b"\x47" + b"\xff" * 400) is None


def session(tmp_path, mode="near", total=15, piece=0.0, quick=True, known=0.0):
    cfg = Config(tmp_path / "c.json")
    cfg.data["sync"] |= {"mode": mode, "total": total}
    cfg.data["asr"]["provider"], cfg.data["translate"]["provider"] = "local", "plamo"

    async def make():
        return Session(cfg, None, lambda m: None, url="x")

    s = asyncio.run(make())
    s.memory, s.picture = Memory(tmp_path / "pace.json"), Picture(known)
    s.source, s.state = Source("t", True, "test", piece=piece), "running"
    r = Run(0, 0.0, tmp_path, quick=quick)
    r.cc = 0
    for i in range(12):
        s.segments.append(HlsSegment(f"{i:06d}.ts", float(i), 1.0, r, i + 0.02 if quick and i % 5 == 0 else None))
    s.playable = 12.0
    return s


def test_a_full_graphics_card_is_named_as_the_reason(tmp_path):
    s = session(tmp_path)
    s.problem = "翻译没有回应"
    s.full.extend([True] * 5)  # it may be full for a moment
    assert s.status()["problem"] == "翻译没有回应"
    s.full.append(True)
    assert "显存不足" in s.status()["problem"]
    s.full.extend([False] * 15)
    assert s.status()["problem"] == "翻译没有回应"


def test_the_playlist_says_that_the_next_piece_can_be_waited_for(tmp_path):
    close, normal = session(tmp_path).playlist(), session(tmp_path, quick=False).playlist()
    assert "CAN-BLOCK-RELOAD=YES" in close and "INDEPENDENT-SEGMENTS" not in close and "TARGETDURATION:1\n" in close
    assert "CAN-BLOCK-RELOAD" not in normal and "INDEPENDENT-SEGMENTS" in normal
    assert session(tmp_path).keys() == [0.02, 5.02, 10.02] and session(tmp_path, quick=False).keys() == []


def test_the_delay_makes_room_for_what_the_source_does(tmp_path):
    def delay(late, **kw):
        s = session(tmp_path, **kw)
        s.peaks.extend((time.time(), x) for x in late)
        return s.suggested_delay()

    least = delay([])
    assert least == 7.0  # five seconds of talk, whisper, plamo and something to spare
    assert delay([], piece=2.0) == least and delay([], piece=8.0) == 13.0  # its last words wait for the next piece
    assert delay([2.0] * 30 + [12.0]) == max(least, CLOSE)  # one bad break is no reason to stay far behind from then on
    assert delay([9.0] * 20) == 10.0  # but this happens all the time
    assert delay([], known=9.0) == 9.0  # the picture of this stream has stopped at less


def test_streamlink_is_told_to_hurry():
    from streamlink import Streamlink
    from streamlink.stream.hls import HLSStream
    from streamlink.stream.hls.hls import HLSStreamReader

    s = Streamlink()
    resolver._hurry(s)
    worker = HLSStreamReader(HLSStream(s, "http://127.0.0.1:9/x.m3u8")).worker
    worker.playlist_targetduration = 5
    assert worker._get_reload_time(types.SimpleNamespace(segments=[], targetduration=5)) == resolver.POLL


def test_how_long_the_pieces_of_a_source_are():
    assert resolver._piece("#EXTM3U\n#EXTINF:9.0,\na.ts\n" + "#EXTINF:5.005,\nb.ts\n" * 4) == 5.005
    assert resolver._piece("#EXTM3U\n") == 0.0


def cut(folder, *args):
    """Runs ffmpeg with some made-up sources, then cuts the result as the closest mode does."""
    folder.mkdir()
    subprocess.run([ffmpeg.FFMPEG, "-loglevel", "error", *args, str(folder / "s.flv")], check=True, cwd=folder)
    subprocess.run(ffmpeg.build(urls=["s.flv"], headers={}, piped=False, live=True, quick=True), cwd=folder, check=True, capture_output=True)
    return folder


def look(folder):
    """What a session makes of these pieces."""
    s = session(folder)
    s.segments.clear()
    s.runs, s.playable = [], 0.0
    run = Run(0, 0.0, folder, quick=True)
    s._collect(run)
    return s, run


def test_sound_that_comes_before_the_picture_counts_as_well(tmp_path):
    """Some rooms send a second or two of it. ffmpeg leaves that out, and everything after it would be taken for a piece later."""
    video = ["-f", "lavfi", "-itsoffset", "1.4", "-i", "testsrc=s=128x72:r=25"]
    folder = cut(tmp_path / "a", *video, "-f", "lavfi", "-i", "sine=440:r=44100", "-t", "8", "-c:v", "libx264", "-g", "75", "-keyint_min", "75",
                 "-sc_threshold", "0", "-bf", "0", "-c:a", "aac")
    s, _ = look(folder)
    for x in s.segments:
        first = ffmpeg.key_frame((folder / x.name).read_bytes(), marked=False)
        assert x is s.segments[0] and first == pytest.approx(1.4, abs=0.1) or first == pytest.approx(x.start, abs=0.1)
    assert s.playable == pytest.approx(8, abs=0.3)
    # The player is sent into the piece that has the key frame, though it is the last picture of it.
    first = s.segments[0]
    while len(s.segments) > 1:  # at the time when playing begins there is no other yet
        s.segments.pop()
    assert first.key == pytest.approx(1.4, abs=0.1) and first.start <= s.keys()[0] <= first.start + first.duration - 0.3


def test_every_piece_brings_the_settings_of_its_picture(tmp_path):
    """Also after they have changed, as when a guest joins and the picture turns upright."""
    parts = []
    for name, size in (("a", "128x72"), ("b", "72x128")):
        part = tmp_path / f"{name}.mp4"
        subprocess.run([ffmpeg.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=s={size}:r=25", "-f", "lavfi", "-i", "sine=440:r=44100", "-t", "5",
                        "-c:v", "libx264", "-g", "60", "-c:a", "aac", str(part)], check=True)
        parts.append(f"file '{part.as_posix()}'\n")
    (tmp_path / "list.txt").write_text("".join(parts))
    folder = cut(tmp_path / "c", "-f", "concat", "-safe", "0", "-i", str(tmp_path / "list.txt"), "-c", "copy")

    def frames():
        run = subprocess.run([ffmpeg.FFMPEG, "-v", "error", "-i", "ffmpeg.m3u8", "-an", "-f", "framemd5", "-"], cwd=folder, capture_output=True, check=True)
        assert not run.stderr
        return [x.split(b",")[-1] for x in run.stdout.splitlines() if not x.startswith(b"#")]

    before = frames()
    look(folder)
    after = frames()
    assert len(before) > 240 and len(before) - len(after) < 10 and after == before[: len(after)]  # not a single picture has changed; the last few may be in hand
    for piece in sorted(folder.glob("0*.ts")):
        run = subprocess.run([ffmpeg.FFMPEG, "-v", "error", "-i", piece.name, "-an", "-frames:v", "1", "-f", "null", "-"], cwd=folder, capture_output=True)
        assert b"non-existing PPS" not in run.stderr
    assert ffmpeg.with_settings(b"", b"x") == (b"", b"x")


@pytest.mark.parametrize("apart, count", [(99, 5), (114, 4)])  # with 114 so far from the end that the order of the pictures matters
def test_key_frames_at_the_end_of_a_piece_are_handed_on(tmp_path, apart, count):
    """With one every 4 s, or nearly so, they would lie there again and again, and after damage the picture waited for one three times as long."""
    folder = cut(tmp_path / "k", "-f", "lavfi", "-i", "testsrc=s=128x72:r=25", "-f", "lavfi", "-i", "sine=440:r=44100", "-t", "17", "-c:v", "libx264",
                 "-g", str(apart), "-keyint_min", str(apart), "-sc_threshold", "0", "-bf", "7", "-b_strategy", "0", "-x264-params", "b-pyramid=normal", "-c:a", "aac")
    pieces = sorted(folder.glob("0*.ts"))

    def frames(kind):
        run = subprocess.run([ffmpeg.FFMPEG, "-v", "error", "-i", "ffmpeg.m3u8", "-map", kind, "-f", "framemd5", "-"], cwd=folder, capture_output=True, check=True)
        assert not run.stderr
        return [x.split(b",")[-1] for x in run.stdout.splitlines() if not x.startswith(b"#")]

    before, sound = frames("v"), frames("a")
    late = [k for p in pieces if (k := ffmpeg.key_frame(p.read_bytes())) is not None]
    s, run = look(folder)
    assert s.keys() == [pytest.approx(k, abs=0.02) for k in late] and len(late) == count
    assert all(x.key < x.start + x.duration - 0.35 for x in s.segments if x.key is not None)
    gone = len(before) - len(frames("v"))
    assert not run.tail and not gone or gone < 10  # the end of a stream may still be in hand
    assert frames("v") == before[: len(before) - gone] and frames("a") == sound[: len(frames("a"))] and len(sound) - len(frames("a")) < 25
    assert s.playable == pytest.approx((len(before) - gone) / 25, abs=0.1) and max(x.duration for x in s.segments) < 1.5


def test_every_subtitle_is_there_when_its_words_are_spoken():
    """However fast or slow the engines are: what is said has to be heard, recognised and translated before it is shown."""
    for mode in ("near", "calm"):
        for ear, pen in ((0.4, 1.3), (1.2, 1.5), (1.7, 3.6), (2.5, 1.3), (6.3, 4.5)):
            for picture in (2.0, 8.0, 14.0, 25.0):
                p = pace(mode, ear, pen, picture)
                assert p.words + p.ear + p.pen < p.delay and p.delay >= picture
                assert p.words > 4.99 and (mode == "near" or p.delay >= 15)
    assert [pace("near", *x, 2.0).delay for x in ((0.4, 1.3), (1.7, 3.6), (6.3, 4.5))] == [7.5, 11.0, 16.5]
    # Where the stream comes in pieces, an engine that hears everything once has to wait for the end of a sentence to arrive.
    once = dict(gap=2.0, again=False)
    assert pace("near", 1.7, 3.6, 2.0, **once).delay == 13.0 and pace("calm", 1.7, 3.6, 2.0, **once) == pace("calm", 1.7, 3.6, 2.0)
    assert pace("near", 0.4, 1.3, 2.0, gap=2.0).delay == 7.5 and pace("near", 0.4, 1.3, 2.0, gap=5.0).delay == 10.5
    fast, slow = pace("calm", 1.2, 1.5, 3), pace("calm", 6.3, 4.5, 3)
    assert fast.delay == 15 and fast.words == pytest.approx(10.8) and slow.delay == 17.5  # too slow for 15 s
    assert pace("calm", 1.2, 1.5, 3, total=25).words == 15 and pace("calm", 1.2, 1.5, 3, total=99).delay == 30


def test_subtitles_that_are_late_move_the_picture_but_not_the_length_of_sentences():
    """Otherwise longer sentences would make them later still, and so on for ever."""
    usual, late = pace("near", 1.2, 1.5, 2.0), pace("near", 1.2, 1.5, 2.0, late=9.0)
    assert late.delay == 9.5 and late.words == usual.words
    assert pace("near", 1.2, 1.5, 2.0, late=4.0) == usual


def test_the_speed_of_the_engines_is_measured_and_remembered(tmp_path):
    s = session(tmp_path)
    assert s.pace().ear == 0.4
    s.hearing.extend([2.0] * 9 + [30.0])  # a single slow one says nothing
    s.writing.extend([0.5] * 6)
    assert (s.pace().ear, s.pace().pen) == (2.0, 0.5)
    s.url = "https://live.example.com/room/123?from=x"
    s.picture.stopped(7.0, time.time())
    s._remember()
    assert "example" not in (tmp_path / "pace.json").read_text("utf-8")  # what somebody watches is nobody's business
    again = session(tmp_path)
    assert (again.pace().ear, again.pace().pen) == (2.0, 0.5)
    assert again.memory.stream("https://live.example.com/room/123") == 8.0 and again.memory.stream("https://live.example.com/room/9") == 0
    (tmp_path / "pace.json").write_text("broken")
    assert session(tmp_path).pace().ear == 0.4


def test_the_connection_and_the_computer_change_what_to_expect(tmp_path):
    m = Memory(tmp_path / "pace.json")
    assert m.engine("ear openai x", 1.8) == 1.8 and m.engine("ear local x", 1.2) == 1.2  # nothing is known yet
    m.probe({"openai": 0.33, "local": 3.0})  # farther away than in the tests, and a slower graphics card
    assert m.engine("ear openai x", 1.8) == pytest.approx(2.4) and m.engine("pen openai y", 3.6) == pytest.approx(3.8)
    assert m.engine("pen codex y", 4.5) == pytest.approx(4.7) and m.engine("ear local x", 1.2) == pytest.approx(3.6)
    assert m.engine("ear custom x", 3.0) == 3.0
    m.keep("https://live.example.com/1", {"": 7.0, "a|b": 9.0}, {"ear openai x": 2.0, "ear local x": 1.0})  # what really happens counts more
    assert m.engine("ear openai x", 1.8) == 2.0 and m.engine("ear local x", 1.2) == 1.0
    m = Memory(tmp_path / "pace.json")  # the next day, with a better connection and a game on the graphics card
    m.probe({"openai": 0.13, "local": 6.0})
    assert m.engine("ear openai x", 1.8) == pytest.approx(1.4) and m.engine("ear local x", 1.2) == 2.0
    assert m.stream("https://live.example.com/1") == 7 and m.stream("https://live.example.com/1", "a|b") == 9
    view = m.view()
    assert view["took"] == {"ear openai x": 1.4, "ear local x": 2.0} and view["trip"] == {"openai": 130} and view["times"] == {"local": 6.0}
    assert view["shift"]["ear"] == {"openai": 0, "codex": 0}
    m.forget()
    assert Memory(tmp_path / "pace.json").stream("https://live.example.com/1") == 0


def test_subtitles_that_keep_coming_late_move_the_picture_by_a_second(tmp_path):
    s, now = session(tmp_path), time.time()
    s.edge_log.append((now, 100 - now))
    s.steady_from = 0.0
    usual = s.suggested_delay()
    s._note_lag(100 - usual)
    s._note_lag(100 - usual - 1)  # once is nothing
    assert s.suggested_delay() == usual
    s._note_lag(100 - usual - 1)
    assert s.suggested_delay() == usual + 1 and s.pace().words == 5
    for _ in range(4):  # that is enough now
        s._note_lag(100 - usual - 1)
    assert s.suggested_delay() == usual + 1
    s.relearn()
    assert s.suggested_delay() == usual


def test_the_delay_is_found_by_trying():
    p = Picture(now=0)
    assert p.least(500) == 0
    p.stopped(6.0, 100)
    p.stopped(6.0, 102)  # the same standstill
    assert p.least(101) == p.least(279) == 7 and p.least(281) == 6.5 and p.least(311) == 6  # it goes well: closer again, step by step
    p.stopped(6.0, 320)  # too close once more, so now it stays longer
    assert p.least(320) == 7 and p.least(320 + 359) == 7 and p.least(320 + 361) == 6.5
    assert Picture(8.0, now=0).least(59) == 8 and Picture(8.0, now=0).least(61) == 7.5  # as it was the last time, then better if possible
    for i in range(40):
        p.stopped(18.0, 1000 + 10 * i)
    assert p.known == 20


def test_only_new_stops_count_and_only_close_to_the_live_moment(tmp_path):
    s = session(tmp_path)
    s.on_stops(1)
    assert s.picture.known == 8.0
    s.on_stops(1)
    s.on_stops(0)  # the page was loaded again and counts anew
    assert s.picture.known == 8.0 and s.stops == 0
    calm = session(tmp_path, mode="calm")
    calm.on_stops(3)
    assert calm.picture.known == 0 and calm.suggested_delay() == 15


def test_twitch_with_low_latency_does_not_come_in_pieces():
    usual = "#EXTM3U\n" + "#EXTINF:2.000,live\na.ts\n" * 4
    assert resolver._piece(usual) == 2.0 and resolver._piece(usual + "#EXT-X-TWITCH-PREFETCH:https://x/b.ts\n") == 0.0


def test_the_playlist_has_the_times_at_which_pictures_are_shown(tmp_path):
    """They come in another order than they are shown in, and ffmpeg takes the wrong one for the end of a piece."""
    folder = cut(tmp_path / "b", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30", "-f", "lavfi", "-i", "sine=440:r=44100", "-t", "9", "-c:v", "libx264",
                 "-g", "90", "-bf", "7", "-b_strategy", "0", "-x264-params", "b-pyramid=normal", "-c:a", "aac")
    s, _ = look(folder)
    for x, following in zip(s.segments, list(s.segments)[1:]):
        assert ffmpeg.last_shown((folder / x.name).read_bytes()) == pytest.approx(following.start, abs=0.02)
    assert ffmpeg.last_shown(b"") is None


def test_playing_does_not_begin_at_the_very_end_of_a_piece(tmp_path):
    s = session(tmp_path)
    s.segments[5].key = 5.95
    assert s.keys() == [0.02, 10.02]
    for x in s.segments:
        x.key = 5.95 if x.start == 5 else None
    assert s.keys() == [5.65]  # unless there is no other
