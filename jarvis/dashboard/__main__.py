"""Start the JARVIS dashboard.

    python -m jarvis.dashboard              start everything and open the window
    python -m jarvis.dashboard --no-window  don't open a window (it waits in the tray; used when starting with Windows)
    python -m jarvis.dashboard --no-voice   skip the microphone and the voice

The window opens at once and shows the helper servers coming up; JARVIS connects
to it as soon as he is ready. Starting it a second time only brings the window back.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import traceback
from pathlib import Path


def _quiet_console(log_dir: Path) -> None:
    """When started without a console (pythonw), send output to a log file instead of nowhere."""
    if sys.stdout is None or sys.stderr is None:
        log_dir.mkdir(parents=True, exist_ok=True)
        log = open(log_dir / "dashboard.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def bring_up(cfg: dict, dash, power, use_voice: bool) -> None:
    """Start the helper servers, build JARVIS and connect him to the open page.

    JARVIS is ready as soon as his brain answers. The memory server can take a couple of
    minutes after a cold start, so he starts on the simple local memory and moves to the
    real one when it comes up (see join_memory) instead of making you wait for it."""
    try:
        from ..services import ready

        starting = None
        if cfg.get("services"):
            dash.note("starting the helper servers")

            def say(message: str) -> None:
                print(message)
                if dash.core is None:
                    dash.note(message)

            def wake() -> None:
                status = power.wake(say=say)
                down = [name for name, ok in status.items() if not ok]
                if down:
                    print(f"not running: {', '.join(down)} (see data/logs)")

            power.starting = {svc["name"] for svc in power.services}  # wake() narrows this to the ones that are down
            starting = threading.Thread(target=wake, daemon=True)
            starting.start()

        from ..__main__ import build
        from .core import Core
        from .voice import Voice

        mem = cfg.get("memory") or {}
        wants_store = mem.get("backend", "openviking") == "openviking"
        mem_health = str(mem.get("url", "http://127.0.0.1:1933")).rstrip("/") + "/health"
        mem_service = power.service_for(mem_health)
        store_is_up = wants_store and ready(mem_health, timeout=1.0)
        # Not up yet: don't even try to connect, start on the local stand-in.
        build_cfg = cfg if (store_is_up or not wants_store) else {**cfg, "memory": {**mem, "backend": "local"}}
        agent = build(build_cfg)

        # Wait for the brain only. Its server's own health check says when the model is loaded;
        # if it was tried and didn't come up, carry on: JARVIS will say his brain is offline.
        brain_url = str(getattr(agent.brain, "base_url", "") or getattr(agent.brain, "host", ""))
        brain_service = power.service_for(brain_url) if brain_url else None
        while starting is not None and starting.is_alive():
            brain_ready = (brain_service not in power.starting) if brain_service else agent.brain.available()
            if brain_ready:
                break
            time.sleep(0.2)

        core = Core(agent, cfg, hub=dash.hub)
        voice = Voice(core) if use_voice else None
        if not use_voice:
            core.voice_note = "Voice is off"
        if wants_store and getattr(agent.memory, "name", "") != "openviking":
            if mem_service and (store_is_up or (starting is not None and starting.is_alive())):
                core.set_memory_note("Long-term memory is still starting. It joins in a moment.")
                threading.Thread(target=join_memory, args=(cfg, core, power, mem_health, mem_service),
                                 daemon=True).start()
            else:
                core.set_memory_note(MEMORY_FALLBACK, warn=True)
        dash.attach(core, voice)
        core.warm_up()
        if voice:
            voice.load_in_background()
        if agent.registry.get("search_documents") is not None:  # read the user's documents while idle
            from ..tools import documents

            core.docs = documents.indexer(agent.ctx, busy=core.busy)
        from .telegram import Telegram

        core.telegram = Telegram(core, agent.ctx.data_dir)
        if core.telegram.token():  # only once a bot is connected on the dashboard
            core.telegram.start()
        if agent.registry.get("intrusion_report") is not None and core.defense_watch_on():  # Defense: alerts while running
            from ..tools import defense

            core.defense = defense.Alerts(agent.ctx, core.defense_alert).start()
    except Exception as e:
        traceback.print_exc()
        dash.fail(f"{type(e).__name__}: {e}")


MEMORY_FALLBACK = ("The memory server isn't running, so this is the simple local memory. "
                   "Details are in data\\logs\\memory.log.")


MEMORY_POLL = 2.0  # seconds between looks at the memory server while it starts
MEMORY_PATIENCE = 20.0  # how long to keep looking once nothing is starting it any more


def join_memory(cfg: dict, core, power, health: str, service: str) -> None:
    """Wait for the memory server, then move JARVIS over to it."""
    from ..config import resolve_dir
    from ..memory import build_memory
    from ..services import ready

    try:
        grace = time.time() + MEMORY_PATIENCE
        while not ready(health, timeout=1.0):
            if service not in power.starting and time.time() > grace:
                core.set_memory_note(MEMORY_FALLBACK, warn=True)  # it was tried and didn't come up
                return
            time.sleep(MEMORY_POLL)
        store = build_memory(cfg, resolve_dir(cfg["paths"]["data"]))
        if getattr(store, "name", "") != "openviking":  # reachable but refused us: stay as we are
            store.close()
            core.set_memory_note(MEMORY_FALLBACK, warn=True)
            return
        core.adopt_memory(store)
        print("long-term memory joined")
    except Exception as e:
        traceback.print_exc()
        core.set_memory_note(f"Long-term memory couldn't join ({type(e).__name__}). Using the simple local memory.", warn=True)


def running(url: str) -> str:
    """Is a dashboard already answering at this address? "ok", "quitting" or "" (nothing there)."""
    import httpx

    try:
        r = httpx.get(url + "health", timeout=1.5)
        data = r.json() if r.status_code == 200 else {}
        return str(data.get("status", "")) if data.get("app") == "jarvis-dashboard" else ""
    except Exception:
        return ""


def _tell(message: str) -> None:
    """Say why the start failed. Started from the desktop shortcut there is no console to print to."""
    print(message)
    if os.name == "nt" and (sys.stdout is None or not sys.stdout.isatty()):
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, "JARVIS", 0x10)
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except Exception as e:
        traceback.print_exc()
        _tell(f"JARVIS couldn't start.\n\n{type(e).__name__}: {e}")
        return 1


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jarvis.dashboard")
    ap.add_argument("--port", type=int, default=0, help="port (default: dashboard.port in config.yaml, or 8765)")
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--config", help="path to config.yaml")
    args = ap.parse_args(argv)

    from ..config import PROJECT_DIR, load_config, resolve_dir

    cfg = load_config(args.config)
    data = resolve_dir(cfg["paths"]["data"])
    _quiet_console(data / "logs")
    import logging

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("jarvis").setLevel(logging.INFO)  # JARVIS's own notes (warm-up, documents) in dashboard.log

    from .power import Power, open_app_window

    settings = cfg.get("dashboard") or {}
    port = args.port or int(settings.get("port", 8765))
    window = str(settings.get("window", "maximized"))
    url = f"http://127.0.0.1:{port}/"
    state = running(url)
    waited = time.time()
    while state == "quitting" and time.time() - waited < 90:  # the last one is still shutting down
        time.sleep(1)
        state = running(url)
    if state == "ok":  # already running: just show it
        if not args.no_window:
            open_app_window(url, window)
        return 0

    from .server import Dashboard

    places = {"root": PROJECT_DIR, "data": data, "home": Path.home()}
    power = Power(cfg, places, data / "logs")
    try:
        dash = Dashboard(None, power, port=port)
    except OSError as e:  # the port is taken by something that isn't the dashboard
        _tell(f"JARVIS can't use port {port}: {e}\n\nSet dashboard.port in config.yaml to another number.")
        return 1
    print(f"JARVIS dashboard: {dash.url}")
    from . import tray

    dash.tray = tray.start(dash, lambda: open_app_window(dash.url, window), cfg)
    threading.Thread(target=bring_up, args=(cfg, dash, power, not args.no_voice), daemon=True).start()
    if not args.no_window:
        threading.Timer(0.3, open_app_window, args=(dash.url, window)).start()
    try:
        dash.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # If something refuses to end (a stuck sound or browser thread), don't linger invisibly.
        watchdog = threading.Timer(12.0, os._exit, args=(0,))
        watchdog.daemon = True
        watchdog.start()
        if dash.tray is not None:
            dash.tray.stop()
        if dash.core is not None:
            dash.core.close()  # closes JARVIS's browser window and lets the memory save
    return 0


if __name__ == "__main__":
    sys.exit(main())
