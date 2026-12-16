"""App and window tools: open apps and websites, list and close programs."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import webbrowser

from .registry import Registry, Risk, Tool, ToolContext, params

# Common Windows apps that can be started by name. Add your own in config: apps.aliases
DEFAULT_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "chrome": "chrome",
    "edge": "msedge",
    "firefox": "firefox",
    "vscode": "code",
    "vs code": "code",
    "terminal": "wt",
    "powershell": "powershell.exe",
    "spotify": "spotify:",
    "word": "winword",
    "excel": "excel",
}


def _aliases(ctx: ToolContext) -> dict[str, str]:
    a = dict(DEFAULT_ALIASES)
    a.update({k.lower(): v for k, v in (ctx.cfg.get("apps", {}).get("aliases") or {}).items()})
    return a


def open_app(ctx: ToolContext, name: str) -> str:
    target = _aliases(ctx).get(name.lower().strip(), name.strip())
    if ctx.is_windows:
        # Like the Run box: finds App Paths (chrome, winword...), URI schemes (ms-settings:) and files.
        # No command line in between, so characters like & or " in a name can't start anything else.
        try:
            os.startfile(target)  # type: ignore[attr-defined]  # Windows only
        except OSError:
            return f"Couldn't find an app called '{name}'. Try its full name, or ask the user where it is installed."
    else:
        exe = shutil.which(target) or target
        subprocess.Popen([exe], start_new_session=True)
    return f"Opened {name}."


def open_url(ctx: ToolContext, url: str) -> str:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url} in the browser."


def list_running(ctx: ToolContext, limit: int = 25) -> str:
    import psutil

    procs = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            procs.append((p.info["memory_info"].rss, p.info["name"], p.info["pid"]))
        except Exception:
            continue
    procs.sort(reverse=True)
    return "\n".join(f"{n} (pid {pid}) {rss / 1e6:,.0f} MB" for rss, n, pid in procs[:limit])


def close_app(ctx: ToolContext, name: str) -> str:
    import psutil

    name_l = name.lower().removesuffix(".exe")
    if ctx.is_windows:
        # Without /F, taskkill closes windows the polite way: apps can still offer to save your work.
        r = subprocess.run(["taskkill", "/IM", name_l + ".exe"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return f"Asked '{name}' to close." if r.returncode == 0 else f"Couldn't close '{name}': not running, or it refused."
    hit = 0
    for p in psutil.process_iter(["name"]):
        n = (p.info["name"] or "").lower().removesuffix(".exe")
        if n == name_l:
            try:
                p.terminate()
                hit += 1
            except Exception:
                pass
    return f"Asked {hit} '{name}' process(es) to close." if hit else f"No running app called '{name}'."


def focus_window(ctx: ToolContext, title: str) -> str:
    try:
        import pygetwindow as gw
    except ImportError:
        return "Window control needs pygetwindow (Windows only)."
    wins = [w for w in gw.getAllWindows() if title.lower() in (w.title or "").lower()]
    if not wins:
        return f"No window with '{title}' in its title."
    w = wins[0]
    if w.isMinimized:
        w.restore()
    w.activate()
    return f"Focused: {w.title}"


RUNNABLE = re.compile(r"\.(exe|bat|cmd|com|ps1|psm1|vbs|vbe|js|jse|wsf|wsh|hta|msi|msp|scr|pif|lnk|reg|cpl|jar|pyw?)\s*$", re.I)


def _zone(path: str) -> int | None:
    """Windows marks files that came from the internet (ZoneId 3) in a hidden Zone.Identifier stream."""
    try:
        with open(path + ":Zone.Identifier", encoding="utf-8", errors="ignore") as f:
            m = re.search(r"ZoneId=(\d)", f.read())
        return int(m.group(1)) if m else None
    except OSError:
        return None


def _open_risk(a: dict, ctx: ToolContext) -> Risk:
    """Apps open without asking. A program or script that came from the internet (in Downloads,
    marked as downloaded by Windows, or on a network path) asks first."""
    name = str(a.get("name", "")).strip().strip('"')
    aliases = _aliases(ctx)
    if name.lower() in aliases or name in aliases.values() or not RUNNABLE.search(name):
        return Risk.SAFE
    if name.startswith(("\\\\", "//")) or re.search(r"[\\/]downloads[\\/]", name, re.I):
        return Risk.CONFIRM
    if ctx.is_windows and (_zone(str(ctx.resolve(name))) or 0) >= 3:
        return Risk.CONFIRM
    return Risk.SAFE


def register(reg: Registry) -> None:
    reg.add(Tool("open_app", "Open an application by common name (chrome, notepad, spotify, settings...) or program path.",
                 params(["name"], name={"type": "string"}), open_app, risk_fn=_open_risk, never_auto=True,
                 describe=lambda a: f"Launch program: {a['name']}"))
    reg.add(Tool("open_url", "Open a website in the default browser.",
                 params(["url"], url={"type": "string"}), open_url, describe=lambda a: f"Open {a['url']}"))
    reg.add(Tool("list_running", "List running programs, biggest memory users first.", params([]), list_running))
    reg.add(Tool("close_app", "Close a running program by process name (e.g. chrome).",
                 params(["name"], name={"type": "string"}), close_app, Risk.CONFIRM,
                 describe=lambda a: f"Close every '{a['name']}' window"))
    reg.add(Tool("focus_window", "Bring a window to the front by part of its title.",
                 params(["title"], title={"type": "string"}), focus_window))
