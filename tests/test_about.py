"""What is taken from a web page, and what is left out."""
import json

from livesub import about, prompts

LD = {"@context": "https://schema.org", "@graph": [
    {"@type": "BreadcrumbList", "itemListElement": [{"name": "首页"}]},
    {"@type": "ItemList", "itemListElement": [{"@type": "VideoObject", "name": "别的视频"}]},
    {"@type": ["VideoObject"], "name": "第32回 &amp; 番外", "uploadDate": "2025-11-03T20:00:00+09:00", "genre": "ゲーム",
     "description": "矢野が挑戦する<br>番組です。\n公式：https://example.com/a?b=1\n番組は<a href='x'>こちら</a>",
     "actor": [{"@type": "Person", "name": "矢野妃菜喜"}, {"name": "林田真尋"}], "author": {"name": "HINALAND"},
     "partOfSeries": {"name": "GAME the HINALAND"}, "hasPart": [{"@type": "Clip", "name": "オープニング"}],
     "comment": [{"@type": "Comment", "text": "荒らし", "author": {"name": "观众甲"}}]}]}
PAGE = f"""<html><head><title>x</title><meta property="og:title" content="第32回 - サイト"><meta name="keywords" content="声優, ゲーム,声優">
<meta name="description" content="短い"><meta name="csrf-token" content="secret"><script type="application/ld+json">{json.dumps(LD)}</script>
<script type="application/ld+json">{{broken</script></head><body><h1>観客の名前</h1><div class="comment">コメント</div></body></html>"""


def test_a_page_tells_about_its_programme_only():
    assert about.from_html(PAGE).split("\n") == [
        "标题：第32回 & 番外", "日期：2025-11-03", "系列：GAME the HINALAND", "分类：ゲーム", "出演：矢野妃菜喜、林田真尋、HINALAND",
        "标签：声優、ゲーム", "章节：オープニング", "简介：矢野が挑戦する", "番組です。", "公式", "番組はこちら"]


def test_the_whole_description_of_a_youtube_page():
    html = '<meta name="keywords" content="ほーみん, 声優"><meta property="og:title" content="雑談"><meta property="og:description" content="声優の法元明菜です。...">' \
           '<script>var r = {"videoDetails":{"shortDescription":"声優の法元明菜です。\\nほーみんって呼んでください。\\u0026 \\"!\\"","author":"x"}};</script>'
    assert about.from_html(html) == '标题：雑談\n标签：ほーみん、声優\n简介：声優の法元明菜です。\nほーみんって呼んでください。& "!"'


def test_what_an_extractor_found():
    info = {"channel": "あきなさんち", "title": "雑談 2026-12-27 21:51", "fulltitle": "雑談", "release_date": "20261216", "categories": ["Entertainment"],
            "tags": ["法元明菜", "ほーみん", "ほーみん"], "chapters": [{"title": "お便り", "start_time": 0}], "description": "https://a.b/c\n\n特技は中国語", "view_count": 5}
    text = "频道：あきなさんち\n标题：雑談\n日期：2026-12-16\n分类：Entertainment\n标签：法元明菜、ほーみん\n章节：お便り\n简介：特技は中国語"
    assert about.from_ytdlp(info) == text
    assert about.undated(text) == text.replace("日期：2026-12-16\n", "")
    assert about.from_ytdlp({"title": "雑談", "description": "雑談"}) == "标题：雑談" and about.from_ytdlp({}) == ""
    assert len(about.from_ytdlp({"title": "t", "description": "あ" * 9000})) == about.MOST


def test_channel_and_title_are_added_where_the_page_lacks_them():
    assert about.complete("标题：雑談 - Twitch\n简介：ほーみんです", 频道="ほーみん", 标题="雑談", 分类="Minecraft") == "频道：ほーみん\n分类：Minecraft\n标题：雑談 - Twitch\n简介：ほーみんです"
    assert about.complete("", 频道="", 标题="", 分类="") == ""


def test_junk_from_a_page_does_no_harm():
    assert about.from_page({"og:title": 5, "description": None, "evil": "x"}, [1, None, "[]", '"x"', '{"@type": 3}', '{"@type":"VideoObject","name":{"a":1},"keywords":7}']) == ""


def test_both_backgrounds_are_told_apart():
    assert prompts.study_user({"instructions": " 虹咲的直播 "}, "标题：x") == "【自定义要求】\n虹咲的直播\n\n【节目页面】\n标题：x"
    assert prompts.study_user({"instructions": ""}, "") == ""
