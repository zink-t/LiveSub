"""The names behind a programme without any model: from its page, and from what Wikipedia has about the things named there.

For viewers who have neither an API key nor a subscription, and for the times when theirs does not answer. The page names works, groups
and performers; the article about a work lists its characters with their readings and voices. Nicknames are hardly found this way, so a
model does better where there is one. Only the names on the page are sent, to the Japanese and the Chinese Wikipedia, and only for
programmes in Japanese: elsewhere there is little that sounds the same and is written differently.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import re
import sys
import unicodedata

import aiohttp

from .sound import katakana, plain

log = logging.getLogger("livesub.lookup")
SITES = {"ja": "https://ja.wikipedia.org/w/api.php", "zh": "https://zh.wikipedia.org/w/api.php"}
HEADERS = {"User-Agent": "SubtitlePlayer/1.0", "Accept-Encoding": "gzip"}
WAIT = 12  # seconds for one answer
REST = 60  # seconds that are waited at most when it asks for some patience. It answers ten questions a minute
BATCH = 20  # articles per question; it gives no more beginnings at once
MOST_ASKED = 40  # names looked up
WORKS = 2  # articles that are read as a whole
ROLES = 60

KANA = re.compile("[ぁ-ゖァ-ヺ]")
HAN = re.compile(r"[\u3400-\u9fff]")
FIELD = re.compile(r"^(频道|投稿者|标题|日期|系列|分类|出演|标签|章节|简介|自定义要求)：")
CAST = re.compile(r"^\W*(?:出演者?|キャスト|MC|司会|ゲスト|パーソナリティ|声優|メンバー|アーティスト|CV|歌|唄|嘉宾|主持|出演者)[^:：]{0,8}(?:[:：]\s*(.*))?$", re.I)
CREW = re.compile(r"^\W*(?:翻[译譯]|听译|校[对對]|时[轴间]|時軸|压制|壓制|字幕|后期|制作|视频|歌曲翻译|搬运|投稿)[^:：]{0,6}[:：]")
READ = r"[ぁ-ゖァ-ヺー・ 　]{2,24}"
SPELT = re.compile(rf"([\u3400-\u9fff々ぁ-ゖァ-ヺーA-Za-z][^\s（）()「」『』、。:：]{{0,11}}(?:[ 　][^\s（）()「」『』、。:：]{{1,11}})?)[（(]({READ})[）)]")
# What an article is about, as its short description or its first sentence says.
PEOPLE = re.compile("声優|歌手|俳優|女優|タレント|芸人|コメディアン|ミュージシャン|作家|漫画家|監督|作曲家|作詞家|アナウンサー|YouTuber|VTuber|ライバー|選手|騎手|力士|棋士|モデル|アイドル（|アイドル$|人物|パーソナリティ|シンガー")
WORK = re.compile("アニメ|ゲーム|漫画|小説|プロジェクト|シリーズ|作品|ドラマ|映画|グループ|ユニット|バンド|コンビ|番組|アルバム|シングル|楽曲|企画|イベント|キャラクター|チーム|球団|クラブ|コンテンツ|フランチャイズ")
MANY = re.compile("アニメ|ゲーム|漫画|小説|プロジェクト|シリーズ|作品|ドラマ|グループ|ユニット|バンド|コンテンツ|フランチャイズ")  # has characters or members
PLACE = re.compile("アリーナ|ホール|ドーム|スタジアム|劇場|展示場|テーマパーク|遊園地|放送局|出版社|レーベル|企業|会社")
ORDINARY = re.compile("職業|ジャンル|概念|種類|形態|一種|総称|用語|曖昧さ回避|一覧|言語|サイト|サービス|プラットフォーム|暦|曜日|都道府県|国家")
ROLE = re.compile(rf"^[\s・*●○◆]*([^\s（(：:。、]{{1,12}}(?:[ 　][^\s（(：:。、]{{1,12}})?)（({READ})(?:[、,，：:／/][^）]*)?）(.*)$")
VOICE = re.compile(r"(?:声|演|CV|キャスト)?\s*[-–—―：:]\s*([^\s\-–—―：:（(→/／、。]{2,8}(?:[ 　][^\s\-–—―：:（(→/／、。]{1,6})?)(?=$|[\s（(→/／、。])")
PLAYED = re.compile(r"([\u3400-\u9fff々ぁ-ゖァ-ヺー・]{3,14}?)役の([\u3400-\u9fff々ぁ-ゖァ-ヺー]{3,8}?)(?=[がはをともにへ、。])")
# New Japanese forms that Windows does not know in Chinese.
FORMS = str.maketrans("桜沢歩広浜竜辺斎渋豊恵姫剣楽穂辻咲亜真円伝対団図囲塩実帰応戦歴気満滝瀬焼獣畑県発観訳読験麗々桒栄芸薬蔵覚関駅鶏黒", "樱泽步广滨龙边斋涩丰惠姬剑乐穗辻咲亚真圆传对团图围盐实归应战历气满泷濑烧兽畑县发观译读验丽々桑荣艺药藏觉关站鸡黑")


KEEPS = "毬"  # which would become another word


class Silent(Exception):
    """The site cannot be reached."""


_one = asyncio.Semaphore(1)  # question at a time: it turns away those who ask much at once


def possible(background: str, lang: str) -> bool:
    """Whether there is any use in looking: only for what is or may be Japanese."""
    said = "".join(FIELD.sub("", x) for x in background.splitlines() if not re.fullmatch("【[^】]+】", x))
    return lang in ("", "auto", "ja") and bool(KANA.search(said) or HAN.search(said))


def simplified(text: str) -> str:
    """Kanji as they are written in Chinese today."""
    text = text.translate(FORMS)
    if sys.platform != "win32" or not text:
        return text
    out = ctypes.create_unicode_buffer(len(text) + 1)
    n = ctypes.windll.kernel32.LCMapStringEx("zh-CN", 0x02000000, text, len(text), out, len(text) + 1, None, None, 0)
    return "".join(a if a in KEEPS else b for a, b in zip(text, out[:n])) if n == len(text) else text


def _bare(title: str) -> str:
    """Without what tells it from other articles of the same name."""
    return re.sub(r"\s*[（(][^（）()]*[）)]$", "", title).strip()


def named(background: str) -> tuple[list[str], list[tuple[str, str]]]:
    """What may be a name in the background, the likeliest first, and names whose reading stands there."""
    score: dict[str, float] = {}

    def add(text: str, weight: float) -> None:
        text = " ".join(unicodedata.normalize("NFKC", text).split()).strip("・-–—:： 、。,.")
        text = re.sub(r"(?<=..)(?:さん|ちゃん|くん|様|役)$", "", text)
        if 2 <= len(text) <= 60 and re.search(r"[^\W\d_]", text) and not re.fullmatch(r"[#＃]?第?\d+\s*(?:回|話|期|集|回目|弾)?", text):
            score[text] = max(score.get(text, 0), weight)

    spelt, label, listing = [], "", 0
    for line in background.splitlines():
        if m := FIELD.match(line):
            label, line, listing = m[1], line[m.end():], 0
        if line.startswith("【自定义要求】") or line.startswith("【节目页面】"):
            label = "自定义要求" if "自定义" in line else ""
            continue
        if label in ("日期", "分类", "章节", "投稿者") or CREW.match(line):
            continue
        spelt += [(" ".join(a.split()), " ".join(b.split())) for a, b in SPELT.findall(line) if HAN.search(a)]
        if label in ("系列", "出演", "标签"):
            for x in line.split("、"):
                add(x, 3)
            continue
        for x in re.findall(r"[#＃]([^\s#＃、。]+)", line):
            add(x, 2)
        for x in re.findall(r"「([^「」]+)」|『([^『』]+)』", line):
            add("".join(x), 1.5)
        if label == "标题" or label == "频道":
            parts = [x for x in re.split(r"[【】「」『』|｜/／#＃\[\]()（）〜～]|\s[-–—]\s", line) if x.strip()]
            for x in parts:
                add(x, 2)
                for y in re.split(r"[\s・]+", x):
                    add(y, 1)
                # A title goes on after the name: 虹ヶ咲学園スクールアイドル同好会 8th Live …
                words = x.split()
                for n in range(1, min(len(words), 6)):
                    add(" ".join(words[:n]), 1.8)
            continue
        listing -= 1
        found = CAST.match(line)
        if found or listing > 0 and len(line) <= 24:
            for x in re.split(r"[、,，/／&＆]|\s*と\s*", re.sub(r"[（(][^（）()]*[）)]", "、", (found[1] or "") if found else line)):
                add(x, 2.5)
            listing = 12 if found else listing
        for x in re.findall(r"[（(](?:CV|声)[:：.]?\s*([^（）()]+)[）)]", line, re.I):
            add(x, 2.5)
        if label == "自定义要求":
            for x in re.findall(r"[ァ-ヺー]{3,}|[\u3400-\u9fff々ぁ-ゖァ-ヺー]{3,14}", line):
                add(x, 2)
    return sorted(score, key=lambda x: -score[x])[:MOST_ASKED], list(dict.fromkeys(spelt))


async def _ask(http: aiohttp.ClientSession, site: str, **params) -> list[dict]:
    """The articles that answer the question, with a note of what each was asked for as."""
    params |= {"action": "query", "format": "json", "formatversion": "2", "redirects": "1"}
    async with _one:
        for attempt in range(3):
            try:
                async with http.get(SITES[site], params=params, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=WAIT)) as r:
                    if r.status == 200:
                        data = json.loads(await r.text())
                        break
                    why, after = f"HTTP {r.status}", r.headers.get("Retry-After", "")
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
                why, after = type(e).__name__, "1"
            pause = int(after) if after.isdigit() else 5
            if attempt == 2 or pause > REST:
                raise Silent(why)
            await asyncio.sleep(pause)
    query = data.get("query") or {} if isinstance(data, dict) else {}
    pages = [p for p in query.get("pages") or [] if not p.get("missing") and not p.get("invalid") and p.get("title")]
    came = {x["to"]: x["from"] for kind in ("redirects", "converted", "normalized") for x in query.get(kind) or [] if "from" in x and "to" in x}
    for p in pages:
        name, p["asked"] = p["title"], {p["title"]}
        while name in came and came[name] not in p["asked"]:
            name = came[name]
            p["asked"].add(name)
    return pages


async def _articles(http: aiohttp.ClientSession, site: str, titles: list[str], other: str) -> list[dict]:
    """The beginnings of these articles, and what they are called in the other language."""
    titles = [x for x in dict.fromkeys(titles) if not re.search(r"[|#<>\[\]{}]", x)]
    parts = [titles[i:i + BATCH] for i in range(0, len(titles), BATCH)]
    more = {"converttitles": "1", "variant": "zh-cn", "inprop": "varianttitles"} if site == "zh" else {}
    found = await asyncio.gather(*(_ask(http, site, titles="|".join(x), prop="extracts|langlinks|description|pageprops|info", ppprop="disambiguation", lllang=other,
                                        lllimit="max", exintro="1", explaintext="1", exlimit="max", exchars="160", **more) for x in parts))
    return [p for pages in found for p in pages if "disambiguation" not in (p.get("pageprops") or {})]


def _kind(p: dict) -> str:
    """person, work, place, or nothing where it is an ordinary word."""
    said = p.get("description") or ""
    first = (p.get("extract") or "").split("。")[0]
    if ORDINARY.search(said) or not said and ORDINARY.search(first):
        return ""
    said = said or first
    if re.search("グループ|ユニット|バンド|コンビ|作品|シリーズ|番組|アニメ$|漫画$|ゲーム$|小説$", said):
        return "work"
    return "person" if PEOPLE.search(said) else "work" if WORK.search(said) else "place" if PLACE.search(said) else ""


def _reading(p: dict) -> str:
    """How the article says that its title is read."""
    m = re.match(rf"^[『「]?[^（(]{{1,60}}?[』」]?\s*[（(]({READ})(?=[、，,）)\s])", p.get("extract") or "")
    return " ".join(m[1].split()) if m else ""


def _characters(text: str) -> list[dict]:
    """The people that an article about a work or a group lists, with their readings and voices."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        if len(line) > 160 or not (m := ROLE.match(line)):
            continue
        name, read = " ".join(m[1].split()), " ".join(m[2].split())
        if len(plain(name)) < 2 or not HAN.search(name) and not KANA.search(name) or re.search(r"\d|話$|回$|編$|曲$|[「」『』]", name) or plain(name) in out:
            continue
        voice = VOICE.search(m[3])
        out[plain(name)] = {"name": name, "reading": read, "voice": " ".join(voice[1].split()) if voice else ""}
    if not out:  # they stand in a table, which is not in the text
        for name, voice in PLAYED.findall(text):
            name = re.split("[ぁ-ゖ](?=[\u3400-\u9fff]{2})", name)[-1] if len(name) > 8 else name
            if HAN.search(name) or re.fullmatch("[ァ-ヺー・]+", name):
                out.setdefault(plain(name), {"name": name, "reading": "", "voice": voice})
    return list(out.values())


def _in_chinese_text(name: str, text: str) -> str:
    """What stands before a Japanese name in brackets: 长崎爽世（長崎 そよ…"""
    spelt = r"\s*".join(map(re.escape, re.sub(r"\s", "", name)))
    m = re.search(rf"([\u3400-\u9fff·・]{{2,10}})\s*[（(][^（）()]{{0,14}}?{spelt}", text)
    return m[1] if m else ""


def _row(name: str, reading: str, zh: str, person: bool) -> dict:
    joined = re.sub(r"(?<=[\u3400-\u9fffぁ-ゖァ-ヺ々ー])\s+(?=[\u3400-\u9fffぁ-ゖァ-ヺ々])", "", name)
    zh = zh or (simplified(katakana(joined)) if HAN.search(joined) else joined)
    return {"name": joined, "reading": reading, "zh": zh} | ({"nick": ""} if person else {})


async def study(http: aiohttp.ClientSession, background: str) -> dict:
    """The names behind this background, in the form in which a model gives them, and whether some questions went unanswered.
    Raises Silent if nothing came of it for that reason."""
    names, spelt = named(background)
    silent: list[Silent] = []

    async def some(asked) -> list[dict]:
        """The answer, or nothing once the site has stopped answering: what is known by then is still of use."""
        if silent:
            asked.close()
            return []
        try:
            return await asked
        except Silent as e:
            silent.append(e)
            return []

    there = plain(background)
    # The tags of a video that somebody passed on are in Chinese, and lead to the Japanese article.
    japanese = [x for x in names if KANA.search(x) or not HAN.search(x)]
    chinese = [x for x in names if not KANA.search(x)]
    zh_first, ja_first = await asyncio.gather(some(_articles(http, "zh", chinese, "ja")), some(_articles(http, "ja", names, "zh")))
    over = {link["title"]: p for p in zh_first for link in p.get("langlinks") or []}
    have = {p["title"] for p in ja_first}
    pages = ja_first + (await some(_articles(http, "ja", [x for x in over if x not in have], "zh")) if over else [])
    ask = next((x for x in japanese if len(x) > 5), "")
    if ask and not any(_kind(p) == "work" for p in pages):  # no article has just that name
        near = await some(_ask(http, "ja", generator="search", gsrsearch=ask[:120], gsrlimit="5", prop="info"))
        titles = [p["title"] for p in near if len(k := plain(_bare(p["title"]))) > 3 and k in there]
        pages += await some(_articles(http, "ja", titles, "zh")) if titles else []
    seen, good = set(), []
    for p in pages:
        if p["title"] not in seen and (kind := _kind(p)):
            seen.add(p["title"])
            good.append((p, kind))

    def rank(p: dict) -> int:
        spots = [names.index(x) for x in p["asked"] if x in names] + ([names.index(x) for x in over[p["title"]]["asked"] if x in names] if p["title"] in over else [])
        return min(spots, default=len(names))

    good.sort(key=lambda x: rank(x[0]))
    works = [p for p, kind in good if kind == "work" and MANY.search((p.get("description") or "") + (p.get("extract") or "")[:80])]
    works = sorted(works, key=lambda p: -len(max(p["asked"] | {_bare(p["title"])}, key=lambda x: (plain(x) in there) * len(x))))[:WORKS]  # the part of a series that it is about
    near = lambda r: plain(r["name"]) in there or bool(r["voice"]) and (plain(r["voice"]) in there or plain(simplified(r["voice"])) in there)  # noqa: E731
    whole = [(p, _characters((await some(_ask(http, "ja", titles=p["title"], prop="extracts", explaintext="1", exlimit="1")) or [{}])[0].get("extract") or "")) for p in works]
    whole.sort(key=lambda x: -sum(map(near, x[1])))
    works, roles = [p for p, _ in whole], {}
    for _, people in whole:
        for r in people:
            roles.setdefault(plain(r["name"]), r)
    cast = sorted(roles.values(), key=lambda r: not near(r))[:ROLES]
    chinese_titles = {p["title"]: link["title"] for p, _ in good for link in p.get("langlinks") or []}
    voices = [r["voice"] for r in cast if r["voice"]][:BATCH]
    main = next((t for p in works if (t := chinese_titles.get(p["title"]))), "") if any(KANA.search(r["name"]) for r in cast) else ""
    texts, titled, speakers = await asyncio.gather(
        some(_ask(http, "zh", titles=main, prop="extracts", explaintext="1", exlimit="1", variant="zh-cn")) if main else asyncio.sleep(0, []),
        some(_articles(http, "zh", list(chinese_titles.values())[:BATCH], "ja")) if chinese_titles else asyncio.sleep(0, []),
        some(_articles(http, "ja", voices, "zh")) if voices else asyncio.sleep(0, []))
    text = "\n".join(x.get("extract") or "" for x in texts)
    in_zh = {name: _bare((p.get("varianttitles") or {}).get("zh-cn") or p["title"]) for p in titled for name in p["asked"]}

    here = {p["title"]: x for p in over.values() for x in p["asked"] if x in names}  # as the page itself writes it in Chinese
    in_zh |= {t: simplified(here[p["title"]]) for t, p in over.items() if p["title"] in here and not KANA.search(here[p["title"]])}
    rows: dict[str, dict] = {}

    def add(name: str, reading: str, zh: str, person: bool) -> None:
        if len(key := plain(name)) > 1:
            rows.setdefault(key, _row(name, reading, zh, person))

    def article(p: dict, person: bool) -> None:
        reading, zh = _reading(p), in_zh.get(p["title"]) if person else ""
        zh = zh or in_zh.get(chinese_titles.get(p["title"], ""), "")
        name = _bare(p["title"])
        if person and " " in reading and (m := re.match(r"^([^\s（(]{1,8} [^\s（(]{1,8})[（(]", p.get("extract") or "")):
            name = m[1]
        add(name, reading, zh, person)

    for p, kind in good:
        if kind == "person":
            article(p, True)
    for name, reading in spelt:
        add(name, reading, "", " " in name or " " in reading)
    whole_names = [plain(r["name"]) for r in cast if r["reading"]]
    for r in cast:
        if not r["reading"] and any(plain(r["name"]) in x for x in whole_names):
            continue
        add(r["name"], r["reading"], _in_chinese_text(r["name"], text) if KANA.search(r["name"]) else "", True)
    for p in speakers:
        if _kind(p) == "person":
            chinese_titles |= {p["title"]: link["title"] for link in p.get("langlinks") or []}
            article(p, True)
    for p, kind in good:
        if kind != "person":
            article(p, False)
    first = next((p for p in titled if works and chinese_titles.get(works[0]["title"]) in p["asked"]), None)
    said = re.split("(?<=。)", " ".join((first.get("extract") or "").split()))[0] if first else ""
    about = said if 10 < len(said) <= 200 else f"{_bare(works[0]['title'])}：{works[0].get('description')}" if works and works[0].get("description") else ""
    if silent and not rows:
        raise silent[0]
    log.info("%d names from Wikipedia, %d of them characters%s", len(rows), len(cast), f", then it was silent: {silent[0]}" if silent else "")
    return {"about": about, "terms": list(rows.values()), "part": bool(silent)}
