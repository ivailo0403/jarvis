"""The replay: real past asks run again to measure the brain, changing nothing JARVIS knows."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis import __main__ as cli
from jarvis import replay as R
from jarvis.agent import Agent
from jarvis.brain.base import BrainReply, ToolCall
from jarvis.config import DEFAULTS
from jarvis.memory.local import LocalMemory
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools.registry import Risk, Tool, params


def _diary(data: Path, day: str, entries):
    d = data / "diary"
    d.mkdir(parents=True, exist_ok=True)
    lines = [f"# JARVIS diary, {day}"]
    for hhmm, ask in entries:
        lines += [f"\n## {hhmm} {ask}", "- Answer (local, 2 s): done", "- Steps: open_app(...)"]
    (d / f"{day}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------- which asks are replayed ----------------
def test_cases_come_from_the_diary_newest_day_first_each_once_tasks_only(tmp_path):
    _diary(tmp_path, "2026-12-17", [("09:00", "open Notepad and type my address"), ("09:05", "yes go ahead")])
    _diary(tmp_path, "2026-12-18", [("08:00", "scan my own wifi ACME_FiberNet"),
                                    ("08:10", "Open Notepad and type my address")])  # the same ask again
    cases = R.collect_cases(tmp_path)
    assert cases == ["scan my own wifi ACME_FiberNet", "Open Notepad and type my address"]
    assert R.collect_cases(tmp_path, limit=1) == ["scan my own wifi ACME_FiberNet"]


def test_no_diary_means_nothing_to_replay(tmp_path):
    assert R.collect_cases(tmp_path) == []


def test_a_list_of_your_own_wins_over_the_diary(tmp_path):
    _diary(tmp_path, "2026-12-18", [("08:00", "something from the diary")])
    mine = tmp_path / "replay_cases.json"
    mine.write_text(json.dumps(["do the first thing", "  ", 7, "do the second thing"]), encoding="utf-8")
    assert R.collect_cases(tmp_path) == ["do the first thing", "do the second thing"]
    mine.write_text(json.dumps({"cases": ["only this"]}), encoding="utf-8")
    assert R.collect_cases(tmp_path) == ["only this"]
    mine.write_text("{not json", encoding="utf-8")
    assert R.collect_cases(tmp_path) == []  # a broken list is not quietly swapped for the diary


# ---------------- running and reporting ----------------
class FakeAgent:
    """Answers from a script of ask -> (answer, meter, tools)."""

    def __init__(self, script):
        self.script = dict(script)
        self.mode = "local"
        self.last_meter = None
        self.answered_by = "local"
        self.last_tools: set[str] = {"left_over"}
        self.resets = 0

    def reset(self):
        self.resets += 1

    def ask(self, text):
        assert self.last_tools == set()  # every case starts as a new conversation
        answer, meter, tools = self.script[text]
        if isinstance(answer, BaseException):
            raise answer
        self.last_meter, self.last_tools = meter, tools
        return answer


SCRIPT = {
    "a task": ("done", {"worked": True, "seconds": 2.0, "rounds": 2, "tools": 3, "cost": 0.01, "brain": "local"}, {"open_app"}),
    "another task": ("I got stuck", {"worked": False, "seconds": 8.0, "rounds": 5, "cost": 0.02, "brain": "local"}, set()),
}


def test_a_run_counts_what_was_answered_and_what_it_cost():
    agent = FakeAgent(SCRIPT)
    seen = []
    run = R.replay(agent, ["a task", "another task"], on_case=lambda i, n, r: seen.append((i, n, r["worked"])))
    assert agent.resets == 2 and seen == [(1, 2, True), (2, 2, False)]
    s = run["summary"]
    assert (s["cases"], s["worked"], s["worked_pct"]) == (2, 1, 50.0)
    assert s["median_seconds"] == 5.0 and s["avg_rounds"] == 3.5 and s["total_cost"] == 0.03
    assert run["results"][0]["tools"] == ["open_app"] and run["results"][0]["steps"] == 3
    assert "stopped" not in run


def test_one_case_that_blows_up_does_not_stop_the_run():
    agent = FakeAgent({**SCRIPT, "a bad one": (RuntimeError("brain offline"), {}, set())})
    run = R.replay(agent, ["a bad one", "a task"])
    bad, good = run["results"]
    assert bad["worked"] is False and "brain offline" in bad["error"] and good["worked"] is True
    assert "brain offline" in R.report(run)


def test_ctrl_c_stops_and_still_reports_what_was_done():
    agent = FakeAgent({**SCRIPT, "the long one": (KeyboardInterrupt(), {}, set())})
    run = R.replay(agent, ["a task", "the long one", "another task"])
    assert run["stopped"] is True and [r["ask"] for r in run["results"]] == ["a task"]
    assert "stopped early" in R.report(run)


def test_an_empty_run_reports_without_falling_over():
    assert "0 requests replayed" in R.report(R.replay(FakeAgent({}), []))
    assert "1 request replayed" in R.report(R.replay(FakeAgent(SCRIPT), ["a task"]))


def test_the_report_compares_with_an_earlier_run():
    now = R.replay(FakeAgent(SCRIPT), ["a task", "another task"])
    was = json.loads(json.dumps(now))  # as read back from a saved file
    was["brain"] = "local (qwen)"
    was["summary"].update(worked_pct=100.0, median_seconds=9.0, total_cost=0.0)
    was["results"][0]["worked"], was["results"][1]["worked"] = False, True
    text = R.report(now, was)
    assert "Against the earlier run on local (qwen)" in text
    assert "50% (was 100%, -50%)" in text and "5 s (was 9 s, -4 s)" in text and "$0.03 (was $0, +$0.03)" in text
    assert "Answered before, not now (1):\n  another task" in text
    assert "Not answered (1):\n  another task\n      I got stuck" in text  # with what it said instead
    assert "Answered now, not before (1):\n  a task" in text


def test_the_brain_label_names_the_models_in_play():
    agent = SimpleNamespace(mode="auto", brain=SimpleNamespace(model="qwen3.5-9b"), cloud=SimpleNamespace(model="claude-haiku-5-5"))
    assert R.brain_label(agent) == "auto (qwen3.5-9b + claude-haiku-5-5)"
    agent.mode = "claude"
    assert R.brain_label(agent) == "claude (claude-haiku-5-5)"
    assert R.brain_label(SimpleNamespace(mode="local", brain=SimpleNamespace(model="qwen3.5-9b"), cloud=None)) == "local (qwen3.5-9b)"


# ---------------- a replay changes nothing JARVIS knows ----------------
class Brain:
    name = "local"
    label = "local"
    model = "test-model"
    vision = False

    def __init__(self, replies):
        self.replies = list(replies)
        self.msgs_seen: list[list[dict]] = []

    def available(self):
        return True

    def context_size(self):
        return 10 ** 6

    def chat(self, messages, tools):
        self.msgs_seen.append(messages)
        return self.replies.pop(0)


def call(name, **args):
    return BrainReply("", [ToolCall(f"c{name}", name, args)])


@pytest.fixture
def env(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    mem.remember("The user's router is in the hallway.")
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=data, cfg=DEFAULTS, memory=mem)
    asked: list[str] = []

    def confirm(summary):  # the real one would stop and wait for the user
        asked.append(summary)
        return False

    guard = Guard(ctx, confirm, data / "actions.jsonl")
    reg = build_registry(DEFAULTS)
    ran: list[str] = []
    reg.add(Tool("wipe_everything", "Delete things for good.", params(["what"], what={"type": "string"}),
                 lambda ctx, what: ran.append(what) or "wiped", risk=Risk.CONFIRM, never_auto=True))
    reg.add(Tool("peek", "Look at something.", params([], at={"type": "string"}),
                 lambda ctx, at="": ran.append(at) or "seen"))
    return SimpleNamespace(data=data, mem=mem, ctx=ctx, guard=guard, reg=reg, ran=ran, asked=asked, tmp=tmp_path)


def replay_agent(env, replies):
    agent = Agent(Brain(replies), env.mem, env.reg, env.guard, env.ctx, DEFAULTS)
    R.prepare(agent, env.data / "replay")
    return agent


def test_no_tool_runs_and_nobody_is_asked_to_approve(env):
    agent = replay_agent(env, [call("peek", at="the desk"), call("wipe_everything", what="the disk"),
                               BrainReply("That is what I would do.")])
    r = R.run_case(agent, "tidy the desk and then wipe the old disk")
    assert r["worked"] is True and r["tools"] == ["peek", "wipe_everything"] and r["rounds"] == 3
    assert env.ran == [] and env.asked == []  # neither tool ran, and the user was not stopped for a yes
    told = [m["content"] for m in agent.brain.msgs_seen[-1] if m["role"] == "tool"]
    assert len(told) == 2 and all(t.startswith("(dry run) Would have done") for t in told)


def test_nothing_is_added_to_the_diary_the_skills_or_memory(env):
    agent = replay_agent(env, [call("peek", at="one"), call("peek", at="two"), BrainReply("Looked twice.")])
    r = R.run_case(agent, "look at the desk and then the shelf")
    assert r["worked"] is True and r["steps"] == 2  # two steps that worked: saved as a skill in normal use
    assert not (env.data / "diary").exists() and not (env.data / "skills.json").exists()
    assert agent.skills.items == []
    turns = env.mem.db.execute("SELECT count(*) FROM notes WHERE kind='turn'").fetchone()[0]
    assert turns == 0 and env.mem.facts() == ["The user's router is in the hallway."]
    agent.reset()  # a new conversation normally commits the last one to memory; here there is nothing to commit
    assert env.mem.db.execute("SELECT count(*) FROM notes").fetchone()[0] == 1


def test_memory_can_still_be_read(env):
    agent = replay_agent(env, [BrainReply("In the hallway.")])
    assert agent.memory.recall("router") == env.mem.recall("router") != []
    assert agent.ctx.memory is agent.memory and agent.memory.name == "local"
    agent.memory.remember("a made-up fact")
    assert env.mem.facts() == ["The user's router is in the hallway."]


def test_steps_are_logged_apart_from_the_action_log_and_usage_is_counted(env):
    agent = replay_agent(env, [call("wipe_everything", what="the disk"), BrainReply("Planned.")])
    R.run_case(agent, "wipe the old disk in the drawer")
    assert not (env.data / "actions.jsonl").exists()
    step = json.loads((env.data / "replay" / "actions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert step["tool"] == "wipe_everything" and step["result"] == "dry-run"
    assert len((env.data / "usage.jsonl").read_text(encoding="utf-8").splitlines()) == 1  # a real request: counted


def test_approval_is_refused_if_the_dry_run_is_ever_switched_off(env):
    agent = replay_agent(env, [call("wipe_everything", what="the disk"), BrainReply("It was refused.")])
    agent.guard.dry_run = False
    R.run_case(agent, "wipe the old disk in the drawer")
    assert env.ran == []
    told = [m["content"] for m in agent.brain.msgs_seen[-1] if m["role"] == "tool"]
    assert told and told[0].startswith("DENIED")


def test_an_agent_in_normal_use_still_writes_its_diary(env):
    agent = Agent(Brain([call("peek", at="one"), call("peek", at="two"), BrainReply("Looked twice.")]),
                  env.mem, env.reg, env.guard, env.ctx, DEFAULTS)
    agent.ask("look at the desk and then the shelf")
    assert env.ran == ["one", "two"] and list((env.data / "diary").glob("*.md"))
    assert [s["ask"] for s in agent.skills.items] == ["look at the desk and then the shelf"]


# ---------------- the command ----------------
@pytest.fixture
def command(env, monkeypatch):
    """`python -m jarvis --replay` with the model, memory and services replaced by the test's own."""
    cfg = {**DEFAULTS, "paths": {**DEFAULTS["paths"], "data": str(env.data)}}
    built = SimpleNamespace(agent=None, replies=[], cloud=None, mode="local", services=0)

    def build(cfg, speaker=None, dry_run=False):
        assert dry_run is True
        built.agent = Agent(Brain(built.replies), env.mem, env.reg, env.guard, env.ctx, cfg, cloud=built.cloud)
        built.agent.mode = built.mode
        return built.agent

    monkeypatch.setattr(cli, "build", build)
    monkeypatch.setattr(cli, "start_services", lambda cfg: built.__setattr__("services", built.services + 1) or {})
    monkeypatch.setattr(cli, "resolve_dir", lambda p: Path(p))
    args = lambda **kw: SimpleNamespace(**{"replay_cases": 40, "replay_out": None, "replay_baseline": None, "yes": False, **kw})
    return SimpleNamespace(cfg=cfg, built=built, args=args, run=lambda **kw: cli.run_replay(cfg, args(**kw)))


def test_the_command_says_so_when_there_is_nothing_to_replay(command, capsys):
    assert command.run() == 1 and command.built.services == 0
    assert "Nothing to replay yet" in capsys.readouterr().out


def test_the_command_replays_reports_and_saves(command, env, capsys):
    _diary(env.data, "2026-12-18", [("08:00", "look at the desk and then the shelf"), ("08:05", "ok")])
    command.built.replies = [call("peek", at="one"), BrainReply("Looked.")]
    out_file = env.tmp / "before.json"
    assert command.run(replay_out=str(out_file)) == 0
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["summary"]["cases"] == 1 and saved["results"][0]["tools"] == ["peek"] and env.ran == []
    shown = capsys.readouterr().out
    assert "answered" in shown and "1 of 1" in shown
    assert [p.name for p in (env.data / "diary").glob("*.md")] == ["2026-12-18.md"]  # the replay added no entry
    assert "Looked." not in (env.data / "diary" / "2026-12-18.md").read_text(encoding="utf-8")

    command.built.replies = [BrainReply("")]  # an empty answer: not answered this time
    assert command.run(replay_baseline=str(out_file)) == 0
    assert "Answered before, not now (1)" in capsys.readouterr().out


def test_a_baseline_that_cannot_be_read_stops_before_anything_starts(command, env, capsys):
    _diary(env.data, "2026-12-18", [("08:00", "look at the desk and then the shelf")])
    assert command.run(replay_baseline=str(env.tmp / "missing.json")) == 1
    assert command.built.services == 0 and command.built.agent is None
    assert "Can't read the earlier run" in capsys.readouterr().out


class Cloud(Brain):
    name = "claude"
    label = "Claude"
    model = "claude-haiku-5-5"

    def warm(self, *a, **k):
        return False


def with_claude(command, env):
    _diary(env.data, "2026-12-18", [("08:00", "look at the desk and then the shelf")])
    command.built.cloud = Cloud([call("peek", at="one"), BrainReply("Looked.")])
    command.built.mode = "claude"
    return command.built.cloud


@pytest.mark.parametrize("typed, went", [("no", False), ("", False), ("y", False), ("yes", True), (" YES ", True)])
def test_claude_is_only_used_after_a_typed_yes(command, env, monkeypatch, capsys, typed, went):
    claude = with_claude(command, env)
    monkeypatch.setattr(cli.console, "input", lambda prompt="": typed)
    assert command.run() == (0 if went else 1)
    assert len(claude.msgs_seen) == (2 if went else 0)
    assert "sent to Claude" in capsys.readouterr().out


def test_yes_on_the_command_line_skips_the_question(command, env, monkeypatch):
    claude = with_claude(command, env)
    monkeypatch.setattr(cli.console, "input", lambda prompt="": pytest.fail("asked anyway"))
    assert command.run(yes=True) == 0 and len(claude.msgs_seen) == 2 and env.ran == []


def test_a_brain_that_is_not_running_is_said_up_front(command, env, monkeypatch, capsys):
    _diary(env.data, "2026-12-18", [("08:00", "look at the desk and then the shelf")])
    monkeypatch.setattr(Brain, "available", lambda self: False)
    assert command.run() == 1 and command.built.agent.brain.msgs_seen == []
    assert "nothing to measure" in capsys.readouterr().out
    assert not (env.data / "usage.jsonl").exists()


def test_the_local_brain_needs_no_question(command, env, monkeypatch):
    _diary(env.data, "2026-12-18", [("08:00", "look at the desk and then the shelf")])
    command.built.replies = [call("peek", at="one"), BrainReply("Looked.")]
    monkeypatch.setattr(cli.console, "input", lambda prompt="": pytest.fail("asked although nothing leaves the PC"))
    assert command.run() == 0
