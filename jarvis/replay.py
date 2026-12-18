"""Replay real requests against the current brain, to measure a change instead of guessing.

Benchmark leaderboards test other models on other tasks, so they can't say whether a new model
or setting is better for JARVIS. Its own past requests can. This takes 30-50 real asks from the
diary (or the list in data/replay_cases.json), sends each one to whatever brain is set up now,
and reports how many it answered, how long it took, how many rounds, which tools it chose and
what Claude charged. Save a run, change a model or a setting, run again, and compare the two.

    python -m jarvis --replay                                  # recent asks, with a report
    python -m jarvis --replay --replay-out before.json         # keep the result
    python -m jarvis --replay --replay-baseline before.json    # compare with an earlier run

A replay reads what JARVIS knows and changes none of it (see prepare):
- No tool runs. Each step gets "(dry run) Would have done: ..." back, so nothing is opened,
  sent, bought, written or deleted, and nothing needs approving.
- Nothing is added to memory, the diary or the skills. The steps it logs go to data/replay/.
- The requests are real, so the speed and cost log (data/usage.jsonl) counts them.

What that means for the numbers: "answered" says the brain reached a final answer without
getting stuck, going offline or running out of steps. It does not say the job was done right,
because no tool ran, and a request that needs to read something first gets no further than
planning it. Use a replay to compare speed, rounds, tool choice and cost between two set-ups.
The first request of a run includes the model's cold start.

When the brain is Claude the past requests are sent to Anthropic and each answer costs money, so
the command asks first unless --yes is given.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from pathlib import Path
from typing import Any, Callable

from .journal import is_task

ASK = re.compile(r"^##\s+\d\d:\d\d\s+(.+?)\s*$")


def collect_cases(data_dir: Path, limit: int = 40) -> list[str]:
    """The asks to replay: the list in data/replay_cases.json when there is one (a list, or
    {"cases": [...]}), else recent asks from the diary: newest day first, each once, replies
    and fragments left out."""
    curated = data_dir / "replay_cases.json"
    if curated.exists():
        try:
            raw = json.loads(curated.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = []
        listed = raw.get("cases", []) if isinstance(raw, dict) else raw
        listed = listed if isinstance(listed, list) else []
        return [c.strip() for c in listed if isinstance(c, str) and c.strip()][:max(0, limit)]
    cases: list[str] = []
    seen: set[str] = set()
    for md in sorted((data_dir / "diary").glob("*.md"), reverse=True):
        try:
            lines = md.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            m = ASK.match(line)
            if not m:
                continue
            ask = m.group(1).strip()
            if ask.lower() in seen or not is_task(ask):
                continue
            seen.add(ask.lower())
            cases.append(ask)
    return cases[:max(0, limit)]


class ReadOnlyMemory:
    """JARVIS's memory for a replay: it can be asked, and nothing said is kept."""

    def __init__(self, inner: Any):
        self.inner = inner
        self.name = getattr(inner, "name", "")

    def recall(self, query: str, limit: int = 5) -> list[str]:
        return self.inner.recall(query, limit=limit)

    def recent(self, limit: int = 12) -> list[str]:
        recent = getattr(self.inner, "recent", None)
        return recent(limit=limit) if recent else []

    def record(self, role: str, text: str) -> None:
        pass

    def remember(self, fact: str) -> None:
        pass

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self.inner.close()


def prepare(agent: Any, folder: Path) -> None:
    """Set an agent up for a replay: it reads what JARVIS knows and changes none of it. No tool
    runs, nothing is added to memory, the diary or the skills, and the log of its steps goes to
    `folder` (data/replay/) instead of the action log."""
    guard = agent.guard
    guard.dry_run = True
    # Nothing runs in a dry run, so there is nothing for the user to approve. The answer is tied
    # to the dry run itself: were it ever switched off, every confirmation would be refused.
    guard.confirm = lambda summary: guard.dry_run is True
    folder.mkdir(parents=True, exist_ok=True)
    guard.log_path = folder / "actions.jsonl"
    agent.memory = agent.ctx.memory = ReadOnlyMemory(agent.memory)
    agent.notes = False


def run_case(agent: Any, ask: str) -> dict[str, Any]:
    """Ask one thing as the start of a new conversation and record how it went."""
    agent.reset()
    agent.last_tools = set()  # no tools carried over from the case before
    began = time.monotonic()
    try:
        answer = agent.ask(ask)
    except Exception as e:  # one bad case never stops the run
        return {"ask": ask, "worked": False, "error": f"{type(e).__name__}: {e}"[:200],
                "seconds": round(time.monotonic() - began, 2), "rounds": 0, "steps": 0, "tools": [], "cost": 0.0}
    m = dict(agent.last_meter or {})
    return {
        "ask": ask,
        "answer": " ".join((answer or "").split())[:200],
        "worked": bool(m.get("worked")),
        "brain": m.get("brain") or getattr(agent, "answered_by", ""),
        "model": m.get("model", ""),
        "seconds": m.get("seconds", round(time.monotonic() - began, 2)),
        "rounds": m.get("rounds", 0),
        "steps": m.get("tools", 0),
        "tools": sorted(getattr(agent, "last_tools", None) or ()),
        "in": m.get("in", 0), "out": m.get("out", 0),
        "cache_read": m.get("cache_read", 0), "cache_write": m.get("cache_write", 0),
        "cost": m.get("cost", 0.0),
    }


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    worked = sum(1 for r in results if r.get("worked"))
    secs = [float(r.get("seconds") or 0) for r in results]
    return {
        "cases": n,
        "worked": worked,
        "worked_pct": round(100 * worked / n, 1) if n else 0.0,
        "median_seconds": round(statistics.median(secs), 1) if secs else 0.0,
        "total_seconds": round(sum(secs), 1),
        "avg_rounds": round(statistics.mean(r.get("rounds") or 0 for r in results), 1) if n else 0.0,
        "total_cost": round(sum(float(r.get("cost") or 0) for r in results), 4),
    }


def replay(agent: Any, cases: list[str], on_case: Callable[[int, int, dict[str, Any]], None] | None = None
           ) -> dict[str, Any]:
    """Run every case in turn. Ctrl+C stops after the cases done so far, which are still reported."""
    results: list[dict[str, Any]] = []
    stopped = False
    for i, ask in enumerate(cases, 1):
        try:
            r = run_case(agent, ask)
        except KeyboardInterrupt:
            stopped = True
            break
        results.append(r)
        if on_case:
            on_case(i, len(cases), r)
    run = {"when": round(time.time()), "brain": brain_label(agent), "summary": summary(results), "results": results}
    if stopped:
        run["stopped"] = True
    return run


def brain_label(agent: Any) -> str:
    """Which set-up answered, for the report: the mode and the models behind it."""
    mode = getattr(agent, "mode", "") or "local"
    local = getattr(getattr(agent, "brain", None), "model", "") or ""
    cloud = getattr(getattr(agent, "cloud", None), "model", "") or ""
    models = {"local": local, "claude": cloud}.get(mode, " + ".join(x for x in (local, cloud) if x))
    return f"{mode} ({models})" if models else mode


def _change(now: float, was: float, unit: str = "", lead: str = "") -> str:
    diff = round(now - was, 4)
    return f"{lead}{now:g}{unit} (was {lead}{was:g}{unit}, {'+' if diff >= 0 else '-'}{lead}{abs(diff):g}{unit})"


def report(run: dict[str, Any], baseline: dict[str, Any] | None = None) -> str:
    """The run in a few lines. With a baseline: what changed, and the asks whose outcome flipped."""
    s = run["summary"]
    lines = [f"{s['cases']} request{'' if s['cases'] == 1 else 's'} replayed on {run.get('brain') or '?'}"
             + (" (stopped early)" if run.get("stopped") else ""),
             f"  answered     {s['worked']} of {s['cases']} ({s['worked_pct']:g}%)",
             f"  median time  {s['median_seconds']:g} s a request ({s['total_seconds']:g} s in all)",
             f"  rounds       {s['avg_rounds']:g} a request",
             f"  Claude cost  ${s['total_cost']:g}"]
    if baseline and isinstance(baseline.get("summary"), dict):
        b = baseline["summary"]
        lines += ["", f"Against the earlier run on {baseline.get('brain') or '?'}:",
                  "  answered     " + _change(s["worked_pct"], float(b.get("worked_pct") or 0), "%"),
                  "  median time  " + _change(s["median_seconds"], float(b.get("median_seconds") or 0), " s"),
                  "  rounds       " + _change(s["avg_rounds"], float(b.get("avg_rounds") or 0)),
                  "  Claude cost  " + _change(s["total_cost"], float(b.get("total_cost") or 0), lead="$")]
        before = {r.get("ask"): bool(r.get("worked")) for r in baseline.get("results") or []}
        lost = [r["ask"] for r in run["results"] if before.get(r["ask"]) is True and not r.get("worked")]
        won = [r["ask"] for r in run["results"] if before.get(r["ask"]) is False and r.get("worked")]
        if lost:
            lines += ["", f"Answered before, not now ({len(lost)}):"] + [f"  {a[:70]}" for a in lost[:10]]
        if won:
            lines += ["", f"Answered now, not before ({len(won)}):"] + [f"  {a[:70]}" for a in won[:10]]
    slow = sorted(run["results"], key=lambda r: -float(r.get("seconds") or 0))[:3]
    if slow:
        lines += ["", "Slowest:"]
        lines += [f"  {float(r.get('seconds') or 0):6.1f} s  {r['ask'][:60]}" for r in slow]
    failed = [r for r in run["results"] if not r.get("worked")]
    if failed:
        lines += ["", f"Not answered ({len(failed)}):"]
        for r in failed[:10]:  # with what it said instead, which is usually the reason
            why = str(r.get("error") or r.get("answer") or "")[:70]
            lines.append(f"  {r['ask'][:60]}" + (f"\n      {why}" if why else ""))
    return "\n".join(lines)
