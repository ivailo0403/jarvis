"""Finding the desktop programs the media modules drive (Upscayl, OBS, OpenSCAD, rclone, Syncthing...).

Each is looked for in config.yaml (programs: {name: path}), then its usual Windows install folders
(newest version first), then PATH. Nothing here installs anything: installs are done once on the PC
(winget), see docs/MEDIA_TOOLS.md.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def bases() -> list[str]:
    home = os.environ.get("USERPROFILE") or str(Path.home())
    return [b for b in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", ""),
                        os.environ.get("LOCALAPPDATA", ""), os.environ.get("APPDATA", ""),
                        os.path.join(home, "scoop", "apps"), os.path.join(os.environ.get("LOCALAPPDATA", ""),
                                                                           "Microsoft", "WinGet", "Packages")) if b]


def find(cfg: dict, key: str, patterns: list[str], names: list[str]) -> str | None:
    configured = (cfg.get("programs") or {}).get(key)
    if configured:
        return str(configured) if Path(str(configured)).exists() else None
    if os.name == "nt":
        for base in bases():
            for pat in patterns:
                hits = sorted(glob.glob(os.path.join(base, pat)), reverse=True)
                if hits:
                    return hits[0]
    for n in names:
        hit = shutil.which(n)
        if hit:
            return hit
    return None


def child_env(extra: dict | None = None) -> dict:
    """This process's environment plus extra, for a child program; a None value removes that variable,
    so a stale setting left in the user's environment can't ride along."""
    out = dict(os.environ)
    for k, v in (extra or {}).items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def run(argv: list[str], timeout: float = 600, cwd: str | None = None, env: dict | None = None,
        stopped=None, stderr: bool = True, encoding: str | None = None) -> tuple[int, str]:
    """Run a program without a window; returns (exit code, output). A Stop press ends it early.
    stderr=False: only what it prints to stdout (its warnings and notices are dropped).
    encoding: force the decoding of its output (e.g. "utf-8" for Node tools that print UTF-8 regardless
    of the Windows console code page); leave None to use the system locale."""
    kwargs: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if stderr else subprocess.DEVNULL, stdin=subprocess.DEVNULL, cwd=cwd,
                            env=child_env(env), text=True, errors="replace", encoding=encoding, **kwargs)
    import time

    end = time.time() + timeout
    while True:
        try:
            out = proc.communicate(timeout=0.5)[0] or ""
            return proc.returncode, out
        except subprocess.TimeoutExpired:
            if time.time() > end or (stopped and stopped()):
                proc.kill()
                out = proc.communicate()[0] or ""
                return -9, out + ("\n(stopped: it took too long)" if time.time() > end else "\n(stopped)")


def spawn_console(argv: list[str], cwd: str | None = None, env: dict | None = None) -> int:
    """Open argv in its own visible console window and return at once; gives the process id.

    For interactive, full-screen terminal programs the user watches and types into (e.g. Strix's TUI).
    The env is handed to the new process only, never saved to the user's environment. On Windows the
    program gets a fresh console (CREATE_NEW_CONSOLE); elsewhere it is detached in its own session."""
    full = child_env(env)
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_CONSOLE | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(argv, cwd=cwd, env=full, creationflags=flags)
    else:
        proc = subprocess.Popen(argv, cwd=cwd, env=full, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return proc.pid


def tail(text: str, n: int = 600) -> str:
    return " ".join((text or "").split())[-n:]
