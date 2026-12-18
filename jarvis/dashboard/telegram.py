"""Talk to JARVIS from your phone through a Telegram bot of your own.

Setup (once): make a bot with @BotFather in Telegram (that's your account step), paste its token
on the dashboard, press "Pair a phone" and send the bot the code shown there. From then on JARVIS
answers your messages there as if you had typed them on the dashboard, and the few questions he
asks ("May I delete...?") come to the chat too: reply yes or no.

Only paired Telegram accounts are answered; anyone else who finds the bot gets no reply at all.
The token is kept in data/telegram.key (no tool can read it). Messages pass through Telegram's
servers, like any Telegram chat. While a request comes from the phone, JARVIS doesn't speak at home.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

import httpx

API = "https://api.telegram.org"
PAIR_MINUTES = 10
MAX_PAIR_TRIES = 5
CHUNK = 4000  # Telegram allows 4096 characters per message

HELP = ("I'm JARVIS, on your PC at home. Write what you want done, as on the dashboard. "
        "When I ask before doing something, reply yes or no. /stop stops what I'm doing; /new starts a fresh conversation. "
        "Under attack: /lockdown cuts this PC's internet (Telegram stays) and locks the screen; /calm goes back to "
        "watching; /guard shows Guard mode.")
GUARD_CMDS = ("/lockdown", "/calm", "/guard", "/allclear")


class Telegram:
    def __init__(self, core, data_dir: Path, client: httpx.Client | None = None) -> None:
        self.core = core
        self.data_dir = Path(data_dir)
        self.key_path = self.data_dir / "telegram.key"
        self.state_path = self.data_dir / "telegram.json"
        self.http = client or httpx.Client(timeout=70)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._events: threading.Thread | None = None
        self.pair_code: str | None = None
        self.pair_until = 0.0
        self.pair_tries = 0
        self.active_chat: int | None = None  # the chat whose request JARVIS is working on
        self.bot = ""
        self.note = ""

    # ---- saved state ---------------------------------------------------------------------------
    def token(self) -> str:
        try:
            return self.key_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def users(self) -> list[int]:
        return [int(u) for u in self._state().get("users", [])]

    # ---- the Bot API ---------------------------------------------------------------------------
    def _call(self, method: str, token: str | None = None, http_timeout: float = 20, **payload) -> Any:
        r = self.http.post(f"{API}/bot{token or self.token()}/{method}", json=payload, timeout=http_timeout)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(str(data.get("description") or f"Telegram said no ({r.status_code})"))
        return data["result"]

    def send(self, chat: int, text: str) -> None:
        text = text.strip() or "(no answer)"
        for i in range(0, len(text), CHUNK):
            try:
                self._call("sendMessage", chat_id=chat, text=text[i:i + CHUNK])
            except Exception as e:
                self.note = f"couldn't send: {e}"

    # ---- setup from the dashboard ----------------------------------------------------------------
    def set_token(self, token: str) -> dict[str, Any]:
        token = token.strip()
        if not token:
            return self.forget()
        if not re.fullmatch(r"\d{5,12}:[A-Za-z0-9_-]{30,60}", token):
            return {"error": "That isn't a bot token. @BotFather gives one like 123456789:AAE..."}
        try:
            me = self._call("getMe", token=token)
        except Exception as e:
            return {"error": f"Telegram didn't accept that token: {e}"}
        self.data_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
        self._save({"users": [], "offset": 0, "bot": me.get("username", "")})  # a new bot starts unpaired
        self.bot = me.get("username", "")
        self.start()
        return self.status()

    def forget(self) -> dict[str, Any]:
        self.key_path.unlink(missing_ok=True)
        self.state_path.unlink(missing_ok=True)
        self.pair_code, self.bot = None, ""
        return self.status()

    def new_pair_code(self) -> dict[str, Any]:
        if not self.token():
            return {"error": "Paste the bot's token first."}
        self.pair_code = f"{secrets.randbelow(10**6):06d}"
        self.pair_until = time.time() + PAIR_MINUTES * 60
        self.pair_tries = 0
        self.start()
        return self.status()

    def status(self) -> dict[str, Any]:
        code = self.pair_code if self.pair_code and time.time() < self.pair_until else None
        return {"set": bool(self.token()), "bot": self.bot or self._state().get("bot", ""),
                "phones": len(self.users()), "pair_code": code, "note": self.note,
                "running": bool(self._thread and self._thread.is_alive())}

    # ---- running ---------------------------------------------------------------------------------
    def start(self) -> "Telegram":
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="jarvis-telegram", daemon=True)
            self._thread.start()
        if self._events is None or not self._events.is_alive():
            self._events = threading.Thread(target=self._forward, name="jarvis-telegram-asks", daemon=True)
            self._events.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.token():
                self._stop.wait(5)
                continue
            try:
                state = self._state()
                updates = self._call("getUpdates", http_timeout=65, offset=state.get("offset", 0), timeout=50,
                                     allowed_updates=["message"])
            except Exception as e:
                self.note = f"can't reach Telegram: {type(e).__name__}"
                self._stop.wait(15)
                continue
            self.note = ""
            for u in updates:
                with self._lock:
                    state = self._state()
                    state["offset"] = max(int(state.get("offset", 0)), int(u.get("update_id", 0)) + 1)
                    self._save(state)
                try:
                    self.handle(u)
                except Exception as e:  # one odd message must not end the bridge
                    self.note = f"a message failed: {type(e).__name__}"

    def handle(self, update: dict[str, Any]) -> None:
        msg = update.get("message") or {}
        chat = (msg.get("chat") or {})
        if chat.get("type") != "private":
            return  # groups and channels are ignored
        uid, cid = int((msg.get("from") or {}).get("id", 0)), int(chat.get("id", 0))
        text = str(msg.get("text") or "").strip()
        if uid not in self.users():
            self._try_pair(uid, cid, text)
            return  # strangers get no answer at all
        if not text:
            self.send(cid, "I can only read text for now.")
            return
        if text in ("/start", "/help"):
            self.send(cid, HELP)
            return
        if text.split()[0].lower() in GUARD_CMDS:
            threading.Thread(target=self._guard, args=(cid, text.split()[0].lower()), daemon=True).start()
            return
        if text == "/stop":
            self.send(cid, "Stopping." if self.core.stop() else "I'm not doing anything right now.")
            return
        threading.Thread(target=self._ask, args=(cid, text), daemon=True).start()

    def _try_pair(self, uid: int, cid: int, text: str) -> None:
        m = re.fullmatch(r"/(?:pair|start)\s+(\d{6})", text)
        if not m or not self.pair_code or time.time() > self.pair_until:
            return
        if not secrets.compare_digest(m.group(1), self.pair_code):
            self.pair_tries += 1
            if self.pair_tries >= MAX_PAIR_TRIES:
                self.pair_code = None  # too many wrong codes: make a new one on the dashboard
            return
        with self._lock:
            state = self._state()
            state["users"] = sorted(set(state.get("users", [])) | {uid})
            self._save(state)
        self.pair_code = None
        self.send(cid, "Paired. " + HELP)

    def _guard(self, cid: int, cmd: str) -> None:
        """Guard mode from the phone (tools/guardmode.py). Straight to the tool: no model in between, so it works
        while JARVIS is busy and can't be talked out of it. Lifting a lockdown is only possible on the PC."""
        from ..tools import guardmode

        ctx = self.core.agent.ctx
        if cmd == "/lockdown":
            out = guardmode.lockdown(ctx)
        elif cmd == "/calm":
            out = guardmode.calm(ctx)
        elif cmd == "/allclear":
            out = ("All clear only works on the PC itself: Apps > Defense > All clear, and Windows asks for admin. "
                   "That way nobody who got into the PC or into your Telegram can lift a lockdown.")
        else:
            out = guardmode.guard_mode(ctx, "status")
        out = out.removeprefix("ERROR: ")
        self.send(cid, out)
        if cmd in ("/lockdown", "/calm"):
            try:
                self.core.add("jarvis", f"From Telegram ({cmd}): {out}", alert="defense")
            except Exception:
                pass

    def _ask(self, cid: int, text: str) -> None:
        if text == "/new":
            res = self.core.new_conversation()
            self.send(cid, "Busy right now; try again in a moment." if "error" in res else "Fresh start.")
            return
        self.active_chat = cid
        try:
            res = self.core.chat(text, source="telegram", wait=True)
        finally:
            if self.active_chat == cid:
                self.active_chat = None
        if "answered" in res:
            self.send(cid, "Going ahead." if res["answered"] else "Understood, I won't.")
        elif res.get("error") == "busy":
            self.send(cid, "I'm still on the last request. Send /stop to stop it.")
        elif "answer" in res:
            self.send(cid, res["answer"])

    def _forward(self) -> None:
        """Questions JARVIS asks while working on a phone request go to the phone too."""
        q = self.core.hub.subscribe()
        try:
            while not self._stop.is_set():
                try:
                    ev = q.get(timeout=1)
                except Exception:
                    continue
                if ev.get("type") == "confirm" and self.active_chat:
                    self.send(self.active_chat, f"May I? {ev.get('summary', '')}\nReply yes or no.")
        finally:
            self.core.hub.unsubscribe(q)
