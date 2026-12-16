"""Shell tool: run a PowerShell command (bash on Linux/macOS).

Runs without asking, with two exceptions: commands that delete, uninstall, shut down or run
downloaded code ask first, and so does every command once JARVIS has read a web page in this
conversation (a page could try to talk it into running something). The guard's hard blocks
apply on top of this.
"""

from __future__ import annotations

import re
import subprocess

from .registry import Registry, Risk, Tool, ToolContext, params

MAX_OUT = 6000

RISKY = re.compile(
    r"\b(remove-\w+|ri|rm|rmdir|rd|del|erase|clear-(content|item|recyclebin)|uninstall\S*|stop-computer|restart-computer"
    r"|shutdown|logoff|reg(\.exe)?\s+(delete|add|import)|set-itemproperty|set-executionpolicy|invoke-expression|iex"
    r"|net\s+(user|localgroup)|schtasks|sc(\.exe)?\s+(delete|config)|diskpart)\b|\.delete\(|-e(nc|ncodedcommand|c)?\s+[a-z0-9+/=]{16,}", re.I)


def _risk(a: dict, ctx: ToolContext) -> Risk:
    return Risk.CONFIRM if ctx.web_seen or RISKY.search(str(a.get("command", ""))) else Risk.SAFE


def run_shell(ctx: ToolContext, command: str, timeout: int = 60) -> str:
    if ctx.is_windows:
        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    else:
        argv = ["bash", "-lc", command]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=min(int(timeout), 600),
                           cwd=str(ctx.workspace), encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return f"Timed out after {timeout}s."
    out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT] + "\n...[truncated]"
    return f"exit code {r.returncode}\n{out}".strip()


def register(reg: Registry) -> None:
    reg.add(Tool("run_shell",
                 "Run a PowerShell command on this PC and return its output. Use for anything the other tools can't do.",
                 params(["command"], command={"type": "string"}, timeout={"type": "integer", "description": "seconds"}),
                 run_shell, risk_fn=_risk, never_auto=True,
                 describe=lambda a: f"Run shell command:\n    {a['command']}"))
