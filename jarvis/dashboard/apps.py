"""The dashboard's Apps view: start programs, open folders and files, browse the PC, and run any JARVIS
tool from a form, without asking JARVIS first.

Nothing here gets around the safety guard: every action is a Tool run through guard.run, so the hard
blocks, the few "may I?" questions and the action log apply exactly as when JARVIS does it. Programs
are started by their id from the list below (the page never sends a command line), and files are only
read for previews when they sit inside your folders.
"""

from __future__ import annotations

import glob
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import webbrowser
from collections import OrderedDict
from pathlib import Path
from typing import Any

from ..tools.registry import Risk, Tool, ToolContext, params

# id, name, group, target (an alias open_app knows, a program name on PATH, or a URI scheme)
WINDOWS_PROGRAMS = [
    ("explorer", "File Explorer", "Windows", "explorer.exe"),
    ("notepad", "Notepad", "Windows", "notepad.exe"),
    ("calculator", "Calculator", "Windows", "calc.exe"),
    ("paint", "Paint", "Windows", "mspaint.exe"),
    ("taskmgr", "Task Manager", "Windows", "taskmgr.exe"),
    ("settings", "Settings", "Windows", "ms-settings:"),
    ("terminal", "Terminal", "Windows", "wt"),
    ("chrome", "Chrome", "Web", "chrome"),
    ("edge", "Edge", "Web", "msedge"),
    ("firefox", "Firefox", "Web", "firefox"),
    ("vscode", "VS Code", "Work", "code"),
    ("word", "Word", "Work", "winword"),
    ("excel", "Excel", "Work", "excel"),
    ("spotify", "Spotify", "Media", "spotify:"),
]
ALWAYS_THERE = {"explorer.exe", "notepad.exe", "calc.exe", "mspaint.exe", "taskmgr.exe", "ms-settings:"}
WORK_FOLDERS = [("workspace", "JARVIS workspace", ""), ("pictures", "Pictures made", "pictures"),
                ("videos", "Videos", "videos"), ("3d", "3D models", "3d"), ("offers", "Offers", "offers"),
                ("workshop", "Workshop jobs", "workshop"), ("upscaled", "Upscaled pictures", "upscaled"),
                ("sketches", "Sketches", "sketches")]
HOME_FOLDERS = [("documents", "Documents", "Documents"), ("desktop", "Desktop", "Desktop"),
                ("downloads", "Downloads", "Downloads"), ("mypictures", "Your pictures", "Pictures"),
                ("music", "Music", "Music"), ("myvideos", "Your videos", "Videos")]

IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
          ".bmp": "image/bmp"}
MEDIA = {**IMAGES, ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/mp4", ".m4v": "video/mp4",
         ".mp3": "audio/mpeg", ".m4b": "audio/mp4", ".wav": "audio/wav", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".flac": "audio/flac"}
TEXTS = {".txt", ".md", ".srt", ".json", ".csv", ".log", ".py", ".yaml", ".yml", ".xml", ".ini", ".scad"}
# Never listed or shown, whatever folder they are in: keys, sign-ins and password stores.
SECRET = re.compile(r"(anthropic\.key|llm\.key|telegram\.key|phone\.key|azure-speech\.key|credentials|^\.env$|id_rsa|id_ed25519|\.pem$|\.pfx$|\.p12$|\.kdbx$|"
                    r"passwords?\b|passes\b|logins?\b)", re.I)
FILE_TAIL = r"\.(?:png|jpe?g|webp|gif|bmp|mp4|mkv|mov|webm|avi|mp3|wav|m4a|ogg|srt|blend|stl|step|stp|glb|gltf|obj|fcstd|scad|3mf|excalidraw|svg|m4b|docx|xlsx|pptx|pdf|txt|csv|zip)"
PATH_START = re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/]|/)")
PATH_END = re.compile(FILE_TAIL + r"(?=$|[\s,;:.)\"'])", re.I)
CHUNK = 8 * 1024 * 1024  # a video is sent in pieces of at most this, so it can be scrubbed

# Tools the Apps view doesn't offer as a form (none so far: a standing rule typed into its form is his own words).
HIDDEN_TOOLS: set[str] = set()
GROUPS = [
    ("Files", {"list_dir", "read_file", "search_files", "write_file", "make_dir", "move_path", "delete_path"}),
    ("Programs", {"open_app", "close_app", "list_running", "focus_window", "open_with", "open_web"}),
    ("Screen and keyboard", {"screenshot", "mouse_click", "type_text", "press_keys"}),
    ("JARVIS's browser", {"browser_open", "browser_look", "browser_read", "browser_click", "browser_type", "browser_keys",
                          "browser_scroll", "browser_back", "browser_find", "browser_video", "play_wordle", "open_url"}),
    ("Workshop", {"workshop", "workshop_prices"}),
    ("Pictures and 3D", {"make_picture", "edit_picture", "recolour", "blender_run", "freecad_run", "openscad_run", "upscale", "sketch"}),
    ("Media", {"obs", "music", "audiobook"}),
    ("Sync", {"cloud", "syncthing"}),
    ("Video", {"video", "video_download"}),
    ("Store", {"calculate", "materials", "make_offer"}),
    ("Mail and people", {"mail_list", "mail_read", "mail_send", "mail_manage", "contacts", "send_whatsapp", "phone_call"}),
    ("Phone line", {"ai_call", "phone_line", "call_log"}),
    ("Business apps", {"business_apps", "business_call", "business_server", "shop_report"}),
    ("Security lab", {"lab_status", "list_authorizations", "authorize_target", "revoke_authorization",
                      "nmap_scan", "run_sqlmap", "msf_run", "hashcat_crack", "wifi_scan", "wifi_capture",
                      "analyze_file", "decompile_apk"}),
    ("Strix", {"strix_scan", "strix_terminal", "strix_dashboard", "strix_model", "strix_runs", "strix_report"}),
    ("Defense", {"intrusion_report", "block_ip", "defense_mark", "guard_mode"}),
    ("Documents", {"search_documents", "documents_index"}),
    ("Day", {"weather", "briefing", "remind_me", "set_timer", "reminders", "get_time"}),
    ("PC and memory", {"system_status", "run_shell", "remember", "recall", "rules", "usage_report"}),
]
PLUGIN_GROUPS = {"concat": "Video", "desktop": "Screen and keyboard"}  # plug-ins that belong with JARVIS's own tools
# Quick tools run at once on their own thread; the rest wait their turn on JARVIS's own thread
# (the browser insists on one thread, and the graphics card does one big job at a time).
INSTANT = {"workshop_prices", "obs", "music", "syncthing", "open_app", "open_with", "open_web", "close_app", "focus_window", "list_running", "calculate", "materials",
           "get_time", "system_status", "usage_report", "ai_call", "phone_line", "call_log", "weather", "briefing", "remind_me", "set_timer", "reminders", "make_offer",
           "lab_status", "list_authorizations", "strix_model", "strix_runs", "strix_report", "strix_terminal", "strix_dashboard", "intrusion_report"}


# Which Apps screen a tool's live run belongs on, so a run JARVIS does from voice or chat shows up on
# that screen too (not only in the "Runs" stream, which shows every app). Tools not here show in Runs only.
APP_FOR = {
    "make_picture": "pictures", "edit_picture": "pictures", "recolour": "pictures", "upscale": "upscayl", "video": "video", "video_download": "video",
    "blender_run": "3d", "freecad_run": "3d", "openscad_run": "openscad", "workshop": "workshop",
    "workshop_prices": "workshop", "motion_make": "motion", "sketch": "sketch", "obs": "obs",
    "music": "music", "audiobook": "audiobooks", "calculate": "store", "materials": "store",
    "make_offer": "store", "shop_report": "shop", "search_documents": "documents", "documents_index": "documents",
    "mail_list": "mail", "mail_read": "mail", "mail_send": "mail", "mail_manage": "mail",
    "send_whatsapp": "messages", "phone_call": "messages", "contacts": "contacts",
    "ai_call": "phone", "phone_line": "phone", "call_log": "phone", "weather": "weather", "briefing": "weather",
    "remind_me": "reminders", "set_timer": "reminders", "reminders": "reminders", "cloud": "sync",
    "syncthing": "sync", "business_apps": "business", "business_call": "business", "business_server": "business",
    "usage_report": "usage", "open_app": "programs", "open_with": "programs", "close_app": "programs",
    "focus_window": "programs", "list_running": "programs", "lab_status": "security",
    "list_authorizations": "security", "authorize_target": "security", "revoke_authorization": "security",
    "nmap_scan": "security", "run_sqlmap": "security", "msf_run": "security", "hashcat_crack": "security",
    "wifi_scan": "security", "wifi_capture": "security", "analyze_file": "security", "decompile_apk": "security",
    "strix_scan": "strix", "strix_terminal": "strix", "strix_dashboard": "strix",
    "strix_model": "strix", "strix_runs": "strix", "strix_report": "strix",
    "intrusion_report": "defense", "block_ip": "defense", "defense_mark": "defense", "guard_mode": "defense",
}
# Tools whose run can leave a file or picture worth showing on its card; others skip the folder scan,
# so quick tools (the clock, a sum) stay quick.
MAKES_FILES = {"make_picture", "edit_picture", "recolour", "upscale", "video", "video_download", "blender_run", "freecad_run",
               "openscad_run", "workshop", "motion_make", "sketch", "audiobook", "make_offer"}


def group_of(name: str) -> str:
    if "__" in name:
        server = name.split("__", 1)[0]
        return PLUGIN_GROUPS.get(server.lower(), "Plug-in: " + server)
    for label, names in GROUPS:
        if name in names:
            return label
    return "Other"


# ---- programs ---------------------------------------------------------------------------------
def _app_path_registered(exe: str) -> bool:
    """Windows: a program registered under App Paths (how the Run box finds chrome, winword...)."""
    try:
        import winreg
    except ImportError:
        return False
    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe if exe.lower().endswith('.exe') else exe + '.exe'}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            winreg.CloseKey(winreg.OpenKey(hive, key))
            return True
        except OSError:
            continue
    return False


def _scheme_registered(scheme: str) -> bool:
    try:
        import winreg
    except ImportError:
        return False
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme.rstrip(":")))
        return True
    except OSError:
        return False


def installed(target: str) -> bool:
    if not target:
        return False
    if target in ALWAYS_THERE and os.name == "nt":
        return True
    if re.match(r"^[A-Za-z]:[\\/]|^/", target):
        return Path(target).exists()
    if target.endswith(":"):
        return _scheme_registered(target)
    return bool(shutil.which(target) or shutil.which(target + ".exe") or _app_path_registered(target))


def freecad_gui(cfg: dict) -> str | None:
    """FreeCAD's window program, next to the FreeCADCmd that JARVIS runs scripts with."""
    from ..tools import cad

    cmd = cad.freecad_exe(cfg)
    if not cmd:
        return None
    for name in ("FreeCAD.exe", "freecad.exe", "FreeCAD", "freecad"):
        p = Path(cmd).parent / name
        if p.is_file():
            return str(p)
    return shutil.which("freecad") or None


def concat_exe(cfg: dict) -> str | None:
    """The Concat video editor: the program its MCP plug-in starts, or where its installer puts it."""
    for s in ((cfg.get("mcp") or {}).get("servers") or []):
        cmd = str(s.get("command") or "")
        if "concat" in (str(s.get("name", "")) + cmd).lower() and cmd and Path(cmd).is_file():
            return cmd
    if os.name == "nt":
        for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", r"C:\Program Files")):
            for hit in sorted(glob.glob(os.path.join(base, "Programs", "Concat", "*.exe")) +
                              glob.glob(os.path.join(base, "Concat", "*.exe"))):
                if Path(hit).stem.lower() == "concat":
                    return hit
    return shutil.which("concat")


_START: dict[str, Any] = {"at": 0.0, "rows": []}
_START_LOCK = threading.Lock()


def start_menu(fresh: bool = False) -> list[dict[str, str]]:
    """Every program in the Start menu, Store apps included (PowerShell's Get-StartApps), kept for 10 minutes.
    Each opens through the shell's own AppsFolder, like clicking it in the Start menu."""
    if os.name != "nt":
        return []
    with _START_LOCK:
        if _START["rows"] and not fresh and time.time() - _START["at"] < 600:
            return _START["rows"]
        rows: list[dict[str, str]] = []
        try:
            out = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            found = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
            found = [found] if isinstance(found, dict) else found
        except Exception:
            found = []
        seen: set[str] = set()
        for r in sorted(found, key=lambda r: str(r.get("Name") or "").lower()):
            name, app = str(r.get("Name") or "").strip(), str(r.get("AppID") or "").strip()
            if not name or not app or name.lower() in seen:
                continue
            if re.search(r"\b(uninstall|readme|read me|help|license|website|release notes|documentation)\b", name, re.I):
                continue
            seen.add(name.lower())
            rows.append({"id": "start:" + app, "name": name, "group": "Start menu", "target": "shell:AppsFolder\\" + app})
        _START.update(at=time.time(), rows=rows)
        return rows


def programs(cfg: dict, check=installed, fresh: bool = False) -> list[dict[str, Any]]:
    """Every program the Apps view can start: JARVIS's own (Blender, FreeCAD, Concat), everything in the
    Start menu, and any in config apps.aliases. Without a Start menu list (not Windows), the usual ones."""
    from ..tools import cad

    out = [{"id": "blender", "name": "Blender", "group": "Made for JARVIS", "target": cad.blender_exe(cfg) or ""},
           {"id": "freecad", "name": "FreeCAD", "group": "Made for JARVIS", "target": freecad_gui(cfg) or ""},
           {"id": "concat", "name": "Concat", "group": "Made for JARVIS", "target": concat_exe(cfg) or ""}]
    menu = start_menu(fresh)
    if menu:
        out += [dict(p, found=True) for p in menu]
    else:
        out += [{"id": i, "name": n, "group": g, "target": t} for i, n, g, t in WINDOWS_PROGRAMS]
    known = {p["id"] for p in out}
    for alias, target in ((cfg.get("apps") or {}).get("aliases") or {}).items():
        pid = "alias:" + str(alias).lower()
        if pid not in known:
            out.append({"id": pid, "name": str(alias).title() if str(alias).islower() else str(alias), "group": "Yours",
                        "target": str(target)})
    for p in out:
        if "found" not in p:
            p["found"] = bool(p["target"]) and check(p["target"])
    return [p for p in out if p["found"]]


def folders(ctx: ToolContext) -> list[dict[str, str]]:
    out = [{"id": i, "name": n, "path": str(ctx.workspace / sub) if sub else str(ctx.workspace)} for i, n, sub in WORK_FOLDERS]
    home = Path.home()
    out += [{"id": i, "name": n, "path": str(home / sub)} for i, n, sub in HOME_FOLDERS if (home / sub).is_dir()]
    return out


# ---- dashboard-only tools ---------------------------------------------------------------------
def _open_with(ctx: ToolContext, program: str, path: str) -> str:
    p = ctx.resolve(path)
    if not p.exists():
        return f"ERROR: there is no {p}."
    kwargs: dict[str, Any] = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    if program == "explorer":  # the folder, with the file picked out
        if not ctx.is_windows:
            return f"ERROR: showing a file in its folder needs Windows ({p.parent})."
        subprocess.Popen(["explorer.exe", f"/select,{p}"], **kwargs)
        return f"Showed {p.name} in its folder."
    from ..tools import cad

    exe = {"blender": cad.blender_exe, "freecad": freecad_gui}.get(program, lambda cfg: None)(ctx.cfg)
    if not exe:
        return f"ERROR: {program} isn't installed on this PC."
    subprocess.Popen([exe, str(p)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    return f"Opened {p.name} in {program.title() if program != 'freecad' else 'FreeCAD'}."


def _open_web(ctx: ToolContext, url: str) -> str:
    url = url.strip()
    if re.match(r"^(?!https?://)[a-z][a-z0-9+.\-]*:(?!\d)", url, re.I):  # javascript:, file:, ms-...: are not websites
        return f"ERROR: only web addresses (http or https) open here: {url}"
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    if not re.match(r"^https?://[^\s/$.?#][^\s]*$", url, re.I):
        return f"ERROR: that isn't a web address: {url}"
    webbrowser.open(url)
    return f"Opened {url} in your browser."


def extra_tools() -> dict[str, Tool]:
    """Actions the page offers that JARVIS's brain doesn't need (it has open_app and its own browser)."""
    return {
        "open_with": Tool("open_with", "Open a file in Blender or FreeCAD, or show it in its folder.",
                          params(["program", "path"], program={"type": "string", "enum": ["blender", "freecad", "explorer"]},
                                 path={"type": "string"}), _open_with, Risk.SAFE,
                          describe=lambda a: (f"Show {Path(str(a.get('path', ''))).name} in its folder" if a.get("program") == "explorer"
                                              else f"Open {Path(str(a.get('path', ''))).name} in {a.get('program', '')}")),
        "open_web": Tool("open_web", "Open a website in your own browser.", params(["url"], url={"type": "string"}),
                         _open_web, Risk.SAFE, describe=lambda a: f"Open {a.get('url', '')} in your browser"),
    }


# ---- what the page shows ------------------------------------------------------------------------
def tool_list(registry, extra: dict[str, Tool]) -> list[dict[str, Any]]:
    out = []
    for name, t in list(registry.tools.items()) + list(extra.items()):
        if name in HIDDEN_TOOLS:
            continue
        out.append({"name": name, "description": t.description, "parameters": t.parameters, "group": group_of(name),
                    "asks": t.risk == Risk.CONFIRM and t.risk_fn is None, "instant": name in INSTANT})
    order = {label: i for i, (label, _) in enumerate(GROUPS)}
    out.sort(key=lambda t: (order.get(t["group"], 50 if t["group"].startswith("Plug-in") else 40), t["group"], t["name"]))
    return out


def recent_files(folder: Path, limit: int = 40, exts: set[str] | None = None) -> list[dict[str, Any]]:
    """The newest files in a folder (and one level down), newest first."""
    if not folder.is_dir():
        return []
    found = []
    try:
        entries = list(folder.iterdir())
        for sub in [e for e in entries if e.is_dir() and not e.name.startswith((".", "__"))][:50]:
            try:
                entries += list(sub.iterdir())[:400]
            except OSError:
                continue
    except OSError:
        return []
    for p in entries[:4000]:
        try:
            if (not p.is_file() or p.name.startswith((".", "~$")) or p.suffix.lower() in (".pyc", ".tmp")
                    or SECRET.search(p.name) or (exts and p.suffix.lower() not in exts)):
                continue
            st = p.stat()
        except OSError:
            continue
        found.append({"path": str(p), "name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                      "kind": kind_of(p)})
    found.sort(key=lambda f: f["mtime"], reverse=True)
    return found[:limit]


def kind_of(p: Path) -> str:
    ext = p.suffix.lower()
    if ext in IMAGES:
        return "image"
    if ext in {".mp4", ".mkv", ".mov", ".webm", ".avi"}:
        return "video"
    if ext in {".mp3", ".wav", ".m4a", ".m4b", ".ogg", ".flac"}:
        return "audio"
    if ext == ".blend":
        return "blender"
    if ext in {".fcstd", ".step", ".stp", ".stl", ".obj", ".glb", ".gltf", ".3mf", ".scad"}:
        return "model"
    if ext in TEXTS:
        return "text"
    if ext in {".docx", ".doc", ".xlsx", ".xls", ".pptx", ".pdf", ".odt", ".rtf", ".epub"}:
        return "document"
    return "file"


def list_folder(path: Path, limit: int = 500) -> dict[str, Any]:
    """A folder for the Files screen: folders first, then files, A to Z."""
    items = []
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith((".", "~$")) or e.name.lower() in ("desktop.ini", "thumbs.db") or SECRET.search(e.name):
                    continue
                try:
                    is_dir = e.is_dir()
                    st = e.stat()
                except OSError:
                    continue
                items.append({"name": e.name, "path": str(Path(path) / e.name), "dir": is_dir,
                              "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime,
                              "kind": "folder" if is_dir else kind_of(Path(e.name))})
    except PermissionError:
        return {"path": str(path), "error": "Windows doesn't let this account open that folder.", "items": []}
    except OSError as e:
        return {"path": str(path), "error": f"Couldn't open it: {e.strerror or e}", "items": []}
    items.sort(key=lambda i: (not i["dir"], i["name"].lower()))
    parent = str(path.parent) if path.parent != path else ""
    return {"path": str(path), "parent": parent, "items": items[:limit], "more": max(0, len(items) - limit)}


def drives() -> list[str]:
    if os.name != "nt":
        return ["/"]
    import string

    return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]


def paths_in(text: str) -> list[str]:
    """Paths of files that exist, named anywhere in a tool's answer (spaces in folder names too)."""
    out: list[str] = []
    for line in (text or "").splitlines()[:80]:
        starts = [m.start() for m in PATH_START.finditer(line)]
        for m in PATH_END.finditer(line):
            for s in starts:  # the earliest start first: the longest name that is a real file wins
                if s >= m.end():
                    break
                cand = line[s:m.end()]
                if '"' in cand or "<" in cand or "|" in cand:
                    continue
                try:
                    if Path(cand).is_file() and not SECRET.search(Path(cand).name):
                        if cand not in out:
                            out.append(cand)
                        break
                except OSError:
                    continue
    return out


def files_after(ctx: ToolContext, since: float, text: str = "") -> list[dict[str, Any]]:
    """Files a job made: named in its result, or new in the workspace since it started."""
    seen: OrderedDict[str, None] = OrderedDict((p, None) for p in paths_in(text))
    for f in recent_files(ctx.workspace, limit=30):
        if f["mtime"] >= since - 1:
            seen[f["path"]] = None
    out = []
    for path in list(seen)[:40]:  # a Workshop job makes 16 (drawings, lists, STEP, render...)
        p = Path(path)
        try:
            out.append({"path": path, "name": p.name, "size": p.stat().st_size, "kind": kind_of(p)})
        except OSError:
            continue
    return out


def open_windows() -> list[dict[str, Any]]:
    """The windows you can switch to (like Alt+Tab), with their program. Windows only."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    import psutil

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    dwm = ctypes.windll.dwmapi  # type: ignore[attr-defined]
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    GWL_EXSTYLE, WS_EX_TOOLWINDOW, DWMWA_CLOAKED = -20, 0x80, 14
    me = os.getpid()

    def pid_of(hwnd) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    rows: list[dict[str, Any]] = []

    def top(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        cloaked = wintypes.DWORD()
        if dwm.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if not n:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = pid_of(hwnd)
        kids: list[int] = []

        def child(h, _):  # a Store app lives inside ApplicationFrameHost's frame
            cp = pid_of(h)
            if cp != pid:
                kids.append(cp)
                return False
            return True

        try:
            name = psutil.Process(pid).name()
            if name.lower() == "applicationframehost.exe":
                user32.EnumChildWindows(hwnd, proc_type(child), 0)
                if kids:
                    pid, name = kids[0], psutil.Process(kids[0]).name()
        except Exception:
            return True
        if pid != me and buf.value not in ("Program Manager", "Windows Input Experience"):
            rows.append({"title": buf.value, "program": name.removesuffix(".exe").removesuffix(".EXE"), "pid": pid})
        return True

    user32.EnumWindows(proc_type(top), 0)
    return rows[:60]


class Thumbs:
    """Small JPEG previews of pictures, kept in memory (a gallery of 1 MB PNGs is slow otherwise)."""

    def __init__(self, keep: int = 200) -> None:
        self.keep = keep
        self.cache: OrderedDict[tuple, bytes] = OrderedDict()

    def get(self, path: Path, size: int = 360) -> bytes | None:
        try:
            key = (str(path), path.stat().st_mtime, size)
        except OSError:
            return None
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        try:
            from PIL import Image

            with Image.open(path) as img:
                img.thumbnail((size, size))
                buf = io.BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=80)
        except Exception:
            return None
        self.cache[key] = buf.getvalue()
        while len(self.cache) > self.keep:
            self.cache.popitem(last=False)
        return self.cache[key]


def note_for_brain(summary: str, result: str) -> str:
    """What JARVIS is told about something done from the Apps view, so "what did I just make?" works."""
    short = " ".join(str(result).split())[:300]
    return f"(At {time.strftime('%H:%M')} the user did this themselves from the dashboard's Apps view: {summary}. Result: {short})"
