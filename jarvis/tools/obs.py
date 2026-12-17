"""OBS Studio: record, stream, switch scenes and mute sources through OBS's built-in WebSocket (obs-websocket 5).

In OBS: Tools > WebSocket Server Settings > Enable. JARVIS reads the port and password from OBS's own
settings file on this PC (nothing to paste), or from config.yaml obs: {port, password}.
Going LIVE (start streaming) sends you to the public, so it runs at once only when you asked to stream or
go live; otherwise it asks first. Recording, scenes, mute and screenshots never ask.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import progs
from .registry import Registry, Risk, Tool, ToolContext, params
from .wsclient import WebSocket, WSError

ACTIONS = ["status", "scenes", "scene", "record_start", "record_stop", "record_pause", "record_resume", "stream_start",
           "stream_stop", "replay_save", "mute", "unmute", "screenshot", "sources"]
LIVE_WORDS = re.compile(r"\b(stream|streaming|go live|live|broadcast)\b|(стрийм|на живо|излъчв)", re.I)


def settings(cfg: dict) -> dict:
    o = dict(cfg.get("obs") or {})
    if "password" not in o or "port" not in o:
        p = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "obs-studio" / "plugin_config" / "obs-websocket" / "config.json"
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
            o.setdefault("port", j.get("server_port", 4455))
            o.setdefault("password", j.get("server_password", "") if j.get("auth_required", True) else "")
            o.setdefault("enabled", j.get("server_enabled", False))
        except (OSError, ValueError):
            pass
    o.setdefault("port", 4455)
    o.setdefault("password", "")
    return o


def exe(cfg: dict) -> str | None:
    return progs.find(cfg, "obs", [r"obs-studio\bin\64bit\obs64.exe"], ["obs64", "obs"])


class OBS:
    def __init__(self, cfg: dict, timeout: float = 5.0) -> None:
        s = settings(cfg)
        try:
            self.ws = WebSocket(f"ws://127.0.0.1:{int(s['port'])}", timeout)
        except (OSError, WSError) as e:
            raise WSError("OBS isn't answering: start OBS and turn on Tools > WebSocket Server Settings > Enable "
                          f"WebSocket server. ({e})") from None
        hello = self.ws.recv()
        ident = {"rpcVersion": 1}
        auth = (hello.get("d") or {}).get("authentication")
        if auth:
            if not s.get("password"):
                raise WSError("OBS asks for its WebSocket password and JARVIS couldn't read it: put it in config.yaml obs: password.")
            secret = base64.b64encode(hashlib.sha256((s["password"] + auth["salt"]).encode()).digest()).decode()
            ident["authentication"] = base64.b64encode(hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
        self.ws.send({"op": 1, "d": ident})
        try:
            msg = self.ws.recv()
        except WSError as e:
            raise WSError(f"OBS refused the password ({e}).") from None
        if msg.get("op") != 2:
            raise WSError("OBS didn't let JARVIS in.")
        self.n = 0

    def req(self, kind: str, data: dict | None = None) -> dict:
        self.n += 1
        rid = f"j{self.n}"
        self.ws.send({"op": 6, "d": {"requestType": kind, "requestId": rid, "requestData": data or {}}})
        while True:
            msg = self.ws.recv()
            d = msg.get("d") or {}
            if msg.get("op") == 7 and d.get("requestId") == rid:
                st = d.get("requestStatus") or {}
                if not st.get("result"):
                    raise WSError(f"OBS: {st.get('comment') or 'code ' + str(st.get('code'))}")
                return d.get("responseData") or {}

    def close(self) -> None:
        self.ws.close()


def status(ctx: ToolContext) -> dict:
    s = settings(ctx.cfg)
    out = {"installed": bool(exe(ctx.cfg)), "port": s.get("port"), "enabled": s.get("enabled"), "connected": False}
    try:
        o = OBS(ctx.cfg, 2.0)
        try:
            out.update(connected=True, scenes=[x["sceneName"] for x in reversed(o.req("GetSceneList").get("scenes", []))],
                       scene=o.req("GetCurrentProgramScene").get("sceneName") or o.req("GetCurrentProgramScene").get("currentProgramSceneName"),
                       record=o.req("GetRecordStatus"), stream=o.req("GetStreamStatus"),
                       inputs=[i["inputName"] for i in o.req("GetInputList").get("inputs", [])][:40])
        finally:
            o.close()
    except (WSError, OSError, KeyError, ValueError) as e:
        out["error"] = str(e)
    return out


def obs(ctx: ToolContext, action: str = "status", name: str = "") -> str:
    if action not in ACTIONS:
        return f"ERROR: action must be one of {', '.join(ACTIONS)}."
    try:
        o = OBS(ctx.cfg)
    except (WSError, OSError) as e:
        return f"ERROR: {e}"
    try:
        if action == "status":
            r, s = o.req("GetRecordStatus"), o.req("GetStreamStatus")
            sc = o.req("GetCurrentProgramScene")
            return (f"OBS: scene '{sc.get('sceneName') or sc.get('currentProgramSceneName')}'. Recording: "
                    f"{'ON ' + r.get('outputTimecode', '') if r.get('outputActive') else 'off'}"
                    f"{' (paused)' if r.get('outputPaused') else ''}. Streaming: "
                    f"{'LIVE ' + s.get('outputTimecode', '') if s.get('outputActive') else 'off'}.")
        if action == "scenes":
            return "Scenes: " + ", ".join(x["sceneName"] for x in reversed(o.req("GetSceneList").get("scenes", [])))
        if action == "sources":
            return "Sources: " + ", ".join(i["inputName"] for i in o.req("GetInputList").get("inputs", []))
        if action == "scene":
            names = [x["sceneName"] for x in o.req("GetSceneList").get("scenes", [])]
            hit = next((n for n in names if n.lower() == name.lower()), None) or next((n for n in names if name.lower() in n.lower()), None)
            if not name or not hit:
                return f"ERROR: no scene called '{name}'. Scenes: {', '.join(names)}."
            o.req("SetCurrentProgramScene", {"sceneName": hit})
            return f"Switched OBS to the scene '{hit}'."
        if action == "record_start":
            o.req("StartRecord")
            return "Recording started in OBS."
        if action == "record_stop":
            path = o.req("StopRecord").get("outputPath", "")
            return f"Recording stopped. Saved: {path}" if path else "Recording stopped."
        if action == "record_pause":
            o.req("PauseRecord")
            return "Recording paused."
        if action == "record_resume":
            o.req("ResumeRecord")
            return "Recording resumed."
        if action == "stream_start":
            o.req("StartStream")
            return "OBS is LIVE now (streaming started)."
        if action == "stream_stop":
            o.req("StopStream")
            return "Streaming stopped."
        if action == "replay_save":
            o.req("SaveReplayBuffer")
            return "Saved the replay buffer (the last moments) to OBS's recordings folder."
        if action in ("mute", "unmute"):
            names = [i["inputName"] for i in o.req("GetInputList").get("inputs", [])]
            hit = next((n for n in names if n.lower() == name.lower()), None) or next((n for n in names if name.lower() in n.lower()), None)
            if not name or not hit:
                return f"ERROR: no source called '{name}'. Sources: {', '.join(names)}."
            o.req("SetInputMute", {"inputName": hit, "inputMuted": action == "mute"})
            return f"{'Muted' if action == 'mute' else 'Unmuted'} '{hit}'."
        if action == "screenshot":
            sc = name or o.req("GetCurrentProgramScene").get("sceneName") or o.req("GetCurrentProgramScene").get("currentProgramSceneName")
            data = o.req("GetSourceScreenshot", {"sourceName": sc, "imageFormat": "png", "imageWidth": 1280}).get("imageData", "")
            raw = base64.b64decode(data.split(",", 1)[-1])
            folder = ctx.workspace / "pictures"
            folder.mkdir(parents=True, exist_ok=True)
            p = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-obs.png"
            p.write_bytes(raw)
            try:
                import io

                from PIL import Image

                from .pictures import picture

                with Image.open(io.BytesIO(raw)) as img:
                    ctx.image = picture(img)
            except Exception:
                pass
            return f"Took a picture of the OBS scene '{sc}': {p}"
    except (WSError, OSError, KeyError, ValueError) as e:
        return f"ERROR: {e}"
    finally:
        o.close()
    return "ERROR: nothing done."


def _risk(a: dict, ctx: ToolContext) -> Risk:
    if a.get("action") == "stream_start" and not LIVE_WORDS.search(ctx.request or ""):
        return Risk.CONFIRM
    return Risk.SAFE


def register(reg: Registry) -> None:
    reg.add(Tool("obs", "Control OBS Studio: status, scenes, scene (switch to name), record_start/stop/pause/resume, "
                 "stream_start/stop (going live), replay_save, mute/unmute (name of a source), sources, screenshot "
                 "(of the current scene or name).", params(["action"], action={"type": "string", "enum": ACTIONS},
                                                             name={"type": "string"}), obs, risk_fn=_risk,
                 describe=lambda a: "OBS: " + str(a.get("action", "")).replace("_", " ") + (f" {a.get('name')}" if a.get("name") else "")))
