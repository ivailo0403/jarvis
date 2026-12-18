"""The safety guard: every tool call goes through here.

1. Hard blocks: a few actions that could wreck Windows are refused outright
   (formatting disks, deleting system folders, wiping boot config, turning
   off the antivirus or firewall, adding antivirus exclusions), and JARVIS can't change its own program, settings or
   data with its file tools. Not even a "yes" runs these.
2. Confirmation: only deleting (a folder, or anything outside your folders),
   uninstalling, buy/pay clicks, running a program or code that came from the
   internet, and keeping a lesson JARVIS proposed as a standing rule are shown
   to you and run only if you answer yes. Other
   CONFIRM-risk actions run without asking when listed in config:
   tools.auto_approve, except where the next point says otherwise.
2b. Always ask, whatever tools.auto_approve says: commands that change the PC's
   security settings (shell.SENSITIVE, also when typed with type_text), writing
   where programs start by themselves (Startup folder, PowerShell profiles,
   .ssh), and, once a web page, email or plug-in output has been read in the
   conversation, commands that send data off the PC, script or program files,
   and writes outside your folders (security.strict_after_web: true widens this
   to every command, keystroke and click). Outside text can try to steer JARVIS
   (prompt injection); this way it can't plant or steal anything without you.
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
    # Switching the PC's defences off: a Defender exclusion or a disabled firewall is how malware hides.
    r"\b(add|set)-mppreference\b.*-exclusion",
    r"\bnetsh\b.*\b(advfirewall|firewall)\b.*\bstate\s+off\b",
    r"\bnetsh\s+firewall\s+set\s+opmode\s+(mode=)?disable",
    r"\bset-netfirewallprofile\b.*-enabled\s+(\$?false|0)\b",
]

# Where programs hide so they start again after a reboot, and keys that let someone log in. Writing
# here always asks, even with write_file in tools.auto_approve.
PERSIST_PATHS = (
    r"/start menu/programs/startup(/|$)",
    r"/(windows)?powershell/[^/]*profile[^/]*\.ps1$",
    r"/\.ssh(/|$)",
    r"/microsoft/windows/powershell/psreadline(/|$)",
)

# Once a web page, an email or a plug-in's output is in the conversation, its text could be trying to steer
# JARVIS (prompt injection). By default only the moves such text would need to do lasting harm then ask:
# sending data out, writing script or program files, writing outside your folders. Everyday commands keep
# running on your word (asking after every page was 22 needless asks in one evening, 16 Dec 2026).
# security.strict_after_web: true makes every shell command, keystroke, click and plug-in action ask instead.
TAINT_ASK = {"run_shell", "type_text", "press_keys", "mouse_click", "write_file", "move_path"}
# A plug-in tool whose name says it types, clicks, runs or writes (Windows-MCP: Click, Type, Shell, ...).
TAINT_PLUGIN = re.compile(r"(shell|powershell|cmd|command|exec|run|launch|type|key|shortcut|click|drag|write|move|"
                          r"registry|process|app)", re.I)
# Script and program files: written after outside content was read, they ask even inside your folders.
RUNNABLE = re.compile(r"\.(exe|com|bat|cmd|ps1|psm1|vbs|vbe|js|jse|wsf|wsh|hta|scr|lnk|url|reg|msi|dll|jar|py|pyw)$", re.I)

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
SECRET_SHELL = (r"(anthropic\.key|llm\.key|telegram\.key|mail\.key|mail\.json|contacts\.json|connections[\\/]+|business\.json|business[\\/]+[\w-]+\.env|"
                r"anthropic[\\/]+credentials|anthropic_api_key|anthropic_auth_token)")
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
                    return "this command could damage Windows, wipe a disk or switch off its defences"
            if re.search(SECRET_SHELL, cmd):
                return "JARVIS's keys and sign-ins are private"
        if tool.name == "type_text":  # typed into a terminal, it runs just like run_shell
            text = str(args.get("text", "")).lower()
            for pat in BLOCKED_SHELL:
                if re.search(pat, text):
                    return "this command could damage Windows or switch off its defences"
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

    # ---- always ask ----------------------------------------------------------
    def _paths(self, args: dict) -> list[Path]:
        return [self.ctx.resolve(str(args[k])) for k in PATH_ARGS if args.get(k)]

    def _strict_reason(self, tool: Tool, args: dict) -> str | None:
        """Why this call must ask you, even if its tool is auto-approved; None when it needn't."""
        if tool.name in WRITE_TOOLS:
            for p in self._paths(args):
                if any(re.search(pat, _norm(p)) for pat in PERSIST_PATHS):
                    return "a place programs use to start by themselves or to log in"
        if tool.name == "type_text":
            from .shell import sensitive

            text = str(args.get("text", ""))
            if sensitive(text):
                return "the text is a command that changes the PC's security settings"
        if not getattr(self.ctx, "web_seen", False):
            return None
        why = "after reading a web page, email or plug-in output"
        strict = bool(((self.ctx.cfg or {}).get("security") or {}).get("strict_after_web"))
        if tool.name in ("write_file", "move_path"):
            for p in self._paths(args):
                if not self.ctx.inside_roots(p) or RUNNABLE.search(_norm(p)):
                    return why
            return None
        if tool.name == "run_shell":
            from .shell import sends_out

            if sends_out(str(args.get("command", ""))):
                return why + ", it sends data off this PC"
        elif tool.name == "type_text":
            from .shell import sends_out

            if sends_out(str(args.get("text", ""))):
                return why + ", the text sends data off this PC"
        if not strict:
            return None
        if tool.name in TAINT_ASK:
            return why
        if "__" in tool.name and TAINT_PLUGIN.search(tool.name.split("__", 1)[1]):
            return why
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
        strict = self._strict_reason(tool, args)  # asks even when the tool is in tools.auto_approve
        if strict:
            risk, entry["strict"] = Risk.CONFIRM, strict
            summary = entry["summary"] = f"{summary} ({strict})"
        entry["risk"] = risk.value
        if risk == Risk.CONFIRM:
            auto = tool.name in self.auto_approve and not tool.never_auto and not by_rule and not strict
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
