"""The safety guard: every tool call goes through here.

1. Hard blocks: a few actions that could wreck Windows are refused outright
   (formatting disks, deleting system folders, wiping boot config, turning
   off the antivirus), and JARVIS can't change its own program, settings or
   data with its file tools. Not even a "yes" runs these.
2. Confirmation: only deleting (a folder, or anything outside your folders),
   uninstalling, buy/pay clicks, running a program or code that came from the
   internet, and keeping a lesson JARVIS proposed as a standing rule are shown
   to you and run only if you answer yes. Other
   CONFIRM-risk actions run without asking when listed in config:
   tools.auto_approve.
3. Action log: every call, its decision and its result go to
   data/actions.jsonl, so you can always see what JARVIS did.

Who decides is a setting, tools.safety:
  rules       the fixed rules above ask you and refuse (the default).
  model_asks  where the rules would ask, the model's own safety check decides instead: go, ask you,
              or stop. The hard blocks stay.
  model       the same, and the hard blocks go to that check too: nothing is refused by code.
The check is Agent.judge, a short conversation of its own that holds your words and the step, and
none of the pages, mails or files the working conversation has read. Three questions stay yours in
every mode: a standing rule of yours that says "ask me before...", keeping a lesson as a standing
rule, and authorising a target for the security lab (whose own gate is not part of this guard).
A step you run by hand from the dashboard has no model in it, so any question there goes to you.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Callable

from ..config import PROJECT_DIR
from .registry import Risk, Tool, ToolContext

log = logging.getLogger(__name__)

# tools.safety: who decides where the fixed rules ask or refuse, and how --check words it.
SAFETY = {"rules": "JARVIS's fixed rules ask you and refuse",
          "model_asks": "the model's safety check decides where the rules would ask; the refusals stay fixed",
          "model": "the model's safety check decides, also where the rules would refuse outright"}
VERDICTS = ("go", "ask", "stop")  # what the model's safety check can answer
DENIED = "DENIED: the user said no to this action. Do not retry it; ask what they want instead."
STOPPED = ("STOPPED by your own safety check: {why} It was not done. Tell the user so and why, and do not "
           "try another way to do the same thing.")

# Shell commands that are refused outright (case-insensitive).
BLOCKED_SHELL = [
    r"\bformat(\.com)?\s+[a-z]:",
    r"\bformat-volume\b",
    r"\bclear-disk\b",
    r"\binitialize-disk\b",
    r"\bdiskpart\b",
    r"\bbcdedit\b",
    r"\bvssadmin\s+delete\b",
    r"\bwbadmin\s+delete\b",
    r"\bcipher\s+/w",
    r"\bset-mppreference\b.*-disable",
    r"\breg(\.exe)?\s+delete\s+hklm",
    r"remove-item\b.*-recurse.*\b[a-z]:\\(windows|program files|users)?\\?[\"']?\s*($|-)",
    r"\brm\s+-rf\s+/(\s|$)",
    r"\bdel\s+/[sq].*\b[a-z]:\\(windows)?\\?\s*$",
    r"\brd\s+/s.*\b[a-z]:\\(windows)?\\?\s*$",
    r"\btakeown\b.*\\windows",
]

# Folders JARVIS may never write, move or delete in.
PROTECTED_DIRS_WIN = [
    "C:/Windows",
    "C:/Program Files",
    "C:/Program Files (x86)",
    "C:/ProgramData/Microsoft",
    "C:/Boot",
]

WRITE_TOOLS = {"write_file", "delete_path", "move_path", "make_dir"}
# Keys and sign-ins JARVIS holds (its model-server key, the Claude key, Anthropic's sign-in file).
# No tool may read them, so no web page can talk JARVIS into sending them anywhere.
SECRET_SHELL = (r"(anthropic\.key|openrouter\.key|llm\.key|telegram\.key|mail\.key|mail\.json|contacts\.json|connections[\\/]+|business\.json|business[\\/]+[\w-]+\.env|"
                r"anthropic[\\/]+credentials|anthropic_api_key|anthropic_auth_token|openrouter_api_key)")
PATH_ARGS = ("path", "src", "dst")


def _norm(p: str | Path) -> str:
    return str(p).replace("\\", "/").rstrip("/").lower()


def safety_mode(cfg: dict) -> str:
    """tools.safety from the settings; a word it doesn't know means the fixed rules."""
    word = str((cfg.get("tools") or {}).get("safety") or "rules").strip().lower().replace("-", "_").replace(" ", "_")
    return word if word in SAFETY else "rules"


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


class Guard:
    def __init__(self, ctx: ToolContext, confirm: Callable[[str], bool], log_path: Path,
                 auto_approve: set[str] | None = None, dry_run: bool = False, safety: str = "rules"):
        self.ctx = ctx
        self.confirm = confirm
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.auto_approve = auto_approve or set()
        self.dry_run = dry_run
        self.safety = safety if safety in SAFETY else "rules"  # an unknown word: the fixed rules

    # ---- hard blocks -------------------------------------------------------
    def blocked_reason(self, tool: Tool, args: dict) -> str | None:
        if tool.name == "run_shell":
            cmd = str(args.get("command", "")).lower()
            for pat in BLOCKED_SHELL:
                if re.search(pat, cmd):
                    return "this command could damage Windows or wipe a disk"
            if re.search(SECRET_SHELL, cmd):
                return "JARVIS's keys and sign-ins are private"
        for key in PATH_ARGS:  # any tool, reading too: JARVIS's data folder holds its keys and browser logins
            if key in args:
                np = _norm(self.ctx.resolve(str(args[key])))
                own = _norm(self.ctx.data_dir)
                if (np == own or np.startswith(own + "/")) and tool.name not in WRITE_TOOLS:
                    return "JARVIS's private data folder (keys, browser logins) is off limits to tools"
                if re.search(SECRET_SHELL, np):
                    return "JARVIS's keys and sign-ins are private"
        if tool.name in WRITE_TOOLS:
            for key in PATH_ARGS:
                if key not in args:
                    continue
                p = self.ctx.resolve(str(args[key]))
                np = _norm(p)
                if p.parent == p or re.fullmatch(r"[a-z]:", np):
                    return "it targets the root of a drive"
                if np == _norm(Path.home()):
                    return "it targets your whole user folder"
                if np == _norm(self.log_path) or np == _norm(self.log_path.parent):
                    return "the action log is protected"
                for own in (PROJECT_DIR, self.ctx.data_dir):  # so no web page can talk JARVIS into rewriting itself
                    if np == _norm(own) or np.startswith(_norm(own) + "/"):
                        return "JARVIS's own program and data folders are protected"
                if self.ctx.is_windows:
                    # check both the path as written and as resolved (symlinks, ..\)
                    for cand in {np, _norm(str(args[key]))}:
                        for d in PROTECTED_DIRS_WIN:
                            if cand == _norm(d) or cand.startswith(_norm(d) + "/"):
                                return f"{d} is a protected system folder"
        return None

    # ---- run ---------------------------------------------------------------
    def run(self, tool: Tool, args: dict, judge: Callable[[dict], tuple[str, str]] | None = None) -> str:
        """Run one tool call, or refuse it. `judge` is the model's safety check (Agent.judge), handed in
        when the model chose this step; it is used only where tools.safety gives it the decision."""
        summary = tool.summary(args)
        entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": tool.name, "args": args, "summary": summary}
        if self.safety == "rules" or self.dry_run:
            judge = None  # the fixed rules decide; and a dry run runs nothing, so there is nothing to judge

        reason = self.blocked_reason(tool, args)
        if reason and self.safety != "model":
            entry["decision"] = "blocked"
            self._log(entry)
            return f"BLOCKED by safety guard: {reason}. Tell the user it was refused and why."
        if reason:  # tools.safety: model. Not refused by code: the safety check decides, or the user
            entry["refused_by_rules"] = reason

        risk = tool.risk_for(args, self.ctx)
        try:  # a desktop click on a control the last Snapshot named "Buy now", "Pay", ... always asks
            from .screen import pay_target

            pay = pay_target(tool.name, args)
        except Exception:
            pay = None
        if pay:
            risk = Risk.CONFIRM
            entry["pay"] = pay
            summary = entry["summary"] = summary + ': the "' + pay + '" button'
        rule = None
        if tool.name != "rules":
            try:
                from ..rules import store

                rule = store(self.ctx).asks_for(tool.name, summary)  # "ask me before you email anyone"
            except Exception:
                rule = None
            if rule:
                risk, entry["rule"] = Risk.CONFIRM, rule
        entry["risk"] = risk.value
        if reason or risk == Risk.CONFIRM:
            auto = (tool.name in self.auto_approve and not tool.never_auto
                    and not reason and not pay and not rule)
            if auto:
                entry["decision"] = "auto-approved"
            else:
                # Whose yes it takes. The user's own: their standing rule says to ask, or the yes hands
                # out a lasting permission. Otherwise the model's safety check, where one was handed in.
                verdict, note = "ask", ""
                if judge is not None and not rule and not tool.ask_user:
                    verdict, note = self._verdict(judge, {"tool": tool.name, "summary": summary, "args": args,
                                                          "refused": reason or "", "pay": pay or ""})
                    entry["model"] = {"verdict": verdict, "note": note}
                if verdict == "stop":
                    entry["decision"] = "model-stopped"
                    self._log(entry)
                    return STOPPED.format(why=_sentence(note or "it gave no reason"))
                if verdict == "go":
                    entry["decision"] = "model-approved"
                else:
                    question = summary  # what the step does, from the tool itself; then why it is asked
                    if reason:
                        question += f"\nJARVIS's fixed rules would refuse this: {reason}."
                    if note:
                        question += f"\nSafety check: {note}"
                    if not self.confirm(question):
                        entry["decision"] = "denied"
                        self._log(entry)
                        return DENIED
                    entry["decision"] = "approved"
        else:
            entry["decision"] = "allowed"

        if self.dry_run:
            entry["result"] = "dry-run"
            self._log(entry)
            return f"(dry run) Would have done: {summary}"

        try:
            result = tool.func(self.ctx, **args)
            entry["result"] = str(result)[:500]
        except TypeError as e:
            result = f"ERROR: bad arguments for {tool.name}: {e}"
            entry["error"] = result
        except Exception as e:
            result = f"ERROR: {type(e).__name__}: {e}"
            entry["error"] = result
        self._log(entry)
        return str(result)

    def _verdict(self, judge: Callable[[dict], tuple[str, str]], case: dict) -> tuple[str, str]:
        """The safety check's answer. When it fails or can't be read, "ask": then the user decides."""
        try:
            verdict, note = judge(case)
        except Exception as e:
            if self.ctx.stopped is not None and self.ctx.stopped():
                raise  # the user pressed Stop while it was checking: the request ends, nothing is asked
            log.warning("safety check gave no answer, asking the user instead: %s", e)
            return "ask", ""
        verdict = str(verdict or "").strip().lower()
        if verdict not in VERDICTS:
            return "ask", ""
        return verdict, " ".join(str(note or "").split())[:300]

    def _log(self, entry: dict) -> None:
        from ..redact import redact_obj

        entry = redact_obj(json.loads(json.dumps(entry, ensure_ascii=False, default=str)))  # no passwords or keys on disk
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
