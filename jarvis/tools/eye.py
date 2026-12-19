"""Jarvis Eye: the live 3D globe (flights, ships, satellites, cameras, weather) as part of JARVIS.

Jarvis Eye is its own app (a separate repository, a Node web app on http://localhost:4173). This module
starts and stops it, shows it on its own Apps screen, flies it to a place, and connects its MCP tools so
the brain can ask it things ("what landed in Sofia in the last hour?", "which planes are over Varna?").

Set `eye.folder` in config.yaml to the jarvis-eye folder; left empty, a `jarvis-eye` folder next to this
repository is used when there is one. Node 24 comes from `eye.node`, a portable `node-v24*` folder next to
jarvis-eye, or PATH. Only the Eye tools in `eye.tools` reach the brain (its quake, air and fire tools are
left out: JARVIS's own bg_* tools answer those for Bulgaria).
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .registry import Registry, Risk, Tool, ToolContext, params

REPO = Path(__file__).resolve().parents[2]
AUTO_FIND = True  # look for a jarvis-eye folder next to this repository (the tests turn this off)
DEFAULT_URL = "http://localhost:4173"
# The Eye's MCP tools JARVIS uses. Left out: its quake, air and fire tools (bg_* cover Bulgaria), number-plate
# cameras, military sites, the panel's own plumbing, and its worldwide extras.
DEFAULT_TOOLS = [
    "aircraft_in_area", "find_aircraft", "get_aircraft_track", "get_aircraft_info",
    "vessels_in_area", "find_vessel", "get_vessel_track",
    "satellites_overhead", "next_satellite_pass",
    "find_cctv_cameras", "get_traffic_flow", "situation_brief",
    "history_departures_arrivals", "history_track", "history_in_area", "history_object_details",
    "history_events_near", "show_in_gods_eye_view",
]


def conf(cfg: dict) -> dict:
    return cfg.get("eye") or {}


def enabled(cfg: dict) -> bool:
    return conf(cfg).get("enabled", True) is not False


def folder(cfg: dict) -> Path | None:
    """The jarvis-eye checkout, or None when there is none."""
    want = str(conf(cfg).get("folder") or "").strip()
    if not want and not AUTO_FIND:
        return None
    p = Path(want).expanduser() if want else REPO.parent / "jarvis-eye"
    return p if (p / "package.json").is_file() and (p / "server" / "mcp" / "stdio.js").is_file() else None


def node(cfg: dict) -> str | None:
    want = str(conf(cfg).get("node") or "").strip()
    if want:
        return want if Path(want).exists() else None
    eye = folder(cfg)
    if eye:
        exe = "node.exe" if os.name == "nt" else "bin/node"
        hits = sorted(glob.glob(str(eye.parent / "node-v24*" / exe)), reverse=True)
        if hits:
            return hits[0]
    return shutil.which("node")


def url(cfg: dict) -> str:
    return str(conf(cfg).get("url") or DEFAULT_URL).rstrip("/")


def port(cfg: dict) -> int:
    tail = url(cfg).rsplit(":", 1)[-1].split("/")[0]
    return int(tail) if tail.isdigit() else 4173


def installed(cfg: dict) -> bool:
    eye = folder(cfg)
    return bool(eye and (eye / "node_modules" / "vite" / "bin" / "vite.js").is_file())


def mcp_server(cfg: dict) -> dict | None:
    """The Eye's MCP server entry for mcp_client, or None (no Eye, no Node, turned off, or one already listed)."""
    if not enabled(cfg) or conf(cfg).get("mcp", True) is False:
        return None
    listed = (cfg.get("mcp") or {}).get("servers") or []
    if any(str(s.get("name") or "").lower() == "eye" for s in listed):
        return None  # the user's own entry wins
    eye, exe = folder(cfg), node(cfg)
    if not eye or not exe or not installed(cfg):
        return None
    return {"name": "eye", "command": exe, "args": [str(eye / "server" / "mcp" / "stdio.js"), "--api-base", url(cfg)],
            "cwd": str(eye), "tools": list(conf(cfg).get("tools") or DEFAULT_TOOLS), "startup_timeout": 60,
            "max_description": 600, "env": {"NO_COLOR": "1"}}


def servers(cfg: dict) -> list[dict]:
    """config.yaml's MCP servers plus the Eye's, when there is one."""
    listed = list((cfg.get("mcp") or {}).get("servers") or [])
    extra = mcp_server(cfg)
    return listed + ([extra] if extra else [])


# ---- the running app ----

def running(cfg: dict, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url(cfg) + "/api/history/status", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _state_file(ctx: ToolContext) -> Path:
    return Path(ctx.data_dir) / "eye" / "process.json"


def _log_file(ctx: ToolContext) -> Path:
    return Path(ctx.data_dir) / "eye" / "eye.log"


def _ours(ctx: ToolContext):
    """The Eye process JARVIS started, as a psutil Process, or None. A process id Windows has since given to
    another program is never touched: its start time must match the one written down."""
    try:
        saved = json.loads(_state_file(ctx).read_text(encoding="utf-8"))
        import psutil

        proc = psutil.Process(int(saved["pid"]))
        if abs(proc.create_time() - float(saved["created"])) > 1 or proc.status() == psutil.STATUS_ZOMBIE:
            return None
        return proc
    except Exception:
        return None


def history_on(cfg: dict) -> bool:
    return bool(conf(cfg).get("history", True))


def start(ctx: ToolContext, wait: float = 60) -> str:
    cfg = ctx.cfg
    if running(cfg):
        return f"Jarvis Eye is already running at {url(cfg)}."
    eye, exe = folder(cfg), node(cfg)
    if not eye:
        return ("ERROR: Jarvis Eye isn't on this PC. Clone github.com/ivailo0403/jarvis-eye next to the jarvis folder, "
                "or set eye.folder in config.yaml to where it is.")
    if not exe:
        return "ERROR: Node 24 wasn't found. Put the portable node-v24 folder next to jarvis-eye, or set eye.node."
    if not installed(cfg):
        return "ERROR: Jarvis Eye's packages aren't installed yet. Say 'set up Jarvis Eye' (eye_setup) once."
    log = _log_file(ctx)
    log.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PORT": str(port(cfg)), "NO_COLOR": "1",
           # Lets JARVIS's own dashboard (a page on this PC) show the globe on the Jarvis Eye screen.
           "GEV_EMBED_FRAME_ANCESTORS": "http://localhost:* http://127.0.0.1:*",
           "PATH": str(Path(exe).parent) + os.pathsep + os.environ.get("PATH", "")}
    if history_on(cfg):
        env.setdefault("EYE_HISTORY_ENABLED", "1")
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    with log.open("ab") as out:
        proc = subprocess.Popen([exe, str(eye / "node_modules" / "vite" / "bin" / "vite.js"), "--strictPort"],
                                cwd=str(eye), env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=flags, start_new_session=os.name != "nt")
    try:
        import psutil

        created = psutil.Process(proc.pid).create_time()
    except Exception:
        created = time.time()
    _state_file(ctx).write_text(json.dumps({"pid": proc.pid, "created": created, "started": time.time()}),
                                encoding="utf-8")
    end = time.time() + wait
    while time.time() < end:
        if proc.poll() is not None:
            return f"ERROR: Jarvis Eye stopped while starting (exit {proc.returncode}). The log is {log}."
        if running(cfg, timeout=1):
            return f"Jarvis Eye is running at {url(cfg)}" + (" and recording Bulgaria's history." if history_on(cfg) else ".")
        if ctx.stopped and ctx.stopped():
            break
        time.sleep(1)
    return f"Jarvis Eye is still starting (the first start can take a minute). It will be at {url(cfg)}."


def stop(ctx: ToolContext) -> str:
    proc = _ours(ctx)
    if not proc:
        if running(ctx.cfg):
            return "Jarvis Eye is running, but not started by JARVIS (from start_jarvis_eye.bat?): close its window to stop it."
        return "Jarvis Eye isn't running."
    try:
        import psutil

        family = proc.children(recursive=True) + [proc]
        for p in family:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(family, timeout=8)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
    except Exception as e:
        return f"ERROR: couldn't stop Jarvis Eye: {type(e).__name__}: {e}"
    _state_file(ctx).unlink(missing_ok=True)
    return "Jarvis Eye stopped."


def setup(ctx: ToolContext) -> str:
    """npm ci in the jarvis-eye folder, with the Node found above."""
    from . import progs

    eye, exe = folder(ctx.cfg), node(ctx.cfg)
    if not eye or not exe:
        return start(ctx)  # says what is missing
    npm = Path(exe).parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    argv = [exe, str(npm), "ci", "--no-audit", "--no-fund"] if npm.is_file() else [shutil.which("npm") or "npm", "ci"]
    env = {"PATH": str(Path(exe).parent) + os.pathsep + os.environ.get("PATH", "")}
    code, out = progs.run(argv, timeout=1800, cwd=str(eye), env=env, stopped=ctx.stopped, encoding="utf-8")
    if code != 0:
        return f"ERROR: installing Jarvis Eye's packages failed (exit {code}): {progs.tail(out)}"
    return "Jarvis Eye's packages are installed. Restart JARVIS once so it connects to the Eye's tools, then say 'open the Eye'."


def where(ctx: ToolContext, place: str) -> tuple[str, float, float] | None:
    from . import briefing, bulgaria

    name = place.strip()
    for town, (lat, lon) in bulgaria.TOWNS.items():
        if name.split(",")[0].strip().lower() == town.lower():
            return town, lat, lon
    try:
        p = briefing.place(name)
    except briefing.WeatherError:
        return None
    return p.get("name", name), float(p["latitude"]), float(p["longitude"])


def view_url(cfg: dict, lat: float | None = None, lon: float | None = None, alt_m: int = 25000, embed: bool = False) -> str:
    base = url(cfg) + ("/?embed=1" if embed else "/")
    if lat is None or lon is None:
        return base
    return f"{base}#v=2&lat={lat:.4f}&lon={lon:.4f}&alt={int(alt_m)}&pitch=-45"


def open_eye(ctx: ToolContext, place: str = "", height_km: float = 25, browser: bool = True) -> str:
    """Start the Eye if needed and open it (over `place` when given). browser=False: only give the screen's link."""
    cfg = ctx.cfg
    said = "" if running(cfg) else start(ctx)
    if said.startswith("ERROR"):
        return said
    spot = None
    if place.strip():
        spot = where(ctx, place)
        if not spot:
            return f"ERROR: I couldn't find '{place}' on the map."
    lat, lon = spot[1:] if spot else (None, None)
    alt_m = int(max(0.3, min(float(height_km or 25), 20000)) * 1000)
    if not browser:  # the Jarvis Eye screen shows it in its own frame
        return f"Jarvis Eye over {spot[0] if spot else 'the map'}: {view_url(cfg, lat, lon, alt_m, embed=True)}"
    link = view_url(cfg, lat, lon, alt_m)
    import webbrowser

    webbrowser.open(link)
    return (f"{said} " if said else "") + (f"Opened Jarvis Eye over {spot[0]}." if spot else "Opened Jarvis Eye.") + f" ({link})"


def status(ctx: ToolContext) -> dict:
    cfg = ctx.cfg
    eye = folder(cfg)
    up = running(cfg)
    return {"folder": str(eye) if eye else "", "node": node(cfg) or "", "installed": installed(cfg), "running": up,
            "ours": bool(_ours(ctx)), "url": url(cfg), "embed": view_url(cfg, embed=True), "history": history_on(cfg),
            "tools": list(conf(cfg).get("tools") or DEFAULT_TOOLS), "connected": bool(mcp_server(cfg)),
            "log": str(_log_file(ctx))}


def eye_status(ctx: ToolContext) -> str:
    d = status(ctx)
    if not d["folder"]:
        return start(ctx)
    state = "running" if d["running"] else ("installed, not running" if d["installed"] else "packages not installed")
    return (f"Jarvis Eye: {state}, {d['url']}. Folder {d['folder']}. History recording "
            f"{'on' if d['history'] else 'off'}. {len(d['tools'])} of its tools are connected to JARVIS"
            f"{'' if d['connected'] else ' once it is installed and JARVIS restarts'}.")


def register(reg: Registry) -> None:
    reg.add(Tool("eye_open", "Open Jarvis Eye, the live 3D globe of flights, ships, satellites, public cameras and "
                 "weather, starting it if needed; place flies it there (a town or any place name).",
                 params([], place={"type": "string", "description": "where to look, like 'Varna' or 'Sofia Airport'"},
                        height_km={"type": "number", "description": "camera height in km (default 25)"}),
                 lambda ctx, place="", height_km=25, browser=True, **kw: open_eye(ctx, place, height_km, browser),
                 describe=lambda a: f"Jarvis Eye {a.get('place') or ''}".strip()))
    reg.add(Tool("eye_start", "Start Jarvis Eye (the live globe) in the background without opening it.",
                 params([]), lambda ctx, **kw: start(ctx), describe=lambda a: "Start Jarvis Eye"))
    reg.add(Tool("eye_stop", "Stop Jarvis Eye if JARVIS started it.", params([]), lambda ctx, **kw: stop(ctx),
                 describe=lambda a: "Stop Jarvis Eye"))
    reg.add(Tool("eye_status", "Is Jarvis Eye installed and running, and which of its tools JARVIS uses.", params([]),
                 lambda ctx, **kw: eye_status(ctx), describe=lambda a: "Jarvis Eye status"))
    reg.add(Tool("eye_setup", "Install Jarvis Eye's packages (npm ci in its folder; downloads from npm, a few minutes).",
                 params([]), lambda ctx, **kw: setup(ctx), risk=Risk.CONFIRM, describe=lambda a: "Set up Jarvis Eye"))
