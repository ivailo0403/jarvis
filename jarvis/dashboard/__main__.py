"""Start the JARVIS dashboard.

    python -m jarvis.dashboard              start everything and open the window
    python -m jarvis.dashboard --no-window  don't open a window (just serve)
    python -m jarvis.dashboard --no-voice   skip the microphone and the voice

The window opens at once and shows the helper servers coming up; JARVIS connects
to it as soon as he is ready. Starting it a second time only brings the window back.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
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
    """Start the helper servers, build JARVIS and connect him to the open page."""
    try:
        if cfg.get("services"):
            dash.note("starting the helper servers")

            def say(message: str) -> None:
                print(message)
                dash.note(message)

            status = power.wake(say=say)
            down = [name for name, ok in status.items() if not ok]
            if down:
                print(f"not running: {', '.join(down)} (see data/logs)")
        dash.note("loading memory and tools")

        from ..__main__ import build
        from .core import Core
        from .voice import Voice

        core = Core(build(cfg), cfg, hub=dash.hub)
        voice = Voice(core) if use_voice else None
        if not use_voice:
            core.voice_note = "Voice is off"
        dash.attach(core, voice)
        if voice:
            voice.load_in_background()
    except Exception as e:
        traceback.print_exc()
        dash.fail(f"{type(e).__name__}: {e}")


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

    from ..services import ready
    from .power import Power, open_app_window

    settings = cfg.get("dashboard") or {}
    port = args.port or int(settings.get("port", 8765))
    window = str(settings.get("window", "maximized"))
    url = f"http://127.0.0.1:{port}/"
    if ready(url + "health", timeout=1.0):  # already running: just show it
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
        if dash.core is not None:
            dash.core.close()  # closes JARVIS's browser window and lets the memory save
    return 0


if __name__ == "__main__":
    sys.exit(main())
