"""Music: play, pause, skip, search and queue songs in Pear Desktop (the YouTube Music desktop app).

Pear Desktop has an "API Server" plug-in (Plugins > API Server, port 26538). With its authorization set to
"No authorization" it just works; with "Authorize at first" JARVIS asks it for a key once (Pear shows a
pop-up you accept) and keeps it in data/connections/pear.key.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx

from . import progs
from .registry import Registry, Tool, ToolContext, params

ACTIONS = ["now", "play", "pause", "toggle", "next", "previous", "volume", "like", "dislike", "shuffle", "repeat", "queue",
           "search", "play_song", "add_to_queue", "seek", "mute"]


def exe(cfg: dict) -> str | None:
    return progs.find(cfg, "pear", [r"Programs\pear-desktop\Pear Desktop.exe", r"Programs\pear-desktop\*.exe",
                                    r"Programs\youtube-music\YouTube Music.exe"], ["pear-desktop"])


class Pear:
    def __init__(self, ctx: ToolContext, transport: Any = None) -> None:
        m = ctx.cfg.get("music") or {}
        self.base = f"http://127.0.0.1:{int(m.get('port', 26538))}"
        self.key_path = ctx.data_dir / "connections" / "pear.key"
        self.client = httpx.Client(timeout=8, transport=transport)

    def _headers(self) -> dict:
        try:
            k = self.key_path.read_text(encoding="utf-8").strip()
        except OSError:
            k = ""
        return {"Authorization": f"Bearer {k}"} if k else {}

    def auth(self) -> None:
        r = self.client.post(f"{self.base}/auth/jarvis", timeout=60)  # Pear shows a pop-up: he accepts it
        if r.status_code >= 400:
            raise RuntimeError("Pear Desktop didn't give JARVIS a key (the pop-up was refused?).")
        tok = (r.json() or {}).get("accessToken", "")
        if not tok:
            raise RuntimeError("Pear Desktop answered without a key.")
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        self.key_path.write_text(tok, encoding="utf-8")

    def call(self, method: str, path: str, body: Any = None) -> Any:
        url = f"{self.base}/api/v1/{path.lstrip('/')}"
        try:
            r = self.client.request(method, url, json=body, headers=self._headers())
            if r.status_code == 401:
                self.auth()
                r = self.client.request(method, url, json=body, headers=self._headers())
        except httpx.HTTPError:
            raise RuntimeError("Pear Desktop isn't answering: open it and turn on Plugins > API Server.") from None
        if r.status_code >= 400:
            raise RuntimeError(f"Pear Desktop said {r.status_code}: {r.text[:200]}")
        if r.status_code == 204 or not r.content:
            return None
        return r.json()


def _song_text(s: dict | None) -> str:
    if not s:
        return "Nothing is playing."
    t = f"'{s.get('title', '?')}' by {s.get('artist', '?')}"
    if s.get("album"):
        t += f" ({s['album']})"
    el, total = s.get("elapsedSeconds"), s.get("songDuration")
    if total:
        t += f", {int(el or 0) // 60}:{int(el or 0) % 60:02d} of {int(total) // 60}:{int(total) % 60:02d}"
    return t + (" — paused" if s.get("isPaused") else " — playing")


def _walk(o: Any, out: list) -> None:
    """Songs anywhere in a YouTube Music search answer (videoId + title text)."""
    if isinstance(o, dict):
        vid = None
        nav = o.get("navigationEndpoint") or o.get("playNavigationEndpoint") or {}
        if isinstance(nav, dict) and isinstance(nav.get("watchEndpoint"), dict):
            vid = nav["watchEndpoint"].get("videoId")
        if o.get("videoId") and isinstance(o.get("videoId"), str):
            vid = vid or o["videoId"]
        if "musicResponsiveListItemRenderer" in o:
            r = o["musicResponsiveListItemRenderer"]
            texts = []
            for col in r.get("flexColumns", []):
                runs = (((col.get("musicResponsiveListItemFlexColumnRenderer") or {}).get("text") or {}).get("runs") or [])
                texts.append("".join(x.get("text", "") for x in runs))
            ids = []
            _ids(r, ids)
            if ids and texts:
                out.append({"videoId": ids[0], "title": texts[0], "by": " ".join(texts[1:2])})
            return
        for v in o.values():
            _walk(v, out)
    elif isinstance(o, list):
        for v in o:
            _walk(v, out)


def _ids(o: Any, out: list) -> None:
    if isinstance(o, dict):
        if isinstance(o.get("videoId"), str):
            out.append(o["videoId"])
        for v in o.values():
            _ids(v, out)
    elif isinstance(o, list):
        for v in o:
            _ids(v, out)


def search(p: Pear, query: str) -> list[dict]:
    found: list[dict] = []
    _walk(p.call("POST", "search", {"query": query}), found)
    seen, out = set(), []
    for f in found:
        if f["videoId"] not in seen:
            seen.add(f["videoId"])
            out.append(f)
    return out[:10]


def status(ctx: ToolContext) -> dict:
    out: dict[str, Any] = {"installed": bool(exe(ctx.cfg)), "connected": False}
    try:
        p = Pear(ctx)
        out["song"] = p.call("GET", "song")
        out["volume"] = p.call("GET", "volume")
        out["connected"] = True
    except Exception as e:
        out["error"] = str(e)
    return out


def music(ctx: ToolContext, action: str = "now", query: str = "", value: float | None = None, transport: Any = None) -> str:
    if action not in ACTIONS:
        return f"ERROR: action must be one of {', '.join(ACTIONS)}."
    p = Pear(ctx, transport)
    try:
        if action == "now":
            return "Now: " + _song_text(p.call("GET", "song"))
        simple = {"play": "play", "pause": "pause", "toggle": "toggle-play", "next": "next", "previous": "previous",
                  "like": "like", "dislike": "dislike", "shuffle": "shuffle", "mute": "toggle-mute"}
        if action in simple:
            p.call("POST", simple[action])
            if action in ("next", "previous", "play", "toggle"):
                import time

                time.sleep(0.8)
                return f"Done ({action}). Now: " + _song_text(p.call("GET", "song"))
            return f"Done ({action})."
        if action == "volume":
            if value is None:
                v = p.call("GET", "volume") or {}
                return f"Volume {v.get('state')}%" + (" (muted)" if v.get("isMuted") else "")
            p.call("POST", "volume", {"volume": max(0, min(100, int(value)))})
            return f"Volume set to {max(0, min(100, int(value)))}%."
        if action == "repeat":
            p.call("POST", "switch-repeat", {"iteration": 1})
            return "Repeat mode is now " + str((p.call("GET", "repeat-mode") or {}).get("mode")) + "."
        if action == "seek":
            p.call("POST", "seek-to", {"seconds": max(0, int(value or 0))})
            return f"Jumped to {int(value or 0) // 60}:{int(value or 0) % 60:02d}."
        if action == "queue":
            q = p.call("GET", "queue") or {}
            items = []
            _walk(q, items)
            return "Queue: " + ("; ".join(f"{i + 1}. {x['title']} – {x['by']}" for i, x in enumerate(items[:25])) or "empty")
        if action in ("search", "play_song", "add_to_queue"):
            if not query:
                return "ERROR: say what to look for (query)."
            hits = search(p, query)
            if not hits:
                return f"Nothing found for '{query}'."
            if action == "search":
                return "Found: " + "; ".join(f"{i + 1}. {h['title']} – {h['by']}" for i, h in enumerate(hits))
            top = hits[0]
            p.call("POST", "queue", {"videoId": top["videoId"], "insertPosition": "INSERT_AFTER_CURRENT_VIDEO"})
            if action == "play_song":
                p.call("POST", "next")
                return f"Playing '{top['title']}' – {top['by']}."
            return f"Added '{top['title']}' – {top['by']} to play next."
    except RuntimeError as e:
        return f"ERROR: {e}"
    return "ERROR: nothing done."


def register(reg: Registry) -> None:
    reg.add(Tool("music", "Control music in Pear Desktop (YouTube Music app): now (what's playing), play, pause, toggle, "
                 "next, previous, volume (value 0-100, none = tell it), mute, like, dislike, shuffle, repeat, queue, "
                 "search (query), play_song (query: finds it and plays it now), add_to_queue (query), seek (value = seconds).",
                 params(["action"], action={"type": "string", "enum": ACTIONS}, query={"type": "string"}, value={"type": "number"}),
                 lambda ctx, **a: music(ctx, **a),
                 describe=lambda a: "Music: " + str(a.get("action", "")).replace("_", " ") + (f" {a.get('query')}" if a.get("query") else "")))
