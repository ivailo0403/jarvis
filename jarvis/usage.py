"""Speed and cost: how long each answer took, how many tokens it used and what the cloud brain charged for it.

Every request leaves one line in data/usage.jsonl: when, which brain, how many rounds and tool steps,
seconds in total and in the brain, tokens read and written (and read again from the provider's cache), the
cost in US dollars, and how much the output shrinking saved. The question itself is not written here
(the diary has it). Claude's costs are estimates from Anthropic's published prices per million tokens;
OpenRouter says what it charged with every answer, and that figure is used as it is; the local model
costs nothing.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

# US dollars per million tokens: (input, output, cache read). Writing to the 5-minute cache costs 1.25x
# input. From Anthropic's price list (November 2026); where it names no cache-read price, a tenth of the
# input price. Haiku 5.5 costs more above 100K tokens of prompt, which JARVIS never sends (its history
# is cut at about 24K characters).
PRICES = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
NAMES = {"claude-fable-5-2": "Claude Fable 5.2", "claude-opus-5-5": "Claude Opus 5.5", "claude-opus-5": "Claude Opus 5",
         "claude-opus-4-8": "Claude Opus 4.8", "claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-sonnet-5": "Claude Sonnet 5",
         "claude-haiku-5-5": "Claude Haiku 5.5",
         # through OpenRouter (brain/openrouter.py)
         "deepseek/deepseek-v4.1-flash": "DeepSeek V4.1 Flash", "deepseek/deepseek-v4-pro-0813": "DeepSeek V4 Pro",
         "anthropic/claude-fable-5.2": "Claude Fable 5.2 (OpenRouter)"}
PERIODS = {"today": "Today", "7d": "Last 7 days", "30d": "Last 30 days", "month": "This month"}
MAX_BYTES = 5_000_000  # then the file starts again (the old one kept as usage.old.jsonl)


def price_of(model: str) -> tuple[float, float, float] | None:
    model = (model or "").lower()
    if model in PRICES:
        return PRICES[model]
    for name in sorted(PRICES, key=len, reverse=True):  # "claude-haiku-5-5-20261101" and the like
        if model.startswith(name):
            return PRICES[name]
    return None


def name_of(model: str, paid: bool = False) -> str:
    """What a model is called in reports. A model nobody was charged for and no price list knows is the local one."""
    model = model or ""
    return NAMES.get(model) or (model if model and (paid or price_of(model)) else "Local model")


def cost(model: str, inp: int, out: int, cache_read: int = 0, cache_write: int = 0) -> float:
    """Dollars for one call. `inp` is the uncached input only, as Claude reports it."""
    p = price_of(model)
    if p is None:
        return 0.0
    return (inp * p[0] + out * p[1] + cache_read * p[2] + cache_write * p[0] * 1.25) / 1_000_000


class Meter:
    """Counts one request: each brain round and each tool step."""

    def __init__(self) -> None:
        self.began = time.monotonic()
        self.rounds = 0
        self.tools = 0
        self.brain_s = 0.0
        self.tool_s = 0.0
        self.tokens = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
        self.cost = 0.0
        self.cloud = False  # a cloud brain answered at least one round
        self.models: dict[str, int] = defaultdict(int)
        self.tps: list[float] = []
        self.shrunk = [0, 0]  # characters before and after shrinking tool output
        self.checks = 0  # safety checks the model made on its own steps (tools.safety)

    def brain(self, seconds: float, usage: dict[str, Any] | None, label: str = "", check: bool = False) -> None:
        """One brain call. check: a safety check on a step, not a round of the work: its time, tokens
        and cost count, but it is no round and does not name the model that did the request."""
        self.brain_s += seconds
        u = usage or {}
        model = str(u.get("model") or label or "")
        if check:
            self.checks += 1
        else:
            self.rounds += 1
            self.models[model] += 1
        for k in self.tokens:
            self.tokens[k] += int(u.get(k) or 0)
        if u.get("cloud"):
            self.cloud = self.cloud or not check
            if isinstance(u.get("cost"), (int, float)):  # the provider's own figure (OpenRouter)
                self.cost += float(u["cost"])
            else:
                self.cost += cost(model, int(u.get("in") or 0), int(u.get("out") or 0), int(u.get("cache_read") or 0),
                                  int(u.get("cache_write") or 0))
        if u.get("tps") and not check:
            self.tps.append(float(u["tps"]))

    def tool(self, seconds: float, before: int, after: int) -> None:
        self.tools += 1
        self.tool_s += seconds
        self.shrunk[0] += before
        self.shrunk[1] += after

    def done(self, brain: str, worked: bool) -> dict[str, Any]:
        model = max(self.models, key=self.models.get) if self.models else ""
        rec = {"ts": round(time.time(), 1), "brain": brain, "model": model, "worked": worked,
               "seconds": round(time.monotonic() - self.began, 2), "brain_s": round(self.brain_s, 2),
               "tool_s": round(self.tool_s, 2), "rounds": self.rounds, "tools": self.tools, **self.tokens,
               "cost": round(self.cost, 6), "saved": max(0, self.shrunk[0] - self.shrunk[1])}
        if self.tps:
            rec["tps"] = round(statistics.mean(self.tps), 1)
        if self.cloud:
            rec["cloud"] = True
        if self.checks:
            rec["checks"] = self.checks
        return rec


class UsageLog:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def add(self, rec: dict[str, Any]) -> None:
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                    os.replace(self.path, self.path.with_name("usage.old.jsonl"))
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except OSError:
            pass  # the meter must never cost an answer

    def records(self, since: float = 0.0) -> list[dict[str, Any]]:
        out = []
        for p in (self.path.with_name("usage.old.jsonl"), self.path):
            try:
                with p.open(encoding="utf-8") as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(r, dict) and r.get("ts", 0) >= since:
                            out.append(r)
            except OSError:
                continue
        return out

    def report(self, period: str = "7d", now: dt.datetime | None = None) -> dict[str, Any]:
        period = period if period in PERIODS else "7d"
        now = now if now is not None and now.tzinfo else (now or dt.datetime.now()).astimezone()
        today = now.date()
        first = {"today": today, "7d": today - dt.timedelta(days=6), "30d": today - dt.timedelta(days=29),
                 "month": today.replace(day=1)}[period]
        since = dt.datetime.combine(first, dt.time(0), now.tzinfo).timestamp()
        recs = [r for r in self.records(since) if r.get("ts", 0) < now.timestamp() + 60]
        days = {(first + dt.timedelta(days=i)).isoformat(): {"day": (first + dt.timedelta(days=i)).isoformat(),
                                                             "requests": 0, "cost": 0.0}
                for i in range((today - first).days + 1)}
        by_brain: dict[str, dict[str, Any]] = {}
        secs = []
        for r in recs:
            day = dt.datetime.fromtimestamp(r["ts"], now.tzinfo).date().isoformat()
            if day in days:
                days[day]["requests"] += 1
                days[day]["cost"] += float(r.get("cost") or 0)
            key = r.get("model") or r.get("brain") or "local"
            b = by_brain.setdefault(key, {"name": name_of(key, bool(r.get("cloud"))), "requests": 0,
                                          "seconds": [], "in": 0, "out": 0, "cache_read": 0, "cost": 0.0, "tps": []})
            b["requests"] += 1
            b["seconds"].append(float(r.get("seconds") or 0))
            for k in ("in", "out", "cache_read"):
                b[k] += int(r.get(k) or 0)
            b["cost"] += float(r.get("cost") or 0)
            if r.get("tps"):
                b["tps"].append(float(r["tps"]))
            secs.append(float(r.get("seconds") or 0))
        brains = []
        for key, b in sorted(by_brain.items(), key=lambda kv: -kv[1]["requests"]):
            brains.append({"model": key, "name": b["name"], "requests": b["requests"],
                           "median_s": round(statistics.median(b["seconds"]), 1) if b["seconds"] else 0,
                           "in": b["in"], "out": b["out"], "cache_read": b["cache_read"], "cost": round(b["cost"], 4),
                           "tps": round(statistics.mean(b["tps"]), 1) if b["tps"] else None})
        slow = sorted(recs, key=lambda r: -float(r.get("seconds") or 0))[:8]
        return {
            "period": period, "label": PERIODS[period], "from": first.isoformat(), "to": today.isoformat(),
            "requests": len(recs), "worked": sum(1 for r in recs if r.get("worked")),
            "median_s": round(statistics.median(secs), 1) if secs else 0,
            "p90_s": round(sorted(secs)[int(0.9 * (len(secs) - 1))], 1) if secs else 0,
            "cost": round(sum(float(r.get("cost") or 0) for r in recs), 4),
            "tokens": sum(int(r.get("in") or 0) + int(r.get("out") or 0) + int(r.get("cache_read") or 0) for r in recs),
            "saved": sum(int(r.get("saved") or 0) for r in recs),
            "brains": brains, "by_day": [dict(d, cost=round(d["cost"], 4)) for d in days.values()],
            "slowest": [{"ts": r["ts"], "seconds": r.get("seconds"), "rounds": r.get("rounds"), "tools": r.get("tools"),
                         "brain_s": r.get("brain_s"), "tool_s": r.get("tool_s"),
                         "name": name_of(r.get("model", ""), bool(r.get("cloud")))}
                        for r in slow],
        }


def dollars(x: float) -> str:
    if x == 0:
        return "$0"
    if x < 0.01:
        return f"${x:.4f}"
    return f"${x:,.2f}"


def _only_claude(rep: dict[str, Any]) -> bool:
    return not any(b.get("cost") and "/" in str(b.get("model", "")) for b in rep.get("brains") or [])


def summary(rep: dict[str, Any]) -> str:
    if not rep["requests"]:
        return f"No requests {rep['label'].lower()} yet."
    lines = [f"{rep['label']}: {rep['requests']} request{'s' if rep['requests'] != 1 else ''}, "
             f"half answered within {rep['median_s']} s and 9 in 10 within {rep['p90_s']} s. "
             f"{'Claude' if _only_claude(rep) else 'The cloud brains'} cost about {dollars(rep['cost'])}."]
    for b in rep["brains"]:
        bit = f"{b['name']}: {b['requests']} request{'s' if b['requests'] != 1 else ''}, typically {b['median_s']} s"
        if b["cost"]:
            bit += f", {dollars(b['cost'])}"
        if b.get("tps"):
            bit += f", {b['tps']} tokens a second"
        lines.append(bit + ".")
    if rep["saved"]:
        lines.append(f"Shrinking tool output saved about {rep['saved'] // 4:,} tokens.".replace(",", " "))
    return "\n".join(lines)


def register(reg: Any, log: UsageLog) -> None:
    from .tools.registry import Tool, params

    def usage_report(ctx: Any, period: str = "7d") -> str:
        return summary(log.report(period))

    reg.add(Tool("usage_report",
                 "How fast JARVIS has been answering and what the cloud brain (Claude, OpenRouter) has cost: requests, "
                 "typical and slow answer times, tokens and dollars per brain. period: today, 7d (default), 30d or month.",
                 params([], period={"type": "string", "enum": list(PERIODS)}), usage_report))
