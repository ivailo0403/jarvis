"""Coding jobs: a branch in its own folder, tests run by JARVIS, nothing pushed without a yes."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from jarvis import coder as CO
from jarvis.config import DEFAULTS
from jarvis.tools import Guard, Registry, ToolContext

# A stand-in coding agent: does what the goal's first word says, and notes how it was called.
AGENT = r'''
import os, sys, time, pathlib
goal = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
pathlib.Path(os.environ["AGENT_LOG"]).write_text(repr(sys.argv) + "\n" + sys.stdin.read(), encoding="utf-8")
word = goal.split()[0]
if word == "SLEEP":
    time.sleep(60)
if word in ("ADD", "BREAK", "CRASH"):
    pathlib.Path("feature.py").write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    want = 4 if word != "BREAK" else 5
    pathlib.Path("tests").mkdir(exist_ok=True)
    pathlib.Path("tests/test_feature.py").write_text(
        "from feature import double\n\n\ndef test_double():\n    assert double(2) == %d\n" % want, encoding="utf-8")
    pathlib.Path("__pycache__").mkdir(exist_ok=True)
    pathlib.Path("__pycache__/junk.pyc").write_text("x", encoding="utf-8")
if word == "CRASH":
    sys.exit(3)
print("Added double() with a test.")
'''


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    blank = tmp_path / "gitconfig"
    blank.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(blank))  # this machine's own git settings stay out of the tests
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("AGENT_LOG", str(tmp_path / "agent.log"))
    home, ws = tmp_path / "home", tmp_path / "ws"
    repo = home / "GitHub" / "shop"
    (repo / "tests").mkdir(parents=True)
    ws.mkdir()
    (repo / "conftest.py").write_text("", encoding="utf-8")
    (repo / "app.py").write_text("print('shop')\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (repo / ".gitignore").write_text("settings.local\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=Owner", "-c", "user.email=owner@example.com", "commit", "-q", "-m", "start")
    (repo / "settings.local").write_text("private", encoding="utf-8")
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT, encoding="utf-8")
    cfg = copy.deepcopy(DEFAULTS)
    cfg["coder"].update(command=[sys.executable, str(agent), "{goal_file}"], gh=False)
    ctx = ToolContext(workspace=ws, allowed_roots=[home], data_dir=tmp_path / "data", cfg=cfg)
    asked: list[str] = []
    answer = {"yes": True}
    guard = Guard(ctx, lambda s: asked.append(s) or answer["yes"], tmp_path / "data" / "actions.jsonl",
                  auto_approve={"code_task", "code_publish"})
    reg = Registry()
    CO.register(reg, ctx)
    return dict(ctx=ctx, guard=guard, reg=reg, repo=repo, ws=ws, tmp=tmp_path, asked=asked, answer=answer, cfg=cfg)


def start(env, goal, repo="shop"):
    return env["guard"].run(env["reg"].get("code_task"), {"repo": repo, "goal": goal})


def job(env, number=1):
    return CO.store(env["ctx"]).get(number)


# ---------------- a job from start to finish ----------------
def test_a_job_makes_a_branch_with_the_work_and_leaves_my_copy_alone(env):
    repo = env["repo"]
    (repo / "app.py").write_text("print('shop, being edited')\n", encoding="utf-8")  # my own unsaved change
    out = start(env, "ADD a double function with a test")
    j = job(env)
    assert j["state"] == "ready" and j["tests"]["state"] == "passed"
    assert out.startswith("Coding job 1: ready") and "Tests: passed (python -m pytest -q -x)" in out
    assert "The agent said: Added double() with a test." in out
    assert "Nothing has left this PC" in out and "code_publish with job 1" in out
    assert "Your own unsaved changes in shop were left alone" in out
    folder = Path(j["folder"])
    assert folder.parent == env["ws"] / "code" and (folder / "feature.py").is_file()
    assert sorted(j["files"]) == ["feature.py", "tests/test_feature.py"]  # and not the __pycache__ it left
    assert "2 files changed" in j["changed"]
    # my copy: same branch, same commit, my edit and my private file untouched, nothing new
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "rev-parse", "HEAD") == j["base"]
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('shop, being edited')\n"
    assert not (repo / "feature.py").exists() and (repo / "settings.local").read_text(encoding="utf-8") == "private"
    assert not (folder / "settings.local").exists()  # what git ignores never reaches the agent
    assert (folder / "app.py").read_text(encoding="utf-8").strip() == "print('shop')"
    assert j["branch"].startswith("jarvis/add-a-double-function-with-a-")
    assert git(repo, "log", "-1", "--format=%s", j["branch"]) == "ADD a double function with a test"
    assert git(repo, "log", "-1", "--format=%an", j["branch"]) == "JARVIS"  # no identity set up: its own name, not a guess


def test_the_goal_goes_in_by_file_and_standard_input_never_on_the_command_line(env):
    goal = "ADD a thing & echo pwned | del *.* %PATH% \"quoted\""
    start(env, goal)
    called, _, stdin = (env["tmp"] / "agent.log").read_text(encoding="utf-8").partition("\n")
    assert "pwned" not in called and "ADD" not in called
    assert goal in stdin and CO.BRIEF in stdin
    assert not list((env["tmp"] / "data" / "code").glob("goal-*"))  # the goal file is gone afterwards


def test_failing_tests_are_reported_and_the_branch_is_kept(env):
    out = start(env, "BREAK the double function please")
    j = job(env)
    assert j["state"] == "tests failed" and j["tests"]["state"] == "failed"
    assert "Tests: failed" in out and "assert double(2) == 5" in out
    assert Path(j["folder"]).is_dir()


def test_an_agent_that_changes_nothing_leaves_nothing_behind(env):
    out = start(env, "NOTHING to do here really")
    j = job(env)
    assert j["state"] == "nothing changed" and "branch" not in j
    assert out.startswith("Coding job 1: nothing changed")
    assert not list((env["ws"] / "code").glob("*")) and git(env["repo"], "branch", "--list", "jarvis/*") == ""


def test_a_crash_keeps_the_partial_work_and_says_so(env):
    out = start(env, "CRASH half way through the work")
    j = job(env)
    assert j["state"] == "partial" and "exit code 3" in j["why"]
    assert "The agent stopped with an error (exit code 3)." in out and (Path(j["folder"]) / "feature.py").is_file()


def test_the_time_limit_ends_the_agent(env):
    env["cfg"]["coder"]["minutes"] = 0.01
    began = time.monotonic()
    out = start(env, "SLEEP for a very long time")
    assert time.monotonic() - began < 20
    assert job(env)["state"] == "stopped" and "It took more than 0.01 minutes, so I stopped it." in out
    assert git(env["repo"], "branch", "--list", "jarvis/*") == ""


def test_the_stop_button_ends_the_agent(env):
    began = time.monotonic()
    env["ctx"].stopped = lambda: time.monotonic() - began > 0.5
    out = start(env, "SLEEP until someone stops me")
    assert time.monotonic() - began < 20 and "Stopped by the user." in out


def test_secrets_in_the_goal_are_not_written_down(env):
    start(env, "ADD a login that uses password hunter2secret for the admin")
    j = job(env)
    assert "hunter2secret" not in json.dumps(CO.store(env["ctx"]).all())
    assert "hunter2secret" not in git(env["repo"], "log", "-1", "--format=%B", j["branch"])


def test_the_repositorys_own_identity_is_used_when_it_has_one(env):
    git(env["repo"], "config", "user.name", "Owner")
    git(env["repo"], "config", "user.email", "owner@example.com")
    start(env, "ADD a double function with a test")
    assert git(env["repo"], "log", "-1", "--format=%an", job(env)["branch"]) == "Owner"


def test_starting_asks_first_unless_it_is_auto_approved(env):
    ctx = env["ctx"]
    asked: list[str] = []
    strict = Guard(ctx, lambda s: asked.append(s) or False, env["tmp"] / "data" / "actions.jsonl")
    out = strict.run(env["reg"].get("code_task"), {"repo": "shop", "goal": "ADD a double function with a test"})
    assert out.startswith("DENIED") and len(asked) == 1
    assert asked[0].startswith('Start a coding job in shop: "ADD a double function with a test".')
    assert "up to 20 minutes" in asked[0]
    assert CO.store(ctx).all() == [] and not (env["ws"] / "code").exists()


def test_only_one_job_at_a_time(env):
    assert CO._BUSY.acquire(blocking=False)
    try:
        assert start(env, "ADD a double function with a test").startswith("A coding job is already running.")
    finally:
        CO._BUSY.release()


def test_a_goal_must_say_something(env):
    assert start(env, "fix").startswith("ERROR: say what to build or fix")


# ---------------- which repository ----------------
def test_a_repository_is_found_by_name_or_path_inside_my_folders(env, tmp_path):
    ctx = env["ctx"]
    assert CO.find_repo(ctx, "Shop") == env["repo"].resolve()
    assert CO.find_repo(ctx, str(env["repo"])) == env["repo"].resolve()
    with pytest.raises(CO.CodeError, match="can't find a repository called 'nowhere'"):
        CO.find_repo(ctx, "nowhere")
    plain = tmp_path / "home" / "notes"
    plain.mkdir()
    with pytest.raises(CO.CodeError, match="is not a git repository"):
        CO.find_repo(ctx, str(plain))


def test_a_repository_outside_my_folders_needs_to_be_listed(env, tmp_path):
    other = tmp_path / "elsewhere" / "tool"
    other.mkdir(parents=True)
    git(other, "init", "-q")
    with pytest.raises(CO.CodeError, match="is outside your folders"):
        CO.find_repo(env["ctx"], str(other))
    env["cfg"]["coder"]["repos"] = {"tool": str(other)}
    assert CO.find_repo(env["ctx"], "tool") == other.resolve()


# ---------------- which agent ----------------
def test_with_no_agent_it_says_how_to_get_one_and_makes_nothing(env, monkeypatch):
    env["cfg"]["coder"]["command"] = []
    real = CO.shutil.which
    monkeypatch.setattr(CO.shutil, "which", lambda name, *a, **k: None if name == "claude" else real(name, *a, **k))
    out = start(env, "ADD a double function with a test")
    assert out == "ERROR: " + CO.NO_AGENT
    assert CO.store(env["ctx"]).all() == [] and git(env["repo"], "branch", "--list", "jarvis/*") == ""
    assert not list((env["tmp"] / "data" / "code").glob("goal-*"))


def test_claude_code_is_called_as_documented_with_the_key_only_in_its_environment(env, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ctx = env["ctx"]
    argv, extra, label = CO.claude_command(ctx, "claude")
    assert label == "Claude Code" and extra == {}
    assert "--bare" not in argv  # no key of its own: it uses whatever sign-in the program has
    assert argv[:1] == ["claude"] and "-p" in argv
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    at = argv.index("--allowedTools")  # each rule is its own argument, and the next flag ends the list
    assert tuple(argv[at + 1:at + 1 + len(CO.CLAUDE_TOOLS)]) == CO.CLAUDE_TOOLS and "Bash(python -m pytest *)" in CO.CLAUDE_TOOLS
    assert argv[at + 1 + len(CO.CLAUDE_TOOLS)] == "--output-format"
    assert not any(t == "Bash" or t.startswith("Bash(git") for t in CO.CLAUDE_TOOLS)  # no free shell, no git
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--max-budget-usd") + 1] == "2.00"
    assert "--model" not in argv and "--dangerously-skip-permissions" not in argv
    ctx.data_dir.mkdir(parents=True, exist_ok=True)
    (ctx.data_dir / "anthropic.key").write_text("sk-test-key-for-the-agent\n", encoding="utf-8")
    env["cfg"]["coder"].update(model="sonnet", budget_usd=0.5)
    argv, extra, _ = CO.claude_command(ctx, "claude")
    assert extra == {"ANTHROPIC_API_KEY": "sk-test-key-for-the-agent"}
    assert "--bare" in argv and "sk-test-key-for-the-agent" not in " ".join(argv)
    assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--max-budget-usd") + 1] == "0.50"
    env["cfg"]["coder"]["bare"] = False
    assert "--bare" not in CO.claude_command(ctx, "claude")[0]


def test_claude_is_picked_when_it_is_installed_and_no_other_agent_is_set(env, monkeypatch, tmp_path):
    env["cfg"]["coder"]["command"] = []
    monkeypatch.setattr(CO.shutil, "which", lambda name, *a, **k: f"/opt/{name}")
    argv, _, label = CO.agent_command(env["ctx"], tmp_path / "goal.txt", tmp_path)
    assert argv[0] == "/opt/claude" and label == "Claude Code"
    env["cfg"]["coder"]["command"] = "aider --yes"
    with pytest.raises(CO.CodeError, match="must be a list"):
        CO.agent_command(env["ctx"], tmp_path / "goal.txt", tmp_path)


def test_the_agents_reply_is_read_from_json_or_plain_text():
    reply = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "All done.",
                        "total_cost_usd": 0.4212, "session_id": "abc"})
    assert CO.read_reply("warming up\n" + reply + "\n") == ("All done.", False, 0.4212)
    assert CO.read_reply(json.dumps({"result": "Not signed in", "is_error": True}, indent=2)) == ("Not signed in", True, None)
    assert CO.read_reply("just words\nand more") == ("just words\nand more", False, None)


# ---------------- which tests ----------------
def test_tests_come_from_config_or_a_fixed_pytest_call(env, tmp_path):
    ctx, repo = env["ctx"], env["repo"]
    cmd, shown = CO.tests_for(ctx, repo, repo)
    assert cmd[1:] == ["-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"] and shown == "python -m pytest -q -x"
    env["cfg"]["coder"]["tests"] = {"SHOP": "npm test"}
    assert CO.tests_for(ctx, repo, repo) == ("npm test", "npm test")
    bare = tmp_path / "home" / "plain"
    bare.mkdir()
    cmd, why = CO.tests_for(ctx, bare, bare)
    assert cmd is None and "coder.tests" in why


# ---------------- publishing ----------------
@pytest.fixture
def ready(env):
    origin = env["tmp"] / "origin.git"
    git(env["tmp"], "init", "-q", "--bare", str(origin))
    git(env["repo"], "remote", "add", "origin", str(origin))
    start(env, "ADD a double function with a test")
    env["origin"] = origin
    return env


def test_publishing_always_asks_then_pushes_the_branch(ready):
    env = ready
    j = job(env)
    out = env["guard"].run(env["reg"].get("code_publish"), {"job": 1})  # auto-approve lists it; it still asks
    (question,) = env["asked"]
    assert question.startswith(f"Push branch {j['branch']} to {env['origin']} and open a pull request (2 files changed")
    assert "tests passed" in question and question.endswith("Other people may be able to see it there")
    assert out.startswith(f"Pushed {j['branch']} to {env['origin']}.")
    assert git(env["origin"], "branch", "--list", "jarvis/*").strip("* ") == j["branch"]
    assert job(env)["state"] == "published"
    again = env["guard"].run(env["reg"].get("code_publish"), {"job": 1})
    assert again.startswith("Job 1 is already published") and len(env["asked"]) == 1


def test_a_no_pushes_nothing(ready):
    env = ready
    env["answer"]["yes"] = False
    assert env["guard"].run(env["reg"].get("code_publish"), {"job": 1}).startswith("DENIED")
    assert git(env["origin"], "branch", "--list") == "" and job(env)["state"] == "ready"


def test_on_github_the_answer_is_a_link_that_opens_the_pull_request(ready, monkeypatch):
    env = ready
    monkeypatch.setattr(CO, "web_address", lambda remote: ("github.com/acme/shop", "https://github.com/acme/shop"))
    out = env["guard"].run(env["reg"].get("code_publish"), {"job": 1})
    link = f"https://github.com/acme/shop/compare/{job(env)['branch']}?expand=1"
    assert job(env)["published"] == link and link in out and "press Create pull request" in out


def test_publishing_a_job_that_is_not_there_asks_nothing(env):
    assert env["guard"].run(env["reg"].get("code_publish"), {"job": 7}) == "There is no coding job 7. Use code_jobs to list them."
    start(env, "NOTHING to do here really")
    assert "has no branch to publish" in env["guard"].run(env["reg"].get("code_publish"), {"job": 1})
    assert env["asked"] == []


def test_without_a_remote_there_is_nowhere_to_push(env):
    start(env, "ADD a double function with a test")
    assert "has no 'origin' remote" in env["guard"].run(env["reg"].get("code_publish"), {"job": 1})
    assert job(env)["state"] == "ready"


@pytest.mark.parametrize("remote, shown, page", [
    ("https://github.com/acme/shop.git", "https://github.com/acme/shop.git", "https://github.com/acme/shop"),
    ("https://someone:ghp_secrettoken123@github.com/acme/shop", "https://github.com/acme/shop", "https://github.com/acme/shop"),
    ("git@github.com:acme/shop.git", "git@github.com:acme/shop.git", "https://github.com/acme/shop"),
    ("ssh://git@github.com/acme/shop.git", "ssh://github.com/acme/shop.git", "https://github.com/acme/shop"),
    ("https://gitlab.example.com/acme/shop.git", "https://gitlab.example.com/acme/shop.git", ""),
    ("/srv/git/shop.git", "/srv/git/shop.git", ""),
])
def test_a_remote_is_shown_without_its_password(remote, shown, page):
    assert CO.web_address(remote) == (shown, page)


# ---------------- looking at jobs, throwing one away ----------------
def test_jobs_can_be_listed_shown_and_discarded_after_a_yes(env):
    jobs = env["reg"].get("code_jobs")
    assert env["guard"].run(jobs, {}) == "No coding jobs yet."
    start(env, "ADD a double function with a test")
    j = job(env)
    assert env["guard"].run(jobs, {"action": "list"}).startswith('Job 1 (ready): "ADD a double function with a test" in shop')
    shown = env["guard"].run(jobs, {"action": "show", "job": 1})
    assert "feature.py" in shown and "tests/test_feature.py" in shown
    assert env["asked"] == []
    env["answer"]["yes"] = False
    assert env["guard"].run(jobs, {"action": "discard", "job": 1}).startswith("DENIED")
    assert Path(j["folder"]).is_dir()
    env["answer"]["yes"] = True
    out = env["guard"].run(jobs, {"action": "discard", "job": 1})
    assert out == "Discarded job 1: its folder and local branch are gone."
    assert env["asked"][-1].startswith('Throw away coding job 1 ("ADD a double function with a test")')
    assert not Path(j["folder"]).exists() and git(env["repo"], "branch", "--list", "jarvis/*") == ""
    assert job(env)["state"] == "discarded"
    assert env["guard"].run(jobs, {"action": "show", "job": 9}) == "There is no coding job 9. Use action=list to see them."


# ---------------- in the agent ----------------
def test_the_tools_come_with_the_agent_and_can_be_turned_off(tmp_path):
    from jarvis.agent import Agent
    from jarvis.memory.local import LocalMemory
    from jarvis.tools import build_registry

    def make(cfg, name):
        ws = tmp_path / name
        ws.mkdir()
        mem = LocalMemory(tmp_path / f"{name}.sqlite3")
        c = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / name / "data", cfg=cfg, memory=mem)
        return Agent(object(), mem, build_registry(cfg), Guard(c, lambda s: True, ws / "actions.jsonl"), c, cfg)

    on = make(DEFAULTS, "on").registry
    assert all(on.get(n) for n in ("code_task", "code_publish", "code_jobs"))
    assert on.get("code_publish").never_auto and on.get("code_task").risk_for({}, None).value == "confirm"
    off_cfg = copy.deepcopy(DEFAULTS)
    off_cfg["coder"]["enabled"] = False
    assert make(off_cfg, "off").registry.get("code_task") is None


def test_words_for_programming_bring_the_tools_to_the_local_brain(env):
    from jarvis import toolpick
    from jarvis.tools import build_registry

    reg = build_registry(DEFAULTS)
    CO.register(reg, env["ctx"])
    specs = reg.specs()
    budget = toolpick.budget_for(16384, toolpick.SHARE)
    for ask in ("fix the bug in my shop repo", "add a feature to the website code", "open a pull request for job 2"):
        assert "code_task" in [s.name for s in toolpick.pick(specs, ask, budget)] or \
               "code_publish" in [s.name for s in toolpick.pick(specs, ask, budget)], ask
