"""Start with Windows: a shortcut in your Startup folder that starts JARVIS without opening its window
(it sits in the tray; click the icon to open it). Off unless you turn it on, from the tray icon or
the dashboard. Turning it off removes the shortcut, nothing else.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .config import PROJECT_DIR

NAME = "JARVIS.lnk"


def folder() -> Path | None:
    """The current user's Startup folder (no admin rights needed), or None off Windows."""
    appdata = os.environ.get("APPDATA")
    if os.name != "nt" or not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut() -> Path | None:
    f = folder()
    return f / NAME if f else None


def enabled() -> bool:
    s = shortcut()
    return bool(s and s.exists())


def available() -> bool:
    return folder() is not None


def _pythonw() -> Path:
    venv = PROJECT_DIR / ".venv" / "Scripts" / "pythonw.exe"
    return venv if venv.exists() else Path(sys.executable).with_name("pythonw.exe")


def enable() -> str:
    s = shortcut()
    if s is None:
        return "Starting with Windows only works on Windows."
    s.parent.mkdir(parents=True, exist_ok=True)
    # Paths go in through environment variables, so nothing in them can act as a command.
    script = ("$l = (New-Object -ComObject WScript.Shell).CreateShortcut($env:J_LNK);"
              "$l.TargetPath = $env:J_EXE; $l.Arguments = '-m jarvis.dashboard --no-window';"
              "$l.WorkingDirectory = $env:J_DIR; $l.IconLocation = $env:J_ICO; $l.Description = 'JARVIS desktop assistant';"
              "$l.WindowStyle = 7; $l.Save()")
    env = {**os.environ, "J_LNK": str(s), "J_EXE": str(_pythonw()), "J_DIR": str(PROJECT_DIR),
           "J_ICO": str(PROJECT_DIR / "jarvis" / "dashboard" / "static" / "jarvis.ico")}
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env, capture_output=True,
                       text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode or not s.exists():
        return f"Couldn't add JARVIS to Windows start-up: {(r.stderr or r.stdout).strip()[:200]}"
    return "JARVIS now starts with Windows, in the tray."


def disable() -> str:
    s = shortcut()
    if s is None:
        return "Starting with Windows only works on Windows."
    if s.exists():
        s.unlink()  # only our own shortcut
    return "JARVIS no longer starts with Windows."


def set_enabled(on: bool) -> str:
    return enable() if on else disable()
