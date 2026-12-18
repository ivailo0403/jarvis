"""What JARVIS keeps about its own work: a daily diary and the methods that worked (skills).

Diary: data/diary/YYYY-MM-DD.md, one entry per request (time, what you asked, the answer, the
steps). Skills: data/skills.json, the steps of requests that worked, found again by the words of a
new request and shown to the brain as "a method that worked before". Both go through redact()
first, so passwords, keys and card numbers are never written down. Both live in JARVIS's data
folder, which file tools can't touch; the brain reads them only through read_diary and skills.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .redact import redact

FAILED = ("ERROR", "DENIED", "BLOCKED", "STOPPED", "Nothing on the page changed", "No such", "You already did")
WORD = re.compile(r"[^\W_]+", re.U)
STOP = set("""a an the and or but to of in on at for with from by about into over is are was be been it its this that
these those i me my you your we our he she they them can could would should will shall do does did please just
now then also some any all what which who how when where why there here up out so as if not no yes ok okay hey
jarvis sir go get let make""".split())
MAX_SKILLS = 200


def words(text: str) -> set[str]:
    return {w for w in (x.lower() for x in WORD.findall(text or "")) if w not in STOP and len(w) > 1}


# A saved skill is matched to future requests by the words of its `ask`, so a conversational reply
# makes a bad skill: "try again", "yes i have everything i think" and "open it for me please" were
# all stored (each continued a job, so each had steps), and their words then pulled unrelated steps
# into new requests. Two checks keep them out. An ask that opens with an answer word replies to
# something said before; "please", "ok" or "right" in front of a request do not, so they are not
# in that list. And whatever is asked must have two words that carry meaning once filler is gone.
ANSWER_OPENERS = set("""yes yeah yep yup no nope nah sure thanks thank ta correct exactly absolutely
definitely maybe cheers""".split())
FILLER = set("""try again retry redo continue ahead stop wait hold done thanks thank sure fine good great
maybe think actually really still correct right perfect cool nice yeah yep nope nah lovely cheers well
alright hmm um uh""".split())


def is_task(ask: str) -> bool:
    """True if `ask` reads like a request worth keeping as a skill, not a reply or a fragment."""
    toks = [x.lower() for x in WORD.findall(ask or "")]
    if not toks or toks[0] in ANSWER_OPENERS:
        return False
    return len(words(ask) - FILLER) >= 2


# Saying a target may be tested, or taking that back, is the user's decision each time it is made.
# It is never part of a remembered method: a skill once held authorize_target(...) with a WiFi
# name speech recognition had misheard, ready to be offered again. The lab tools say what is
# missing when a target has no permission, so a method does not need the step either.
CONSENT_STEPS = ("authorize_target(", "revoke_authorization(")


def method(steps: list[str]) -> list[str]:
    """The steps worth remembering: everything but giving or withdrawing permission."""
    return [s for s in steps if not s.startswith(CONSENT_STEPS)]


def step_text(name: str, args: dict[str, Any]) -> str:
    parts = []
    for k, v in args.items():
        v = v if isinstance(v, (int, float, bool)) else str(v)
        v = (v[:57] + "...") if isinstance(v, str) and len(v) > 60 else v
        parts.append(f"{k}={v!r}" if isinstance(v, str) else f"{k}={v}")
    return redact(f"{name}({', '.join(parts)})")


def worked_steps(messages: list[dict[str, Any]]) -> list[str]:
    """The tool steps of one request that did something, in order, with repeats folded."""
    results = {m.get("tool_call_id"): m.get("content", "") for m in messages if m["role"] == "tool"}
    runs: list[list] = []
    for m in messages:
        for tc in m.get("tool_calls") or []:
            if str(results.get(tc.id, "")).startswith(FAILED):
                continue
            s = step_text(tc.name, tc.arguments)
            if runs and runs[-1][0] == s:
                runs[-1][1] += 1
            else:
                runs.append([s, 1])
    return [s if n == 1 else f"{s} x{n}" for s, n in runs]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class Diary:
    def __init__(self, folder: Path):
        self.folder = folder

    def add(self, ask: str, answer: str, steps: list[str], brain: str, seconds: float,
            when: dt.datetime | None = None) -> None:
        when = when or dt.datetime.now()
        path = self.folder / f"{when:%Y-%m-%d}.md"
        self.folder.mkdir(parents=True, exist_ok=True)
        head = "" if path.exists() else f"# JARVIS diary, {when:%A %d %B %Y}\n"
        ask = " ".join(redact(ask).split())[:300]
        lines = [f"\n## {when:%H:%M} {ask}", f"- Answer ({brain or 'local'}, {seconds:.0f} s): "
                 + " ".join(redact(answer).split())[:600]]
        if steps:
            lines.append("- Steps: " + "; ".join(steps)[:900])
        with path.open("a", encoding="utf-8") as f:
            f.write(head + "\n".join(lines) + "\n")

    def read(self, day: str = "today") -> str:
        today = dt.date.today()
        d = (day or "today").strip().lower()
        if d == "today":
            date = today
        elif d == "yesterday":
            date = today - dt.timedelta(days=1)
        else:
            try:
                date = dt.date.fromisoformat(d)
            except ValueError:
                return "Give the day as today, yesterday or YYYY-MM-DD."
        path = self.folder / f"{date:%Y-%m-%d}.md"
        if not path.exists():
            days = sorted(p.stem for p in self.folder.glob("*.md"))[-7:] if self.folder.exists() else []
            return f"No diary for {date:%Y-%m-%d}." + (f" Days with a diary: {', '.join(days)}." if days else "")
        text = path.read_text(encoding="utf-8")
        return text if len(text) <= 6000 else "...(earlier entries left out)\n" + text[-6000:]


class Skills:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.items: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []
        if not isinstance(self.items, list):
            self.items = []
        self._tidy()

    def _tidy(self) -> None:
        """Bring skills saved by older versions up to today's rules, once, when any break them:
        drop chat fragments (see is_task) and permission steps (see method). The file as it was
        stays next to it as skills.json.bak."""
        kept = []
        for s in self.items:
            steps = method(s.get("steps") or []) if isinstance(s, dict) else []
            if len(steps) >= 2 and is_task(s.get("ask", "")):
                kept.append(s if len(steps) == len(s["steps"]) else {**s, "steps": steps})
        if kept == self.items:
            return
        self.items = kept
        try:
            self.path.with_suffix(self.path.suffix + ".bak").write_bytes(self.path.read_bytes())
            self.save()
        except OSError:
            pass

    def save(self) -> None:
        _write(self.path, json.dumps(self.items, ensure_ascii=False, indent=1))

    @staticmethod
    def _match(a: set[str], b: set[str]) -> float:
        if not a or not b:
            return 0.0
        shared = len(a & b)
        if shared < min(2, len(a), len(b)):
            return 0.0
        return shared / max(len(a), len(b))

    def learn(self, ask: str, steps: list[str], brain: str = "") -> dict[str, Any] | None:
        """Keep the method of a request that worked (two steps or more). A request like an earlier
        one updates it, keeping the shorter method."""
        steps = method(steps)
        if len(steps) < 2 or not is_task(ask):
            return None
        w = words(ask)
        if not w:
            return None
        best = max(self.items, key=lambda s: self._match(w, set(s["words"])), default=None)
        if best is not None and self._match(w, set(best["words"])) >= 0.6:
            if len(steps) <= len(best["steps"]):
                best.update(steps=steps[:12], brain=brain or best.get("brain", ""))
            best["ok"] = best.get("ok", 1) + 1
            best["last"] = time.time()
            skill = best
        else:
            skill = {"ask": " ".join(redact(ask).split())[:200], "words": sorted(w), "steps": steps[:12],
                     "brain": brain, "ok": 1, "last": time.time()}
            self.items.append(skill)
            if len(self.items) > MAX_SKILLS:
                self.items.sort(key=lambda s: s["last"])
                self.items = self.items[-MAX_SKILLS:]
        self.save()
        return skill

    def find(self, ask: str, limit: int = 2) -> list[dict[str, Any]]:
        w = words(ask)
        scored = sorted(((self._match(w, set(s["words"])), s) for s in self.items), key=lambda x: -x[0])
        return [s for score, s in scored if score >= 0.5][:limit]

    def listing(self) -> str:
        if not self.items:
            return "No saved skills yet. A request that works in two steps or more is saved as one."
        recent = sorted(reversed(self.items), key=lambda s: -s["last"])  # newest first, also when two share a time
        return "\n".join(f"{i}. '{s['ask']}': {' -> '.join(s['steps'])[:200]} (worked {s.get('ok', 1)}x)"
                         for i, s in enumerate(recent, 1))

    def forget(self, number: int) -> str:
        recent = sorted(reversed(self.items), key=lambda s: -s["last"])  # newest first, also when two share a time
        if not 1 <= int(number) <= len(recent):
            return f"There is no skill number {number}. Use skills with action=list to see them."
        gone = recent[int(number) - 1]
        self.items.remove(gone)
        self.save()
        return f"Forgot the skill for '{gone['ask']}'."


def register(reg, diary: Diary, skills: Skills) -> None:
    from .tools.registry import Tool, params

    reg.add(Tool("read_diary", "Read JARVIS's diary: what you were asked and what you did on a day "
                 "(today, yesterday or YYYY-MM-DD).", params([], day={"type": "string"}),
                 lambda ctx, day="today": diary.read(day), describe=lambda a: f"Read the diary for {a.get('day', 'today')}"))
    reg.add(Tool("skills", "Methods you saved from requests that worked. action=list shows them; action=forget with "
                 "number removes one (when the user says it's wrong).",
                 params(["action"], action={"type": "string", "enum": ["list", "forget"]}, number={"type": "integer"}),
                 lambda ctx, action, number=0: skills.listing() if action == "list" else skills.forget(number),
                 describe=lambda a: "List saved skills" if a.get("action") == "list" else f"Forget skill {a.get('number')}"))
