"""Learning from mistakes: what went wrong is written down, and a lesson becomes a standing rule
only when you say yes.

Three things mark a request as having gone wrong:
- corrected: your next message says so ("no, I said the blue one", "that's wrong", "try again").
- stuck:     JARVIS went round in circles, or ran out of steps.
- claimed:   it said it had done something that it had not.

Each is kept in <data>/lessons.json with the request, what was tried and, for a correction, your
words. When you correct it, the brain is told so for that one request and may propose a lesson
("When asked for X, do Y first").

A proposed lesson changes nothing. It becomes a standing rule (rules.json, kind "do") only through
`lessons` with action=approve, and that step always asks you with the exact wording, by voice, in
the text box or on the phone. It can't be auto-approved from config. So neither the model nor a web
page can teach JARVIS anything behind your back, and a bad lesson costs one "no".
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from .redact import redact
from .tools.registry import Registry, Risk, Tool, ToolContext, params

_LOCK = threading.Lock()
MISTAKES_KEPT = 30
LESSONS_KEPT = 20  # waiting for a yes at most; the oldest go first
TEXT_CHARS = 200
TRIED_CHARS = 300
KINDS = {"corrected": "you corrected me", "stuck": "I got stuck", "steps": "I ran out of steps",
         "claimed": "I said it was done when it was not"}

# A plain "no" answers a question JARVIS asked; after a statement it says the statement was wrong.
_NO = r"(?:no+|nope|nah|не)(?![\w'])(?!\s+(?:problem|worries|thanks|thank|need|rush|matter|idea|one|more)\b)"
_OTHER = (r"(?:wrong|incorrect|not (?:that|this|what|the|quite|right|like)|"
          r"that(?:'s| is| was) (?:not|wrong|incorrect)|that (?:isn'?t|wasn'?t)|"
          r"(?:that|it|this) (?:didn'?t|did not|doesn'?t|does not) work|"
          r"i (?:said|meant|asked|told you|didn'?t (?:say|ask|mean))|"
          r"you (?:didn'?t|did not|got (?:it|that) wrong|made a mistake|misheard|misunderstood|are wrong|were wrong)|"
          r"still (?:not|wrong|no|nothing|the same)|try (?:it |that )?again|(?:do|say) (?:it|that) again|again|"
          r"грешно|грешка|казах|опитай пак|пак опитай)(?![\w'])")
NO = re.compile(r"^\W*" + _NO, re.I)
OTHER = re.compile(r"^\W*" + _OTHER, re.I)


def is_correction(request: str, last_answer: str) -> bool:
    """The user is saying the previous answer was wrong, going by how the request opens."""
    if not (last_answer or "").strip():
        return False  # nothing to correct yet
    if OTHER.match(request or ""):
        return True
    return bool(NO.match(request or "")) and not last_answer.rstrip().endswith("?")


def _clean(text: Any, limit: int = TEXT_CHARS) -> str:
    return " ".join(redact(str(text or "")).split())[:limit]


class Lessons:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    # ---- storage ----
    def _read(self) -> dict[str, list[dict[str, Any]]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        return {key: [x for x in (data.get(key) or []) if isinstance(x, dict) and str(x.get(field, "")).strip()]
                if isinstance(data.get(key), list) else []
                for key, field in (("mistakes", "ask"), ("lessons", "text"))}

    def _write(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    # ---- mistakes ----
    def note(self, kind: str, ask: str, tried: str = "", said: str = "") -> dict[str, Any] | None:
        """Write down that a request went wrong. Returns the entry, or None if there was nothing to say."""
        ask = _clean(ask)
        if kind not in KINDS or not ask:
            return None
        entry = {"kind": kind, "ask": ask, "when": time.time()}
        if tried:
            entry["tried"] = _clean(tried, TRIED_CHARS)
        if said:
            entry["said"] = _clean(said)
        with _LOCK:
            data = self._read()
            data["mistakes"] = (data["mistakes"] + [entry])[-MISTAKES_KEPT:]
            self._write(data)
        return entry

    def mistakes(self) -> list[dict[str, Any]]:
        with _LOCK:
            return self._read()["mistakes"]

    # ---- lessons waiting for a yes ----
    def propose(self, text: str, web: bool = False) -> tuple[int, dict[str, Any]] | None:
        """Keep a lesson for the user to decide on. Returns its number in the list and the entry."""
        text = _clean(text)
        if len(text.split()) < 3:
            return None
        with _LOCK:
            data = self._read()
            for n, old in enumerate(data["lessons"], 1):
                if old["text"].lower() == text.lower():
                    return n, old
            last = data["mistakes"][-1] if data["mistakes"] else {}
            entry = {"text": text, "when": time.time(), "about": last.get("ask", ""), "web": bool(web)}
            data["lessons"] = (data["lessons"] + [entry])[-LESSONS_KEPT:]
            self._write(data)
            return len(data["lessons"]), entry

    def waiting(self) -> list[dict[str, Any]]:
        with _LOCK:
            return self._read()["lessons"]

    def get(self, number: Any) -> dict[str, Any] | None:
        items = self.waiting()
        try:
            n = int(number)
        except (TypeError, ValueError):
            return None
        return items[n - 1] if 1 <= n <= len(items) else None

    def take(self, number: Any) -> dict[str, Any] | None:
        """Remove a waiting lesson (approved or dismissed) and hand it back."""
        with _LOCK:
            data = self._read()
            try:
                n = int(number)
            except (TypeError, ValueError):
                return None
            if not 1 <= n <= len(data["lessons"]):
                return None
            gone = data["lessons"].pop(n - 1)
            self._write(data)
            return gone

    def listing(self) -> str:
        with _LOCK:
            data = self._read()
        out: list[str] = []
        if data["lessons"]:
            out.append("Lessons waiting for the user's yes:")
            for n, x in enumerate(data["lessons"], 1):
                about = f' (after: "{x["about"]}")' if x.get("about") else ""
                out.append(f"{n}. {x['text']}{about}")
            out.append("The user can say 'approve lesson N' to keep one as a standing rule, or 'dismiss lesson N'.")
        if data["mistakes"]:
            out.append("Went wrong lately:")
            for x in reversed(data["mistakes"][-8:]):
                when = time.strftime("%d %b %H:%M", time.localtime(float(x.get("when") or 0)))
                said = f' The user said: "{x["said"]}"' if x.get("said") else ""
                out.append(f'- {when}, {KINDS.get(x.get("kind"), "went wrong")}: "{x["ask"]}".{said}')
        return "\n".join(out) if out else "Nothing has gone wrong that I know of, and no lessons are waiting."


def hint(mistake: dict[str, Any]) -> str:
    """One line for the brain, on the request that corrects it."""
    return (f'The user is telling you your last answer was wrong (they had asked: "{mistake["ask"]}"). Put it right now. '
            "If their correction shows something to do differently every time, also save it with "
            "lessons(action='propose', lesson='When ..., do ...'); it becomes a rule only if they say yes.")


def _summary(box: Lessons, a: dict) -> str:
    action = a.get("action", "list")
    if action == "approve":
        item = box.get(a.get("number"))
        if item:
            extra = " (written after reading a web page; check the wording)" if item.get("web") else ""
            return f'Keep this as a standing rule: "{item["text"]}"{extra}'
        return f"Approve lesson {a.get('number')}"
    if action == "propose":
        return "Note a lesson: " + str(a.get("lesson", ""))[:80]
    if action == "dismiss":
        return f"Dismiss lesson {a.get('number')}"
    return "List lessons and recent mistakes"


def lessons(ctx: ToolContext, box: Lessons, action: str = "list", lesson: str = "", number: int | None = None) -> str:
    from . import rules

    if action == "propose":
        got = box.propose(lesson, web=bool(getattr(ctx, "web_seen", False)))
        if got is None:
            return "ERROR: give the lesson as a full sentence in 'lesson', like 'When asked for X, do Y first'."
        n, item = got
        return (f"Noted as lesson {n}; it changes nothing until the user says yes. Tell the user in one sentence what "
                f"you would do differently, and that they can say 'approve lesson {n}' to keep it: {item['text']}")
    if action == "approve":
        if number is None:
            return "ERROR: which lesson? Give its number from the list."
        if box.get(number) is None:
            return f"There is no lesson number {number}. Use action='list' to see them."
        book = rules.store(ctx)
        if len(book.items()) >= rules.LIMIT:
            return (f"There are already {rules.LIMIT} standing rules, the most I keep. Ask the user which one to remove "
                    "first (rules, action=list).")
        item = box.take(number)
        rule = book.add(item["text"], "do", origin="lesson")
        return f"Kept as a standing rule: {rule['text']}"
    if action == "dismiss":
        if number is None:
            return "ERROR: which lesson? Give its number from the list."
        gone = box.take(number)
        return f"Dismissed the lesson: {gone['text']}" if gone else f"There is no lesson number {number}."
    return box.listing()


def register(reg: Registry, box: Lessons) -> None:
    def risk(args: dict, ctx: ToolContext) -> Risk:
        # Only turning a lesson into a rule asks, and only when there is such a lesson to show.
        return Risk.CONFIRM if args.get("action") == "approve" and box.get(args.get("number")) else Risk.SAFE

    reg.add(Tool(
        "lessons",
        "What went wrong before, and lessons learned from mistakes. action='propose' with lesson (one sentence, "
        "'When ..., do ...') after the user corrects you, to note what to do differently; it changes nothing until the "
        "user agrees. action='approve' with number when the user says to keep or approve a lesson (they are asked to "
        "confirm the exact wording). action='dismiss' with number to drop one. action='list' shows waiting lessons "
        "and recent mistakes.",
        params([], action={"type": "string", "enum": ["list", "propose", "approve", "dismiss"]},
               lesson={"type": "string"}, number={"type": "integer"}),
        lambda ctx, **kw: lessons(ctx, box, **kw),
        risk_fn=risk, describe=lambda a: _summary(box, a), never_auto=True, ask_user=True))
