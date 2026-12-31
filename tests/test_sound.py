"""Names that were heard one sound off."""
import sys
from types import SimpleNamespace

import pytest

from livesub import kana
from livesub.sound import apart, garbled, in_chinese, listed, misheard, nearest, plausible, suffix

NAMES = [
    {"name": "ニジガク", "reading": "にじがく", "zh": "虹咲"},
    {"name": "中須かすみ", "reading": "なかす かすみ", "nick": "かすみん", "zh": "中须霞"},
    {"name": "上原歩夢", "reading": "うえはらあゆむ", "nick": "歩夢、あゆぴ", "zh": "上原步梦"},
    {"name": "朝香果林", "reading": "あさかかりん", "nick": "果林さん、カリン", "zh": "朝香果林"},
    {"name": "宮下愛", "reading": "みやしたあい", "nick": "", "zh": "宫下爱"},
    {"name": "佐藤まりな", "reading": "さとうまりな", "nick": "まりちゃん", "zh": "佐藤真里奈"},
    {"name": "鈴木せりな", "reading": "すずきせりな", "nick": "", "zh": "铃木芹奈"},
]


@pytest.mark.parametrize("text, found", [
    ("やすみちゃん、手強いライバル出現かも。", {"やすみちゃん": "かすみちゃん"}),  # one sound was taken for another
    ("すみちゃん、どう？", {"すみちゃん": "かすみちゃん"}),  # the first one was lost
    ("今日はやすみちゃんが来ました", {"やすみちゃん": "かすみちゃん"}),
    ("ヤスミちゃんだ", {"ヤスミちゃん": "かすみちゃん"}),
    ("カシンさんは？", {"カシンさん": "カリンさん"}),
    ("かすみちゃん、かすみんちゃん、あゆむちゃん、あいちゃん、あゆぴちゃん、かりんちゃん", {}),  # they are who they are
    ("なかすさんと、あのねかすみちゃん", {}),
    ("おばあちゃんと赤ちゃん、みなさん、たくさん", {}),
    ("ひまりちゃんも、さくらちゃんも", {}),  # nobody on the list, and nearly nobody
    ("えりなちゃん", {}),  # まりな or せりな?
    ("やすみの日", {}),
])
def test_who_was_nearly_called(text, found):
    assert misheard([text], NAMES) == found


def test_without_names_there_is_nothing_to_compare():
    assert misheard(["やすみちゃん"], []) == {} == misheard(["やすみちゃん"], NAMES[:1])


def test_a_name_left_in_japanese():
    before = ["やすみちゃん，说不定", "和彼方ちゃん！", "你好", "ちた的姐姐，辛苦了", "刚才みーたん说得对呀", "那个の字", "いや、そんなことないですよ"]
    assert [in_chinese(x) for x in before] == ["ヤスミ酱，说不定", "和彼方酱！", "你好", "チタ的姐姐，辛苦了", "刚才ミータン说得对呀", "那个の字", "いや、そんなことないですよ"]


LISTED = NAMES + [
    {"name": "桜坂しずく", "reading": "おうさか しずく", "nick": "しずくちゃん", "zh": "樱坂雫"},
    {"name": "ミア・テイラー", "reading": "みあ・ていらー", "nick": "ミアちゃん", "zh": "米娅·泰勒"},
    {"name": "大西亜玖璃", "reading": "おおにし あぐり", "nick": "あぐぽん", "zh": "大西亚玖璃"},
    {"name": "堂島ロール", "reading": "どうじまろーる", "zh": "堂岛卷"},
]


@pytest.mark.parametrize("heard, meant, reading", [
    ("こうかいがくしゅう", "校外学習", "こうがいがくしゅう"), ("みずがさき", "虹ヶ咲", "にじがさき"), ("べーすけい", "マイペース系", "まいぺーすけい"),
    ("どんどんぽりぽーず", "道頓堀ポーズ", "どうとんぼりぽーず"), ("めりか", "アメリカ", "あめりか"), ("そっこう", "側溝", "そっこう"),
    ("みやてれあ", "ミア・テイラー", "みあ・ていらー"), ("おおさかさん", "桜坂しずくさん", "おうさかしずくさん"), ("rocked", "rocket", "rocket"),
])
def test_words_that_can_be_mistaken_for_each_other(heard, meant, reading):
    assert plausible(heard, meant, reading, LISTED)


@pytest.mark.parametrize("heard, meant, reading", [
    ("おおさかさん", "宮下愛さん", "あいさん"), ("べーすけい", "癒し系", "いやしけい"), ("ぎぬま", "リム", "りむ"), ("とうとう", "全然", "ぜんぜん"),
    ("じいちゃんさん", "リムさん", "りむさん"), ("ゆゆ", "ミア", "みあ"), ("かりんさん", "まりなさん", "まりなさん"),
])
def test_words_that_only_fit_the_topic(heard, meant, reading):
    assert not plausible(heard, meant, reading, LISTED)


def test_the_nearest_name():
    assert [nearest(x, LISTED) for x in ("おおさかさん", "あくぽん", "どじまろーる", "みやてれあ", "とうとう", "りな")] == ["桜坂しずく", "あぐぽん", "堂島ロール", "ミア・テイラー", "", ""]
    assert (suffix("大阪さん"), suffix("さん"), suffix("大阪")) == ("さん", "", "")
    assert apart("こう", "こー") == 0 == apart("えいが", "エーガ") and apart("か", "が") < apart("か", "さ") < apart("か", "も") <= 1


def test_words_the_recogniser_wrote_in_katakana():
    assert misheard(["あと、ドジマロール食べた。", "アクポンこと", "ミア・テイラーです、アグポンです、ステージ、ファンミーティング"], LISTED) == {"ドジマロール": "堂島ロール", "アクポン": "あぐぽん"}


def test_how_much_is_forgiven():
    """A listed name may differ a little more. Short words may not, though a name is listed."""
    assert not plausible("せいちょう", "緊張", "きんちょう", []) and not plausible("しんかんせん", "ここ", "ここ", []) and not plausible("めっちゃ", "めいちゃん", "めいちゃん", [])
    names = [{"name": "指出毬亜", "reading": "さしで まりあ", "nick": "ちゅんるん、みゆたん", "zh": ""}]
    assert plausible("みゅーたん", "みゆたん", "みゆたん", names) and not plausible("ちゅん", "ちゅんるん", "ちゅんるん", names)
    assert listed("昨日のちゅんるんと、ミユタン", names) == {"ちゅんるん", "みゆたん"} and not listed("ちゅん", names)


def test_foreign_words_are_run_together():
    assert apart("しんこびゅー", "しんくおぶゆー") < 0.1 < apart("しんこびゅー", "しんくてくゆー") and apart("くお", "こ") == apart("こ", "くお")
    assert apart("さくら", "もみじ", 0.2) == 1.0  # not worth working out


SOUNDS = [("しんくおぶゆー", "think of you"), ("にじがく", "ニジガク"), ("ちあもーど", "Cheer Mode"), ("よんす", "4th"), ("どうこうかい", "同好会"), ("らいとあっぷ", "Light Up"), ("らいとあっぷ", "ライトアップ")]


@pytest.mark.parametrize("text, found", [
    ("あの、新国府遊っていう曲で", {"新国府遊": "think of you"}),
    ("ぜひ新興VUは、二次学の皆さん", {"新興VU": "think of you", "二次学": "ニジガク"}),
    ("アランのチアモーロを裏で", {"チアモーロ": "Cheer Mode"}),
    ("深呼吸して、東京公演、二次会", {}),  # words of the language, and nearly
    ("think of youとニジガク学会", {}),  # that is how they are written
    ("ライトアッポ", {}),  # which of the two?
])
def test_spelled_with_what_only_has_the_sound(readings, text, found):
    assert garbled([text], SOUNDS, ["thinkofyou", "にじがく"]) == found


def test_without_readings_nothing_is_compared():
    assert garbled(["新国府遊とチアモーロ"], SOUNDS) == {}


def test_what_windows_knows(monkeypatch):
    monkeypatch.undo()
    if not kana.words("日本"):
        pytest.skip("Japanese is not among the languages of this Windows")
    assert "".join(sound for _, sound in kana.words("二次学")) == "にじがく" and kana.words("") == ()
    assert garbled(["😀 ぜひぜひ新興VUは3人で"], SOUNDS) == {"新興VU": "think of you"}  # Windows shows letters and digits in their wide form


def test_when_nothing_answers(monkeypatch):
    reader = kana._Reader()
    reader._words = lambda text: (_ for _ in ()).throw(OSError("0x80040154"))
    monkeypatch.setitem(sys.modules, "janome.tokenizer", None)
    assert reader("日本") == () and reader.gone and reader("日本") == ()


def test_the_dictionary_steps_in(monkeypatch):
    class Tokenizer:
        def tokenize(self, text):
            return [SimpleNamespace(surface=s, reading=r) for s, r in (("二次", "ニジ"), ("璃奈", "*"), ("学", "ガク"))]

    monkeypatch.setitem(sys.modules, "janome.tokenizer", SimpleNamespace(Tokenizer=Tokenizer))
    reader = kana._Reader()
    reader._words = lambda text: (_ for _ in ()).throw(OSError("0x80040154"))
    assert reader("二次 璃奈学。") == (("二次", "にじ"), (" ", " "), ("璃奈", "璃奈"), ("学", "がく"), ("。", "。"))
    assert not reader.gone and not reader.windows


def test_the_real_dictionary():
    pytest.importorskip("janome")
    reader = kana._Reader()
    reader.windows = False
    text = "二次学  で think、歌おう！ "
    assert "".join(w for w, _ in reader(text)) == text and "".join(s for _, s in reader("二次学の橋")) == "にじがくのはし"
