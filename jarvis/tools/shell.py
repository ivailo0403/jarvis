"""Shell tool: run a PowerShell command (bash on Linux/macOS). Always asks first."""

from __future__ import annotations

import subprocess

from .registry import Registry, Risk, Tool, ToolContext, params

MAX_OUT = 6000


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
                 run_shell, Risk.CONFIRM, never_auto=True,
                 describe=lambda a: f"Run shell command:\n    {a['command']}"))
