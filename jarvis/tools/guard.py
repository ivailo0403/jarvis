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
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable

from ..config import PROJECT_DIR
from .registry import Risk, Tool, ToolContext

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


class Guard:
    def __init__(self, ctx: ToolContext, confirm: Callable[[str], bool], log_path: Path,
                 auto_approve: set[str] | None = None, dry_run: bool = False):
        self.ctx = ctx
        self.confirm = confirm
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.auto_approve = auto_approve or set()
        self.dry_run = dry_run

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
    def run(self, tool: Tool, args: dict) -> str:
        summary = tool.summary(args)
        entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": tool.name, "args": args, "summary": summary}

        reason = self.blocked_reason(tool, args)
        if reason:
            entry["decision"] = "blocked"
            self._log(entry)
            return f"BLOCKED by safety guard: {reason}. Tell the user it was refused and why."

        risk = tool.risk_for(args, self.ctx)
        by_rule = None
        try:  # a desktop click on a control the last Snapshot named "Buy now", "Pay", ... always asks
            from .screen import pay_target

            pay = pay_target(tool.name, args)
        except Exception:
            pay = None
        if pay:
            risk, by_rule = Risk.CONFIRM, "pay button: " + pay
            entry["pay"] = pay
            summary = entry["summary"] = summary + ': the "' + pay + '" button'
        if risk != Risk.CONFIRM and tool.name != "rules" and not by_rule:
            try:
                from ..rules import store

                by_rule = store(self.ctx).asks_for(tool.name, summary)  # "ask me before you email anyone"
            except Exception:
                by_rule = None
            if by_rule:
                risk, entry["rule"] = Risk.CONFIRM, by_rule
        entry["risk"] = risk.value
        if risk == Risk.CONFIRM:
            auto = tool.name in self.auto_approve and not tool.never_auto and not by_rule
            if not auto and not self.confirm(summary):
                entry["decision"] = "denied"
                self._log(entry)
                return "DENIED: the user said no to this action. Do not retry it; ask what they want instead."
            entry["decision"] = "auto-approved" if auto else "approved"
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

    def _log(self, entry: dict) -> None:
        from ..redact import redact_obj

        entry = redact_obj(json.loads(json.dumps(entry, ensure_ascii=False, default=str)))  # no passwords or keys on disk
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
