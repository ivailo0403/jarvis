"""The saved task list: JARVIS writes a multi-step job down and works through it across rounds."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.agent import Agent
from jarvis.brain.base import BrainReply, ToolCall
from jarvis.config import DEFAULTS
from jarvis.memory.local import LocalMemory
from jarvis.planner import MAX_STEPS, Plan, plan, store
from jarvis.tools import Guard, ToolContext, build_registry


@pytest.fixture
def box(tmp_path: Path) -> Plan:
    return Plan(tmp_path / "plan.json")


def ctx(tmp_path, request=""):
    return SimpleNamespace(data_dir=tmp_path, request=request)


# ---------------- the store ----------------
def test_set_needs_at_least_two_steps(box, tmp_path):
    assert "ERROR" in plan(ctx(tmp_path), "set", goal="g", steps=["only one"])
    assert box.current() is None
    out = plan(ctx(tmp_path), "set", goal="tidy up", steps=["open", "sort", "close"])
    assert "Plan set" in out and box.active()
    assert [s["text"] for s in box.current()["steps"]] == ["open", "sort", "close"]


def test_a_new_plan_replaces_the_old_one(box, tmp_path):
    box.set("first", ["a", "b"])
    box.set("second", ["c", "d", "e"])
    assert box.current()["goal"] == "second" and len(box.current()["steps"]) == 3


def test_done_marks_a_step_and_rejects_a_bad_number(box, tmp_path):
    box.set("job", ["one", "two"])
    assert box.done(1)["steps"][0]["done"] is True
    assert box.done(9) is None and box.done(0) is None
    assert "no step 9" in plan(ctx(tmp_path), "done", number=9) or "no step" in plan(ctx(tmp_path), "done", number=9)


def test_add_appends_until_full(box):
    box.set("job", ["a", "b"])
    assert box.add("c")["steps"][-1]["text"] == "c"
    assert box.add("   ") is None  # empty
    while len(box.current()["steps"]) < MAX_STEPS:
        box.add("more")
    assert box.add("one too many") is None  # capped


def test_a_finished_plan_clears_itself(box, tmp_path):
    box.set("job", ["a", "b"])
    box.done(1)
    assert box.active()  # still one open step
    box.done(2)
    assert box.current() is None and not (tmp_path / "plan.json").exists()


def test_a_stale_plan_is_dropped(box, tmp_path):
    box.set("job", ["a", "b"])
    data = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))
    data["updated"] = time.time() - 7 * 3600
    (tmp_path / "plan.json").write_text(json.dumps(data), encoding="utf-8")
    assert box.current() is None


def test_clear_reports_whether_there_was_one(box):
    assert box.clear() is False
    box.set("job", ["a", "b"])
    assert box.clear() is True and box.current() is None


def test_a_broken_file_reads_as_no_plan(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text("{not json", encoding="utf-8")
    assert Plan(p).current() is None
    p.write_text(json.dumps({"goal": "x", "steps": "nope"}), encoding="utf-8")
    assert Plan(p).current() is None
    p.write_text(json.dumps({"goal": "x", "steps": [{"text": "  "}]}), encoding="utf-8")
    assert Plan(p).current() is None  # a plan with no real step is nothing


def test_secrets_never_reach_the_saved_plan(box, tmp_path):
    box.set("log in", ["type the password hunter2 into the box", "click sign in"])
    assert "hunter2" not in (tmp_path / "plan.json").read_text(encoding="utf-8")


# ---------------- what the brain is shown ----------------
def test_context_marks_the_next_open_step(box):
    box.set("tidy the desk", ["open drawer", "sort papers", "close drawer"])
    box.done(1)
    lines = "\n".join(box.context_lines())
    assert 'job: "tidy the desk"' in lines
    assert "[x] 1. open drawer" in lines
    assert "[ ] 2. sort papers   <- do this next" in lines
    assert "[ ] 3. close drawer" in lines and lines.count("<- do this next") == 1
    assert "action='done'" in lines


def test_no_plan_shows_nothing(box):
    assert box.context_lines() == []


# ---------------- the tool wired into the agent ----------------
class Brain:
    name = "local"
    label = "local"
    model = "test"
    vision = False

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def available(self):
        return True

    def context_size(self):
        return 10 ** 6

    def chat(self, messages, tools):
        self.seen.append(messages)
        return self.replies.pop(0)


def call(name, **args):
    return BrainReply("", [ToolCall(f"c-{name}-{len(args)}", name, args)])


def agent(tmp_path, replies):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    c = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS, memory=mem)
    guard = Guard(c, lambda s: True, tmp_path / "data" / "actions.jsonl")
    return Agent(Brain(replies), mem, build_registry(DEFAULTS), guard, c, DEFAULTS)


def test_the_plan_tool_is_offered_to_the_brain(tmp_path):
    assert build_registry(DEFAULTS).get("plan") is not None


def test_a_plan_set_in_one_turn_is_shown_back_in_the_next(tmp_path):
    a = agent(tmp_path, [
        call("plan", action="set", goal="make tea", steps=["boil water", "add bag", "pour"]),
        BrainReply("Plan written; starting."),
        BrainReply("Water is on."),
    ])
    a.ask("make me a cup of tea")                 # turn 1: the brain writes a plan
    assert store(a.ctx).active()
    a.ask("carry on")                              # turn 2
    shown = "\n".join(m["content"] for m in a.brain.seen[-1] if m["role"] in ("system", "user"))
    assert "make tea" in shown and "boil water" in shown and "<- do this next" in shown


def test_a_finished_plan_stops_being_shown(tmp_path):
    a = agent(tmp_path, [
        call("plan", action="set", goal="two things", steps=["first", "second"]),
        call("plan", action="done", number=1),
        call("plan", action="done", number=2),
        BrainReply("Both done."),
        BrainReply("Nothing is on."),
    ])
    a.ask("do the two things")
    assert store(a.ctx).current() is None          # all steps done -> cleared
    a.ask("anything else going on?")
    shown = "\n".join(m["content"] for m in a.brain.seen[-1] if m["role"] in ("system", "user"))
    assert "part-way through a job" not in shown


def test_local_brain_is_always_shown_the_plan_tool():
    from jarvis import toolpick

    assert "plan" in toolpick.CORE


def test_the_brain_is_told_to_plan_only_when_the_tool_is_there(tmp_path):
    a = agent(tmp_path, [])
    assert "plan(action='set')" in a._system()
    a.registry.tools.pop("plan")
    assert "plan(action='set')" not in a._system()
