"""A saved task list JARVIS works through: plan, do, check off, one step at a time.

A small local model loses the thread on a job with several steps. It does the first thing and
forgets the rest, or goes round the same step twice. So for a job that needs more than a couple of
steps JARVIS writes the steps down first, then works through them, marking each done only once it
has really done it. The list is saved (<data>/plan.json) and shown back at the start of every
request, so a long job survives the tool loop, a trimmed history, even a restart.

One plan at a time: the job in hand. Starting a new one replaces it. The brain clears a plan when
the job is finished or dropped, and a plan whose steps are all done, or that has sat untouched for
hours, clears itself so it never haunts the next, unrelated request.

This is a list, not a second brain: there are no sub-agents here. The same brain keeps its own
place on the page.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from .redact import redact
from .tools.registry import Registry, Tool, ToolContext, params

_LOCK = threading.Lock()
MAX_STEPS = 12  # a plan longer than this is a sign the job should be broken up, not a to-do list
STEP_CHARS = 200
GOAL_CHARS = 200
STALE_AFTER = 6 * 3600  # a plan left untouched this long is from a job that moved on; drop it


class Plan:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    # ---- storage ----
    def _read(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            return None
        steps = [{"text": str(s.get("text", "")), "done": bool(s.get("done"))}
                 for s in data["steps"] if isinstance(s, dict) and str(s.get("text", "")).strip()]
        if not steps:
            return None
        return {"goal": str(data.get("goal", "")), "steps": steps,
                "made": float(data.get("made") or 0), "updated": float(data.get("updated") or 0)}

    def _write(self, plan: dict[str, Any] | None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if plan is None:
            self.path.unlink(missing_ok=True)
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    # ---- reading ----
    def current(self) -> dict[str, Any] | None:
        """The live plan, or None. A finished or stale one is dropped and counts as none."""
        with _LOCK:
            plan = self._read()
            if plan is None:
                return None
            done = all(s["done"] for s in plan["steps"])
            stale = plan["updated"] and time.time() - plan["updated"] > STALE_AFTER
            if done or stale:
                self._write(None)
                return None
            return plan

    def active(self) -> bool:
        return self.current() is not None

    # ---- changing ----
    def set(self, goal: str, steps: list[str]) -> dict[str, Any]:
        clean = [" ".join(redact(str(s)).split())[:STEP_CHARS] for s in steps if str(s).strip()][:MAX_STEPS]
        now = time.time()
        plan = {"goal": " ".join(redact(goal).split())[:GOAL_CHARS],
                "steps": [{"text": s, "done": False} for s in clean], "made": now, "updated": now}
        with _LOCK:
            self._write(plan if plan["steps"] else None)
        return plan

    def done(self, number: int) -> dict[str, Any] | None:
        with _LOCK:
            plan = self._read()
            if plan is None or not 1 <= int(number) <= len(plan["steps"]):
                return None
            plan["steps"][int(number) - 1]["done"] = True
            plan["updated"] = time.time()
            self._write(plan)
            return plan

    def add(self, text: str) -> dict[str, Any] | None:
        step = " ".join(redact(str(text)).split())[:STEP_CHARS]
        if not step:
            return None
        with _LOCK:
            plan = self._read()
            if plan is None or len(plan["steps"]) >= MAX_STEPS:
                return None
            plan["steps"].append({"text": step, "done": False})
            plan["updated"] = time.time()
            self._write(plan)
            return plan

    def clear(self) -> bool:
        with _LOCK:
            had = self._read() is not None
            self._write(None)
            return had

    # ---- shown to the brain ----
    def context_lines(self) -> list[str]:
        plan = self.current()
        if plan is None:
            return []
        goal = plan["goal"]
        lines = ["You are part-way through a job" + (f': "{goal}".' if goal else ".")]
        nxt = True
        for i, s in enumerate(plan["steps"], 1):
            mark = "x" if s["done"] else " "
            tail = ""
            if not s["done"] and nxt:
                tail, nxt = "   <- do this next", False
            lines.append(f"  [{mark}] {i}. {s['text']}{tail}")
        lines.append("Keep working through the open steps. Mark one done with plan(action='done', number=N) only once "
                     "you have really done it, and clear the plan with plan(action='clear') when the whole job is done.")
        return lines


def store(ctx_or_dir) -> Plan:
    folder = getattr(ctx_or_dir, "data_dir", ctx_or_dir)
    return Plan(Path(folder) / "plan.json")


def _show(plan: dict[str, Any] | None) -> str:
    if plan is None:
        return "No plan right now."
    out = [f'Plan: "{plan["goal"]}"' if plan["goal"] else "Plan:"]
    for i, s in enumerate(plan["steps"], 1):
        out.append(f"  [{'x' if s['done'] else ' '}] {i}. {s['text']}")
    left = sum(1 for s in plan["steps"] if not s["done"])
    out.append(f"{left} step{'' if left == 1 else 's'} left." if left else "All steps done.")
    return "\n".join(out)


def plan(ctx: ToolContext, action: str = "show", goal: str = "", steps: list | None = None,
         step: str = "", number: int | None = None) -> str:
    box = store(ctx)
    if action == "set":
        items = steps if isinstance(steps, list) else ([steps] if isinstance(steps, str) and steps.strip() else [])
        if len(items) < 2:
            return "ERROR: give at least two steps in 'steps' (a one-step job needs no plan)."
        return "Plan set. Work through it, step by step.\n" + _show(box.set(goal, items))
    if action == "done":
        if number is None:
            return "ERROR: which step? Give its number."
        got = box.done(int(number))
        return (_show(got) if got else f"There is no step {number} to mark done. Use action='show' to see the plan.")
    if action == "add":
        got = box.add(step)
        return ("Added.\n" + _show(got)) if got else "ERROR: nothing to add (no plan, it is full, or the step is empty)."
    if action == "clear":
        return "Plan cleared." if box.clear() else "There was no plan to clear."
    return _show(box.current())


def register(reg: Registry) -> None:
    reg.add(Tool(
        "plan",
        "Your task list for a job that takes several steps. action='set' with goal and steps (a list) writes the "
        "steps down before you start a multi-step job; action='done' with number marks a step finished once you have "
        "really done it; action='add' with step adds a step you discover along the way; action='clear' when the job "
        "is done; action='show' to see it. The open steps are shown back to you on every message, so use this to keep "
        "your place on a long job instead of trying to hold it all in your head. A one- or two-step job needs no plan.",
        params([], action={"type": "string", "enum": ["set", "done", "add", "clear", "show"]},
               goal={"type": "string"}, steps={"type": "array", "items": {"type": "string"}},
               step={"type": "string"}, number={"type": "integer"}),
        plan,
        describe=lambda a: {
            "set": "Write a plan: " + str(a.get("goal", ""))[:60],
            "done": f"Mark plan step {a.get('number')} done",
            "add": "Add a plan step: " + str(a.get("step", ""))[:50],
            "clear": "Clear the plan",
        }.get(a.get("action", "show"), "Show the plan")))
