"""What a stream is about and the names it implies, looked up once so that misheard ones can be told by their sound.

The background comes from the page the video is on and from what the viewer wrote.

Viewers call things by short names and nicknames, and recognition writes those as unrelated words of
the same reading. A translator who is busy with a line only thinks of the full names, so the model is
asked beforehand to write down everything that is likely to be said, together with how it sounds.
Where there is a file about the topic, what stands there comes first and takes precedence. Without a model that could answer, the names
come from the page itself and from Wikipedia, see lookup.py.

All of it is kept on this computer. The same page is not asked about again, whichever model is chosen by then, and the names of
earlier programmes of the same kind serve while the answer about a new one is under way.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time

import aiohttp

from . import about, knowledge, lookup, offline, prompts
from .choice import NONE, Choices
from .api import EngineError, Usage, extract_json
from .chat import chat, table
from .config import Config
from .sound import garbled, katakana, plain, readings

log = logging.getLogger("livesub.terms")
ROW = {"name": "string", "reading": "string", "zh": "string"}
PERSON = ROW | {"nick": "string"}
LISTS = {"short": ROW, "people": PERSON, "roles": PERSON, "groups": ROW, "works": ROW, "events": ROW, "songs": ROW, "terms": ROW}  # what has no list of its own is forgotten
# Having to say how many characters there are first, the model no longer stops at those of today's guests.
SCHEMA = table("terms", about="string", short=ROW, people=PERSON, members="integer", **{k: v for k, v in LISTS.items() if k not in ("short", "people")})
MOST = 120  # names kept per background
KEEP = 300  # backgrounds remembered on disk
STALE = 30 * 86400  # seconds until something found without a model is looked up anew
ALIKE = 0.8  # of the lines of a page that are the same if it is the same page
NEAR = 60  # names taken over from earlier programmes


def _mark(*parts: str) -> str:
    """Something to know it by again. What was watched cannot be read from it."""
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:12]


class Terms:
    def __init__(self, cfg: Config, http: aiohttp.ClientSession, usage: Usage, changed=lambda: None):
        self.cfg, self.http, self.usage, self.changed = cfg, http, usage, changed
        self.file = cfg.path.with_name("terms.json")
        self.list: list[dict] = []
        self.topic: knowledge.Topic | None = None  # the file about it, if there is one
        self.channel = self.title = ""  # of what is playing; people mention both
        self.poster = ""  # who put it there, where that is somebody else
        self.page = ""  # everything the site says about it
        self.address = ""  # where it is
        self.known = False  # whether all of that is there
        self.choices: Choices | None = None  # what the viewer has said about other programmes. Without it nobody is asked
        self.about = ""  # what the model made of all that, in a sentence or two
        self.state = ""  # "" | working | ready | failed
        self.note = ""
        self.by = ""  # who found the names: "ai" or "web"
        self.old = False  # whether they were on this computer already

    @property
    def video(self) -> tuple[str, str, str]:
        return self.channel, self.title, self.about

    @property
    def language(self) -> str:
        """What is spoken in programmes about this topic, as far as the file about it tells."""
        return self.topic.language if self.topic else ""

    def key(self) -> str:
        """Stands for what the list depends on. Empty when there is nothing to look up."""
        topic = self._choose()
        return " ".join(x for x in (topic.stamp if topic else "", self._asked()) if x)

    def _background(self) -> str:
        return prompts.study_user(self.cfg["prompts"], self.page)

    def _choose(self) -> knowledge.Topic | None:
        return knowledge.choose(self._wanted()[0], self._background())

    def _wanted(self) -> tuple[str, str]:
        """Which file is to be used, "auto" for the one that fits the page, and who says so: "you" for this programme, "channel" for
        everything from there, "fixed" for all there is, or nobody."""
        there = lambda name: name == NONE or knowledge.named(name)  # noqa: E731 - it may have been deleted since
        fixed = "auto" if self.cfg["knowledge"] == "ask" else self.cfg["knowledge"]
        if self.choices:
            if (name := self.choices.pages.get(self.address)) and there(name):
                return name, "you"
            said = self.choices.of(self._from())
            if said and not said["every"] and (fixed == "auto" or said["at"] > self.cfg["knowledge_since"]) and there(said["name"]):
                return said["name"], "channel"
        return (fixed, "fixed") if fixed != "auto" and there(fixed) else ("auto", "")

    @property
    def open(self) -> bool:
        """Whether nobody has said which file it is to be."""
        return not self._wanted()[1]

    @property
    def asking(self) -> bool:
        """Whether the viewer is about to be asked."""
        return bool(self.choices and self.known and self.cfg["knowledge"] == "ask" and self.address not in self.choices.pages and self.open and knowledge.topics()[0])

    def _from(self) -> str:
        """Whose programme it is, by which it is known again."""
        return self.channel or self.poster

    def pick(self, name: str, keep: bool) -> None:
        """The viewer has chosen a file for this programme, and with `keep` for all of this channel."""
        if name != NONE and not knowledge.named(name):
            raise EngineError("这份知识库已经不在了")
        self.choices.pages[self.address] = name
        self.choices.keep(self._from(), name, not keep)

    def ahead(self, address: str, title: str) -> dict:
        """The same as choice() for a file that is not open yet. There is nothing to go by but its name."""
        self.address, self.title, self.page, self.known = address, title, about.complete("", 标题=title), True
        return self.choice()

    def put_away(self) -> None:
        """The question stays without an answer. Another time it is asked again."""
        self.choices.pages.setdefault(self.address, None)

    def choice(self) -> dict | None:
        """What the player needs to ask which file to use, or to say which one it is."""
        if not self.choices or not self.known:
            return None
        name, by = self._wanted()
        said, likely, sure, last = self.choices.of(self._from()), "", False, False
        if not by:
            guessed, sure = knowledge.guess(self._background())
            last = not guessed and bool(said) and said["name"] != NONE and bool(knowledge.named(said["name"]))
            likely = guessed.name if guessed else said["name"] if last else ""
        return {"by": by, "name": "" if name in (NONE, "auto") else name, "likely": likely, "sure": sure, "last": last, "ask": self.asking,
                "channel": bool(self._from()), "kept": bool(said and not said["every"])}

    def _asked(self) -> str:
        """Stands for the question to the model. Empty when there is none, or none that it could answer."""
        background = self._background()
        if not background or not self._model() and not lookup.possible(background, self.cfg["asr"]["language"]):
            return ""
        return self._key(background, "ai" if self._model() else "web")

    def _model(self) -> bool:
        """Whether there is one that can be asked."""
        return self.cfg.translate_provider() != "none" and not offline.only_translates(self.cfg)

    @staticmethod
    def _key(background: str, by: str) -> str:
        return hashlib.sha256("\0".join((by, background, prompts.STUDY if by == "ai" else "")).encode()).hexdigest()[:24]

    async def study(self, again: bool = False) -> None:
        """Fills the list for the present background: at once with what is on file, later with what the model can think of.
        A failure is noted, never raised: subtitles work without it. With `again`, what was found out before does not count."""
        key, self.topic, background = self._asked(), self._choose(), self._background()
        self._set("ready" if self.topic else "")
        if not key:
            return
        saved, by, note = self._saved(), "ai" if self._model() else "web", ""
        old = "" if again else self._same(saved, background, by)
        if old:
            key, found = old, self._parse(saved[old])
            by = saved[old].get("by", by)
        else:
            near = self._related(saved, background)
            self._set("working", found={"about": "", "terms": near})
            found = None
            if by == "ai":
                try:
                    found = await self._ask(near)
                except EngineError as e:
                    log.warning("no names for this background: %s", e)
                    by, note = "web", str(e)
                    key = self._same(saved, background, "web") or self._key(background, "web")
                    found = self._parse(saved[key]) if key in saved else None
            found = found or await self._look_up(background, near)
            if not found:
                self._set("failed" if note else "ready" if near or self.topic else "", note, found={"about": "", "terms": near})
                return
        self._set("ready", note, found, by, bool(old))
        log.info("%d names for this background%s", len(self.list), ", as before" if old else f", from the {by}")
        entry = saved.pop(key, {}) if old else {"at": 0 if found.pop("part", False) else round(time.time())}  # half an answer is asked for again
        saved[key] = found | {"by": by, "at": entry.get("at", 0)} | self._marks(background)  # the latest used goes last
        try:
            self.file.write_text(json.dumps(dict(list(saved.items())[-KEEP:]), ensure_ascii=False), "utf-8")
        except OSError as e:
            log.warning("cannot remember the names: %s", e)

    def _marks(self, background: str) -> dict:
        own = self.cfg["prompts"]["instructions"].strip()
        return {"channel": _mark(who) if (who := self.channel or self.poster) else "", "page": _mark(self.channel, self.title, own) if self.title else "",
                "how": _mark(prompts.STUDY), "lines": [_mark(x)[:6] for x in background.splitlines()[:80]]}

    def _same(self, saved: dict[str, dict], background: str, by: str) -> str:
        """The key of what is kept about this very page, if there is something. Sites change a line now and then, and a page does not
        say the same to everybody. What a model thought of is taken even if there is none any more."""
        mine, lines = self._marks(background), {_mark(x)[:6] for x in background.splitlines()[:80]}

        def fits(key: str, row: dict) -> bool:
            if key == self._key(background, row["by"]):
                return True
            theirs = set(row.get("lines") or [])
            return bool(mine["page"]) and row.get("page") == mine["page"] and len(lines & theirs) >= ALIKE * max(len(lines), len(theirs))

        for kind in (("ai",) if by == "ai" else ("ai", "web")):
            for key, row in reversed(saved.items()):
                fresh = row.get("how") == mine["how"] if kind == "ai" else time.time() - row.get("at", 0) < STALE
                if row.get("by") == kind and fresh and fits(key, row):
                    return key
        return ""

    def _related(self, saved: dict[str, dict], background: str) -> list[dict]:
        """The names of earlier programmes of the same kind: of this channel and naming one of the same things, or naming several of them."""
        text, channel, found = plain(re.sub("^投稿者：.*", "", background, flags=re.M)), self._marks(background)["channel"], []
        for key, row in saved.items():
            try:
                terms = self._parse(row)["terms"]
            except EngineError:
                continue
            both = {k for r in terms for x in (r["name"], r["zh"]) if len(k := plain(x)) > 2 and k in text}
            if len(both) >= (1 if channel and row.get("channel") == channel else 3):
                found.append((len(both), terms))
        rows: dict[str, dict] = {}
        for _, terms in sorted(reversed(found), key=lambda x: -x[0])[:3]:
            for r in terms:
                rows.setdefault(plain(r["name"]), r)
        rows.pop(plain(self.poster), None)
        return list(rows.values())[:NEAR]

    async def _look_up(self, background: str, near: list[dict]) -> dict | None:
        """What there is without a model."""
        if not lookup.possible(background, self.cfg["asr"]["language"]):
            return None
        try:
            answer = await lookup.study(self.http, background)
            found = self._parse(answer)
        except (lookup.Silent, EngineError) as e:
            log.info("nothing from Wikipedia: %s", e)
            return None
        rows = {plain(r["name"]): r for r in found["terms"]}
        return {"about": found["about"], "terms": list(({plain(r["name"]): r for r in near} | rows).values())[:MOST], "part": answer["part"]}

    async def _ask(self, near: list[dict] = ()) -> dict:
        question = self._background() + (prompts.study_known(near) if near else "")
        data = extract_json(await chat(self.cfg, self.http, self.usage, prompts.STUDY, question, SCHEMA, think=True))
        found = self._parse(data)
        roles = [r for r in data.get("roles") or [] if isinstance(r, dict) and r.get("name")] if isinstance(data, dict) else []
        members = data.get("members") if isinstance(data, dict) else 0
        if isinstance(members, int) and len(roles) < members <= 60:
            log.info("only %d of %d characters, asking for the others", len(roles), members)
            try:
                rest = extract_json(await chat(self.cfg, self.http, self.usage, prompts.STUDY,
                                               question + prompts.study_rest([str(r["name"]) for r in roles], members), SCHEMA, think=True))
                if isinstance(rest, dict) and isinstance(rest.get("roles"), list):
                    return self._parse(data | {"roles": roles + rest["roles"]})
            except EngineError as e:
                log.warning("the list of characters stays incomplete: %s", e)
        return found

    def words(self) -> list[str]:
        """The names on the list as they are said: nicknames first, then in full."""
        forms = [x.strip() for r in self._own() for x in (*re.split("[、,，/]", r.get("nick") or ""), r["name"])]
        return list(dict.fromkeys(x for x in (*self._usual(), *forms) if len(x) > 1))

    def many(self) -> list[str]:
        """The same for an engine that hears better the more names it knows, with the most likely ones first."""
        if not self.topic:
            return self.words()
        own = self._own()
        guests = [x.strip() for r in own if r.get("nick") for x in re.split("[、,，/]", r["nick"])[:2]][:8]
        people = [p["name"] for p in self.topic.people if "calls" in p]
        words = (*guests, *self._usual(), *people, *(r["name"] for r in own), *self.topic.rare)
        return list(dict.fromkeys(x for x in words if len(x) > 1))

    def _usual(self) -> list[str]:
        """What is on file as said often, first what is so in this programme."""
        return [*self.topic.expected(self._background()), *self.topic.hear] if self.topic else []

    def hints(self) -> list[str]:
        """The words that the viewer asks to listen for."""
        return [x for x in (x.strip() for x in re.split(r"[、，,;；。\n]", self.cfg["prompts"]["asr"])) if 1 < len(x) <= 40]

    def mentioned(self, texts: list[str]) -> list[dict]:
        """What else is on file about the things that these lines seem to speak of."""
        return self.topic.mentioned(texts) if self.topic else []

    def garbled(self, texts: list[str]) -> dict[str, str]:
        """Words that have nothing but their sound in common with a name on the list or on file, and that name."""
        own = self._own()
        known = {plain(x) for r in own for x in (r["name"], *re.split("[、,，/]", r.get("nick") or ""))} | (self.topic.known.keys() if self.topic else set())
        sounds = [x for r in own for x in (readings(r) if "nick" in r else readings(r)[:1])]  # only people are called by a part of their name
        if self.topic:
            sounds += self.topic.readings + self.topic.sounds_expected(self._background())
        return garbled(texts, sounds, sorted(known, key=len, reverse=True))

    def meant(self, texts: list[str]) -> dict[str, str]:
        """Long phrases on file that stand in these lines in the sound only, by what stands there. Certain enough to be put right at once."""
        return {a: b for t in texts for a, b in self.topic.meant(t).items()} if self.topic else {}

    def _own(self) -> list[dict]:
        """The part of the list that the model thought of."""
        return self.list[len(self.topic.people):] if self.topic else self.list

    def calls(self, most: int = 40) -> list[str]:
        """What people and things are called on the spot, one or two words for each. With the full names among them
        the short ones, which are said far more often, are heard less well, and so are all if there are too many."""
        own = self._own()
        guests = [r for r in own if self.topic and "nick" in r]  # they may be the reason for this programme
        forms = [[x.strip() for r in rows for x in (re.split("[、,，/]", r["nick"])[:2] if r.get("nick") else [r["name"]])] for rows in (guests, own)]
        words = [*forms[0][:8], *self._usual(), *forms[1]]
        return list(dict.fromkeys(x for x in words if 1 < len(x) <= 16 and not re.search(r"[<>\r\n]", x)))[:most]

    def _set(self, state: str, note: str = "", found: dict | None = None, by: str = "", old: bool = False) -> None:
        self.state, self.note, self.by, self.old = state, note, by, old
        self.about, rows = (found["about"], found["terms"]) if found else ("", [])
        self.list = self.topic.merge(rows) if self.topic else rows
        self.changed()

    def _saved(self) -> dict[str, dict]:
        try:
            data = json.loads(self.file.read_text("utf-8"))
            return {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("terms"), list)}
        except (OSError, ValueError, AttributeError):
            return {}

    @staticmethod
    def _parse(data) -> dict:
        lists = [data.get(k) for k in LISTS] if isinstance(data, dict) else [data]
        if not any(isinstance(x, list) for x in lists):
            raise EngineError("模型未按格式返回术语表")
        rows = [r for x in lists if isinstance(x, list) for r in x]
        out: dict[str, dict] = {}
        for r in rows:
            if not isinstance(r, dict):
                continue
            name, reading, zh, nick = (" ".join(str(r.get(k) or "").split())[:60] for k in ("name", "reading", "zh", "nick"))
            if name and name not in out:
                # Viewers who cannot read hiragana prefer a name in katakana, which looks like a name.
                zh = re.sub(r"^[ぁ-ゖー]{2,}", lambda m: katakana(m[0]), zh or name)
                out[name] = {"name": name, "reading": reading, "zh": zh} | ({"nick": nick} if "nick" in r else {})  # people have one, if only an empty one
        about = data.get("about") if isinstance(data, dict) else ""
        return {"about": " ".join(about.split())[:300] if isinstance(about, str) else "", "terms": list(out.values())[:MOST]}

    def public(self) -> dict:
        topic = {"name": self.topic.name, "count": self.topic.count} if self.topic else None
        return {"state": self.state, "note": self.note, "about": self.about, "list": self.list, "topic": topic, "by": self.by, "old": self.old, "choice": self.choice()}
