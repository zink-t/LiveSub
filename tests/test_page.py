"""The player page's styles."""
import re
from pathlib import Path

from livesub import pace
from livesub.config import DEFAULTS, TOTAL

PAGE = Path(__file__).parent.parent / "extension"


def styles():
    return "".join((PAGE / name).read_text("utf-8") for name in ("style.css", "sub.css"))


def test_no_line_of_the_record_is_styled_as_something_else():
    """A line that waited for its translation once had the class of the dark sheet over the picture, and covered the whole window."""
    code, css = (PAGE / "panel.js").read_text("utf-8"), styles()
    line = re.search(r"li\.className = (.+);", code)[1]
    names = re.findall(r"\? '(\w+)' : ''", line)
    assert len(names) == 2
    for name in names:
        rules = [r.strip() for r in re.findall(r"([^{}]+)\{", css) if re.search(rf"\.{name}\b", r)]
        assert rules and all(".log " in r for r in rules)


def test_the_three_bars_have_no_class_of_another_part():
    """One of them was once called "wait", like the dark sheet over the picture, and covered the whole guide."""
    code, css = (PAGE / "picks.js").read_text("utf-8"), styles()
    drawing = code[code.index("export const bars"):code.index("export const KEY")]
    names = set(re.findall(r"class: '(\w+)'", drawing)) | set(re.findall(r"\? '(\w+)' : ''", drawing))
    assert names == {"bars", "figure", "full"}
    for name in names:
        rules = [r.strip() for r in re.findall(r"([^{}]+)\{", css) if re.search(rf"\.{name}\b", r)]
        assert rules and all(".bars" in r or ".effects" in r for r in rules)


def test_the_guide_offers_every_engine_that_hears_with_its_figures():
    """DeepSeek could be chosen for hearing in the panel, but was missing in the guide, and its price was not known."""
    panel, setup, picks = ((PAGE / name).read_text("utf-8") for name in ("panel.js", "setup.js", "picks.js"))
    inside = lambda text, names: set(re.findall(r"'(\w+)'", re.search(names, text, re.S)[1]))  # noqa: E731
    guide = lambda table: set(re.findall(r"^  \['(\w+)'", re.search(rf"const {table} = \[(.+?)\n\];", setup, re.S)[1], re.M))  # noqa: E731
    ears = inside(panel, r"'识别引擎', \[([^\]]+)\]") - {"custom"}
    assert "deepseek" in ears and guide("EARS") == ears
    assert guide("PENS") == inside(panel, r"'翻译引擎', \[(.+?)\], v =>") - {"custom", "asr"}
    assert "['along'] : ['codex', 'agy']" in panel, "a subscription that hears is not asked a second time to translate"
    figures = dict(re.findall(r"'([\w.-]+ [\w./-]+)': \[([^\]]+)\]", re.search(r"const EARS = \{(.+?)\n\};", picks, re.S)[1]))
    for name in ears:
        row = figures[f"{name} {DEFAULTS['asr']['local_model'] if name == 'local' else DEFAULTS['asr']['models'][name]}"]
        assert re.fullmatch(r"[\d.]+, [\d.]+, [\d.]+", row), (name, row)


def test_the_lists_of_engines_have_no_class_of_another_part():
    """A model below its service was once called "sub", like the subtitles over the picture, and flew out of the panel."""
    code, css = (PAGE / "options.js").read_text("utf-8"), styles()
    names = set(re.findall(r"class: [^,}]*?'(\w+)'", code)) | set(re.findall(r"\? '(\w+)' : '", code)) | {"worse", "effects", "two"}
    assert {"variant", "effect", "head", "who", "figure", "better", "worse"} <= names
    for name in names - {"asr", "good"}:
        for rule in (r.strip() for r in re.findall(r"([^{}]+)\{", css)):
            for one in rule.split(","):
                assert not re.search(rf"\.{name}\b(?!-)", one) or ".effects" in one or ".bars" in one, (name, one)


def test_the_recommendations_are_those_of_the_readme():
    code, readme = (PAGE / "picks.js").read_text("utf-8"), (PAGE.parent / "README.md").read_text("utf-8")
    plans = re.search(r"const PLANS = \[\n(.+?)\n\];", code, re.S)[1]
    names = re.findall(r"id: '\w+', name: '([^']+)'", plans)
    rows = re.findall(r"^\| [^|]+ \| (\d+) \|", readme.split("## 引擎方案参考")[1].split("\n- ")[0], re.M)  # the author words the names there differently
    assert len(names) == len(rows) == 7
    for provider, model in re.findall(r"models: \{ (\w+): '([\w.-]+)' \}", plans):
        assert f"'{provider} {model}': [" in code, "only what was tested is recommended"


def test_the_lists_show_the_seconds_of_their_own_step():
    """The total was the same 15 s beside every engine, as "calm" fills up what a quicker one leaves."""
    code = (PAGE / "options.js").read_text("utf-8")
    assert "step(job, cfg, gpu)" in code and "pace.js" not in code
    assert "job" in re.search(r"now = figures\(([^)]*)\)", code)[1] and "figures(job, mixed(" in code


def test_the_recommendations_say_which_service_cannot_be_reached():
    """In the guide, somebody would otherwise choose what cannot work here."""
    setup, picks, app = ((PAGE / name).read_text("utf-8") for name in ("setup.js", "picks.js", "app.js"))
    assert "away(all)" in setup and "away(cfg).length" in picks
    assert "setup.measured()" in app.split("m.type === 'speeds'")[1].split("\n")[0]  # the answer comes after the guide has opened


def test_what_was_measured_is_said_in_seconds():
    """Nobody knows the computer of our tests, so being slower than that one says nothing."""
    code = (PAGE / "pace.js").read_text("utf-8")
    assert "测试用的电脑" not in code and "够快" not in code and "本地 Whisper 识别" in code


def test_the_page_works_out_the_delay_like_the_backend():
    """It shows what every change means at once, also before anything is playing."""
    code, picks = ((PAGE / name).read_text("utf-8") for name in ("pace.js", "picks.js"))
    figures = lambda name: {k: float(v) for k, v in re.findall(r"(\w+): ([\d.]+)", re.search(rf"\b{name} = \{{([^}}]+)\}}", code)[1])}  # noqa: E731
    assert (figures("WORDS"), figures("SPARE"), figures("LONGEST")) == (pace.WORDS, pace.SPARE, pace.LONGEST)
    assert tuple(map(int, re.search(r"TOTAL = \[(\d+), (\d+)\]", code).groups())) == TOTAL
    assert float(re.search(r"UNKNOWN = (\d+)", code)[1]) == pace.UNKNOWN
    for table, seconds, job in (("EARS", pace.EARS, "asr"), ("PENS", pace.PENS, "translate"), ("ALONG", pace.ALONG, "asr")):
        rows = re.findall(r"'([\w.-]+) ([\w./-]*)': \[-?[\d.]+, ([\d.]+), [\d.]+\]", re.search(rf"const {table} = \{{(.+?)\n\}};", picks, re.S)[1])
        for name, model, value in rows:
            if model == (DEFAULTS[job]["models"].get(name) or ("large-v3" if name == "local" else "")):
                assert abs(float(value) - seconds[name]) < 0.5, (name, model)
            assert abs(float(value) - seconds.get(f"{name} {model}", float(value))) < 0.05
        assert {name for name, *_ in rows} == {k for k in seconds if " " not in k} - {"none"}
    scenes = re.findall(r"^  \['(\w+)', '直播", code, re.M)
    assert set(scenes) == set(pace.WORDS) and DEFAULTS["sync"]["mode"] in scenes
