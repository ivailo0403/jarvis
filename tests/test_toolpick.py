"""The local brain sees only the tools that fit its window, and recovers when a request is too big."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from jarvis import toolpick
from jarvis.agent import TOO_BIG, Agent
from jarvis.brain import BrainError
from jarvis.brain.base import BrainReply, ToolCall, ToolSpec
from jarvis.brain.openai_compat import OpenAICompatBrain
from jarvis.config import DEFAULTS
from jarvis.memory.local import LocalMemory
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools.registry import Tool, params

OVER = ('Model server error 400: {"error":{"code":400,"message":"request (56012 tokens) exceeds the available context '
        'size (16384 tokens), try increasing it","type":"exceed_context_size_error","n_prompt_tokens":56012,"n_ctx":16384}}')


def plugin_tools(n=50):
    """Like Concat's plug-in: many tools with long descriptions and schemas."""
    return [Tool(f"concat__timeline_{i}", "Concat video editor: add, trim, split or move a clip on the project "
                 "timeline, set transitions, captions and audio levels. " * 3,
                 params([], **{f"p{j}": {"type": "string", "description": "a long parameter description " * 4}
                               for j in range(8)}),
                 lambda ctx, **a: "ok") for i in range(n)]


@pytest.fixture
def env(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS, memory=mem)
    guard = Guard(ctx, lambda s: False, tmp_path / "data" / "actions.jsonl")
    reg = build_registry(DEFAULTS)
    for t in plugin_tools():
        reg.add(t)
    return dict(ws=ws, mem=mem, ctx=ctx, guard=guard, reg=reg)


class Brain:
    name = "local"
    label = "local"

    def __init__(self, replies, window=16384):
        self.replies = list(replies)
        self.tools_seen: list[list[str]] = []
        self.msgs_seen: list[list[dict]] = []
        self.window = window

    def available(self):
        return True

    def context_size(self):
        return self.window

    def chat(self, messages, tools):
        self.tools_seen.append([t.name for t in tools])
        self.msgs_seen.append(messages)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def agent_with(env, local, cloud=None):
    return Agent(local, env["mem"], env["reg"], env["guard"], env["ctx"], DEFAULTS, cloud=cloud)


# ---------------- picking ----------------
def test_everything_is_shown_when_it_fits():
    specs = build_registry(DEFAULTS).specs()
    assert toolpick.pick(specs, "anything", budget=10 ** 7) == specs


def test_a_tight_window_keeps_the_core_and_what_the_request_needs(env):
    specs = env["reg"].specs()
    budget = toolpick.budget_for(16384)
    got = toolpick.pick(specs, "send an email to Petar with the offer", budget)
    names = [s.name for s in got]
    assert sum(map(toolpick.size, got)) <= budget < sum(map(toolpick.size, specs))
    assert {"open_app", "browser_open", "write_file"} <= set(names)
    assert {"mail_send", "make_offer", "contacts"} <= set(names)
    assert not any("__" in n for n in names)  # plug-ins that don't match stay out
    steady = [s.name for s in toolpick.pick(specs, "", budget)]  # what the warm-up reads
    assert names[:len(steady)] == steady  # same start every time: llama-server reuses it
    other = [s.name for s in toolpick.pick(specs, "what's the weather", budget)]
    assert other[:len(steady)] == steady


def test_plugin_tools_come_when_the_request_is_about_them(env):
    got = [s.name for s in toolpick.pick(env["reg"].specs(), "trim the clip on the timeline and add captions",
                                         toolpick.budget_for(16384))]
    assert any(n.startswith("concat__") for n in got)


def test_words_people_say_find_the_tools_that_use_other_words():
    specs = build_registry(DEFAULTS).specs()
    core = sum(toolpick.size(s) for s in specs if s.name in toolpick.CORE)
    for ask, tool in [("how did the shop do this week", "shop_report"), ("what's the forecast", "weather"),
                      ("ring my mum", "phone_call"), ("text Maria on whatsapp", "send_whatsapp")]:
        got = [s.name for s in toolpick.pick(specs, ask, core + 2500)]
        assert tool in got, ask


# ---------------- the agent ----------------
def test_local_brain_gets_a_fitting_list_and_claude_gets_all(env):
    local = Brain([BrainReply("Hello, sir.")])
    cloud = Brain([BrainReply("Hello from Claude.")], window=10 ** 6)
    cloud.label = "Claude"
    agent = agent_with(env, local, cloud)
    agent.ask("hello")
    total = len(env["reg"].specs())
    assert len(local.tools_seen[0]) < total
    agent.mode = "claude"
    agent.ask("hello again")
    assert len(cloud.tools_seen[0]) == total


def test_follow_up_still_sees_the_tools_of_the_last_question(env):
    local = Brain([BrainReply("", [ToolCall("1", "concat__timeline_7", {})]), BrainReply("Trimmed."),
                   BrainReply("Which one, sir?")])
    agent = agent_with(env, local)
    agent.ask("trim the clip on the timeline")
    agent.ask("and the other one")
    assert "concat__timeline_7" in local.tools_seen[-1]


def test_too_big_is_sent_again_smaller_with_only_this_question(env):
    local = Brain([BrainReply("Hi."), BrainError(OVER), BrainReply("Hello again, sir.")])
    agent = agent_with(env, local)
    agent.ask("hello")
    assert agent.ask("hi there, how are you") == "Hello again, sir."
    first, retry = local.tools_seen[1], local.tools_seen[2]
    assert len(retry) < len(first)
    assert [m["role"] for m in local.msgs_seen[2]][:2] == ["system", "user"]
    assert "hi there, how are you" in local.msgs_seen[2][1]["content"]  # the older question was left out


def test_still_too_big_says_so_plainly_in_local_mode(env):
    local = Brain([BrainError(OVER), BrainError(OVER)])
    agent = agent_with(env, local)
    assert agent.ask("hello") == TOO_BIG


def test_still_too_big_goes_to_claude_in_auto_mode(env):
    local = Brain([BrainError(OVER), BrainError(OVER)])
    cloud = Brain([BrainReply("Claude here.")], window=10 ** 6)
    cloud.label = "Claude"
    agent = agent_with(env, local, cloud)
    agent.mode = "auto"
    assert agent.ask("hello") == "Claude here."


def test_more_tools_adds_what_the_model_asks_for(env):
    local = Brain([BrainReply("", [ToolCall("1", "more_tools", {"what": "edit captions on the video timeline"})]),
                   BrainReply("Got them.")])
    agent = agent_with(env, local)
    agent.ask("hello")
    assert not any(n.startswith("concat__") for n in local.tools_seen[0])
    assert any(n.startswith("concat__") for n in local.tools_seen[1])


# ---------------- the window ----------------
def test_llama_server_window_from_props_and_from_its_error():
    def handler(req: httpx.Request):
        if req.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 32768}})
        return httpx.Response(400, text=OVER.split(": ", 1)[1])

    b = OpenAICompatBrain("http://127.0.0.1:8080/v1")
    b._http = httpx.Client(transport=httpx.MockTransport(handler))
    assert b.context_size() == 32768
    with pytest.raises(BrainError):
        b.chat([{"role": "user", "content": "hi"}], [ToolSpec("t", "d", {"type": "object", "properties": {}})])
    assert b.context_size() == 16384  # the server's own word wins


def test_window_falls_back_to_the_config_when_the_server_is_quiet():
    def handler(req):
        raise httpx.ConnectError("down")

    b = OpenAICompatBrain("http://127.0.0.1:8080/v1", options={"num_ctx": 12288})
    b._http = httpx.Client(transport=httpx.MockTransport(handler))
    assert b.context_size() == 12288


def test_warm_up_reads_the_steady_start_and_knows_when_it_is_out_of_date(env):
    local = Brain([BrainReply("Hello again, sir.")])
    warmed = []
    local.warm = lambda messages, tools: warmed.append((messages[0]["content"], [t.name for t in tools])) or True
    agent = agent_with(env, local)
    agent.mode = "local"
    assert agent.warm_up() and agent.prefix_sig() == agent.warm_sig
    system, names = warmed[0]
    agent.ask("hi there, how are you")
    assert local.tools_seen[0][:len(names)] == names  # the request starts exactly where the warm-up did
    env["reg"].add(Tool("desktop__Snapshot", "See the window's controls.", params([]), lambda ctx: "ok"))
    assert agent.prefix_sig() != agent.warm_sig  # Windows-MCP joined late: its line changes the instructions


# ---------------- a steady list (the local model reuses what it read) ----------------
def test_a_follow_up_that_needs_nothing_new_gets_the_very_same_list(env):
    specs = env["reg"].specs()
    budget = toolpick.budget_for(16384)
    first = [s.name for s in toolpick.pick(specs, "send an email to Petar with the offer", budget)]
    again = [s.name for s in toolpick.pick(specs, "thanks, that's all", budget, earlier="send an email to Petar",
                                           current=first)]
    assert again == first


def test_new_needs_are_added_after_the_tools_already_there(env):
    env["reg"].add(Tool("barn__count_ferrets", "Count the ferrets in the barn.", params([]), lambda ctx: "7"))
    specs = env["reg"].specs()
    budget = toolpick.budget_for(16384)
    first = [s.name for s in toolpick.pick(specs, "what's the weather tomorrow", budget)]
    later = [s.name for s in toolpick.pick(specs, "count the ferrets in the barn", budget, current=first)]
    assert later[:len(first)] == first  # the old list is still the start of the new one
    assert later[len(first):] == ["barn__count_ferrets"]


def test_without_room_old_extras_make_way_but_the_steady_start_stays(env):
    specs = env["reg"].specs()
    budget = toolpick.budget_for(16384)
    steady = [s.name for s in toolpick.pick(specs, "", budget)]
    first = [s.name for s in toolpick.pick(specs, "what's the weather tomorrow", budget)]
    later = toolpick.pick(specs, "trim the clip on the timeline and add captions", budget, current=first)
    names = [s.name for s in later]
    assert names[:len(steady)] == steady and sum(map(toolpick.size, later)) <= budget
    assert any(n.startswith("concat__") for n in names)


def test_the_steady_start_stays_when_a_plug_in_joins_late():
    reg = build_registry(DEFAULTS)
    budget = toolpick.budget_for(16384)
    before = [s.name for s in toolpick.pick(reg.specs(), "", budget)]
    for t in plugin_tools():
        reg.add(t)
    steady = [s.name for s in toolpick.pick(reg.specs(), "", budget)]
    assert before[:len(steady)] == steady  # the plug-ins came after, nothing moved


def test_weak_matches_stay_out(env):
    specs = env["reg"].specs()
    budget = toolpick.budget_for(16384)
    steady = [s.name for s in toolpick.pick(specs, "", budget)]
    got = [s.name for s in toolpick.pick(specs, "what time is it", budget)]
    assert got == steady  # get_time is in the core; nothing else is worth changing the list for


def test_the_agent_keeps_its_list_between_questions(env):
    local = Brain([BrainReply("Of course, sir. What should the email say?"), BrainReply("Very good, sir.")])
    agent = agent_with(env, local)
    agent.ask("I need to email Petar about the offer")
    agent.ask("thanks")
    assert "mail_send" in local.tools_seen[0]
    assert local.tools_seen[1] == local.tools_seen[0]
