"""JARVIS on the phone: real calls through a Twilio number, talked live with Pipecat.

How a call works
- Outgoing: you ask ("call the dentist and move my appointment to Friday"). JARVIS starts the line
  (a small web server on 127.0.0.1 and a Cloudflare tunnel to it), asks Twilio to ring the number, and
  when they pick up, Twilio streams the call's audio to JARVIS. Pipecat turns it into words (Whisper),
  the call brain answers (Claude, or the local brain), and Kokoro speaks the answer back.
- Incoming: OFF until you switch on answering. Then calls to your Twilio number are answered by JARVIS,
  who takes a message. Off again, and Twilio no longer sends calls here.

Safety
- Calls go out only on your word: a number you said, or a contact you named, in a request that asks
  for a call. Anyone else is shown to you first.
- The first sentence of every call says it's an AI assistant. The call brain has no PC tools at all,
  and is told never to give out private details or agree to pay for anything.
- Each call has a time limit (10 minutes unless you change it), so a stuck call can't run up a bill.
- One call at a time. Transcripts stay on this PC in data/calls/. Nothing is recorded as audio.

Keys (your step: the Twilio account and number): Account SID, Auth Token and the number, kept in
data/phone.key. The optional Bulgarian voice (Azure Speech) is kept in data/azure-speech.key.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import twilio

log = logging.getLogger("jarvis.phone")

PORT = 8770
CLAIM_SECONDS = 150  # Twilio must connect the call's audio within this after JARVIS asks for the call
IDLE_STOP = 300  # the line closes this long after the last call, unless answering is on
SETTINGS_FILE = "phone.json"
KEY_FILE = "phone.key"
AZURE_FILE = "azure-speech.key"
DEFAULTS = {"answering": False, "brain": "auto", "claude_model": "claude-haiku-5-5", "max_minutes": 10,
            "language": "en", "owner": ""}


class PhoneError(Exception):
    pass


def _write_secret(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def installed() -> str:
    """'' when Pipecat and its parts are installed, else what's missing."""
    try:
        import fastapi  # noqa: F401
        import pipecat  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError as e:
        return f"the phone parts aren't installed ({e.name}): pip install -r requirements-phone.txt"
    return ""


class Line:
    def __init__(self, data_dir: Path, cfg: dict, root: Path | None = None):
        from ..config import PROJECT_DIR

        self.data_dir = Path(data_dir)
        self.cfg = cfg or {}
        self.root = Path(root or PROJECT_DIR)
        self.calls_dir = self.data_dir / "calls"
        self.port = int(self.phone_cfg().get("port", PORT))
        self.lock = threading.RLock()
        self.pending: dict[str, dict[str, Any]] = {}
        self.active: dict[str, dict[str, Any]] = {}
        self.listeners: list[Callable[[dict[str, Any]], None]] = []
        self.tunnel = None
        self.server = None
        self.server_thread: threading.Thread | None = None
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="phone-prep")
        self.client_factory = twilio.Client  # swapped in tests
        self._idle: threading.Timer | None = None

    # ---- settings and keys ---------------------------------------------------------------------
    def phone_cfg(self) -> dict[str, Any]:
        return self.cfg.get("phone") or {}

    def settings(self) -> dict[str, Any]:
        try:
            saved = json.loads((self.data_dir / SETTINGS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        return {**DEFAULTS, **(saved if isinstance(saved, dict) else {})}

    def save_settings(self, **changes: Any) -> dict[str, Any]:
        allowed = {k: v for k, v in changes.items() if k in DEFAULTS}
        if "brain" in allowed and allowed["brain"] not in ("auto", "claude", "local"):
            raise PhoneError("The call brain is auto, claude or local.")
        if "language" in allowed and allowed["language"] not in ("en", "bg"):
            raise PhoneError("Calls are in English (en) or Bulgarian (bg).")
        if "max_minutes" in allowed:
            allowed["max_minutes"] = max(1, min(60, int(allowed["max_minutes"])))
        data = {**self.settings(), **allowed}
        path = self.data_dir / SETTINGS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data

    def keys(self) -> tuple[str, str, str]:
        try:
            k = json.loads((self.data_dir / KEY_FILE).read_text(encoding="utf-8"))
            return k["account_sid"], k["auth_token"], k["number"]
        except (OSError, ValueError, KeyError, TypeError):
            return "", "", ""

    def auth_token(self) -> str:
        return self.keys()[1]

    def configured(self) -> bool:
        return all(self.keys())

    def client(self):
        sid, token, _ = self.keys()
        if not sid:
            raise PhoneError("The phone line isn't connected yet: add your Twilio keys on Apps > Phone line.")
        return self.client_factory(sid, token)

    def connect(self, account_sid: str, auth_token: str, number: str) -> dict[str, Any]:
        """Check the keys with Twilio, and that the number belongs to the account, then save them."""
        from ..contacts import norm_phone

        sid, token = str(account_sid).strip(), str(auth_token).strip()
        num = norm_phone(str(number), "")
        if not sid.startswith("AC") or len(token) < 20 or not num.startswith("+"):
            raise PhoneError("Give the Account SID (starts with AC), the Auth Token, and the number with its country code (+...).")
        c = self.client_factory(sid, token)
        try:
            acct = c.account()
            kind = c.number_kind(num)
        except twilio.TwilioError as e:
            raise PhoneError(str(e)) from e
        _write_secret(self.data_dir / KEY_FILE, json.dumps({"account_sid": sid, "auth_token": token, "number": num,
                                                            "kind": kind}))
        return {"number": num, "kind": kind, "type": acct.get("type", ""), "name": acct.get("friendly_name", "")}

    def number_kind(self) -> str:
        try:
            return json.loads((self.data_dir / KEY_FILE).read_text(encoding="utf-8")).get("kind", "twilio")
        except (OSError, ValueError, AttributeError):
            return ""

    def forget(self) -> None:
        self.stop()
        (self.data_dir / KEY_FILE).unlink(missing_ok=True)

    def azure_key(self) -> tuple[str, str] | None:
        try:
            k = json.loads((self.data_dir / AZURE_FILE).read_text(encoding="utf-8"))
            return (k["key"], k["region"]) if k.get("key") and k.get("region") else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def set_azure(self, key: str, region: str) -> None:
        if not key:
            (self.data_dir / AZURE_FILE).unlink(missing_ok=True)
            return
        if not str(region).strip():
            raise PhoneError("Give the Azure Speech region too, like westeurope.")
        _write_secret(self.data_dir / AZURE_FILE, json.dumps({"key": str(key).strip(), "region": str(region).strip()}))

    def names(self) -> tuple[str, str]:
        owner = self.settings().get("owner") or (self.cfg.get("user") or {}).get("name") or ""
        if not owner or owner.lower() == "sir":
            owner = "my owner"
        return owner, (self.cfg.get("assistant") or {}).get("name", "JARVIS")

    def voices_dir(self) -> Path:
        from ..config import resolve_dir

        return resolve_dir((self.cfg.get("voice") or {}).get("tts", {}).get("voices_dir", "voices"))

    def call_brain(self) -> dict[str, Any]:
        """Which brain talks on calls. auto: Claude when JARVIS has a Claude key (quicker and better
        on a live call), otherwise the local brain."""
        from ..brain import _api_key, _data_dir

        s = self.settings()
        key_file = _data_dir(self.cfg) / "anthropic.key"
        claude_key = key_file.read_text(encoding="utf-8").strip() if key_file.is_file() else os.environ.get("ANTHROPIC_API_KEY", "")
        want = s.get("brain", "auto")
        if want == "claude" or (want == "auto" and claude_key):
            if not claude_key:
                raise PhoneError("The call brain is set to Claude, but JARVIS has no Claude key (dashboard: Brain).")
            model = s.get("claude_model") or "claude-haiku-5-5"
            return {"kind": "claude", "key": claude_key, "model": model, "label": "Claude " + model}
        local = (self.cfg.get("brain") or {}).get("local") or {}
        if local.get("backend", "ollama") == "openai":
            base = local.get("base_url", "http://127.0.0.1:8080/v1")
        else:
            base = local.get("host", "http://localhost:11434").rstrip("/") + "/v1"
        return {"kind": "local", "key": _api_key(local, self.cfg), "base_url": base,
                "model": local.get("model", "jarvis"), "label": "local brain"}

    # ---- the line: web server + tunnel ---------------------------------------------------------
    def public_url(self) -> str:
        return self.tunnel.url if self.tunnel else ""

    def ws_url(self) -> str:
        return self.public_url().replace("https://", "wss://", 1) + "/twilio/stream"

    def up(self) -> bool:
        return bool(self.server_thread and self.server_thread.is_alive() and self.tunnel and self.tunnel.up())

    def start(self) -> str:
        """Start the web server and the tunnel (once). Returns the public address."""
        with self.lock:
            missing = installed()
            if missing:
                raise PhoneError("JARVIS can't take calls yet: " + missing + ".")
            if not self.configured():
                raise PhoneError("The phone line isn't connected yet: add your Twilio keys on Apps > Phone line.")
            if not (self.server_thread and self.server_thread.is_alive()):
                self._start_server()
            if not (self.tunnel and self.tunnel.up()):
                from .tunnel import Tunnel, find_cloudflared

                exe = find_cloudflared(self.root)
                if not exe:
                    raise PhoneError("cloudflared (the free tunnel Twilio reaches JARVIS through) isn't installed: "
                                     "run scripts/install_phone.ps1.")
                logs = self.data_dir / "logs"
                logs.mkdir(parents=True, exist_ok=True)
                self.tunnel = Tunnel(exe, self.port, logs / "cloudflared.log")
                try:
                    self.tunnel.start()
                except RuntimeError as e:
                    raise PhoneError(str(e)) from e
                if self.settings().get("answering") and self.number_kind() != "verified":  # the address is new: tell Twilio
                    self._point_number(True)
            return self.public_url()

    def _start_server(self) -> None:
        import uvicorn

        from .web import make_app

        config = uvicorn.Config(make_app(self), host="127.0.0.1", port=self.port, log_level="warning",
                                lifespan="off", ws="websockets-sansio")
        self.server = uvicorn.Server(config)
        self.server_thread = threading.Thread(target=self.server.run, name="phone-line", daemon=True)
        self.server_thread.start()
        for _ in range(100):
            if self.server.started:
                return
            time.sleep(0.05)
        raise PhoneError(f"The phone line's server didn't start (is port {self.port} in use?).")

    def stop(self) -> None:
        with self.lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            if self.tunnel:
                self.tunnel.stop()
            if self.server:
                self.server.should_exit = True
            if self.server_thread:
                self.server_thread.join(5)
            self.server = self.server_thread = None

    def _point_number(self, on: bool) -> None:
        _, _, number = self.keys()
        try:
            self.client().set_voice_url(number, (self.public_url() + "/twilio/voice") if on else "")
        except twilio.TwilioError as e:
            raise PhoneError(str(e)) from e

    def set_answering(self, on: bool) -> str:
        on = bool(on)
        if on:
            if self.number_kind() == "verified":
                raise PhoneError("Answering needs a number you got in Twilio. Yours is your own mobile, which JARVIS "
                                 "can call FROM but which still rings your phone, not him.")
            if self.settings().get("language") == "bg" and not self.azure_key():
                raise PhoneError("Answering in Bulgarian needs the Bulgarian voice (Azure Speech key) first.")
            self.start()
            self._point_number(True)
            self.save_settings(answering=True)
            return f"Answering is on: JARVIS answers calls to {self.keys()[2]} and takes a message."
        self.save_settings(answering=False)
        if self.configured() and self.number_kind() != "verified":
            try:
                self._point_number(False)
            except PhoneError as e:
                log.warning("couldn't clear the number's webhook: %s", e)
        self._maybe_idle()
        return "Answering is off: calls to your Twilio number no longer come to JARVIS."

    def _maybe_idle(self) -> None:
        with self.lock:
            if self._idle:
                self._idle.cancel()
            if self.active or self.pending or self.settings().get("answering"):
                return
            self._idle = threading.Timer(IDLE_STOP, self._idle_stop)
            self._idle.daemon = True
            self._idle.start()

    def _idle_stop(self) -> None:
        with self.lock:
            if not (self.active or self.pending or self.settings().get("answering")):
                self.stop()

    # ---- calls ------------------------------------------------------------------------------
    def _new_call(self, **fields: Any) -> tuple[str, dict[str, Any]]:
        s = self.settings()
        call = {"id": time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2), "status": "ringing",
                "created": time.time(), "language": s.get("language", "en"),
                "max_seconds": int(s.get("max_minutes", 10)) * 60, **fields}
        token = secrets.token_urlsafe(24)
        call["_expires"] = time.time() + CLAIM_SECONDS
        from . import bot

        call["_prep"] = self.pool.submit(bot.build_services, self, call)  # load the models while it rings
        with self.lock:
            self.pending[token] = call
        self.changed(call)
        return token, call

    def busy(self) -> bool:
        with self.lock:
            now = time.time()
            for t in [t for t, c in self.pending.items() if c["_expires"] < now]:
                c = self.pending.pop(t)
                c["status"], c["error"] = "no answer", c.get("error") or "The call never connected."
                self._finish(c)
            return bool(self.active or self.pending)

    def place(self, to: str, who: str, goal: str, language: str = "") -> dict[str, Any]:
        """Ring `to` (+E.164) and talk about `goal`. Returns at once; the report comes when it ends."""
        if not self.configured():
            raise PhoneError("The phone line isn't connected yet: add your Twilio keys on Apps > Phone line.")
        if self.busy():
            raise PhoneError("JARVIS is already on a call. One at a time.")
        lang = language or self.settings().get("language", "en")
        if lang == "bg" and not self.azure_key():
            raise PhoneError("JARVIS can't speak Bulgarian on calls yet: the Bulgarian voice needs an Azure Speech key "
                             "(free tier) on Apps > Phone line. English calls work now.")
        self.start()
        _, _, number = self.keys()
        if self._idle:
            self._idle.cancel()
        token, call = self._new_call(direction="outbound", to=to, who=who or to, goal=goal, language=lang)
        try:
            r = self.client().call(to, number, twilio.stream_twiml(self.ws_url(), token), call["max_seconds"] + 60)
        except (twilio.TwilioError, PhoneError) as e:
            with self.lock:
                self.pending.pop(token, None)
            call["status"], call["error"] = "failed", str(e)
            self._finish(call)
            raise PhoneError(str(e)) from e
        call["sid"] = r.get("sid", "")
        self.changed(call)
        return self.public(call)

    def incoming(self, form: dict[str, str]) -> str | None:
        """Twilio asks about a call to your number. A token to answer it, or None to turn it away."""
        if not self.settings().get("answering") or self.busy():
            return None
        frm = form.get("From", "")
        who = frm
        try:
            from ..contacts import Contacts

            for c in Contacts(self.data_dir / "contacts.json").find(frm[-9:]):
                if c.get("phone", "").endswith(frm[-9:]):
                    who = f"{c['name']} ({frm})"
                    break
        except Exception:
            pass
        token, _ = self._new_call(direction="inbound", **{"from": frm}, who=who, sid=form.get("CallSid", ""))
        return token

    def claim(self, token: str) -> dict[str, Any] | None:
        with self.lock:
            call = self.pending.pop(token, None) if token else None
            if not call or call["_expires"] < time.time():
                return None
            self.active[call["id"]] = call
            return call

    async def run(self, ws, call: dict[str, Any], start: dict[str, Any]) -> None:
        from . import bot

        try:
            services = await asyncio.wrap_future(call["_prep"])
            call["brain"] = services.pop("brain", "")
            await bot.run_call(ws, call, start, services, self, self._ended)
        except Exception as e:
            log.exception("phone call failed")
            call["status"], call["error"] = "failed", f"{type(e).__name__}: {e}"
            self._ended(call)

    def _ended(self, call: dict[str, Any]) -> None:
        if call.get("ended"):
            return
        if call.get("status") in ("talking", "ringing"):
            call["status"] = "done"
        with self.lock:
            self.active.pop(call["id"], None)
        self._finish(call)
        self._maybe_idle()

    def _finish(self, call: dict[str, Any]) -> None:
        call["ended"] = time.time()
        if call.get("answered"):
            call["seconds"] = round(call["ended"] - call["answered"])
        self.calls_dir.mkdir(parents=True, exist_ok=True)
        (self.calls_dir / f"{call['id']}.json").write_text(json.dumps(self.public(call), indent=2, ensure_ascii=False),
                                                         encoding="utf-8")
        self.changed(call, done=True)

    def changed(self, call: dict[str, Any], done: bool = False) -> None:
        event = {"type": "phone", "done": done, "call": self.public(call), "text": report_text(call) if done else ""}
        for fn in list(self.listeners):
            try:
                fn(event)
            except Exception:
                log.exception("phone listener failed")

    @staticmethod
    def public(call: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in call.items() if not k.startswith("_")}

    def history(self, limit: int = 20) -> list[dict[str, Any]]:
        out = []
        if self.calls_dir.is_dir():
            for p in sorted(self.calls_dir.glob("*.json"), reverse=True)[:limit]:
                try:
                    out.append(json.loads(p.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return out

    def status(self) -> dict[str, Any]:
        s = self.settings()
        _, _, number = self.keys()
        try:
            brain = self.call_brain()["label"]
        except PhoneError as e:
            brain = str(e)
        with self.lock:
            live = [self.public(c) for c in list(self.active.values()) + list(self.pending.values())]
        return {"installed": installed(), "configured": self.configured(), "number": number, "kind": self.number_kind(),
                "up": self.up(),
                "url": self.public_url(), "answering": bool(s.get("answering")), "settings": s, "brain": brain,
                "bulgarian": bool(self.azure_key()), "live": live, "calls": self.history(15)}


def report_text(call: dict[str, Any]) -> str:
    who = call.get("who") or call.get("to") or call.get("from") or "someone"
    if call.get("direction") == "inbound":
        head = f"Call from {who}"
    else:
        head = f"Call to {who}"
    if call.get("status") == "failed":
        return f"{head} failed: {call.get('error', 'unknown error')}"
    if call.get("status") == "no answer" or not call.get("answered"):
        return f"{head}: nobody answered."
    mins = round((call.get("seconds") or 0) / 60, 1)
    rep = call.get("report") or ""
    if not rep:
        said = [t["text"] for t in call.get("transcript") or [] if t["who"] == "them"]
        rep = ("They said: " + " / ".join(said[-4:])) if said else "They hung up without saying anything."
    return f"{head} ({mins} min): {rep}"


_LINE: Line | None = None
_LINE_LOCK = threading.Lock()


def line_for(data_dir: Path, cfg: dict) -> Line:
    """The one phone line of this JARVIS (made on first use)."""
    global _LINE
    with _LINE_LOCK:
        if _LINE is None or _LINE.data_dir != Path(data_dir):
            _LINE = Line(data_dir, cfg)
        return _LINE
