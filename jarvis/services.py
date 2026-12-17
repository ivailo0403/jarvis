"""Background helpers JARVIS depends on, started automatically when they're not running.

Typical setup on an AMD card:
  brain   llama.cpp llama-server with the chat model on the GPU   (port 8080)
  embed   llama.cpp llama-server with a small embedding model, CPU (port 8081)
  memory  OpenViking server                                        (port 1933)

Each one is described in config.yaml under `services:`. Once started they keep
running in the background (no window) after JARVIS closes, so the next start
is instant. Their output goes to data/<name>.log.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

import httpx


def ready(url: str, timeout: float = 2.0) -> bool:
    try:
        return httpx.get(url, timeout=timeout).status_code == 200
    except Exception:
        return False


def ours(svc: dict, places: dict[str, Path], timeout: float = 2.0) -> bool | None:
    """Is the server answering on this port the one configured here? For a llama-server started with
    --alias, its model list must name that alias (another program can answer /health on the same
    port, and JARVIS would talk to it as his brain). None when there is nothing to check."""
    argv = [str(a) for a in svc.get("command") or []]
    if "--alias" not in argv[:-1]:
        return None
    alias = argv[argv.index("--alias") + 1]
    headers = {}
    if "--api-key-file" in argv[:-1]:
        try:
            key = Path(_fill(argv[argv.index("--api-key-file") + 1], places)).read_text(encoding="utf-8").strip()
            headers["Authorization"] = f"Bearer {key}"
        except OSError:
            pass
    base = svc["health"].rsplit("/health", 1)[0]
    try:
        r = httpx.get(base + "/v1/models", headers=headers, timeout=timeout)
        names = {str(m.get("id")) for m in (r.json().get("data") or [])} if r.status_code == 200 else set()
    except Exception:
        return False
    return alias in names


def _fill(value: str, places: dict[str, Path]) -> str:
    for key, path in places.items():
        value = value.replace("{" + key + "}", str(path))
    return os.path.expandvars(os.path.expanduser(value))


def start(svc: dict, places: dict[str, Path], log_dir: Path, say: Callable[[str], None] = print) -> bool:
    """Make sure one service answers its health URL. Returns True when it's ready."""
    name, health = svc["name"], svc["health"]
    if ready(health):
        if ours(svc, places) is False:
            say(f"{name}: another program is using its port ({health.split('/')[2]}). Close it, then press Wake.")
            return False
        return True
    if not svc.get("autostart", True):
        return False

    argv = [_fill(str(a), places) for a in svc["command"]]
    if not Path(argv[0]).exists():
        found = shutil.which(argv[0])
        if not found:
            say(f"{name}: can't find {argv[0]}")
            return False
        argv[0] = found
    env = os.environ.copy()
    env.update({k: _fill(str(v), places) for k, v in (svc.get("env") or {}).items()})

    log_dir.mkdir(parents=True, exist_ok=True)
    log = open(log_dir / f"{name}.log", "ab")
    kwargs: dict = {"cwd": str(places["root"]), "env": env, "stdout": log, "stderr": subprocess.STDOUT,
                    "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    say(f"Starting {name}...")
    proc = subprocess.Popen(argv, **kwargs)

    deadline = time.time() + float(svc.get("startup_timeout", 180))
    while time.time() < deadline:
        if ready(health):
            return True
        if proc.poll() is not None:
            say(f"{name} stopped while starting (exit code {proc.returncode}); see {log_dir / (name + '.log')}")
            return False
        time.sleep(1)
    say(f"{name} didn't become ready in time; see {log_dir / (name + '.log')}")
    return False


def start_all(cfg: dict, places: dict[str, Path], log_dir: Path, say: Callable[[str], None] = print) -> dict[str, bool]:
    return {svc["name"]: start(svc, places, log_dir, say) for svc in (cfg.get("services") or [])}
