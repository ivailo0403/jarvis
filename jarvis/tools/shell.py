"""Shell tool: run a PowerShell command (bash on Linux/macOS).

Runs without asking. Only two kinds of command ask first: ones that delete or uninstall
something, and ones that run code fetched from the internet or hidden from view (a web page
could try to plant one). The guard's hard blocks apply on top of this.
"""

from __future__ import annotations

import re
import subprocess

from .registry import Registry, Risk, Tool, ToolContext, params

MAX_OUT = 6000

# Deleting or uninstalling something.
DELETES = re.compile(
    r"\b(remove-\w+|ri|rm|rmdir|rd|del|erase|clear-(content|item|recyclebin)|uninstall\S*"
    r"|reg(\.exe)?\s+delete|sc(\.exe)?\s+delete|diskpart)\b|(\.|::)delete\("
    r"|\brobocopy\b.*\s/(mir|purge)\b", re.I)
# Running code that came from the internet, or that can't be read: download-and-run, text run as
# code, encoded commands, and programs or scripts started from the Downloads folder.
FETCHED = re.compile(
    r"\b(invoke-expression|iex|downloadstring)\b|-e(nc|ncodedcommand|c)?\s+[a-z0-9+/=]{16,}"
    r"|downloads[\\/][^\s'\"|;]*\.(exe|msi|msp|bat|cmd|ps1|vbs|js|jse|wsf|hta|scr|jar|lnk|reg)\b", re.I)
GETS = re.compile(r"\b(iwr|invoke-webrequest|irm|invoke-restmethod|curl|wget|start-bitstransfer|downloadfile)\b", re.I)
RUNS = re.compile(r"\b(start-process|saps|msiexec|rundll32|cmd\s+/c)\b|&\s*[\"'$]|\.(exe|msi|ps1|bat|cmd)\b", re.I)


def _risk(a: dict, ctx: ToolContext) -> Risk:
    cmd = str(a.get("command", ""))
    fetched = FETCHED.search(cmd) or (GETS.search(cmd) and RUNS.search(cmd))
    return Risk.CONFIRM if DELETES.search(cmd) or fetched else Risk.SAFE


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
