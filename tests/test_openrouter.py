"""OpenRouter as a cloud brain: the request it sends, what it makes of the answers and errors, how the Brain
switch moves between it and Claude, and where its key lives. A stand-in answers in OpenRouter's place: no
key, no network, nothing paid."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from jarvis import usage as U
from jarvis.agent import Agent
from jarvis.brain import build_openrouter
from jarvis.brain.base import BrainError, BrainReply, ToolCall, ToolSpec
from jarvis.brain.openrouter import MODELS, PROBE, OpenRouterBrain, Refused, more_models
from jarvis.config import DEFAULTS
from jarvis.memory.local import LocalMemory
from jarvis.tools import Guard, ToolContext, build_registry

KEY = "sk-or-v1-" + "t" * 48  # made up; shaped like a real one
FLASH, PRO, KIMI = "deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4-pro-0813", "moonshotai/kimi-k3.1-pro"
CLAUDE_VIA_ROUTER = "anthropic/claude-sonnet-5.5"
LOOKUP = ToolSpec("lookup", "Look something up.", {"type": "object", "properties": {"q": {"type": "string"}}})
THOUGHT = [{"type": "reasoning.text", "text": "They want the note.", "signature": "sig-1"}]


def answer(text="", calls=(), reasoning=None, cost=0.0004, prompt=1200, cached=1000, out=30, finish=None):
    msg: dict = {"role": "assistant", "content": text}
    if calls:
        msg["tool_calls"] = [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                             for cid, name, args in calls]
    if reasoning:
        msg["reasoning_details"] = reasoning
    return {"id": "gen-1", "model": "whatever/the-provider-calls-it",
            "choices": [{"message": msg, "finish_reason": finish or ("tool_calls" if calls else "stop")}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": out, "cost": cost,
                      "prompt_tokens_details": {"cached_tokens": cached}}}


def failure(status, message, **more):
    return status, {"error": {"code": status, "message": message, **more}}


class Stand:
    """OpenRouter's side: hands out the scripted answers in order and keeps every request it was sent."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        status, body = a if isinstance(a, tuple) else (200, a)
        return httpx.Response(status, json=body)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests if r.method == "POST"]


def brain_with(tmp_path, *answers, key=KEY, **kw):
    stand = Stand(*answers)
    key_file = tmp_path / "data" / "openrouter.key"
    if key:
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text(key + "\n", encoding="utf-8")
    brain = OpenRouterBrain(key_file=key_file, transport=httpx.MockTransport(stand), **kw)
    brain._sleep = lambda seconds: None
    return brain, stand


ASK = [{"role": "system", "content": "sys"}, {"role": "user", "content": "what does the note say?"}]


@pytest.fixture
def env(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS, memory=mem)
    guard = Guard(ctx, lambda summary: False, tmp_path / "data" / "actions.jsonl")
    return dict(ws=ws, mem=mem, ctx=ctx, guard=guard, reg=build_registry(DEFAULTS), tmp=tmp_path)


def run(env, name, **args):
    return env["guard"].run(env["reg"].get(name), args)


class FakeBrain:
    name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def available(self):
        return True

    def chat(self, messages, tools):
        self.seen.append(messages)
        return self.replies.pop(0)


class FakeCloud(FakeBrain):
    """The direct Claude brain's place."""

    name = "claude"
    label = "Claude Opus 5.5"
    model = "claude-opus-5-5"


# ---------------- the request and the answer ----------------
def test_the_three_ready_made_choices_and_what_each_can_do():
    assert list(MODELS) == [FLASH, PRO, KIMI]
    assert MODELS[FLASH]["vision"] and not MODELS[PRO]["vision"] and MODELS[KIMI]["vision"]
    b = OpenRouterBrain()
    assert b.model == FLASH and b.label == "DeepSeek V4.1 Flash" and b.vision
    b.model = PRO
    assert b.label == "DeepSeek V4 Pro" and not b.vision
    assert OpenRouterBrain(model="no/such-model").model == FLASH
    assert [c["provider"] for c in b.choices()] == ["openrouter"] * 3


def test_request_shape_and_reply(tmp_path):
    brain, stand = brain_with(tmp_path, answer("It says hi."))
    reply = brain.chat(ASK, [LOOKUP])
    req = stand.requests[0]
    assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    # It says nothing about who is asking.
    assert not any(h.lower() in ("http-referer", "x-title", "x-openrouter-title") for h in req.headers)
    body = stand.bodies()[0]
    assert body["model"] == FLASH and body["messages"] == ASK and body["stream"] is False
    assert body["max_tokens"] == 16000 and body["reasoning"] == {"effort": "low"}
    assert "temperature" not in body and "cache_control" not in body and "provider" not in body
    assert body["tools"] == [{"type": "function", "function": {"name": "lookup", "description": "Look something up.",
                                                               "parameters": LOOKUP.parameters}}]
    assert reply.text == "It says hi." and reply.tool_calls == [] and reply.extra is None
    assert reply.usage == {"model": FLASH, "cloud": True, "in": 200, "out": 30, "cache_read": 1000, "cache_write": 0,
                           "cost": 0.0004}


def test_each_model_thinks_as_hard_as_it_should_and_claude_is_asked_to_cache(tmp_path):
    brain, stand = brain_with(tmp_path, answer("a"), answer("b"), answer("c"), answer("d"),
                              provider={"data_collection": "deny"}, max_tokens=4000)
    brain.model = PRO
    brain.chat(ASK, [])
    brain.model = CLAUDE_VIA_ROUTER  # one listed in config.yaml: Claude through OpenRouter is asked to cache
    brain.chat(ASK, [])
    brain.think = True  # the agent does this for one call when the last steps got nowhere
    brain.chat(ASK, [])
    brain.think, brain.effort = False, "high"  # config: one effort for every model
    brain.model = FLASH
    brain.chat(ASK, [])
    pro, claude, stuck, forced = stand.bodies()
    assert pro["reasoning"] == {"effort": "medium"} and "cache_control" not in pro and "tools" not in pro
    assert claude["reasoning"] == {"effort": "medium"} and claude["cache_control"] == {"type": "ephemeral"}
    assert stuck["reasoning"] == {"effort": "high"} and forced["reasoning"] == {"effort": "high"}
    assert all(b["provider"] == {"data_collection": "deny"} and b["max_tokens"] == 4000 for b in (pro, claude, stuck, forced))


def test_no_more_than_128_tools_go_in_one_request(tmp_path):
    brain, stand = brain_with(tmp_path, answer("ok"))
    brain.chat(ASK, [ToolSpec(f"t{i}", "x", {"type": "object", "properties": {}}) for i in range(140)])
    assert len(stand.bodies()[0]["tools"]) == 128


def test_a_picture_reaches_a_model_that_sees_and_is_named_to_one_that_does_not(tmp_path):
    shot = {"media_type": "image/png", "data": "QUJD"}
    msgs = [*ASK, {"role": "assistant", "content": "", "tool_calls": [ToolCall("c1", "screenshot", {})]},
            {"role": "tool", "name": "screenshot", "tool_call_id": "c1", "content": "Took it.", "image": shot}]
    brain, stand = brain_with(tmp_path, answer("a"), answer("b"))
    brain.chat(msgs, [])
    brain.model = PRO
    brain.chat(msgs, [])
    seeing, blind = stand.bodies()
    assert seeing["messages"][-1]["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    assert blind["messages"][-1]["role"] == "tool" and "can't see pictures" in blind["messages"][-1]["content"]


# ---------------- the reasoning that comes with a tool call ----------------
def tool_round(reply: BrainReply, result="hi") -> list[dict]:
    step = {"role": "assistant", "content": reply.text, "tool_calls": reply.tool_calls}
    if reply.extra:
        step["extra"] = reply.extra
    return [*ASK, step, {"role": "tool", "name": "lookup", "tool_call_id": reply.tool_calls[0].id, "content": result}]


def test_reasoning_goes_back_to_the_model_that_gave_it_and_to_no_other(tmp_path):
    brain, stand = brain_with(tmp_path, answer("", [("c1", "lookup", {"q": "note"})], reasoning=THOUGHT),
                              answer("It says hi."), answer("It says hi."))
    first = brain.chat(ASK, [LOOKUP])
    assert first.tool_calls == [ToolCall("c1", "lookup", {"q": "note"})]
    assert first.extra == {"openrouter": {"model": FLASH, "reasoning_details": THOUGHT}}
    msgs = tool_round(first)
    brain.chat(msgs, [LOOKUP])
    brain.model = PRO  # switched mid-conversation: another model's reasoning means nothing to this one
    brain.chat(msgs, [LOOKUP])
    same, other = stand.bodies()[1:]
    assert same["messages"][2] == {"role": "assistant", "content": "", "reasoning_details": THOUGHT,
                                   "tool_calls": [{"id": "c1", "type": "function",
                                                   "function": {"name": "lookup", "arguments": '{"q": "note"}'}}]}
    assert same["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "hi"}
    assert "reasoning_details" not in other["messages"][2]


def test_plain_text_reasoning_is_handed_back_where_a_provider_gives_only_that(tmp_path):
    first = answer("", [("c1", "lookup", {"q": "note"})])
    first["choices"][0]["message"]["reasoning"] = "They want the note."
    brain, stand = brain_with(tmp_path, first, answer("It says hi."), answer("Hello."))
    reply = brain.chat(ASK, [LOOKUP])
    assert reply.extra == {"openrouter": {"model": FLASH, "reasoning": "They want the note."}}
    brain.chat(tool_round(reply), [LOOKUP])
    assert stand.bodies()[1]["messages"][2]["reasoning"] == "They want the note."
    last = answer("Hello.")  # a final answer's reasoning is not kept: nothing asks for it back
    last["choices"][0]["message"]["reasoning"] = "Just greet."
    stand.answers[:] = [last]
    assert brain.chat(ASK, []).extra is None


def test_reasoning_a_provider_refuses_is_left_out_and_the_request_sent_again(tmp_path):
    refuse = failure(400, "Provider returned error", metadata={"raw": "thinking block does not match"})
    brain, stand = brain_with(tmp_path, answer("", [("c1", "lookup", {"q": "note"})], reasoning=THOUGHT),
                              refuse, answer("It says hi."))
    msgs = tool_round(brain.chat(ASK, [LOOKUP]))
    assert brain.chat(msgs, [LOOKUP]).text == "It says hi."
    with_it, without = stand.bodies()[1:]
    assert "reasoning_details" in with_it["messages"][2] and "reasoning_details" not in without["messages"][2]
    # After three such refusals it stops trying for that model: one request a round again.
    stand.answers += [refuse, answer("a"), refuse, answer("b"), answer("c")]
    for _ in range(3):
        brain.chat(msgs, [LOOKUP])
    assert len(stand.bodies()) == 8 and "reasoning_details" not in stand.bodies()[-1]["messages"][2]


def test_a_400_about_something_else_is_not_tried_twice(tmp_path):
    brain, stand = brain_with(tmp_path, failure(400, "tools: too many"))
    with pytest.raises(Refused, match="OpenRouter error 400: tools: too many"):
        brain.chat(ASK, [LOOKUP])
    assert len(stand.requests) == 1


# ---------------- when it goes wrong ----------------
@pytest.mark.parametrize("status, message, says", [
    (401, "No auth credentials found", "refused the key"),
    (402, "Insufficient credits", "no credit left"),
    (403, "Key limit exceeded", "a spending limit or a guardrail"),
    (404, "No endpoints found matching your data policy.", "data policy. If it speaks of a data policy, allow"),
    (500, "Internal error", "OpenRouter error 500: Internal error"),
])
def test_errors_say_what_to_do_and_never_show_the_key(tmp_path, status, message, says):
    brain, stand = brain_with(tmp_path, failure(status, message))
    with pytest.raises(BrainError) as e:
        brain.chat(ASK, [])
    assert says in str(e.value) and KEY not in str(e.value) and e.value.status == status


def test_a_busy_provider_gets_one_more_try(tmp_path):
    brain, stand = brain_with(tmp_path, failure(429, "Rate limited"), answer("There."))
    assert brain.chat(ASK, []).text == "There." and len(stand.requests) == 2
    brain, stand = brain_with(tmp_path, failure(503, "Down"), failure(503, "Still down"))
    with pytest.raises(Refused, match="OpenRouter error 503: Still down"):
        brain.chat(ASK, [])
    assert len(stand.requests) == 2


def test_an_error_inside_an_accepted_answer_is_still_an_error(tmp_path):
    brain, _ = brain_with(tmp_path, {"error": {"code": 402, "message": "Insufficient credits"}})
    with pytest.raises(Refused, match="no credit left"):
        brain.chat(ASK, [])
    brain, _ = brain_with(tmp_path, {"choices": [{"error": {"code": 502, "message": "Provider disconnected"},
                                                   "message": {"role": "assistant", "content": ""}}]})
    with pytest.raises(Refused, match="Provider disconnected"):
        brain.chat(ASK, [])


def test_offline_an_answer_cut_short_and_a_declined_one(tmp_path):
    brain, _ = brain_with(tmp_path, httpx.ConnectError("no route"))
    with pytest.raises(BrainError, match="Can't reach OpenRouter"):
        brain.chat(ASK, [])
    brain, _ = brain_with(tmp_path, answer("", finish="length"))
    with pytest.raises(BrainError, match="max_tokens"):
        brain.chat(ASK, [])
    brain, _ = brain_with(tmp_path, answer("", finish="content_filter"))
    assert brain.chat(ASK, []).text == "DeepSeek V4.1 Flash declined to help with that one."


# ---------------- the key ----------------
def test_the_key_comes_from_the_file_or_the_environment_and_without_one_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    brain, stand = brain_with(tmp_path, answer("hi"), key="")
    assert not brain.available()
    with pytest.raises(BrainError, match="isn't connected"):
        brain.chat(ASK, [])
    assert stand.requests == []
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "e" * 48)
    assert brain.available()
    brain.chat(ASK, [])
    assert stand.requests[0].headers["authorization"] == "Bearer sk-or-v1-" + "e" * 48
    brain.key_file.parent.mkdir(parents=True, exist_ok=True)
    brain.key_file.write_text(KEY, encoding="utf-8")  # pasted on the dashboard later: used at once, and first
    stand.answers.append(answer("hi"))
    brain.chat(ASK, [])
    assert stand.requests[1].headers["authorization"] == f"Bearer {KEY}"


def test_asking_openrouter_about_the_key_is_free_and_gives_nothing_of_it_back(tmp_path):
    info = {"data": {"label": "sk-or-v1-ttt...ttt", "usage": 1.25, "limit": 10, "limit_remaining": 8.75}}
    brain, stand = brain_with(tmp_path, info, (401, {"error": {"code": 401, "message": "bad"}}), httpx.ConnectError("x"))
    ok = brain.account()
    assert stand.requests[0].method == "GET" and str(stand.requests[0].url) == "https://openrouter.ai/api/v1/key"
    assert ok == {"ok": True, "used": 1.25, "limit": 10.0, "left": 8.75,
                  "note": "OpenRouter accepts the key. $8.75 of this key's limit is left."}
    assert "sk-or" not in json.dumps(ok)
    assert brain.account()["ok"] is False and brain.account()["ok"] is None  # refused; couldn't ask
    nothing, stand = brain_with(tmp_path / "none", info, key="")
    assert nothing.account()["ok"] is False and stand.requests == []
    assert nothing.account("sk-or-v1-" + "n" * 48)["ok"] is True  # a key about to be saved is asked about first
    assert stand.requests[0].headers["authorization"] == "Bearer sk-or-v1-" + "n" * 48


def test_no_tool_can_read_the_key(env):
    key = env["ctx"].data_dir / "openrouter.key"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(KEY)
    assert run(env, "read_file", path=str(key)).startswith("BLOCKED")
    assert run(env, "delete_path", path=str(key)).startswith("BLOCKED")
    for cmd in (f'type "{key}"', "Get-Content data\\openrouter.key", "echo $env:OPENROUTER_API_KEY"):
        assert run(env, "run_shell", command=cmd).startswith("BLOCKED"), cmd


# ---------------- config ----------------
def test_more_models_can_be_listed_in_config(tmp_path):
    extra = more_models({"acme/big-one": "Big One", "acme/eyes": {"label": "Eyes", "vision": True, "effort": "loud"},
                         "typo-without-a-maker": "x"})
    assert extra == {"acme/big-one": {"label": "Big One", "about": "", "vision": False, "effort": "medium"},
                     "acme/eyes": {"label": "Eyes", "about": "", "vision": True, "effort": "medium"}}
    cfg = {"paths": {"data": str(tmp_path)}, "brain": {"openrouter": {
        "model": "acme/big-one", "tool_tokens": 10000, "effort": "high", "models": {"acme/big-one": "Big One"}}}}
    brain = build_openrouter(cfg)
    assert brain.model == "acme/big-one" and brain.label == "Big One" and list(brain.models)[:3] == [FLASH, PRO, KIMI]
    assert brain.key_file == tmp_path / "openrouter.key" and brain.tool_budget == 33000 and brain.effort == "high"
    assert build_openrouter({"brain": {"openrouter": {"enabled": False}}}) is None
    assert build_openrouter(DEFAULTS).model == FLASH  # on unless switched off; does nothing without a key


# ---------------- the Brain switch ----------------
class FakeRouter(FakeBrain):
    """OpenRouter's place in the agent: same switches as the real brain, scripted answers."""

    name = "openrouter"
    tool_budget = 10 ** 7
    tool_limit = 128
    not_connected = OpenRouterBrain.not_connected

    def __init__(self, replies, ready=True):
        super().__init__(replies)
        self.models = {k: dict(v) for k, v in MODELS.items()}
        self.model = FLASH
        self.ready = ready
        self.tools_seen: list[list[str]] = []

    label = property(lambda self: self.models[self.model]["label"])
    vision = property(lambda self: self.models[self.model]["vision"])

    def choices(self):
        return [{"id": k, "label": v["label"], "about": v["about"], "provider": "openrouter"} for k, v in self.models.items()]

    def available(self):
        return self.ready

    def chat(self, messages, tools):
        self.tools_seen.append([t.name for t in tools])
        return super().chat(messages, tools)


def routed(env, replies=(), local=(), cloud=None, ready=True):
    router = FakeRouter(replies, ready)
    brain = FakeBrain(local)
    agent = Agent(brain, env["mem"], env["reg"], env["guard"], env["ctx"], DEFAULTS, cloud=cloud, openrouter=router)
    return agent, router, brain


def test_picking_a_model_picks_whose_key_is_used_and_it_is_remembered(env):
    claude = FakeCloud([])
    agent, router, _ = routed(env, cloud=claude)
    info = agent.brain_info()
    assert info["cloud"] == {"model": "claude-opus-5-5", "label": "Claude Opus 5.5", "ready": True, "provider": "claude"}
    assert [m["id"] for m in info["models"]] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", FLASH, PRO, KIMI]
    assert info["keys"] == {"claude": True, "openrouter": True}

    info = agent.set_brain("cloud", PRO)  # "cloud" is the dashboard's word for the mode saved as "claude"
    assert agent.cloud is router and agent.mode == "claude"
    assert info["cloud"] == {"model": PRO, "label": "DeepSeek V4 Pro", "ready": True, "provider": "openrouter"}
    again, router2, _ = routed(env, cloud=FakeCloud([]))  # a restart
    assert again.cloud is router2 and router2.model == PRO and again.mode == "claude"

    info = agent.set_brain(model="claude-haiku-5-5")  # and back: the Claude brain was only set aside
    assert agent.cloud is claude and claude.model == "claude-haiku-5-5" and info["cloud"]["provider"] == "claude"
    assert router.model == PRO  # it keeps its own last pick
    with pytest.raises(ValueError, match="model must be one of"):
        agent.set_brain(model="gpt")
    with pytest.raises(ValueError, match="brain must be one of"):
        agent.set_brain("gpt", KIMI)
    assert agent.cloud is claude  # a refused switch changes nothing


def test_openrouter_alone_and_a_saved_model_that_is_gone(env):
    agent, router, _ = routed(env)  # no Claude brain at all
    assert [m["provider"] for m in agent.cloud_models()] == ["openrouter"] * 3 and agent.cloud is None
    agent.set_brain(model=KIMI)
    assert agent.cloud is router and agent.brain_info()["keys"] == {"claude": False, "openrouter": True}
    with pytest.raises(ValueError):
        agent.set_brain(model="claude-opus-5-5")
    # OpenRouter switched off later, with its model still saved: Claude keeps its own model, nothing breaks.
    claude = FakeCloud([])
    plain = Agent(FakeBrain([]), env["mem"], env["reg"], env["guard"], env["ctx"], DEFAULTS, cloud=claude)
    assert plain.cloud is claude and claude.model == "claude-opus-5-5"
    assert plain.brain_info()["cloud"]["provider"] == "claude" and plain.brain_info()["keys"]["openrouter"] is False


def test_the_brain_command_takes_a_mode_a_model_or_both(env):
    agent, router, _ = routed(env, cloud=FakeCloud([]))
    assert agent.brain_command("auto")["mode"] == "auto" and agent.cloud is not router
    info = agent.brain_command(f"cloud {FLASH}")
    assert info["mode"] == "claude" and info["cloud"]["label"] == "DeepSeek V4.1 Flash" and agent.cloud is router
    assert agent.brain_command("")["mode"] == "claude"
    assert agent.brain_command("local")["mode"] == "local" and agent.cloud is router
    with pytest.raises(ValueError, match="or a model"):
        agent.brain_command("gpt")


def test_cloud_mode_on_openrouter_answers_and_keeps_the_reasoning_with_its_step(env):
    (env["ws"] / "a.txt").write_text("hi")
    extra = {"openrouter": {"model": FLASH, "reasoning_details": THOUGHT}}
    agent, router, local = routed(env, [BrainReply("", [ToolCall("c1", "read_file", {"path": "a.txt"})], extra=extra),
                                        BrainReply("It says hi.")])
    agent.set_brain("claude", FLASH)
    assert agent.ask("what's in a.txt?") == "It says hi."
    assert local.seen == [] and agent.answered_by == "DeepSeek V4.1 Flash"
    step = router.seen[1][-2]
    assert step["tool_calls"][0].name == "read_file" and step["extra"] == extra  # handed back for the next round
    assert router.seen[1][-1]["content"].endswith("hi")
    assert "read_file" in router.tools_seen[0] and router.tools_seen[0] == router.tools_seen[1]


def test_without_a_key_it_says_how_to_connect_openrouter(env):
    agent, router, local = routed(env, ready=False)
    agent.set_brain("claude", PRO)
    said = agent.ask("hello")
    assert "OpenRouter isn't connected" in said and "dashboard" in said and router.seen == [] and local.seen == []


def test_auto_hands_a_stuck_request_to_the_picked_openrouter_model(env):
    from jarvis.tools.registry import Tool, params

    env["reg"].add(Tool("browser_click", "fake click", params([]), lambda ctx, number: "Nothing on the page changed."))
    stuck = [BrainReply("", [ToolCall(str(i), "browser_click", {"number": i})]) for i in range(2)]
    steps = []
    agent, router, local = routed(env, [BrainReply("A pop-up was in the way; closed it and clicked. Done.")], local=stuck)
    agent.on_tool = lambda name, summary: steps.append((name, summary))
    agent.set_brain("auto", KIMI)
    assert agent.ask("click it").endswith("Done.")
    assert len(local.seen) == 2 and len(router.seen) == 1
    assert ("brain", "Handing this over to Kimi K3.1 Pro") in steps
    assert router.seen[0][-1]["role"] == "tool"  # it sees everything tried so far


def test_with_many_plug_ins_it_gets_the_tools_that_fit_and_can_ask_for_more(env):
    from jarvis import toolpick
    from jarvis.tools.registry import Tool, params

    for i in range(60):  # a plug-in server's worth of tools, far over the budget below
        env["reg"].add(Tool(f"plant__water_{i}", f"Water flower bed number {i} in the greenhouse. " + "x" * 400,
                            params([]), lambda ctx: "watered"))
    env["reg"].add(Tool("plant__prune", "Prune the roses with the secateurs.", params([]), lambda ctx: "pruned"))
    agent, router, _ = routed(env, [BrainReply("", [ToolCall("m1", "more_tools", {"what": "prune roses secateurs"})]),
                                    BrainReply("", [ToolCall("p1", "plant__prune", {})]),
                                    BrainReply("Pruned."), BrainReply("Still tidy.")])
    router.tool_budget = int(sum(toolpick.size(s) for s in env["reg"].specs()) * 0.6)
    agent.set_brain("claude", PRO)
    assert agent.ask("tidy up the garden") == "Pruned."
    first, second, third = router.tools_seen
    everything = [s.name for s in env["reg"].specs()]
    assert len(first) < len(everything) and "read_file" in first and "more_tools" in first
    assert "plant__prune" not in first and second == first + ["plant__prune"] and third == second
    assert agent.history[-1]["content"] == "Pruned."
    agent.ask("and how does it look now?")  # the next question starts from the same list: the provider's cache is reused
    assert router.tools_seen[3][:len(third)] == third


# ---------------- what it cost ----------------
def test_the_meter_takes_openrouters_own_figure(tmp_path):
    m = U.Meter()
    m.brain(1.0, {"model": KIMI, "cloud": True, "in": 1000, "out": 200, "cache_read": 5000, "cost": 0.0123})
    m.brain(1.0, {"model": KIMI, "cloud": True, "in": 100, "out": 20, "cost": 0.002})
    m.brain(1.0, {"model": "claude-haiku-5-5", "cloud": True, "in": 1000, "out": 100})  # Claude direct: the price list
    rec = m.done("Kimi K3.1 Pro", True)
    assert rec["cost"] == round(0.0143 + U.cost("claude-haiku-5-5", 1000, 100), 6) and rec["cloud"] is True
    assert "cloud" not in U.Meter().done("local", True)

    log = U.UsageLog(tmp_path / "usage.jsonl")
    now = U.dt.datetime(2026, 12, 17, 12, 0).astimezone()
    for model, cost, cloud in ((PRO, 0.01, True), ("acme/big-one", 0.02, True), ("jarvis", 0.0, False),
                               ("models/local.gguf", 0.0, False)):
        log.add({"ts": now.timestamp() - 60, "model": model, "seconds": 2.0, "cost": cost, **({"cloud": True} if cloud else {})})
    rep = log.report("today", now=now)
    assert sorted(b["name"] for b in rep["brains"]) == ["DeepSeek V4 Pro", "Local model", "Local model", "acme/big-one"]
    assert "The cloud brains cost about $0.03" in U.summary(rep)


# ---------------- the dashboard ----------------
@pytest.fixture
def dash(env):
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.power import Power
    from jarvis.dashboard.server import Dashboard

    tmp = env["tmp"]
    agent = Agent(FakeBrain([]), env["mem"], env["reg"], env["guard"], env["ctx"], DEFAULTS)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = Dashboard(core, Power({"services": []}, {"root": tmp, "data": tmp, "home": tmp}, tmp / "logs"), voice=None, port=0)
    d.start_in_thread()
    d.client = httpx.Client(base_url=d.url, headers={"X-JARVIS-Token": d.token}, timeout=10)
    yield d
    d.client.close()
    d.stop()
    core.close()


def test_the_page_saves_the_openrouter_key_checks_it_and_never_gives_it_back(dash):
    agent = dash.core.agent
    assert dash.client.post("/api/brain/key", json={"key": KEY, "provider": "openrouter"}).status_code == 400  # switched off
    stand = Stand({"data": {"label": "sk-or-v1-ttt...ttt", "usage": 0.5, "limit": None, "limit_remaining": None}},
                  (401, {"error": {"code": 401, "message": "bad"}}))
    agent.cloud = FakeCloud([])
    agent.openrouter = OpenRouterBrain(key_file=agent.ctx.data_dir / "elsewhere.key", transport=httpx.MockTransport(stand))
    st = dash.client.get("/api/status").json()["brain_mode"]
    assert st["cloud"]["provider"] == "claude" and st["keys"]["openrouter"] is False and len(st["models"]) == 6

    r = dash.client.post("/api/brain", json={"mode": "auto", "model": FLASH}).json()
    assert r["mode"] == "auto" and r["cloud"] == {"model": FLASH, "label": "DeepSeek V4.1 Flash", "ready": False,
                                                  "provider": "openrouter"}
    assert dash.client.post("/api/brain", json={"model": "deepseek/nope"}).status_code == 400
    for bad in ("hello", "sk-ant-api03-" + "x" * 40):  # a Claude key in the OpenRouter field is turned away
        assert dash.client.post("/api/brain/key", json={"key": bad, "provider": "openrouter"}).status_code == 400

    r = dash.client.post("/api/brain/key", json={"key": KEY, "provider": "openrouter"})
    path = agent.ctx.data_dir / "openrouter.key"
    assert r.status_code == 200 and KEY not in r.text and "sk-or" not in r.text
    assert r.json()["cloud"]["ready"] and r.json()["keys"] == {"claude": True, "openrouter": True}
    assert r.json()["checked"] == {"ok": True, "note": "OpenRouter key saved on this PC. OpenRouter accepts the key."}
    assert path.read_text() == KEY and stand.requests[0].headers["authorization"] == f"Bearer {KEY}"
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (agent.ctx.data_dir / "anthropic.key").exists()  # the Claude key file is another matter
    assert KEY not in dash.client.get("/api/state").text

    other = "sk-or-v1-" + "o" * 48  # a key OpenRouter says no to is not kept; the earlier one stays
    r = dash.client.post("/api/brain/key", json={"key": other, "provider": "openrouter"})
    assert r.status_code == 400 and "does not accept" in r.json()["error"] and path.read_text() == KEY
    stand.answers.append(httpx.ConnectError("offline"))  # no internet: kept, and it says it couldn't check
    r = dash.client.post("/api/brain/key", json={"key": other, "provider": "openrouter"}).json()
    assert r["checked"]["ok"] is None and "Couldn't reach OpenRouter" in r["checked"]["note"] and path.read_text() == other
    r = dash.client.post("/api/brain/key", json={"key": "", "provider": "openrouter"}).json()
    assert not path.exists() and r["cloud"]["ready"] is False and "removed" in r["checked"]["note"]


def test_the_page_lists_both_kinds_of_model_and_asks_for_the_right_key():
    page = (Path(__file__).resolve().parent.parent / "jarvis/dashboard/static/index.html").read_text(encoding="utf-8")
    for mid in (*MODELS, "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
        assert f'<option value="{mid}">' in page, mid
    assert "OpenRouter API key (sk-or-…)" in page and "Claude API key (sk-ant-…)" in page
    assert 'provider: cloudNow().c.provider || "claude"' in page  # the key goes to the picked model's provider


# ---------------- the real check (python -m jarvis --check-openrouter) ----------------
def weather(text="It is 4 C with light rain in Reykjavik.", reasoning=THOUGHT):
    return [answer("", [("w1", PROBE.name, {"city": "Reykjavik"})], reasoning=reasoning, cost=0.001),
            answer(text, cost=0.002)]


def test_the_check_makes_a_real_round_trip_with_a_made_up_question(tmp_path):
    brain, stand = brain_with(tmp_path, *weather(), answer("Light rain, 4 C.", cost=0.002))
    res = brain.test(PRO)
    assert res["ok"] and res["steps"] == ["called the tool", "used the tool's answer"] and res["label"] == "DeepSeek V4 Pro"
    assert res["reasoning"] == "sent back and accepted; also works without it" and round(res["cost"], 4) == 0.005
    assert brain.model == FLASH  # the picked model is as it was
    first, second, third = stand.bodies()
    assert first["model"] == PRO and first["tools"][0]["function"]["name"] == "get_weather"
    assert "Reykjavik" in first["messages"][1]["content"]
    assert "reasoning_details" in second["messages"][2] and "reasoning_details" not in third["messages"][2]

    brain, _ = brain_with(tmp_path, *weather(reasoning=None))
    assert brain.test()["reasoning"] == "none came back, so there is none to return"
    brain, _ = brain_with(tmp_path, weather()[0], failure(400, "bad thinking"), answer("4 C.", cost=0.002))
    assert brain.test()["reasoning"] == "refused when sent back; works without it"


def test_the_check_says_what_failed(tmp_path):
    brain, _ = brain_with(tmp_path, answer("Probably cold."))
    assert "without calling the tool" in brain.test()["error"]
    brain, _ = brain_with(tmp_path, *weather("No idea."))
    assert "did not use the tool's answer" in brain.test()["error"]
    brain, _ = brain_with(tmp_path, failure(404, "No endpoints found for deepseek/deepseek-v4-pro-0813."))
    res = brain.test(PRO)
    assert not res["ok"] and "nowhere to send deepseek/deepseek-v4-pro-0813" in res["error"] and brain.model == FLASH
    brain, _ = brain_with(tmp_path, {"data": [{"id": "deepseek/a"}, {"id": "acme/b"}, {"id": "deepseek/c"}]})
    assert brain.listed("deepseek") == ["deepseek/a", "deepseek/c"]


def test_the_command_tries_every_model_and_prints_no_key(tmp_path, monkeypatch, capsys):
    from jarvis import __main__ as cli

    monkeypatch.setattr(cli.console, "width", 200, raising=False)
    cfg = {**DEFAULTS, "paths": {**DEFAULTS["paths"], "data": str(tmp_path / "data")}}
    monkeypatch.setattr(cli, "build_openrouter", lambda cfg: None)
    assert cli.check_openrouter(cfg) == 1 and "switched off" in capsys.readouterr().out
    brain, _ = brain_with(tmp_path, key="")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(cli, "build_openrouter", lambda cfg: brain)
    assert cli.check_openrouter(cfg) == 1 and "No OpenRouter key on this PC yet" in capsys.readouterr().out

    brain, stand = brain_with(tmp_path, {"data": {"label": "sk-or-v1-ttt...ttt", "limit_remaining": 9.5}},
                              *weather(), answer("4 C.", cost=0.002),          # Flash: fine
                              failure(404, "No endpoints found."),                # Pro: gone
                              {"data": [{"id": "deepseek/deepseek-v4-pro-1201"}, {"id": FLASH}]},
                              *weather(), answer("4 C.", cost=0.002))            # Kimi: fine
    monkeypatch.setattr(cli, "build_openrouter", lambda cfg: brain)
    assert cli.check_openrouter(cfg) == 1
    out = capsys.readouterr().out
    assert "OpenRouter accepts the key. $9.50" in out and KEY not in out and "sk-or" not in out
    assert "DeepSeek V4.1 Flash" in out and "called the tool and used the tool's answer" in out
    assert "nowhere to send" in out and "deepseek/deepseek-v4-pro-1201" in out and "Kimi K3.1 Pro" in out
    assert "This check cost about $0.0100" in out

    brain, _ = brain_with(tmp_path, (401, {"error": {"code": 401, "message": "bad"}}))
    monkeypatch.setattr(cli, "build_openrouter", lambda cfg: brain)
    assert cli.check_openrouter(cfg) == 1 and "does not accept this key" in capsys.readouterr().out
    brain, _ = brain_with(tmp_path, {"data": {}}, *[a for _ in range(3) for a in (*weather(), answer("4 C."))])
    monkeypatch.setattr(cli, "build_openrouter", lambda cfg: brain)
    assert cli.check_openrouter(cfg) == 0


def test_the_setup_check_mentions_openrouter_without_calling_it(tmp_path, monkeypatch, capsys):
    from jarvis import __main__ as cli

    brain, stand = brain_with(tmp_path)
    monkeypatch.setattr(cli, "build_openrouter", lambda cfg: brain)
    monkeypatch.setattr(cli, "start_services", lambda cfg: {})
    monkeypatch.setattr(cli, "build_brains", lambda cfg: (SimpleNamespace(name="fake", model="m", available=lambda: True), None))
    monkeypatch.setattr(cli, "build_memory", lambda cfg, data: SimpleNamespace(name="local", close=lambda: None))
    cli.check({**DEFAULTS, "paths": {**DEFAULTS["paths"], "data": str(tmp_path / "data")}})
    assert "OpenRouter key found" in capsys.readouterr().out and stand.requests == []
