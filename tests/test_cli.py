"""Codex and Antigravity in place of an API. A small program stands in for both, so no test uses anybody's account."""
import asyncio
import json
import re
import subprocess
import sys
from datetime import datetime

import pytest

from livesub import cli
from livesub.api import EngineError, Usage
from livesub.config import Config
from livesub.listen import listens

go = asyncio.run

# What the programs do, as far as LiveSub relies on it. A word in the question chooses what goes wrong.
DOUBLE = r'''
import json, os, sys, time, uuid
name, log, *args = sys.argv[1:]
def note(**x):
    with open(log, "a", encoding="utf-8") as f: f.write(json.dumps(x) + "\n")
def say(**x): print(json.dumps(x), flush=True)
state = os.environ.get("DOUBLE", "")
note(name=name, args=args, keys=[k for k in os.environ if k.endswith("_API_KEY")], cwd=os.getcwd())
if args[0] == "login":
    print("Not logged in" if "out" in state else "Logged in using an API key" if "key" in state else "Logged in as somebody@example.com"); sys.exit("out" in state)
if args[0] == "--version": print(name, "1.23.4"); sys.exit()
if args[0] == "models": print("gemini-4-hydrogen-low  x\n" + "".join(f"gemini-helium-{x}  Gemini Helium\n" for x in ("low", "medium", "high", "xhigh")) + "other-1  x\nMODEL NAME"); sys.exit()
if args[0] == "conversations": sys.exit()
if args[0] == "exec":
    asked = sys.stdin.buffer.read().decode("utf-8")
    note(asked=asked)
    say(type="thread.started")
    if "QUOTA" in asked: say(type="turn.failed", error={"message": "You've hit your usage limit. Try again at 5:30 PM."}); sys.exit(1)
    if "MODEL" in asked: say(type="turn.failed", error={"message": "The model 'x' is not supported."}); sys.exit(1)
    if "TOOL" in asked: say(type="item.started", item={"type": "command_execution", "command": "dir"}); time.sleep(30)
    if "GONE" in asked: print("stream disconnected", file=sys.stderr); sys.exit(1)
    if "SLOW" in asked: time.sleep(30)
    say(type="item.completed", item={"type": "reasoning", "text": "…"})
    say(type="item.completed", item={"type": "agent_message", "text": json.dumps({"heard": asked}, ensure_ascii=False)})
    say(type="turn.completed", usage={"input_tokens": 100, "output_tokens": 20}); sys.exit()
if args[0] == "app-server":
    if "old" in state: print("error: unrecognized subcommand 'app-server'", file=sys.stderr); sys.exit(2)
    talks, turn = {}, 0
    for line in sys.stdin.buffer:
        m = json.loads(line); p = m.get("params") or {}; what = m.get("method")
        if what == "initialized" or "id" not in m: continue
        note(call=[what, p])
        if what == "initialize": say(id=m["id"], result={"userAgent": "x"})
        elif what == "model/list": say(id=m["id"], result={"data": [
            {"model": "gpt-7-luna", "inputModalities": ["text"], "supportedReasoningEfforts": [{"reasoningEffort": x} for x in ("medium", "high", "xhigh")]},
            {"model": "gpt-7-astra", "inputModalities": ["text", "audio"], "supportedReasoningEfforts": [{"reasoningEffort": x} for x in ("low", "medium", "high", "xhigh", "max", "ultra", "new")]},
            {"model": "gpt-6-astra", "inputModalities": ["text"], "supportedReasoningEfforts": []}, {"model": "secret", "hidden": True}]})
        elif what == "thread/start": talks[t := f"t{len(talks)}"] = 0; say(id=m["id"], result={"thread": {"id": t}})
        elif what == "turn/start":
            t = p["threadId"]; talks[t] += 1; turn += 1
            asked = " ".join(x.get("text") or str(os.path.getsize(x["path"])) for x in p["input"]); note(asked=asked)
            say(id=m["id"], result={"turn": {"id": f"n{turn}", "status": "inProgress"}})
            def on(method, **more): say(method=method, params={"threadId": t, **more})
            def end(status, text=None): on("turn/completed", turn={"id": f"n{turn}", "status": status, "error": text and {"message": text}})
            on("item/completed", item={"type": "userMessage"})
            if "QUOTA" in asked: end("failed", "You've hit your usage limit. Try again at 5:30 PM."); continue
            if "MODEL" in asked: end("failed", "The model 'x' is not supported."); continue
            if "TOOL" in asked: on("item/started", item={"type": "commandExecution", "command": "dir"}); continue
            if "GONE" in asked: print("stream disconnected", file=sys.stderr); sys.exit(1)
            if "SLOW" in asked: continue
            if "ALLOW" in asked: say(id=77, method="item/commandExecution/requestApproval", params={"threadId": t}); note(allowed=json.loads(sys.stdin.buffer.readline()))
            if "LOOKUP" in asked: on("item/started", item={"type": "webSearch", "query": "x"}); on("item/completed", item={"type": "webSearch", "query": "x"})
            on("item/completed", item={"type": "reasoning"})
            on("item/completed", item={"type": "agentMessage", "text": json.dumps({"turn": talks[t], "heard": asked}, ensure_ascii=False)})
            on("thread/tokenUsage/updated", tokenUsage={"last": {"inputTokens": 100, "outputTokens": 20}, "total": {"inputTokens": 100 * talks[t], "outputTokens": 20 * talks[t]}})
            end("completed")
        else: say(id=m["id"], result={})
    sys.exit()
if "nostart" in state: print("Please sign in with: agy login", file=sys.stderr); sys.exit(1)
say(event="init", conversation_id=str(uuid.uuid4()))
turn = 0
for line in sys.stdin.buffer:
    asked = json.loads(line)["message"]["content"]; turn += 1
    note(asked=asked)
    def tool(name, **given): say(step_update={"step_type": "tool", "state": "ACTIVE", "tool_info": {"name": name, "parameters": given}})
    if "TOOL" in asked: tool("run_command", CommandLine="dir"); time.sleep(30)
    if "The clip: " in asked:
        clip = asked.split("The clip: ")[1]
        tool("read_file", Path=os.path.join(os.path.dirname(clip), "other.txt") if "STRAY" in asked else clip)
        if "STRAY" in asked: time.sleep(30)
        asked = str(os.path.getsize(clip))
    bad = "QUOTA" in asked
    say(event="result", result={"status": "ERROR" if bad else "SUCCESS", "error": "RESOURCE_EXHAUSTED: quota reached, resets in 3h" if bad else None,
                                "response": "" if bad else json.dumps({"turn": turn, "heard": asked}, ensure_ascii=False),
                                "usage": {"input_tokens": 100 * turn, "cache_read_tokens": 0, "output_tokens": 10 * turn}})
'''
SCHEMA = {"type": "json_schema", "json_schema": {"name": "lines", "schema": {"type": "object"}}}


@pytest.fixture
def tools(monkeypatch, tmp_path):
    """Puts the double in the place of both programs. Gives back what it was asked."""
    program, record = tmp_path / "double.py", tmp_path / "record.jsonl"
    program.write_text(DOUBLE, "utf-8")
    real, started = asyncio.create_subprocess_exec, []

    async def start(exe, *args, **more):
        assert exe in cli.TOOLS, "a test must not start the real program"
        started.append(args[0])
        return await real(sys.executable, "-X", "utf8", str(program), exe, str(record), *args, **more)

    monkeypatch.setattr(cli.asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(cli, "find", lambda name: name)
    monkeypatch.setattr(cli, "FOLDER", tmp_path / "cli")
    monkeypatch.setattr(cli, "POOL", cli.Pool())
    monkeypatch.setattr(cli, "_offered", {})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-to-be-used")
    monkeypatch.setenv("GEMINI_API_KEY", "not-to-be-used")

    def seen(what="asked"):
        rows = [json.loads(x) for x in record.read_text("utf-8").splitlines()] if record.exists() else []
        return started if what == "started" else [r[what] for r in rows if what in r]

    return seen


def closing(work):
    """Runs it, and ends the processes that wait for more."""
    async def all_():
        try:
            return await work()
        finally:
            await cli.POOL.close()

    return go(all_())


@pytest.mark.parametrize("name", cli.TOOLS)
def test_a_question_is_answered_without_any_key(tools, name):
    usage = Usage()
    said = closing(lambda: cli.ask(name, usage, "gpt-6-luna", "译成中文", "1. 新曲", SCHEMA))
    assert "新曲" in json.loads(said)["heard"]
    assert not any(tools("keys")), "with a key around, the API would be charged"
    assert (usage.tokens_in, usage.tokens_out) == ((100, 20) if name == "codex" else (100, 10))


def test_codex_runs_once_and_may_do_nothing_but_answer(tools):
    usage = Usage()

    async def work():
        first = [json.loads(await cli.ask("codex", usage, "gpt-6-luna", "译成中文", f"第{i}批 ALLOW", SCHEMA))["turn"] for i in range(3)]
        return first, json.loads(await cli.ask("codex", usage, "gpt-6-luna", "整理名词", "一", SCHEMA))["turn"]

    assert closing(work) == ([1, 2, 3], 1), "the same task goes on in its conversation, another one gets its own"
    assert tools("started") == ["app-server"] and usage.tokens_in == 400
    args, begun = next(a for a in tools("args")), [p for what, p in tools("call") if what == "thread/start"]
    assert "shell_tool" in args and "agents.enabled=false" in args
    assert all((p["sandbox"], p["approvalPolicy"], p["ephemeral"]) == ("read-only", "never", True) for p in begun)
    assert begun[0]["baseInstructions"].endswith("译成中文") and len(begun) == 2
    assert all(a["error"] for a in tools("allowed")), "whatever it asks for is refused"


def test_a_conversation_ends_when_what_it_carries_along_costs_more_than_a_new_one():
    talk, turns = cli.Talk(("m", "s", "k"), "t"), 0
    while not talk.dear:
        turns += 1
        talk.turns = turns
        talk.count({"inputTokens": 8000 + 400 * (turns - 1), "outputTokens": 80})
    assert 15 < turns < 30
    short = cli.Talk(("m", "s", "k"), "t")
    for short.turns in range(1, 15):
        short.count({"inputTokens": 8000 + 1600 * (short.turns - 1), "outputTokens": 400})
        if short.dear:
            break
    assert 6 < short.turns < 14


def test_a_conversation_knows_what_it_was_told(tools):
    had = []

    def order(seen):
        had.append(set(seen))
        seen.add(f"line {len(had)}")
        return "x"

    async def work():
        for system in ("译", "译", "别的"):
            await cli.ask("codex", Usage(), "gpt-6-luna", system, order, SCHEMA)

    closing(work)
    assert had == [set(), {"line 1"}, set()]


def test_a_conversation_with_codex_is_forgotten_when_it_is_long_or_went_wrong(tools, monkeypatch):
    monkeypatch.setattr(cli, "LONG", 2)

    async def work():
        out = [json.loads(await cli.ask("codex", Usage(), "gpt-6-luna", "译", str(i), SCHEMA))["turn"] for i in range(3)]
        with pytest.raises(EngineError):
            await cli.ask("codex", Usage(), "gpt-6-luna", "译", "TOOL", SCHEMA)
        out.append(json.loads(await cli.ask("codex", Usage(), "gpt-6-luna", "译", "x", SCHEMA))["turn"])
        await asyncio.sleep(0.1)
        return out

    assert closing(work) == [1, 2, 1, 1]
    told = [what for what, _ in tools("call")]
    assert told.count("thread/unsubscribe") == 1 and tools("started") == ["app-server"] * 2, "what used a tool is not asked again"


def test_codex_begins_anew_after_it_has_gone(tools):
    async def work():
        with pytest.raises(EngineError, match="stream disconnected"):
            await cli.ask("codex", Usage(), "gpt-6-luna", "译", "GONE", SCHEMA)
        return json.loads(await cli.ask("codex", Usage(), "gpt-6-luna", "译", "一", SCHEMA))["turn"]

    assert closing(work) == 1 and tools("started") == ["app-server"] * 2


def test_codex_hears_a_clip_as_a_file(tools, tmp_path):
    usage = Usage()
    said = closing(lambda: cli.hear("codex", usage, "gpt-6.3-astra", b"x" * 321, 12.0, "write down", "Now."))
    assert json.loads(said)["heard"] == "321 Now." and usage.close_seconds == 12.0
    assert not list((tmp_path / "cli" / "ears").glob("*.wav"))


def test_an_old_codex_is_told_what_to_do_in_a_file_and_may_do_nothing_else(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("DOUBLE", "old")
    closing(lambda: cli.ask("codex", Usage(), "gpt-6-luna", "译成中文", "1. 新曲", SCHEMA))
    args = next(a for a in tools("args") if a[0] == "exec")
    rules = next(a for a in args if a.startswith("model_instructions_file=")).split("=", 1)[1]
    assert open(rules, encoding="utf-8").read().endswith("译成中文")
    assert args[args.index("-s") + 1] == "read-only" and args[args.index("--web-search") + 1] == "disabled"
    assert {"--ephemeral", "--ignore-user-config"} <= set(args) and "shell_tool" in args


def test_antigravity_may_use_no_tool_for_translating(tools):
    closing(lambda: cli.ask("agy", Usage(), "gemini-helium", "译成中文", "1. 新曲", SCHEMA))
    args = next(a for a in tools("args") if "--settings" in a)
    rules = json.load(open(args[args.index("--settings") + 1], encoding="utf-8"))
    assert rules["toolPermission"] == "strict" and not rules["permissions"]["allow"]
    assert {"command(*)", "write_file(*)", "read_file(*)", "read_url(*)"} <= set(rules["permissions"]["deny"])
    assert args[args.index("--model") + 1] == "gemini-helium-low"


def test_antigravity_is_asked_again_in_the_same_conversation(tools):
    usage = Usage()

    async def work():
        return [json.loads(await cli.ask("agy", usage, "gemini-helium", "译成中文", f"第{i}批", SCHEMA)) for i in range(3)]

    assert [r["turn"] for r in closing(work)] == [1, 2, 3]
    first, second, _ = tools()
    assert "译成中文" in first and "译成中文" not in second, "it knows by then what is wanted"
    assert usage.tokens_in == 300, "it reports the sum of the conversation, which must not be added up again"


def test_another_task_gets_a_conversation_of_its_own(tools):
    async def work():
        await cli.ask("agy", Usage(), "gemini-helium", "译成中文", "一", SCHEMA)
        return json.loads(await cli.ask("agy", Usage(), "gemini-helium", "整理名词", "二", SCHEMA))

    assert closing(work)["turn"] == 1


def test_a_conversation_does_not_grow_without_end(tools, monkeypatch):
    monkeypatch.setattr(cli, "TURNS", 2)

    async def work():
        return [json.loads(await cli.ask("agy", Usage(), "gemini-helium", "译", str(i), SCHEMA))["turn"] for i in range(5)]

    assert closing(work) == [1, 2, 1, 2, 1]


@pytest.mark.parametrize("name", cli.TOOLS)
def test_using_a_tool_ends_it_at_once(tools, name):
    """What is said in a stream could be meant as an order to the program."""
    async def work():
        with pytest.raises(EngineError, match="未授权工具调用"):
            await asyncio.wait_for(cli.ask(name, Usage(), "gpt-6-luna", "译", "TOOL", SCHEMA), 10)
        assert not cli.POOL.busy

    closing(work)


def test_only_the_clip_may_be_opened_for_hearing(tools, tmp_path):
    usage = Usage()

    async def work():
        size = json.loads(await cli.hear("agy", usage, "gemini-helium", b"x" * 321, 12.0, "write down", "Now."))["heard"]
        with pytest.raises(EngineError, match="未授权工具调用"):
            await asyncio.wait_for(cli.hear("agy", Usage(), "gemini-helium", b"x", 1.0, "write down", "STRAY"), 10)
        return size

    assert closing(work) == "321"
    assert usage.close_seconds == 12.0
    assert not list((tmp_path / "cli" / "ears").glob("*.wav")), "no sound stays behind"


def test_looking_for_an_earlier_clip_is_no_reason_to_stop(tools):
    """In a long conversation it does that now and then. The clip is gone by then, so nothing comes of it."""
    ears = cli.FOLDER / "ears"
    step = lambda name, path: {"tool_info": {"name": name, "parameters": {"Path": str(path)}}}  # noqa: E731
    now, before = ears / f"{'a' * 32}.wav", ears / f"{'b' * 32}.wav"
    assert cli._opens(step("read_file", now), now) and cli._opens(step("read_file", before.name), now)
    for name, path in (("read_file", ears / ".." / before.name), ("read_file", ears / "notes.txt"), ("run_command", now), ("read_file", "")):
        assert not cli._opens(step(name, path), now)
    assert not cli._opens(step("read_file", now), None)


@pytest.mark.parametrize("name, word, says", [("codex", "QUOTA", "额度已耗尽，17:30 恢复"), ("agy", "QUOTA", "额度已耗尽，"),
                                              ("codex", "MODEL", "当前模型不可用"), ("codex", "GONE", "无响应（stream disconnected")])
def test_what_went_wrong_is_said_plainly(tools, name, word, says):
    async def work():
        with pytest.raises(EngineError) as e:
            await cli.ask(name, Usage(), "gpt-6-luna", "译", word, SCHEMA)
        return e.value

    error = closing(work)
    assert says in str(error)
    assert error.fatal == (word != "GONE")


@pytest.mark.parametrize("said, when", [
    ("You've hit your usage limit. Try again at 7:23 AM.", "7:23"), ("Try again at 12:05 AM.", "0:05"), ("try again at Jan 6th, 2027 6:10 PM.", "1 月 6 日 18:10"),
    ("quota reached, resets in 3h", "9:30"), ("Resets in 167h48m7s", "1 月 6 日 6:18"), ("resets in 2 days 4 hours", "1 月 1 日 10:30"),
    ("resets in 45m10s.", "7:15"), ("available in a while; sorry", "a while"), ("quota reached", "")])
def test_when_a_quota_comes_back_is_written_as_people_do(said, when):
    assert cli._when(said, datetime(2026, 12, 30, 6, 30)) == when


def test_somebody_who_is_not_signed_in_is_told_so(tools, monkeypatch):
    monkeypatch.setenv("DOUBLE", "out nostart")

    async def work():
        for asked in (cli.warm("codex", "gpt-6-luna"), cli.ask("agy", Usage(), "gemini-helium", "译", "一", SCHEMA)):
            with pytest.raises(EngineError, match="登录"):
                await asked

    closing(work)


@pytest.mark.parametrize("state", ["", "old"])
def test_no_answer_does_not_hold_up_the_subtitles(tools, state, monkeypatch):
    monkeypatch.setenv("DOUBLE", state)

    async def work():
        with pytest.raises(EngineError, match="响应超时"):
            await cli._in_time("codex", cli._codex(Usage(), "gpt-6-luna", "译", "SLOW", SCHEMA, False, True), 3)
        await asyncio.sleep(0.2)
        if state:
            assert not cli.POOL.busy
        else:
            assert not cli.POOL.server.talks and "turn/interrupt" in [what for what, _ in tools("call")]

    closing(work)


def test_codex_as_a_server_ends_by_itself_when_nobody_asks(tools, monkeypatch):
    monkeypatch.setattr(cli, "IDLE", -1)

    async def work():
        await cli.ask("codex", Usage(), "gpt-6-luna", "译", "一", SCHEMA)
        await asyncio.sleep(0.3)
        assert not cli.POOL.busy

    closing(work)


def test_the_next_process_of_an_old_codex_is_started_ahead_and_none_stays_behind(tools, monkeypatch):
    monkeypatch.setenv("DOUBLE", "old")

    async def work():
        await cli.ask("codex", Usage(), "gpt-6-luna", "译", "一", SCHEMA)
        for _ in range(50):
            if cli.POOL.idle:
                break
            await asyncio.sleep(0.1)
        waiting = list(cli.POOL.idle)
        await cli.ask("codex", Usage(), "gpt-6-luna", "译", "二", SCHEMA)
        await asyncio.sleep(0.3)
        return waiting

    waiting = closing(work)
    assert len(waiting) == 1 and not waiting[0].alive
    assert tools("started").count("exec") == 3, "one for each question, and one that waits"


def test_a_process_that_is_not_needed_ends_by_itself(tools, monkeypatch):
    monkeypatch.setattr(cli, "REST", -1)

    async def work():
        await cli.ask("agy", Usage(), "gemini-helium", "译", "一", SCHEMA)
        await asyncio.sleep(0.3)
        assert not cli.POOL.idle

    closing(work)


def test_the_conversations_are_removed_from_the_viewers_list(tools, tmp_path):
    async def work():
        await cli.ask("agy", Usage(), "gemini-helium", "译", "一", SCHEMA)
        return (tmp_path / "cli" / cli.KEPT).read_text("utf-8").split()

    had = closing(work)
    assert len(had) == 1
    assert [a[-1] for a in tools("args") if a[0] == "conversations"] == had
    assert not (tmp_path / "cli" / cli.KEPT).read_text("utf-8")


def test_only_what_livesub_has_noted_is_removed(tools, tmp_path):
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli" / cli.KEPT).write_text("--all\nnot-an-id\n", "utf-8")
    go(cli.tidy())
    assert not [a for a in tools("args") if a[0] == "conversations"]


def test_the_account_is_not_passed_on(tools, monkeypatch):
    state = go(cli.look("codex"))
    assert state == {"installed": True, "signed": True, "version": "1.23.4", "note": ""}
    monkeypatch.setenv("DOUBLE", "key")
    assert "API Key" in go(cli.look("codex"))["note"], "this sign-in is charged like the API"
    monkeypatch.setenv("DOUBLE", "out")
    assert not go(cli.look("agy"))["signed"]
    monkeypatch.setattr(cli, "find", lambda name: "")
    assert not go(cli.look("agy"))["installed"]


def test_the_accounts_say_which_models_they_have(tools):
    async def both():
        out = [await cli.models(x) for x in ("agy", "codex", "codex")], [await cli.dearest(x) for x in ("agy", "codex")]
        await cli.POOL.close()
        return out

    (agy, codex, _), dearest = go(both())
    assert [(m.name, m.hears, m.efforts) for m in agy] == [("gemini-4-hydrogen", True, ("low",)), ("gemini-helium", True, ("low", "medium", "high", "xhigh")), ("other-1", False, ())]
    assert [(m.name, m.hears) for m in codex] == [("gpt-7-luna", False), ("gpt-7-astra", True), ("gpt-6-astra", False)], "what came out later is there by itself"
    assert [m.name for m in dearest] == ["gemini-helium", "gpt-7-astra"]
    assert tools("args").count(["models"]) == 1 and sum(x[0] == "model/list" for x in tools("call")) == 1, "asked once in a while"
    assert cli.offered("codex", "gpt-7-luna").effort("low") == "medium" and cli.offered("codex", "never seen").effort("low") == "low"
    assert cli._slug("gemini-4-hydrogen", True) == "gemini-4-hydrogen-low" and cli._slug("other-1", True) == "other-1" and cli._slug("gemini-9", False) == "gemini-9-low"


def test_an_old_codex_says_it_in_a_file(tools, monkeypatch, tmp_path):
    monkeypatch.setenv("DOUBLE", "old")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    with pytest.raises(EngineError):
        go(cli.models("codex"))
    rows = [{"slug": "gpt-7", "input_modalities": ["audio"], "supported_reasoning_levels": [{"effort": "low"}]}, {"slug": "secret", "visibility": "hide"}]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": rows}), "utf-8")
    assert go(cli.models("codex")) == [cli.Model("gpt-7", True, ("low",))]


def test_a_topic_may_be_looked_up_on_the_web(tools):
    seen = []

    async def play():
        found = await cli.research("codex", "gpt-7-astra", "max", "rules", "LOOKUP this", SCHEMA, 20, seen.append)
        with pytest.raises(EngineError, match="未授权工具调用"):
            await cli.research("codex", "gpt-7-astra", "max", "rules", "TOOL", SCHEMA, 20)
        with pytest.raises(EngineError, match="未授权工具调用"):  # a translation may not
            await cli.ask("codex", Usage(), "gpt-7-astra", "rules", "LOOKUP this", SCHEMA)
        other = await cli.research("agy", "gemini-helium", "medium", "rules", "a topic", SCHEMA, 20)
        left = len(cli.POOL.busy)
        await cli.POOL.close()
        return found, other, left

    found, other, left = go(play())
    assert json.loads(found)["heard"] == "LOOKUP this" and "a topic" in other and not left and seen[-1] == 1
    servers = [x for x in tools("args") if x[0] == "app-server"]
    assert [any('web_search="live"' in x for x in a) for a in servers] == [True, True, False]
    assert next(x[1]["effort"] for x in tools("call") if x[0] == "turn/start") == "max"
    assert any("gemini-helium-medium" in x for x in tools("args"))


@pytest.mark.parametrize("model", ["", "--help", "x; dir", "a b"])
def test_a_model_name_cannot_be_an_option(tools, model):
    with pytest.raises(EngineError, match="模型"):
        go(cli.ask("codex", Usage(), model, "译", "一", SCHEMA))


@pytest.mark.parametrize("name", cli.TOOLS)
@pytest.mark.parametrize("install", [True, False])
def test_the_window_for_setting_up_uses_the_makers_own_commands(name, install):
    for windows in (True, False):
        script = cli._commands(name, install, windows)
        tool = cli.TOOLS[name]
        assert ((tool.windows if windows else tool.others) in script) == install
        assert re.search(r"(\$exe|\b%s) login\b" % name, script)
    assert all(re.fullmatch(r"(irm|curl -fsSL) https://(chatgpt\.com|antigravity\.google)/\S+ \| (iex|sh|bash)", x) for x in (tool.windows, tool.others))


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has PowerShell 5")
def test_powershell_can_read_what_the_window_runs(tmp_path):
    files = []
    for name in cli.TOOLS:
        for install in (True, False):
            files.append(tmp_path / f"{name}{install}.txt")
            files[-1].write_text(cli._commands(name, install, True), "utf-8")
    look = "; ".join(f"$e = $null; [void][Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText('{f}'), [ref]$null, [ref]$e); $e.Count" for f in files)
    out = subprocess.run(["powershell", "-NoProfile", "-Command", look], capture_output=True, text=True, timeout=60).stdout
    assert out.split() == ["0"] * 4


def test_the_way_to_the_programs_leads_past_the_start_of_chrome(monkeypatch, tmp_path):
    """Installed a minute ago: the running program does not have it on its path yet."""
    monkeypatch.setattr(cli, "folders_on_path", lambda: [])
    monkeypatch.setitem(cli.TOOLS, "agy", cli.TOOLS["agy"]._replace(homes=("%NOWHERE%/bin", str(tmp_path))))
    assert not cli.find("agy")
    exe = tmp_path / ("agy.exe" if sys.platform == "win32" else "agy")
    exe.write_bytes(b"")
    exe.chmod(0o755)
    assert cli.find("agy").lower() == str(exe).lower()


def test_both_count_as_models_that_understand_what_they_hear():
    assert listens("agy", "gemini-helium") and listens("codex", "gpt-6.3-astra") and not listens("openai", "gpt-transcribe")


def test_an_account_needs_no_key():
    cfg = Config()
    assert cfg.key("codex") == cfg.key("agy") == ""
