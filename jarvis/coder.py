"""Coding jobs: hand a repository and a goal to a coding agent, get back a branch to review.

JARVIS's own brain is not the programmer here. A coding agent does the work (Claude Code when it
is installed, or any command-line agent set under `coder.command` in config.yaml) and JARVIS is
the foreman:

1. `code_task` makes a new branch in its own folder (a git worktree under the workspace). Your
   copy of the repository is left exactly as it is, and what git ignores there (settings, keys,
   data) is not in the new folder at all.
2. The agent works in that folder, with a time limit and, for Claude Code, a spending limit. The
   goal reaches it on standard input and in a file, never on the command line.
3. JARVIS commits what changed, runs the repository's tests itself and reports: what changed,
   whether the tests pass, what the agent said and what it cost.
4. Nothing leaves this PC until `code_publish`, which pushes the branch and opens a pull request.
   That step always asks you first and can't be auto-approved.

The folder and the branch keep the work apart from yours; they are not a sandbox. The agent runs
as you, on this PC, so starting a job asks first unless you list `code_task` in tools.auto_approve.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .redact import redact
from .tools.registry import Registry, Risk, Tool, ToolContext, params

_LOCK = threading.Lock()  # the jobs file
_BUSY = threading.Lock()  # one coding job at a time
JOBS_KEPT = 30
GOAL_CHARS = 2000
SAID_CHARS = 1500
TEST_MINUTES = 15
# What Claude Code may do without anyone there to ask: read and edit files in its folder, and run the tests.
CLAUDE_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep", "Bash(python -m pytest *)", "Bash(pytest *)")
BRIEF = ("Work only inside this folder. Make the change, add or update tests for it where the project has tests, and "
         "run them. Do not push, do not open pull requests, do not change git settings and do not install system "
         "software. When you are done, reply with a short summary of what you changed and whether the tests pass.")
NO_AGENT = ("No coding agent is set up on this PC. Install Claude Code (in PowerShell: irm https://claude.ai/install.ps1 | iex, "
            "or: winget install Anthropic.ClaudeCode), or put another agent's command under coder.command in config.yaml. "
            "Then start JARVIS again.")
NO_GIT = "Git isn't installed, or isn't on the PATH. Install it (winget install Git.Git) and start JARVIS again."
JUNK = (":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/.pytest_cache/**", ":(exclude,glob)**/node_modules/**")


class CodeError(Exception):
    pass


def _flags() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _cfg(ctx: ToolContext) -> dict:
    return (ctx.cfg.get("coder") or {}) if isinstance(ctx.cfg, dict) else {}


def _clean(text: Any, limit: int) -> str:
    return redact(str(text or "")).strip()[:limit]


# ---- git ----------------------------------------------------------------------
def _git(cwd: Path, *args: str, timeout: int = 120) -> tuple[int, str]:
    exe = shutil.which("git")
    if not exe:
        raise CodeError(NO_GIT)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")  # never sit waiting for a password nobody can type
    try:
        r = subprocess.run([exe, *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=env, stdin=subprocess.DEVNULL, creationflags=_flags())
    except subprocess.TimeoutExpired:
        return 124, f"git {args[0]} took more than {timeout} seconds."
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def _must(cwd: Path, *args: str, timeout: int = 120) -> str:
    code, out = _git(cwd, *args, timeout=timeout)
    if code:
        raise CodeError(f"git {args[0]} failed: {out[-400:]}")
    return out


def find_repo(ctx: ToolContext, repo: str) -> Path:
    """The repository's folder from a path or a folder name. Only inside the user's folders, or one
    listed under coder.repos in config.yaml."""
    text = str(repo or "").strip().strip("\"'")
    if not text:
        raise CodeError("Which repository? Give its folder: a path, or the folder's name.")
    named = {str(k).lower(): Path(os.path.expanduser(str(v))) for k, v in (_cfg(ctx).get("repos") or {}).items()}
    found: Path | None = None
    if text.lower() in named:
        found = named[text.lower()]
    elif Path(text).expanduser().is_absolute() or "/" in text or "\\" in text:
        found = ctx.resolve(text)
    else:
        for root in [*ctx.allowed_roots, ctx.workspace]:
            for sub in ("", "GitHub", "Projects", "repos", "code"):
                base = Path(root).expanduser() / sub
                if not base.is_dir():
                    continue
                hit = next((d for d in base.iterdir() if d.is_dir() and d.name.lower() == text.lower()
                            and (d / ".git").exists()), None)
                if hit:
                    found = hit
                    break
            if found:
                break
    if found is None or not found.is_dir():
        raise CodeError(f"I can't find a repository called '{text}'. Give me its full folder path.")
    found = found.resolve()
    listed = any(found == p.resolve() for p in named.values() if p.exists())
    if not (listed or ctx.inside_roots(found)):
        raise CodeError(f"{found} is outside your folders. Add it under coder.repos in config.yaml if I should work on it.")
    if not (found / ".git").exists():
        raise CodeError(f"{found} is not a git repository (there is no .git in it).")
    return found


def _drop(root: Path, folder: str | Path, branch: str = "") -> str:
    """Remove a job's folder and, if given, its local branch. Returns "" or what went wrong.
    Windows can hold a folder for a moment after the program in it has ended, so this tries a few times."""
    out = ""
    for wait in (0, 0.3, 0.6, 1.2, 2.4):
        time.sleep(wait)
        code, out = _git(root, "worktree", "remove", "--force", str(folder))
        if not code or not Path(folder).exists():
            out = ""
            break
    if not out and branch:
        _git(root, "worktree", "prune")
        _git(root, "branch", "-D", branch)
    return out


def _slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())[:6]
    return "-".join(words)[:40].strip("-") or "job"


def web_address(remote: str) -> tuple[str, str]:
    """(address to show, https address of the project page or "") for a git remote, without any password in it."""
    remote = remote.strip()
    shown = re.sub(r"(?<=://)[^/@]+@", "", remote)
    m = re.match(r"^(?:https?://(?:[^/@]+@)?|git@|ssh://git@)(github\.com)[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", remote, re.I)
    return shown, (f"https://github.com/{m.group(2)}/{m.group(3)}" if m else "")


# ---- the agent ----------------------------------------------------------------
def claude_command(ctx: ToolContext, exe: str) -> tuple[list[str], dict[str, str], str]:
    """Claude Code, run once without a person (its documented `-p` mode). Returns (command, extra
    environment, label). The goal is not here: it goes in on standard input."""
    c = _cfg(ctx)
    key_file = Path(ctx.data_dir) / "anthropic.key"
    key = key_file.read_text(encoding="utf-8").strip() if key_file.is_file() else ""
    env = {"ANTHROPIC_API_KEY": key} if key else {}
    argv = [exe]
    if c.get("bare", True) and (key or os.environ.get("ANTHROPIC_API_KEY")):
        argv.append("--bare")  # no hooks, plug-ins or project instructions from the repository; uses the API key
    argv += ["-p", "--permission-mode", "acceptEdits", "--allowedTools", *CLAUDE_TOOLS, "--output-format", "json",
             "--max-budget-usd", f"{float(c.get('budget_usd', 2.0)):.2f}"]
    if c.get("model"):
        argv += ["--model", str(c["model"])]
    return argv, env, "Claude Code"


def agent_command(ctx: ToolContext, goal_file: Path, folder: Path) -> tuple[list[str], dict[str, str], str]:
    c = _cfg(ctx)
    custom = c.get("command")
    choice = str(c.get("agent") or "auto").lower()
    if custom and choice in ("auto", "command"):
        if not isinstance(custom, list) or not all(isinstance(x, str) for x in custom):
            raise CodeError("coder.command in config.yaml must be a list, like [aider, --message-file, '{goal_file}', --yes].")
        argv = [x.replace("{goal_file}", str(goal_file)).replace("{folder}", str(folder)) for x in custom]
        exe = shutil.which(argv[0]) or (argv[0] if Path(argv[0]).is_file() else "")
        if not exe:
            raise CodeError(f"The coding agent '{argv[0]}' from coder.command isn't installed or isn't on the PATH.")
        return [exe, *argv[1:]], {}, Path(argv[0]).stem
    exe = shutil.which("claude") if choice in ("auto", "claude") else None
    if not exe:
        raise CodeError(NO_AGENT)
    return claude_command(ctx, exe)


def _kill(p: subprocess.Popen) -> None:
    """End the agent and whatever it started."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=_flags())
        else:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        p.kill()
    except OSError:
        pass
    p.wait()


def run(ctx: ToolContext, argv: list[str] | str, cwd: Path, minutes: float, stdin_text: str = "",
        env: dict[str, str] | None = None) -> tuple[int | None, str, str]:
    """Run a long command in `cwd`. Returns (exit code or None if it was ended, output, why it was ended)."""
    stopped = getattr(ctx, "stopped", None)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as inp:
        inp.write(stdin_text.encode("utf-8"))
        inp.seek(0)
        extra: dict[str, Any] = {"creationflags": _flags()} if os.name == "nt" else {"start_new_session": True}
        p = subprocess.Popen(argv, cwd=str(cwd), stdin=inp, stdout=out, stderr=subprocess.STDOUT, shell=isinstance(argv, str),
                             env=dict(os.environ, **(env or {})), **extra)
        end, why = time.monotonic() + minutes * 60, ""
        while p.poll() is None:
            if callable(stopped) and stopped():
                why = "Stopped by the user."
            elif time.monotonic() > end:
                why = f"It took more than {minutes:g} minutes, so I stopped it."
            if why:
                _kill(p)
                break
            time.sleep(0.05)
        out.seek(0)
        text = out.read()[-200_000:].decode("utf-8", "replace")
    return (None if why else p.returncode), text, why


def read_reply(output: str) -> tuple[str, bool, float | None]:
    """(what the agent said, whether it reported an error, cost in dollars if known) from its output.
    Claude Code's JSON result is understood; anything else is taken as plain text."""
    text = output.strip()
    for piece in [text, *reversed(text.splitlines())]:
        piece = piece.strip()
        if piece.startswith("{") and piece.endswith("}"):
            try:
                d = json.loads(piece)
            except ValueError:
                continue
            if isinstance(d, dict) and "result" in d:
                cost = d.get("total_cost_usd")
                return str(d.get("result") or ""), bool(d.get("is_error")), float(cost) if isinstance(cost, (int, float)) else None
    return text[-SAID_CHARS:], False, None


# ---- tests --------------------------------------------------------------------
def tests_for(ctx: ToolContext, repo: Path, folder: Path) -> tuple[list[str] | str | None, str]:
    """(command, how it is shown) to test the work, or (None, why not). Only the user's config or a
    fixed pytest call: never a command the brain wrote."""
    own = (_cfg(ctx).get("tests") or {})
    for name, cmd in own.items():
        if str(name).lower() == repo.name.lower() and str(cmd).strip():
            return str(cmd), str(cmd)
    has_tests = any((folder / d).is_dir() and any((folder / d).rglob("test*.py")) for d in ("tests", "test"))
    ini = folder / "pyproject.toml"
    if has_tests or (folder / "pytest.ini").is_file() or (ini.is_file() and "[tool.pytest" in ini.read_text("utf-8", "replace")):
        python = next((str(p) for p in (repo / v / s / n for v in (".venv", "venv")
                                        for s, n in (("Scripts", "python.exe"), ("bin", "python"))) if p.is_file()),
                      sys.executable)
        return [python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"], "python -m pytest -q -x"
    return None, "I only know how to run pytest by myself; set coder.tests for this repository in config.yaml"


def run_tests(ctx: ToolContext, repo: Path, folder: Path) -> dict[str, Any]:
    cmd, shown = tests_for(ctx, repo, folder)
    if cmd is None:
        return {"state": "not run", "note": shown}
    code, out, why = run(ctx, cmd, folder, TEST_MINUTES, env={"PYTHONDONTWRITEBYTECODE": "1"})
    tail = "\n".join(out.strip().splitlines()[-12:])[-1200:]
    if why:
        return {"state": "not run", "note": why, "command": shown}
    if code == 0:
        return {"state": "passed", "command": shown, "tail": tail.splitlines()[-1] if tail else ""}
    if code == 5 or "No module named pytest" in out:
        return {"state": "not run", "command": shown,
                "note": "no tests were found" if code == 5 else "pytest isn't installed for this repository"}
    return {"state": "failed", "command": shown, "tail": tail}


# ---- the jobs file ------------------------------------------------------------
class Jobs:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def all(self) -> list[dict[str, Any]]:
        with _LOCK:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
            return [j for j in data if isinstance(j, dict) and "id" in j] if isinstance(data, list) else []

    def get(self, number: Any) -> dict[str, Any] | None:
        try:
            n = int(number)
        except (TypeError, ValueError):
            return None
        return next((j for j in self.all() if j["id"] == n), None)

    def save(self, job: dict[str, Any]) -> dict[str, Any]:
        items = self.all()
        with _LOCK:
            if "id" not in job:
                job["id"] = max((j["id"] for j in items), default=0) + 1
            items = [j for j in items if j["id"] != job["id"]] + [job]
            items.sort(key=lambda j: j["id"])
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(items[-JOBS_KEPT:], indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        return job


def store(ctx_or_dir) -> Jobs:
    folder = getattr(ctx_or_dir, "data_dir", ctx_or_dir)
    return Jobs(Path(folder) / "code_jobs.json")


def _line(job: dict[str, Any]) -> str:
    tests = job.get("tests") or {}
    where = f", published: {job['published']}" if job.get("published") else ""
    return (f"Job {job['id']} ({job.get('state', '?')}): \"{job.get('goal', '')[:80]}\" in {Path(job.get('repo', '')).name}, "
            f"{job.get('changed') or 'no changes'}, tests {tests.get('state', 'not run')}{where}")


def _report(job: dict[str, Any]) -> str:
    tests = job.get("tests") or {}
    mins = max(1, round(float(job.get("seconds") or 0) / 60))
    cost = f", ${job['cost']:.2f}" if isinstance(job.get("cost"), (int, float)) else ""
    out = [f"Coding job {job['id']}: {job.get('state')} after about {mins} min ({job.get('agent', 'agent')}{cost})."]
    if job.get("why"):
        out.append(job["why"])
    if job.get("branch"):
        out.append(f"Branch {job['branch']} in {job['folder']}: {job.get('changed')}.")
        if job.get("files"):
            out.append("Files: " + ", ".join(job["files"][:12]) + (" ..." if len(job["files"]) > 12 else ""))
        line = f"Tests: {tests.get('state', 'not run')}"
        line += f" ({tests['command']})" if tests.get("command") else ""
        line += f". {tests['note']}" if tests.get("note") else ""
        out.append(line + ("." if not line.endswith(".") else ""))
        if tests.get("state") == "failed" and tests.get("tail"):
            out.append("Test output ends:\n" + tests["tail"])
    if job.get("note"):
        out.append(job["note"])
    if job.get("said"):
        out.append("The agent said: " + job["said"])
    if job.get("published"):
        out.append(f"Published: {job['published']}")
    elif job.get("branch"):
        out.append(f"Nothing has left this PC. If the user wants it on the git host, use code_publish with job {job['id']} "
                   "(they are asked first). To throw it away, code_jobs with action=discard.")
    return "\n".join(out)


# ---- the tools ----------------------------------------------------------------
def code_task(ctx: ToolContext, repo: str, goal: str) -> str:
    goal = str(goal or "").strip()
    if len(goal.split()) < 3:
        return "ERROR: say what to build or fix in 'goal', with every detail the user gave."
    if not _BUSY.acquire(blocking=False):
        return "A coding job is already running. Wait for it to finish, or press Stop."
    folder: Path | None = None
    goal_file: Path | None = None
    root: Path | None = None
    branch, made = "", False
    try:
        root = find_repo(ctx, repo)
        code, base = _git(root, "rev-parse", "HEAD")
        if code:
            return f"ERROR: {root} has no commits yet, so there is nothing to branch from."
        stamp = time.strftime("%m%d-%H%M%S")
        branch = f"jarvis/{_slug(goal)}-{stamp}"
        folder = Path(ctx.workspace).expanduser() / "code" / f"{root.name}-{stamp}"
        goal_file = Path(ctx.data_dir) / "code" / f"goal-{stamp}.txt"
        goal_file.parent.mkdir(parents=True, exist_ok=True)
        prompt = f"{goal[:GOAL_CHARS]}\n\n{BRIEF}\n"
        goal_file.write_text(prompt, encoding="utf-8")
        argv, env, label = agent_command(ctx, goal_file, folder)  # before anything is made: no agent, no branch
        dirty = bool(_git(root, "status", "--porcelain")[1])
        folder.parent.mkdir(parents=True, exist_ok=True)
        _must(root, "worktree", "add", "-b", branch, str(folder), base)
        made = True
        began = time.monotonic()
        exit_code, output, why = run(ctx, argv, folder, float(_cfg(ctx).get("minutes", 20)), stdin_text=prompt, env=env)
        said, failed, cost = read_reply(output)
        job: dict[str, Any] = {"repo": str(root), "goal": _clean(goal, GOAL_CHARS), "agent": label, "base": base,
                               "when": time.time(), "said": _clean(said, SAID_CHARS)}
        if cost is not None:
            job["cost"] = cost
        if why:
            job["why"] = why
        elif exit_code or failed:
            job["why"] = f"The agent stopped with an error (exit code {exit_code})." if exit_code else "The agent reported an error."
        # Keep whatever it changed, even if it was cut short: a half-done branch can still be useful.
        _must(folder, "add", "-A", "--", ".", *JUNK)
        if _git(folder, "status", "--porcelain")[1]:
            message = Path(ctx.data_dir) / "code" / f"message-{stamp}.txt"
            first = " ".join(goal.split())[:66]
            message.write_text(f"{redact(first)}\n\nCoding job by JARVIS ({label}). The request:\n\n{_clean(goal, GOAL_CHARS)}\n",
                               encoding="utf-8")
            who = [] if _git(folder, "config", "user.email")[1] else ["-c", "user.name=JARVIS", "-c", "user.email=jarvis@localhost"]
            _must(folder, *who, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-F", str(message))
            message.unlink(missing_ok=True)
        changed = _git(folder, "diff", "--shortstat", base, "HEAD")[1].strip()
        job["seconds"] = time.monotonic() - began
        if not changed:
            _drop(root, folder, branch)
            made = False
            job["state"] = "stopped" if why else "failed" if job.get("why") else "nothing changed"
            return _report(store(ctx).save(job))
        job.update(branch=branch, folder=str(folder), changed=changed,
                   files=_git(folder, "diff", "--name-only", base, "HEAD")[1].splitlines())
        job["tests"] = {"state": "not run", "note": "the job was stopped"} if why else run_tests(ctx, root, folder)
        job["state"] = ("partial" if job.get("why") else "tests failed" if job["tests"]["state"] == "failed" else "ready")
        if dirty:
            job["note"] = f"Your own unsaved changes in {root.name} were left alone and are not part of this branch."
        made = False  # the job owns the branch and folder from here
        return _report(store(ctx).save(job))
    except CodeError as e:
        return f"ERROR: {e}"
    finally:
        try:
            if goal_file is not None:
                goal_file.unlink(missing_ok=True)
            if made and root is not None and folder is not None:  # something broke half-way: leave nothing behind
                _drop(root, folder, branch)
        except (CodeError, OSError):
            pass
        _BUSY.release()


def _publishable(box: Jobs, number: Any) -> dict[str, Any] | None:
    job = box.get(number)
    return job if job and job.get("branch") and not job.get("published") and Path(job.get("folder", "")).is_dir() else None


def code_publish(ctx: ToolContext, job: int | None = None) -> str:
    box = store(ctx)
    found = box.get(job)
    if found is None:
        return f"There is no coding job {job}. Use code_jobs to list them."
    if found.get("published"):
        return f"Job {found['id']} is already published: {found['published']}"
    if _publishable(box, job) is None:
        return f"Job {found['id']} has no branch to publish ({found.get('state')})."
    folder, branch = Path(found["folder"]), found["branch"]
    try:
        code, remote = _git(folder, "remote", "get-url", "origin")
        if code:
            return "ERROR: this repository has no 'origin' remote, so there is nowhere to push the branch."
        shown, page = web_address(remote)
        code, out = _git(folder, "push", "-u", "origin", branch, timeout=300)
        if code:
            return f"ERROR: the push did not work, so nothing was published. Git said: {redact(out)[-400:]}"
        link = ""
        gh = shutil.which("gh") if page and _cfg(ctx).get("gh", True) else None
        if gh:  # the title and text come from the commit, so no free text goes on a command line
            r = subprocess.run([gh, "pr", "create", "--fill", "--head", branch], cwd=str(folder), capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=120, stdin=subprocess.DEVNULL,
                               creationflags=_flags())
            m = re.search(r"https://github\.com/\S+/pull/\d+", (r.stdout or "") + (r.stderr or ""))
            link = m.group(0) if r.returncode == 0 and m else ""
        if link:
            found["published"] = link
            done = f"Pushed {branch} and opened a pull request: {link}"
        elif page:
            found["published"] = f"{page}/compare/{branch}?expand=1"
            done = (f"Pushed {branch} to {shown}. The pull request is one click away: open {found['published']} "
                    "and press Create pull request.")
        else:
            found["published"] = f"branch {branch} on {shown}"
            done = f"Pushed {branch} to {shown}. Open the pull request on that git host."
        found["state"] = "published"
        box.save(found)
        return done
    except CodeError as e:
        return f"ERROR: {e}"


def code_jobs(ctx: ToolContext, action: str = "list", job: int | None = None) -> str:
    box = store(ctx)
    if action == "list":
        items = box.all()
        return "\n".join(_line(j) for j in reversed(items[-10:])) if items else "No coding jobs yet."
    found = box.get(job)
    if found is None:
        return f"There is no coding job {job}. Use action=list to see them."
    if action == "show":
        text = _report(found)
        if found.get("branch") and Path(found.get("folder", "")).is_dir():
            try:
                text += "\n" + _git(Path(found["folder"]), "diff", "--stat", found["base"], "HEAD")[1][-1500:]
            except CodeError as e:
                text += f"\n({e})"
        return text
    if action == "discard":
        try:
            root = Path(found["repo"])
            if found.get("folder") and Path(found["folder"]).exists():
                wrong = _drop(root, found["folder"])
                if wrong:
                    return f"ERROR: I couldn't remove {found['folder']}: {wrong[-300:]}"
            if found.get("branch"):
                _git(root, "worktree", "prune")
                _git(root, "branch", "-D", found["branch"])
            kept = " The branch you published stays on the git host." if found.get("published") else ""
            found.update(state="discarded", branch="", folder="")
            box.save(found)
            return f"Discarded job {found['id']}: its folder and local branch are gone.{kept}"
        except CodeError as e:
            return f"ERROR: {e}"
    return "ERROR: action is list, show or discard."


def register(reg: Registry, ctx: ToolContext) -> None:
    box = store(ctx)

    def publish_summary(a: dict) -> str:
        job = _publishable(box, a.get("job"))
        if job is None:
            return f"Publish coding job {a.get('job')}"
        try:
            shown = web_address(_git(Path(job["folder"]), "remote", "get-url", "origin")[1])[0]
        except CodeError:
            shown = "its git host"
        return (f"Push branch {job['branch']} to {shown} and open a pull request ({job.get('changed')}; "
                f"tests {(job.get('tests') or {}).get('state', 'not run')}). Other people may be able to see it there")

    def jobs_summary(a: dict) -> str:
        job = box.get(a.get("job"))
        if a.get("action") == "discard" and job:
            return f"Throw away coding job {job['id']} (\"{job.get('goal', '')[:60]}\"): delete its folder and local branch"
        return f"Coding jobs: {a.get('action', 'list')}"

    reg.add(Tool(
        "code_task",
        "Hand a programming job to a coding agent. It works on a new branch in its own copy of the repository, runs the "
        "tests and reports what changed. repo = the repository's folder (a path, or the folder's name); goal = what to "
        "build or fix, with every detail the user gave. Takes several minutes. Nothing is pushed: code_publish does that.",
        params(["repo", "goal"], repo={"type": "string"}, goal={"type": "string"}),
        code_task, risk=Risk.CONFIRM,
        describe=lambda a: (f"Start a coding job in {a.get('repo', '?')}: \"{str(a.get('goal', ''))[:200]}\". A coding agent "
                            "works on a new branch in its own folder for up to "
                            f"{float(_cfg(ctx).get('minutes', 20)):g} minutes; with Claude Code that costs money")))
    reg.add(Tool(
        "code_publish",
        "Push a finished coding job's branch to its git host and open a pull request for the user to review. job = the "
        "job's number. The user is always asked first.",
        params(["job"], job={"type": "integer"}),
        code_publish, never_auto=True, describe=publish_summary,
        risk_fn=lambda a, c: Risk.CONFIRM if _publishable(box, a.get("job")) else Risk.SAFE))
    reg.add(Tool(
        "code_jobs",
        "Coding jobs so far. action=list; action=show with job for one job's report and changed files; action=discard "
        "with job to delete its folder and branch.",
        params([], action={"type": "string", "enum": ["list", "show", "discard"]}, job={"type": "integer"}),
        code_jobs, describe=jobs_summary,
        risk_fn=lambda a, c: Risk.CONFIRM if a.get("action") == "discard" and box.get(a.get("job")) else Risk.SAFE))
