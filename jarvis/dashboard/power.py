"""Vitals and the helper servers: what's running, how loaded the PC is, sleep and wake.

"Sleep" stops the helper servers JARVIS itself runs (brain, embeddings, memory) so
the graphics card and RAM are free for games; "wake" starts them again.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from ..services import _fill, ready, start

GIB = 1024 ** 3


class Power:
    def __init__(self, cfg: dict, places: dict[str, Path], log_dir: Path) -> None:
        self.cfg = cfg
        self.places = places
        self.log_dir = log_dir
        self._cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._lock = threading.Lock()
        self.changing = False
        self.starting: set[str] = set()  # servers that are being started right now

    @property
    def services(self) -> list[dict]:
        return self.cfg.get("services") or []

    def service_status(self, max_age: float = 2.0) -> list[dict[str, Any]]:
        with self._lock:
            stamp, rows = self._cache
            if time.time() - stamp < max_age:
                return rows
            services = self.services
            if len(services) > 1:  # ask them all at once: a closed port can take a while to say no on Windows
                with ThreadPoolExecutor(max_workers=len(services)) as pool:
                    ups = list(pool.map(lambda s: ready(s["health"], timeout=0.6), services))
            else:
                ups = [ready(s["health"], timeout=0.6) for s in services]
            rows = [{"name": s["name"], "up": up, "starting": not up and s["name"] in self.starting}
                    for s, up in zip(services, ups)]
            self._cache = (time.time(), rows)
            return rows

    def vitals(self) -> dict[str, Any]:
        import psutil

        vm = psutil.virtual_memory()
        anchor = Path(self.places["root"]).anchor or "/"
        disk = psutil.disk_usage(anchor)
        return {
            "cpu": round(psutil.cpu_percent(interval=None)),
            "ram_used": round((vm.total - vm.available) / GIB, 1),
            "ram_total": round(vm.total / GIB, 1),
            "ram_pct": round(vm.percent),
            "disk_free": round(disk.free / GIB),
            "disk_total": round(disk.total / GIB),
            "disk_pct": round(disk.percent),
            "drive": anchor,
        }

    # ---- sleep / wake ------------------------------------------------------------
    def _exe(self, svc: dict) -> Path | None:
        first = _fill(str(svc["command"][0]), self.places)
        found = first if Path(first).exists() else shutil.which(first)
        return Path(found).resolve() if found else None

    def _owned_pids(self, svc: dict) -> list[int]:
        """Processes listening on the service's port that really are this service's program
        (or were launched by it). Anything else on that port is left alone."""
        import psutil

        port = urlparse(svc["health"]).port
        exe = self._exe(svc)
        if not port or not exe:
            return []
        pids = set()
        try:
            conns = psutil.net_connections(kind="inet")
        except Exception:
            conns = []
        for c in conns:
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                pids.add(c.pid)
        owned = []
        for pid in pids:
            try:
                proc = psutil.Process(pid)
                chain = [proc] + proc.parents()
                for p in chain:
                    try:
                        if p.exe() and Path(p.exe()).resolve() == exe:
                            owned.append(p.pid)
                            break
                    except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                        continue
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return owned

    def sleep(self, only: set[str] | None = None) -> dict[str, bool]:
        """Stop the helper servers (or just the ones named in `only`). Returns {name: stopped}."""
        import psutil

        out: dict[str, bool] = {}
        for svc in self.services:
            if only is not None and svc["name"] not in only:
                continue
            procs = []
            for pid in self._owned_pids(svc):
                try:
                    root = psutil.Process(pid)
                    procs += root.children(recursive=True) + [root]
                except psutil.NoSuchProcess:
                    continue
            for p in procs:
                try:
                    p.terminate()
                except psutil.NoSuchProcess:
                    pass
            _, alive = psutil.wait_procs(procs, timeout=8)
            for p in alive:
                try:
                    p.kill()
                except psutil.NoSuchProcess:
                    pass
            out[svc["name"]] = not ready(svc["health"], timeout=0.6)
        self._cache = (0.0, [])
        return out

    def wake(self, say: Callable[[str], None] = lambda m: None, only: set[str] | None = None) -> dict[str, bool]:
        """Start whatever isn't running (or just the ones named in `only`), in the configured order.
        Returns {name: ready}."""
        waiting = [s for s in self.services if (only is None or s["name"] in only) and not ready(s["health"], timeout=0.6)]
        self.starting = {s["name"] for s in waiting}
        self._cache = (0.0, [])
        out = {s["name"]: True for s in self.services}
        try:
            for svc in waiting:
                out[svc["name"]] = start(svc, self.places, self.log_dir, say)
                self.starting.discard(svc["name"])
                self._cache = (0.0, [])
        finally:
            self.starting = set()
            self._cache = (0.0, [])
        return out

    def service_for(self, url: str) -> str | None:
        """Name of the configured server that listens where `url` points (matched by port)."""
        port = urlparse(url).port
        for s in self.services:
            if port and urlparse(s["health"]).port == port:
                return s["name"]
        return None


def open_app_window(url: str, size: str = "maximized") -> None:
    """Open the dashboard as its own window (Edge or Chrome app mode), else a normal browser tab.
    size is "maximized" or "WIDTH,HEIGHT" in pixels (dashboard.window in config.yaml)."""
    import re
    import subprocess
    import webbrowser

    size = str(size).replace("x", ",").replace(" ", "")
    flag = f"--window-size={size}" if re.fullmatch(r"\d{3,5},\d{3,5}", size) else "--start-maximized"

    candidates = []
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""),
                     os.environ.get("LocalAppData", "")):
            if base:
                candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                               Path(base) / "Google/Chrome/Application/chrome.exe"]
    for exe in candidates:
        if exe.exists():
            try:
                subprocess.Popen([str(exe), f"--app={url}", flag])
                return
            except OSError:
                continue
    webbrowser.open(url)
