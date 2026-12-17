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


# Store apps whose window lives in a process with another name than the one that starts them
# (calc.exe starts CalculatorApp.exe and ends at once).
PROCESS_NAMES = {"calc": ["calculatorapp", "calculator"], "calculator": ["calculatorapp", "calculator"],
                 "photos": ["microsoft.photos", "photos"], "settings": ["systemsettings"], "camera": ["windowscamera"],
                 "paint": ["mspaint"], "mspaint": ["mspaint"], "file explorer": ["explorer"], "vscode": ["code"],
                 "vs code": ["code"], "word": ["winword"], "edge": ["msedge"], "terminal": ["windowsterminal", "wt"],
                 "task manager": ["taskmgr"], "clock": ["time"], "alarms": ["time"]}


def _stem(name: str) -> str:
    return os.path.basename(str(name)).lower().removesuffix(".exe").strip()


def _targets(ctx: ToolContext, name: str) -> list:
    """The running processes that are this app."""
    import psutil

    key = name.lower().strip()
    wanted = {_stem(key), *PROCESS_NAMES.get(key, [])}
    alias = _aliases(ctx).get(key)
    if alias and ":" not in alias:
        wanted |= {_stem(alias), *PROCESS_NAMES.get(_stem(alias), [])}
    procs = []
    for p in psutil.process_iter(["pid", "name"]):
        if _stem(p.info["name"] or "") in wanted:
            procs.append(p)
    if not procs and len(_stem(key)) >= 4:  # "calculator" -> CalculatorApp: one program whose name contains it
        near = [p for p in psutil.process_iter(["pid", "name"]) if _stem(key) in _stem(p.info["name"] or "")]
        if len({_stem(p.info["name"] or "") for p in near}) == 1:
            procs = near
    return procs


def _close_windows(pids: set[int], post: bool = True) -> int:
    """Windows: send WM_CLOSE (what the X button does) to the top-level windows of these processes.
    A Store app's window (Calculator, Photos...) belongs to the shared ApplicationFrameHost, with the
    app's own window inside it: that frame is closed, never the host process itself."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def pid_of(hwnd) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def has_child_of(hwnd) -> bool:
        found = []

        def child(h, _):
            if pid_of(h) in pids:
                found.append(h)
                return False
            return True

        user32.EnumChildWindows(hwnd, proc_type(child), 0)
        return bool(found)

    targets = []

    def top(hwnd, _):
        if user32.IsWindowVisible(hwnd) and (pid_of(hwnd) in pids or has_child_of(hwnd)):
            targets.append(hwnd)
        return True

    user32.EnumWindows(proc_type(top), 0)
    for hwnd in targets if post else []:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    return len(targets)


def close_app(ctx: ToolContext, name: str) -> str:
    import psutil

    procs = _targets(ctx, name)
    if not procs:
        return f"'{name}' isn't running (no program by that name)."
    exe = procs[0].info["name"]
    pids = {p.pid for p in procs}
    windows = 0
    if ctx.is_windows:
        try:
            windows = _close_windows(pids)
        except Exception:
            windows = 0
        if not windows:  # no window found: ask the processes themselves (taskkill without /F is polite too)
            for pid in pids:
                subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
    gone, alive = psutil.wait_procs(procs, timeout=4)
    if not alive:
        return f"Closed {name} ({exe})."
    if windows and ctx.is_windows:
        try:
            if not _close_windows({p.pid for p in alive}, post=False):
                return f"Closed the {name} window ({exe} keeps running in the background, like a tray app)."
        except Exception:
            pass
    return f"{name} ({exe}) is still open: closing it didn't work. Don't say it's closed."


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
