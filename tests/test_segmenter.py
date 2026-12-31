import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from livesub.segmenter import FRAME, FRAME_S, Segment, Segmenter
from livesub.text import Line, in_sentences, split_text, time_lines


class FakeVad:
    """Reads the speech probability straight from the sample values."""

    def __call__(self, frames):
        return frames[:, 0]


def pcm(*parts):
    """parts: (seconds, probability)"""
    return np.concatenate([np.full(round(s / FRAME_S) * FRAME, p, np.float32) for s, p in parts])


def run(audio, chunk=1700, **kw):
    seg = Segmenter(FakeVad(), **kw)
    out = []
    for i in range(0, len(audio), chunk):
        out += seg.feed(audio[i : i + chunk])
    return out + seg.flush(), seg


def test_short_pauses_do_not_split():
    out, _ = run(pcm((1, 0), (3, 0.9), (1.2, 0), (3, 0.9), (3, 0)))
    assert len(out) == 1
    assert out[0].start == pytest.approx(1, abs=0.05)
    assert out[0].end == pytest.approx(8.2, abs=0.08)


def test_two_second_pause_splits():
    out, _ = run(pcm((3, 0.9), (2.3, 0), (3, 0.9), (3, 0)))
    assert [round(s.start, 1) for s in out] == [0, 5.3]
    assert out[0].end == pytest.approx(3, abs=0.05)


def test_soft_beginnings_and_endings_are_kept_without_overlap():
    # The second sentence starts softly, just when the pause is long enough to end the first.
    out, _ = run(pcm((3, 0.9), (2, 0), (0.1, 0.1), (3, 0.9), (1, 0), (0.5, 0.9), (3, 0)))
    first, second = out
    assert first.audio_start + len(first.audio) / 16000 == pytest.approx(3.5, abs=0.05)
    assert second.start == pytest.approx(5.1, abs=0.05) and second.audio_start == pytest.approx(4.3, abs=0.05)
    out, _ = run(pcm((14, 0.9), (0.3, 0), (4, 0.9), (3, 0)))  # cut in a short pause
    assert out[1].audio_start == pytest.approx(out[0].audio_start + len(out[0].audio) / 16000, abs=0.001)


def test_long_speech_is_cut_at_the_most_obvious_pause():
    # 6 s speech, 0.9 s pause, 5 s speech, 0.2 s pause, then speech without end
    out, _ = run(pcm((6, 0.9), (0.9, 0), (5, 0.9), (0.2, 0), (12, 0.9), (3, 0)))
    assert out[0].end == pytest.approx(6, abs=0.05)
    assert out[1].start == pytest.approx(6.9, abs=0.05)


def test_no_pause_at_all_still_respects_max_len_and_loses_nothing():
    out, _ = run(pcm((50, 0.9), (3, 0)), max_len=15)
    assert all(s.end - s.start <= 15.1 for s in out)
    assert out[0].start == 0 and out[-1].end == pytest.approx(50, abs=0.05)
    for a, b in zip(out, out[1:]):
        assert b.start == pytest.approx(a.end, abs=0.04)


def test_clicks_are_dropped_and_settled_advances():
    out, seg = run(pcm((2, 0), (0.064, 0.9), (4, 0)))
    assert out == []
    assert seg.settled == pytest.approx(6.06, abs=0.05)


def test_settled_waits_for_open_segment():
    seg = Segmenter(FakeVad())
    seg.feed(pcm((2, 0), (3, 0.9)))
    assert seg.settled == pytest.approx(2, abs=0.05)


def sound(*parts):
    """parts: (seconds, probability, loudness from 0 to 1). The detector only sees the first sample of a frame."""
    out = []
    for seconds, prob, loud in parts:
        frames = np.full((round(seconds / FRAME_S), FRAME), loud, np.float32)
        frames[:, 0] = prob
        out.append(frames.reshape(-1))
    return np.concatenate(out)


TALK, CROWD, HUSH = (0.9, 0.1), (0.0, 0.08), (0.0, 0.004)  # probability and loudness


def test_what_is_as_loud_as_talk_is_cut_out_too():
    # The detector notices nobody in the cheering, although somebody may be speaking there.
    audio = sound((60, *TALK), (3, *HUSH), (8, *CROWD), (3, *HUSH), (1.2, *CROWD), (3, *HUSH), (4, *TALK), (3, *HUSH))
    out, _ = run(audio)
    unsure = [s for s in out if not s.sure]
    assert [(round(s.start, 1), round(s.end, 1)) for s in unsure] == [(63.1, 71.1)]  # a short noise is not worth it
    assert unsure[0].talk.sum() * FRAME_S == pytest.approx(8, abs=0.3) and unsure[0].voiced(63, 71) == 0
    before, _ = run(audio, noisy=False)
    assert [(s.start, s.end, len(s.audio)) for s in out if s.sure] == [(s.start, s.end, len(s.audio)) for s in before]


def test_a_voice_after_noise_keeps_its_beginning():
    audio = sound((60, *TALK), (3, *HUSH), (5, *CROWD), (4, *TALK), (3, *HUSH))
    out, _ = run(audio)
    noise, voice = out[-2:]
    assert (noise.sure, voice.sure) == (False, True) and voice.start == pytest.approx(68, abs=0.05)
    assert voice.start - voice.audio_start == pytest.approx(0.8, abs=0.04)
    assert noise.audio_start + len(noise.audio) / 16000 <= voice.audio_start + 0.001


def test_a_deaf_detector_loses_nothing():
    # A voice is noticed for two seconds out of ten, in sound that never pauses.
    out, seg = run(sound(*[(8, *CROWD), (2, 0.9, 0.08)] * 12, (3, *HUSH)))
    assert seg.deaf and out[0].start == pytest.approx(0, abs=0.05) and out[-1].end == pytest.approx(120, abs=0.4)
    for a, b in zip(out, out[1:]):
        assert b.audio_start == pytest.approx(a.audio_start + len(a.audio) / 16000, abs=0.04)
    assert max(s.end - s.start for s in out) <= 15.1


def test_noise_is_cut_where_it_is_quietest():
    out, _ = run(sound((9, *CROWD), (0.5, 0.0, 0.05), (20, *CROWD), (3, *HUSH)))
    assert out[0].end == pytest.approx(9.3, abs=0.25)


def test_settled_waits_for_sound_that_may_become_a_segment():
    seg = Segmenter(FakeVad())
    seg.feed(sound((5, *HUSH), (0.5, *CROWD)))
    assert seg.settled == pytest.approx(5, abs=0.1)
    seg.feed(sound((3, *CROWD)))
    assert seg.open_at is not None and seg.settled == pytest.approx(5, abs=0.1)
    seg.feed(sound((3, *HUSH)))
    assert seg.settled == pytest.approx(11.5, abs=0.1)


def test_sentences_nobody_could_have_said_in_that_time():
    from livesub.text import is_junk, too_fast

    assert too_fast("ご視聴ありがとうございました", 0.4) and too_fast("ありがとうございました", 0.1)
    assert not too_fast("ありがとうございました", 0.9) and not too_fast("はい！", 0.1) and not too_fast("Thank you so much, everyone!", 0.8)
    assert is_junk("ィ") and is_junk("っー。") and not is_junk("えっ") and not is_junk("あ")
    assert is_junk("が") and is_junk("ズ。") and not is_junk("は？") and not is_junk("ん") and is_junk("終わり", voice=False) and not is_junk("終わり")
    assert is_junk("字幕視聴してくださって有難う") and not is_junk("ご視聴ありがとうございました")
    assert is_junk("字幕作成者 初音ミク") and is_junk("〔音楽〕") and is_junk("〈拍手〉") and is_junk("制作:KxIX") and not is_junk("〈引き込め!〉と言われた") and not is_junk("字幕作成者の田中です")
    assert is_junk("おめでとうございます。", voice=False) and is_junk("ごきげんよう、また見てね。", voice=False) and not is_junk("おめでとうございます。", False)
    assert is_junk("ド ノ ノ ノ ノ ネ ノ ノ ノ ノ ニ ノ") and not is_junk("ラ ラ ラ ラ ラ ラ ラ ラ") and not is_junk("ド レ ミ ファ ソ ラ シ ド")
    assert is_junk("字幕作成者 字幕作成者") and is_junk("作詞・作曲・編曲 初音ミク", False) and not is_junk("作詞は私です", False)


def test_cloud_timing_skips_inner_silence():
    probs = np.concatenate([np.full(round(s / FRAME_S), p, np.float32) for s, p in ((3, 0.9), (1.8, 0), (3, 0.9))])
    seg = Segment(10, 17.8, np.zeros(1), 10, probs)
    a, b = time_lines(["あいうえおかきくけこ。", "さしすせそたちつてと。"], seg, "ja")
    assert (a.start, a.end) == (pytest.approx(10, abs=0.05), pytest.approx(13, abs=0.1))
    assert (b.start, b.end) == (pytest.approx(14.8, abs=0.1), pytest.approx(17.8, abs=0.1))


@pytest.mark.parametrize("count", [1, 2, 5, 9])
def test_timing_is_monotonic(count):
    seg = Segment(0, 4, np.zeros(1), 0, np.full(round(4 / FRAME_S), 0.9, np.float32))
    lines = time_lines([f"文{i}です。" for i in range(count)], seg, "ja")
    assert len(lines) == count
    for a, b in zip(lines, lines[1:]):
        assert a.start < b.start and a.end <= b.start + 0.31


def test_split_text():
    assert split_text("今日はいい天気ですね。散歩に行きましょう！") == ["今日はいい天気ですね。", "散歩に行きましょう！"]
    assert split_text("Version 3.5 is out. It costs $4.99 today, which is a bargain.")[0] == "Version 3.5 is out."
    long = "あ" * 30 + "、" + "い" * 30
    assert split_text(long)[0].endswith("、") or len(split_text(long)) > 2
    assert "".join(split_text(long)) == long
    assert split_text("   ") == []


def words(text, start=0.0, per=0.12, pauses=None):
    """One token per character, with extra silence after the given character positions."""
    out, t = [], start
    for i, ch in enumerate(text, 1):
        out.append((t, t + per, ch))
        t += per + (pauses or {}).get(i, 0)
    return out


def test_unpunctuated_japanese_is_split_between_phrases():
    from livesub.text import group_words, weight

    text = "お届けしますが12月で今年もあとわずか2026年もときめきいっぱいの1年だったよね皆さんどうでしたか"
    lines = [x.text for x in group_words(words(text), "ja")]
    assert "".join(lines) == text and len(lines) >= 2
    assert all(weight(x) <= 32 for x in lines)
    assert not any(x.endswith(("ときめきい", "ときめ", "いっぱ", "わず")) for x in lines)


def test_long_compound_is_still_divided():
    from livesub.text import group_words, weight

    text = "ラブライブ虹ヶ咲学園スクールアイドル同好会生放送必見2026ときめき総まとめ&新情報発表90分スペシャル最終章は2027年2月5日公開です"
    lines = [x.text for x in group_words(words(text), "ja")]
    assert "".join(lines) == text
    assert all(weight(x) <= 32 for x in lines), lines


def test_split_prefers_an_audible_pause():
    from livesub.text import group_words

    text = "細かいということでめちゃくちゃ可愛かったですこの感想はこの後みんなで話します"
    cut = text.index("この感想")
    lines = [x.text for x in group_words(words(text, pauses={cut: 0.5}), "ja")]
    assert lines[0] == text[:cut]


def test_english_breaks_at_spaces():
    from livesub.text import group_words

    text = "so what we are going to do today is walk through the whole castle and then maybe fight the final boss if we still have some time left"
    toks, t = [], 0.0
    for i, w in enumerate(text.split(" ")):
        toks.append((t, t + 0.2, (" " if i else "") + w)); t += 0.22
    lines = [x.text for x in group_words(toks, "en")]
    assert " ".join(lines) == text and len(lines) >= 2


def test_recogniser_loops_are_removed_but_real_repeats_stay():
    from livesub.text import Line, drop_loops, squash_repeats

    mk = lambda *t: [Line(i, i + 1, squash_repeats(x)) for i, x in enumerate(t)]
    assert drop_loops(mk("絵、" * 9, "絵、" * 9, "絵、" * 9)) == []
    assert [x.text for x in drop_loops(mk("いっぱい。", "いっぱい。", "はい。"))] == ["いっぱい。", "いっぱい。", "はい。"]
    assert squash_repeats("ああああああああああ") == "ああああ…"
    assert squash_repeats("ありがとう。ありがとう。") == "ありがとう。ありがとう。"


@pytest.mark.skipif(sys.platform != "win32", reason="about Windows")
def test_a_computer_without_microsofts_library(tmp_path):
    """The voice detector and CTranslate2 start with the library in the environment, and with that one only."""
    system = Path(os.environ["SystemRoot"]) / "System32"
    for name in ("msvcp140.dll", "msvcp140_1.dll"):
        if not (system / name).exists():
            pytest.skip("it is not on this computer")
        shutil.copy(system / name, tmp_path)
    code = f"""
import ctypes, ctypes.wintypes as w, pathlib
real = ctypes.WinDLL
def without(name, *a, **k):
    if str(name).startswith("msvcp140"): raise FileNotFoundError(name)
    return real(name, *a, **k)
ctypes.WinDLL = without
from livesub.asr import add_msvc_dlls
add_msvc_dlls(pathlib.Path({str(tmp_path)!r}))
import numpy as np, ctranslate2
from livesub.segmenter import SileroStream
print(SileroStream()(np.zeros((2, 512), np.float32)).shape)
k, p = real("kernel32"), real("psapi")
k.GetCurrentProcess.restype = w.HANDLE
p.EnumProcessModules.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
p.GetModuleFileNameExW.argtypes = [w.HANDLE, w.HMODULE, w.LPWSTR, w.DWORD]
all_, n, name = (w.HMODULE * 2000)(), w.DWORD(), ctypes.create_unicode_buffer(1000)
p.EnumProcessModules(k.GetCurrentProcess(), all_, ctypes.sizeof(all_), ctypes.byref(n))
for m in all_[:n.value // ctypes.sizeof(w.HMODULE)]:
    p.GetModuleFileNameExW(k.GetCurrentProcess(), m, name, 1000)
    if name.value.lower().endswith(("msvcp140.dll", "msvcp140_1.dll")): print("LOADED", name.value)
"""
    done = subprocess.run([sys.executable, "-X", "utf8", "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=Path(__file__).parent.parent)
    loaded = [Path(x[7:]) for x in done.stdout.splitlines() if x.startswith("LOADED")]
    assert "(2," in done.stdout and len(loaded) == 2, done.stdout + done.stderr
    assert {x.parent.resolve() for x in loaded} == {tmp_path.resolve()}, loaded


def test_talk_without_a_line_is_found():
    whole = run(pcm((4, 0.9), (1, 0), (6, 0.9), (3, 0)))[0][0]
    assert whole.unheard([(0, 4), (5, 11)], 2) == []
    (part,) = whole.unheard([(0, 4)], 2)
    assert part.start == pytest.approx(5, abs=0.4) and part.end == pytest.approx(11, abs=0.4) and len(part.audio) == pytest.approx((part.end - part.start) * 16000, abs=600)
    assert part.audio.mean() > 0.7 and part.audio_start == part.start and whole.unheard([(0, 4)], 7) == [] and len(whole.unheard([], 2)) == 1
    first, second = whole.unheard([], 2, 8)  # too much at once
    assert first.end == pytest.approx(second.start) and 4 < first.end < 5  # divided where nobody speaks


def test_lines_know_their_sentence():
    lines = [Line(0, 2, "これからも私たちと一緒に、"), Line(2, 4, "咲かせていきましょう！"), Line(4, 5, "はい"), Line(9, 10, "次の曲です。")]
    in_sentences(lines)
    assert [x.whole for x in lines] == ["これからも私たちと一緒に、咲かせていきましょう！"] * 2 + ["はい", "次の曲です。"]
