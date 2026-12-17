"""Files in sync: rclone (cloud drives: Google Drive, OneDrive, Dropbox, Mega, S3...) and Syncthing (folders kept the
same between his own PCs and phone, peer to peer).

- cloud: list the connected clouds, look inside one, copy files up or down, check sizes. `sync` makes the
  target an exact copy and so DELETES what the source doesn't have there: it always asks first.
  Connecting a cloud (rclone config) needs his login once; JARVIS never sees that password.
- syncthing: status of every synced folder and device, rescan a folder, pause or resume one. The API key is
  read from Syncthing's own config file on this PC.
Install once: winget install Rclone.Rclone; winget install Syncthing.Syncthing (or SyncTrayzor).
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from . import progs
from .registry import Registry, Risk, Tool, ToolContext, params

CLOUD_ACTIONS = ["remotes", "list", "copy", "sync", "size", "about", "check"]
ST_ACTIONS = ["status", "rescan", "pause", "resume"]


def rclone_exe(cfg: dict) -> str | None:
    return progs.find(cfg, "rclone", [r"Rclone.Rclone_*\rclone-*\rclone.exe", r"rclone\rclone.exe", r"rclone\current\rclone.exe"],
                      ["rclone"])


def syncthing_exe(cfg: dict) -> str | None:
    return progs.find(cfg, "syncthing", [r"Syncthing.Syncthing_*\syncthing-*\syncthing.exe", r"Programs\Syncthing\syncthing.exe",
                                         r"SyncTrayzor\syncthing.exe", r"syncthing\current\syncthing.exe"], ["syncthing"])


def _remote_ok(p: str) -> bool:
    return bool(re.match(r"^[A-Za-z0-9_\-. ]+:", p or "")) and not re.match(r"^[A-Za-z]:[\\/]", p or "")


def remotes(b: str) -> list[str]:
    """Connected clouds ("gdrive:  drive"), from stdout only: rclone's NOTICE/ERROR lines are not remotes."""
    code, out = progs.run([b, "listremotes", "--long"], timeout=30, stderr=False)
    if code != 0:
        return []
    return [ln.strip() for ln in out.splitlines()
            if re.match(r"^[\w\-. ]+:(\s|$)", ln.strip()) and not re.search(r"\b(NOTICE|ERROR|WARNING|INFO)\b", ln)
            and not re.match(r"^\d{4}/\d\d/\d\d", ln.strip())]


def cloud(ctx: ToolContext, action: str = "remotes", source: str = "", target: str = "") -> str:
    b = rclone_exe(ctx.cfg)
    if not b:
        return "ERROR: rclone isn't installed on this PC yet (winget install Rclone.Rclone)."
    if action not in CLOUD_ACTIONS:
        return f"ERROR: action must be one of {', '.join(CLOUD_ACTIONS)}."
    if action == "remotes":
        found = remotes(b)
        return ("Connected clouds:\n" + "\n".join(found)) if found else ("No cloud connected yet. Connecting one is a one-time "
                                                                         "step with your login: run 'rclone config' (Apps > Sync explains).")
    loc = lambda p: p if _remote_ok(p) else str(ctx.resolve(p))  # noqa: E731
    if action == "list":
        code, out = progs.run([b, "lsjson", loc(source), "--max-depth", "1", "--no-mimetype"], timeout=120, stderr=False)
        if code != 0:
            return f"ERROR: rclone couldn't open {source} (is the name right? see the remotes action). {progs.tail(out, 300)}".strip()
        items = json.loads(out or "[]")
        rows = [f"{'[folder] ' if i.get('IsDir') else ''}{i.get('Name')}" + ("" if i.get("IsDir") else f" ({i.get('Size', 0) / 1e6:.1f} MB)")
                for i in sorted(items, key=lambda i: (not i.get("IsDir"), str(i.get("Name")).lower()))[:200]]
        return f"{source}: {len(items)} item(s)\n" + "\n".join(rows)
    if action in ("size", "about"):
        argv = [b, "size", loc(source), "--json"] if action == "size" else [b, "about", source.split(":")[0] + ":", "--json"]
        code, out = progs.run(argv, timeout=600, stopped=ctx.stopped, stderr=False)
        if code != 0:
            return f"ERROR: rclone couldn't read {source} (is the name right? see the remotes action). {progs.tail(out, 300)}".strip()
        j = json.loads(out or "{}")
        if action == "size":
            return f"{source}: {j.get('count')} files, {j.get('bytes', 0) / 1e9:.2f} GB"
        return f"{source.split(':')[0]}: used {j.get('used', 0) / 1e9:.2f} GB, free {j.get('free', 0) / 1e9:.2f} GB of {j.get('total', 0) / 1e9:.2f} GB"
    if not source or not target:
        return "ERROR: give a source and a target (a folder on this PC, or remote:folder)."
    if action == "check":
        code, out = progs.run([b, "check", loc(source), loc(target), "--one-way"], timeout=3600, stopped=ctx.stopped)
        return ("Same: every file in the source is in the target." if code == 0 else "Different: " + progs.tail(out, 600))
    code, out = progs.run([b, action, loc(source), loc(target), "--stats-one-line", "--stats", "0", "-v"], timeout=6 * 3600,
                          stopped=ctx.stopped)
    if code != 0:
        return f"ERROR: rclone {action} failed: {progs.tail(out, 600)}"
    copied = len(re.findall(r": Copied", out))
    deleted = len(re.findall(r": Deleted", out))
    return f"rclone {action} done: {copied} file(s) copied" + (f", {deleted} deleted in the target" if deleted else "") + f" ({source} → {target})."


def _cloud_risk(a: dict, ctx: ToolContext) -> Risk:
    return Risk.CONFIRM if a.get("action") == "sync" else Risk.SAFE


# ---- Syncthing ---------------------------------------------------------------------------------
def st_settings(cfg: dict) -> tuple[str, str]:
    c = cfg.get("syncthing") or {}
    url, key = c.get("url", "http://127.0.0.1:8384"), c.get("key", "")
    if not key:
        for p in (Path(os.environ.get("LOCALAPPDATA", "")) / "Syncthing" / "config.xml",
                  Path.home() / "AppData" / "Local" / "Syncthing" / "config.xml",
                  Path(os.environ.get("APPDATA", "")) / "SyncTrayzor" / "syncthing" / "config.xml",
                  Path.home() / ".local" / "state" / "syncthing" / "config.xml", Path.home() / ".config" / "syncthing" / "config.xml"):
            try:
                root = ET.parse(p).getroot()
                k = root.findtext("gui/apikey")
                if k:
                    key = k.strip()
                    addr = root.findtext("gui/address") or ""
                    if addr and not c.get("url"):
                        url = "http://" + addr.replace("0.0.0.0", "127.0.0.1")
                    break
            except (OSError, ET.ParseError):
                continue
    return url.rstrip("/"), key


class ST:
    def __init__(self, cfg: dict, transport: Any = None) -> None:
        self.url, key = st_settings(cfg)
        if not key:
            raise RuntimeError("Syncthing isn't set up on this PC (no config with an API key found).")
        self.c = httpx.Client(timeout=8, headers={"X-API-Key": key}, transport=transport)

    def get(self, path: str, **q) -> Any:
        try:
            r = self.c.get(self.url + path, params=q)
        except httpx.HTTPError:
            raise RuntimeError("Syncthing isn't running: start it (or SyncTrayzor).") from None
        r.raise_for_status()
        return r.json()

    def send(self, method: str, path: str, body: Any = None, **q) -> None:
        try:
            r = self.c.request(method, self.url + path, params=q, json=body)
        except httpx.HTTPError:
            raise RuntimeError("Syncthing isn't running.") from None
        r.raise_for_status()


def st_overview(st: ST) -> dict:
    folders = st.get("/rest/config/folders")
    devices = st.get("/rest/config/devices")
    conns = (st.get("/rest/system/connections") or {}).get("connections", {})
    me = (st.get("/rest/system/status") or {}).get("myID", "")
    fl = []
    for f in folders:
        try:
            s = st.get("/rest/db/status", folder=f["id"])
        except Exception:
            s = {}
        fl.append({"id": f["id"], "label": f.get("label") or f["id"], "path": f.get("path", ""), "paused": f.get("paused", False),
                   "state": s.get("state", ""), "need": s.get("needFiles", 0), "files": s.get("localFiles", 0),
                   "bytes": s.get("localBytes", 0), "errors": s.get("errors", 0)})
    dv = [{"id": d["deviceID"][:7], "name": d.get("name") or d["deviceID"][:7], "connected": bool(conns.get(d["deviceID"], {}).get("connected")),
           "paused": d.get("paused", False)} for d in devices if d["deviceID"] != me]
    return {"folders": fl, "devices": dv}


def syncthing(ctx: ToolContext, action: str = "status", folder: str = "", transport: Any = None) -> str:
    if action not in ST_ACTIONS:
        return f"ERROR: action must be one of {', '.join(ST_ACTIONS)}."
    try:
        st = ST(ctx.cfg, transport)
        o = st_overview(st)
        if action == "status":
            fs = "; ".join(f"{f['label']}: {'paused' if f['paused'] else f['state'] or '?'}" + (f", {f['need']} file(s) to sync" if f["need"] else "")
                           + (f", {f['errors']} error(s)" if f["errors"] else "") for f in o["folders"]) or "no folders"
            ds = "; ".join(f"{d['name']}: {'connected' if d['connected'] else 'not connected'}" for d in o["devices"]) or "no other devices"
            return f"Syncthing folders: {fs}.\nDevices: {ds}."
        hit = next((f for f in o["folders"] if folder.lower() in (f["id"].lower(), f["label"].lower())), None) or \
            next((f for f in o["folders"] if folder and folder.lower() in f["label"].lower()), None)
        if not hit:
            return f"ERROR: no synced folder '{folder}'. Folders: {', '.join(f['label'] for f in o['folders'])}."
        if action == "rescan":
            st.send("POST", "/rest/db/scan", folder=hit["id"])
            return f"Syncthing is rescanning '{hit['label']}'."
        st.send("PATCH", f"/rest/config/folders/{hit['id']}", {"paused": action == "pause"})
        return f"{'Paused' if action == 'pause' else 'Resumed'} syncing '{hit['label']}'."
    except (RuntimeError, httpx.HTTPError) as e:
        return f"ERROR: {e}"


def status(ctx: ToolContext) -> dict:
    out: dict[str, Any] = {"rclone": bool(rclone_exe(ctx.cfg)), "syncthing": bool(syncthing_exe(ctx.cfg)) or bool(st_settings(ctx.cfg)[1])}
    if out["rclone"]:
        out["remotes"] = remotes(rclone_exe(ctx.cfg))
    try:
        out.update(st_overview(ST(ctx.cfg)))
        out["st_running"] = True
    except Exception as e:
        out["st_running"] = False
        out["st_error"] = str(e)
    return out


def register(reg: Registry) -> None:
    reg.add(Tool("cloud", "Cloud drives through rclone: remotes (which are connected), list (source = remote:folder or a "
                 "folder here), size, about (free space), copy (source → target, adds and updates, never deletes), "
                 "check (is everything in source also in target), sync (target becomes an exact copy: deletes extra "
                 "files there, always asks).",
                 params(["action"], action={"type": "string", "enum": CLOUD_ACTIONS}, source={"type": "string"},
                        target={"type": "string"}), cloud, risk_fn=_cloud_risk,
                 describe=lambda a: f"Cloud: {a.get('action')} {a.get('source', '')}" + (f" → {a.get('target')}" if a.get("target") else "")))
    reg.add(Tool("syncthing", "Syncthing (folders kept in sync between his PCs and phone): status, rescan, pause, resume "
                 "(folder = its name).", params(["action"], action={"type": "string", "enum": ST_ACTIONS}, folder={"type": "string"}),
                 lambda ctx, **a: syncthing(ctx, **a), describe=lambda a: f"Syncthing: {a.get('action')} {a.get('folder', '')}".strip()))
