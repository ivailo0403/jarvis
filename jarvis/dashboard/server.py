"""The dashboard's local web server (standard library only).

Safety: it binds to 127.0.0.1, accepts only requests addressed to this PC by name
(so a website can't reach it by pointing its own domain at 127.0.0.1), and every
/api call must carry the secret token that the page receives when it loads.
"""

from __future__ import annotations

import base64
import json
import os
import re
import queue
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .core import Core, Hub
from .power import Power

STATIC = Path(__file__).parent / "static"
MAX_BODY = 16_000_000  # room for a photo attached in chat (base64); the dashboard is localhost-only
STATIC_TYPES = {".woff2": "font/woff2", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8"}
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "script-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
                               "font-src 'self'; frame-src http://localhost:* http://127.0.0.1:*",  # the Jarvis Eye screen
}


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return  # the page went away mid-answer (closed or reloaded): nothing worth a traceback
        super().handle_error(request, client_address)


class Dashboard:
    """The page can open before JARVIS is ready: start with core=None, then attach() the core.
    Until then the page shows the helper servers coming up and refuses requests politely."""

    def __init__(self, core: Core | None, power: Power, voice=None, host: str = "127.0.0.1", port: int = 8765,
                 token: str | None = None) -> None:
        self.core = core
        self.hub = core.hub if core else Hub()
        self.power = power
        self.voice = voice
        self.started = time.time()
        self.boot_note = ""
        self.boot_error = ""
        self.token = token or secrets.token_urlsafe(24)
        self.httpd = _Server((host, port), self._handler())
        self.port = self.httpd.server_address[1]
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.url = f"http://127.0.0.1:{self.port}/"
        self.closing = False  # Quit was pressed; /health says so until the program has ended
        self.quitting = False  # set once everything is shut down
        self.tray = None  # the tray icon (tray.py), on Windows

    def static_version(self) -> str:
        """Changes whenever a page file changes, so the browser never keeps an old copy after an update."""
        try:
            return str(int(max(f.stat().st_mtime for f in STATIC.glob("*.*"))))
        except ValueError:
            return "0"

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def start_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self.serve_forever, daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---- starting up -----------------------------------------------------------------
    def attach(self, core: Core, voice=None) -> None:
        """JARVIS is ready: connect him to the page that is already open."""
        self.core, self.voice = core, voice
        core.power = self.power
        if self.tray is not None:
            core.notifier = self.tray.notify  # reminders show as the tray icon's notification
        self.boot_note = ""
        self.hub.publish({"type": "ready"})

    def note(self, text: str) -> None:
        self.boot_note = text
        self.hub.publish({"type": "boot", "note": text, "error": ""})

    def fail(self, error: str) -> None:
        self.boot_error = error
        self.hub.publish({"type": "boot", "note": "", "error": error})

    # ---- API -----------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        core = self.core
        out = {
            "services": self.power.service_status(), "vitals": self.power.vitals(), "changing": self.power.changing,
            "booting": core is None, "boot_note": self.boot_note, "boot_error": self.boot_error,
            "state": "idle", "speak": False, "voice_ready": False, "voice_note": "", "last_seconds": None,
            "pending": [], "started": self.started, "memory": "", "memory_note": "", "memory_warn": False,
            "page": self.static_version(),  # an open page from an older build sees this and reloads itself
        }
        from .. import autostart

        out["autostart"] = autostart.enabled() if autostart.available() else None  # None: not offered here
        if core is not None:
            out.update({
                "state": core.state, "speak": core.speak_enabled, "voice_ready": core.voice_ready,
                "voice_note": core.voice_note, "last_seconds": core.last_seconds, "pending": core.pending(),
                "started": core.started, "memory": getattr(core.agent.memory, "name", ""),
                "memory_note": core.memory_note, "memory_warn": core.memory_warn,
                "brain_mode": core.agent.brain_info(),
                "telegram": self._telegram().status(),
                "documents": self._documents(),
            })
        return out

    def _documents(self) -> dict[str, Any] | None:
        """How far the document index has got (Systems panel); None when document search is off."""
        ix = self.core.docs
        if ix is None:
            return None
        try:
            c = ix.index.counts()
        except Exception:
            return None
        return {**c, "reading": bool(ix.running)}

    def _telegram(self):
        """The phone bridge (made on first use when the dashboard didn't start one)."""
        if self.core.telegram is None:
            from .telegram import Telegram

            self.core.telegram = Telegram(self.core, self.core.agent.ctx.data_dir)
        return self.core.telegram

    def get(self, path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == "/api/status":
            return 200, self.status()
        if self.core is None:  # still starting: the page gets an empty but well-formed view
            cfg = self.power.cfg
            if path == "/api/state":
                return 200, {"user": cfg.get("user", {}).get("name", ""),
                             "assistant": cfg.get("assistant", {}).get("name", "JARVIS"), "brain": {}, "memory": "",
                             "transcript": [], "ptt_key": "", "browser": False, **self.status()}
            if path == "/api/log":
                return 200, {"actions": []}
            if path == "/api/memory":
                return 200, {"memories": []}
            if path == "/api/reminders":
                return 200, {"reminders": []}
            return 404, {"error": "not found"}
        if path == "/api/state":
            return 200, {**self.core.snapshot(), **self.status()}
        if path == "/api/log":
            return 200, {"actions": self.core.actions(int((query.get("n") or ["60"])[0]))}
        if path == "/api/memory":
            return 200, {"memories": self.core.memories((query.get("q") or [""])[0])}
        if path == "/api/reminders":
            return 200, {"reminders": self.core.reminder_list()}
        if path.startswith("/api/apps") or path == "/api/jobs":
            return self._apps_get(path, {k: v[0] for k, v in query.items() if v})
        if path.startswith("/api/mail"):
            return self._mail_get(path, {k: v[0] for k, v in query.items() if v})
        if path == "/api/business":
            from ..tools.business import Business

            return 200, Business(self.core.agent.ctx.data_dir).status()
        if path == "/api/usage":  # the Speed and cost screen: ?period=today|7d|30d|month
            from .. import usage

            log = getattr(self.core.agent, "usage", None) or usage.UsageLog(self.core.agent.ctx.data_dir / "usage.jsonl")
            return 200, log.report((query.get("period") or ["7d"])[0])
        if path == "/api/shop":  # the Shop dashboard: ?period=today|7d|30d|month&fresh=1&low=3
            from ..tools import shop
            from ..tools.business import Business

            q = {k: v[0] for k, v in query.items() if v}
            period = q.get("period", "7d") if q.get("period") in shop.PERIODS else "7d"
            try:
                low = min(1000, max(0, int(q.get("low", shop.LOW_STOCK))))
            except ValueError:
                low = shop.LOW_STOCK
            return 200, shop.get_report(Business(self.core.agent.ctx.data_dir), period, q.get("fresh") == "1", low)
        if path == "/api/phone":  # the Phone line screen
            return 200, self._phone().status()
        if path == "/api/defense/info":  # the Defense screen's Info button: everything about one warning (?key=)
            from ..tools import defense_info

            return 200, defense_info.details(self.core.agent.ctx, (query.get("key") or [""])[0])
        if path.startswith("/api/x/"):  # a module's own screen: what it has and how it stands (tools/<name>.status)
            from ..tools import SCREEN_MODULES

            name = path[len("/api/x/"):]
            if name not in SCREEN_MODULES:
                return 404, {"error": "not found"}
            import importlib

            mod = importlib.import_module(f"..tools.{name}", __package__)
            import inspect

            kw = {"fresh": True} if (query.get("fresh") or [""])[0] == "1" and "fresh" in inspect.signature(mod.status).parameters else {}
            return 200, mod.status(self.core.agent.ctx, **kw)
        if path == "/api/contacts":
            from ..contacts import book

            return 200, {"contacts": book(self.core.agent.ctx).find((query.get("q") or [""])[0])[:500]}
        return 404, {"error": "not found"}

    # ---- email (the Mail screen reads directly; sending and sorting go through the tools) ----------
    def _mailbox(self):
        from ..tools.mail import Mailbox

        return Mailbox(self.core.agent.ctx.data_dir)

    def _mail_get(self, path: str, q: dict[str, str]) -> tuple[int, Any]:
        import imaplib

        from ..tools.mail import MailError, Mailbox, _why

        mb = self._mailbox()
        try:
            if path == "/api/mail":
                return 200, mb.status()
            if path == "/api/mail/guess":
                return 200, Mailbox.guess(q.get("address", ""))
            if path == "/api/mail/list":
                return 200, mb.list(q.get("folder", "inbox"), q.get("q", ""), q.get("unread") == "1", int(q.get("n", 30)))
            if path == "/api/mail/message":
                return 200, mb.message(q.get("uid", ""), q.get("folder", "inbox"))
            if path == "/api/mail/folders":
                with mb.imap() as c:
                    return 200, {"folders": mb.folders(c)}
        except (MailError, imaplib.IMAP4.error, OSError) as e:
            return 400, {"error": str(e) if isinstance(e, MailError) else _why(e)}
        return 404, {"error": "not found"}

    # ---- the Apps view -------------------------------------------------------------
    def _apps_get(self, path: str, q: dict[str, str]) -> tuple[int, Any]:
        from . import apps
        from ..tools import video

        core = self.core
        ctx, cfg = core.agent.ctx, core.agent.cfg
        if path == "/api/apps":
            from ..tools import cad

            return 200, {"programs": apps.programs(cfg, fresh=q.get("fresh") == "1"), "folders": apps.folders(ctx),
                         "tools": apps.tool_list(core.agent.registry, core.extra_tools),
                         "workspace": str(ctx.workspace), "home": str(Path.home()), "drives": apps.drives(),
                         "windows": bool(ctx.is_windows), "mail": self._mailbox().status(),
                         "examples": {"blender": cad.BLENDER_EXAMPLE, "freecad": cad.FREECAD_EXAMPLE},
                         "video": {"actions": list(video.ACTIONS), "formats": list(video.FORMATS),
                                   "shapes": list(video.SHAPES)}}
        if path == "/api/jobs":
            return 200, {"jobs": core.job_list()}
        if path == "/api/apps/files":  # the newest files in one of the folders the Apps view knows
            known = {f["id"]: f["path"] for f in apps.folders(ctx)}
            if q.get("folder") not in known:
                return 404, {"error": "no such folder"}
            exts = {e if e.startswith(".") else "." + e for e in q.get("ext", "").lower().split(",") if e} or None
            return 200, {"path": known[q["folder"]], "files": apps.recent_files(Path(known[q["folder"]]), int(q.get("n", 40)), exts)}
        if path == "/api/apps/list":  # the Files screen
            target = Path(q.get("path") or Path.home())
            reason = self._off_limits(target)
            if reason:
                return 403, {"error": reason}
            if not target.is_dir():
                return 404, {"error": f"There is no folder {target}."}
            return 200, apps.list_folder(target)
        if path == "/api/apps/text":  # the start of a text file, for the preview on the Files screen
            found = self.file_target(q.get("path", ""))
            if not found or not found[1].startswith("text/"):
                return 404, {"error": "That file can't be shown here."}
            with found[0].open("r", encoding="utf-8", errors="replace") as f:
                text = f.read(200_000)
            return 200, {"text": text, "more": found[0].stat().st_size > 200_000}
        if path == "/api/apps/windows":
            try:
                return 200, {"windows": apps.open_windows()}
            except Exception as e:
                return 200, {"windows": [], "note": f"Couldn't list the windows: {e}"}
        return 404, {"error": "not found"}

    def _off_limits(self, path: Path) -> str | None:
        """The same line the guard draws for JARVIS's own file tools: his data folder (keys, logins) stays shut."""
        guard = self.core.agent.guard
        stand_in = self.core.agent.registry.get("list_dir") or self.core.extra_tools["open_with"]
        return guard.blocked_reason(stand_in, {"path": str(path)})

    def file_target(self, raw: str) -> tuple[Path, str] | None:
        """A file the page may show: a picture, clip, sound or text inside your folders or the workspace.
        Never JARVIS's data folder, and never a file named like a key or a password list."""
        from . import apps

        if self.core is None or not raw:
            return None
        ctx = self.core.agent.ctx
        try:
            p = Path(raw).resolve()
        except OSError:
            return None
        ext = p.suffix.lower()
        ctype = apps.MEDIA.get(ext) or ("text/plain; charset=utf-8" if ext in apps.TEXTS else None)
        try:
            p.relative_to(ctx.workspace.resolve())
            inside = True
        except ValueError:
            inside = ctx.inside_roots(p)
        if not ctype or not inside or apps.SECRET.search(p.name) or self._off_limits(p) or not p.is_file():
            return None
        return p, ctype

    def post(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        core = self.core
        if path == "/api/quit":  # {"servers": "keep"} ends the program but leaves the helper servers running
            keep = body.get("servers") == "keep"
            threading.Thread(target=self.quit, args=(keep,), daemon=True).start()
            return 202, {"ok": True}
        if core is None:
            return 503, {"error": "JARVIS is still starting"}
        if path == "/api/chat":
            text = str(body.get("text", "")).strip()
            image = None
            if body.get("image"):  # a photo attached in chat: raw file bytes, base64 in the JSON
                try:
                    from ..tools import pictures
                    raw = base64.b64decode(str(body["image"]), validate=True)
                    image = pictures.from_bytes(raw)  # downscales to 1280 px, re-encodes (drops EXIF)
                except Exception as e:
                    return 400, {"error": f"bad image: {type(e).__name__}"}
            if not text and not image:
                return 400, {"error": "empty"}
            if "error" in core.chat_async(text, "text", image=image):
                return 409, {"error": "busy"}
            return 202, {"ok": True}
        if path == "/api/stop":
            return 200, {"stopping": core.stop()}
        if path == "/api/brain":  # {"mode": "local"|"claude"|"auto", "model": a Claude or OpenRouter model}, either or both
            try:
                info = core.agent.set_brain(body.get("mode"), body.get("model"))
            except ValueError as e:
                return 400, {"error": str(e)}
            core.hub.publish({"type": "brain", **info})
            return 200, info
        # {"key": "sk-ant-..."} saves it for JARVIS alone; {"key": ""} removes it. With "provider": "openrouter"
        # the same for the OpenRouter key ("sk-or-...").
        if path == "/api/brain/key":
            if str(body.get("provider", "claude")) == "openrouter":
                return self._openrouter_key(str(body.get("key", "")).strip())
            return self._claude_key(str(body.get("key", "")).strip())
        if path == "/api/telegram":  # {"token": "123:AA..."} connects a bot; {"token": ""} disconnects it
            res = self._telegram().set_token(str(body.get("token", "")))
            return (400 if "error" in res else 200), res
        if path == "/api/mail":  # connect a mailbox (checks the password first), or {"forget": true}
            mb = self._mailbox()
            if body.get("forget"):
                return 200, mb.forget()
            try:
                port = lambda k: int(body.get(k) or 0)  # noqa: E731
                res = mb.connect(str(body.get("address", "")), str(body.get("password", "")), str(body.get("name", "")),
                                 str(body.get("imap_host", "")), port("imap_port"), str(body.get("smtp_host", "")), port("smtp_port"))
            except ValueError:
                return 400, {"error": "The ports must be numbers."}
            return (400 if "error" in res else 200), res
        if path == "/api/business":  # connect an app with its key (checked first), or {"app": .., "forget": true}
            from ..tools.business import APPS, Business

            app = str(body.get("app", "")).lower()
            if app not in APPS:
                return 400, {"error": "Unknown app."}
            b = Business(self.core.agent.ctx.data_dir)
            if body.get("forget"):
                return 200, b.forget(app)
            res = b.connect(app, str(body.get("url", "")), str(body.get("key", "")), str(body.get("user", "")),
                            str(body.get("account_id", "")), str(body.get("db", "")), str(body.get("company_id", "")))
            return (400 if "error" in res else 200), res
        if path == "/api/phone":
            return self._phone_post(body)
        if path == "/api/business/first":  # Akaunting's first start: the admin login he typed, for that one start
            from ..tools import business as bz

            app = str(body.get("app", "")).lower()
            if app != "akaunting":
                return 400, {"error": "Only Akaunting needs this."}
            email, pw = str(body.get("admin_email", "")).strip(), str(body.get("admin_password", ""))
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(pw) < 8:
                return 400, {"error": "Type the email you'll log in with and a password of 8 or more characters."}
            bz.FIRST_ENV["akaunting"] = {"ADMIN_EMAIL": email, "ADMIN_PASSWORD": pw,
                                         "COMPANY_NAME": str(body.get("company_name", "")).strip()[:80] or "My company",
                                         "COMPANY_EMAIL": str(body.get("company_email", "")).strip()[:120] or email}
            job = self.core.run_job("business_server", {"app": "akaunting", "action": "start"}, app="business")
            return (400 if "error" in job else 200), job
        if path == "/api/telegram/pair":
            res = self._telegram().new_pair_code()
            return (400 if "error" in res else 200), res
        if path == "/api/autostart":  # {"on": true|false}
            from .. import autostart

            note = autostart.set_enabled(bool(body.get("on")))
            return 200, {"autostart": autostart.enabled(), "note": note}
        if path == "/api/job":  # {"tool": "make_picture", "args": {...}, "app": "pictures", "wait": 20}
            try:
                wait = min(60.0, max(0.0, float(body.get("wait") or 0)))
            except (TypeError, ValueError):
                wait = 0.0
            res = core.run_job(str(body.get("tool", "")), body.get("args") or {}, str(body.get("app", "")), wait)
            return (400 if "error" in res else 200), res
        if path == "/api/recolour":  # a photo + a brushed mask from the dashboard's recolour tool
            colour = str(body.get("colour", "")).strip()
            if not colour:
                return 400, {"error": "pick a colour"}
            try:
                photo = base64.b64decode(str(body.get("photo", "")), validate=True)
                mask = base64.b64decode(str(body.get("mask", "")), validate=True)
            except Exception:
                return 400, {"error": "bad image data"}
            import io as _io

            from PIL import Image
            try:
                Image.open(_io.BytesIO(photo)).load()
                Image.open(_io.BytesIO(mask)).load()
            except Exception:
                return 400, {"error": "that wasn't a valid image"}
            # The uploaded photo and brushed mask are inputs, not outputs: keep them out of the pictures
            # gallery (a hidden folder), and keep only the most recent handful so they don't pile up.
            folder = core.agent.ctx.workspace / ".recolour"
            folder.mkdir(parents=True, exist_ok=True)
            old = sorted(folder.glob("*.png"))
            for f in old[:-18]:
                try:
                    f.unlink()
                except OSError:
                    pass
            stamp = time.strftime("%Y%m%d-%H%M%S")
            pp, mp = folder / f"{stamp}-brush-photo.png", folder / f"{stamp}-brush-mask.png"
            pp.write_bytes(photo)
            mp.write_bytes(mask)
            try:
                feather = max(0, min(40, int(body.get("feather", 3))))
            except (TypeError, ValueError):
                feather = 3
            res = core.run_job("recolour", {"source": str(pp), "mask": str(mp), "colour": colour, "feather": feather},
                               "pictures", min(60.0, max(0.0, float(body.get("wait") or 20))))
            return (400 if "error" in res else 200), res
        if path == "/api/job/cancel":
            return 200, {"ok": core.cancel_job(str(body.get("id", "")))}
        if path == "/api/apps/open":  # {"id": "blender"} a program, {"folder": "pictures"}, or {"path": "..."}
            return self._open(body)
        if path == "/api/reminders/cancel":  # {"id": "..."}
            return 200, {"ok": self.core.cancel_reminder(str(body.get("id", "")))}
        if path == "/api/confirm":
            ok = core.answer_confirm(str(body.get("id", "")), bool(body.get("allow")))
            return (200 if ok else 404), {"ok": ok}
        if path == "/api/speak":
            core.speak_enabled = bool(body.get("on"))
            return 200, {"speak": core.speak_enabled}
        if path == "/api/remember":
            fact = str(body.get("fact", "")).strip()
            if not fact:
                return 400, {"error": "empty"}
            core.agent.memory.remember(fact)
            return 200, {"ok": True}
        if path == "/api/new":
            if "error" in core.new_conversation():
                return 409, {"error": "busy"}
            return 200, {"ok": True}
        if path == "/api/listen/start":
            if not self.voice or not self.voice.listen_start():
                return 409, {"error": core.voice_note or "voice is still loading"}
            return 200, {"ok": True}
        if path == "/api/listen/stop":
            if self.voice:
                self.voice.listen_stop()
            return 200, {"ok": True}
        if path in ("/api/sleep", "/api/wake"):
            if self.power.changing:
                return 409, {"error": "busy"}
            threading.Thread(target=self._power, args=(path == "/api/wake",), daemon=True).start()
            return 202, {"ok": True}
        return 404, {"error": "not found"}

    def _open(self, body: dict[str, Any]) -> tuple[int, Any]:
        """Start a program from the Apps list, or open a folder or file in its own program."""
        from . import apps

        core = self.core
        if body.get("id"):
            found = {p["id"]: p for p in apps.programs(core.agent.cfg)}
            prog = found.get(str(body["id"]))
            if not prog:
                return 404, {"error": "That program isn't on this PC."}
            res = core.run_job("open_app", {"name": prog["target"]}, "programs", wait=15)
        elif body.get("folder"):
            known = {f["id"]: f["path"] for f in apps.folders(core.agent.ctx)}
            if str(body["folder"]) not in known:
                return 404, {"error": "no such folder"}
            Path(known[str(body["folder"])]).mkdir(parents=True, exist_ok=True)
            res = core.run_job("open_app", {"name": known[str(body["folder"])]}, str(body.get("app", "")), wait=15)
        elif body.get("path"):
            how = str(body.get("with") or "")
            if how:
                res = core.run_job("open_with", {"program": how, "path": str(body["path"])}, str(body.get("app", "")), wait=15)
            else:
                res = core.run_job("open_app", {"name": str(body["path"])}, str(body.get("app", "")), wait=15)
        else:
            return 400, {"error": "Say what to open."}
        return (400 if "error" in res else 200), res

    def _claude_key(self, key: str) -> tuple[int, Any]:
        """Keep the Claude API key in data/anthropic.key, readable by this Windows user only in
        practice (the data folder sits in their profile). It is never sent back to the page."""
        core = self.core
        path = Path(core.agent.ctx.data_dir) / "anthropic.key"
        if not key:
            path.unlink(missing_ok=True)
        elif not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,300}", key):
            return 400, {"error": "That doesn't look like a Claude API key. It starts with sk-ant-."}
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(key)
        info = core.agent.brain_info()
        core.hub.publish({"type": "brain", **info})
        return 200, info

    def _openrouter_key(self, key: str) -> tuple[int, Any]:
        """Keep the OpenRouter key in data/openrouter.key, the way the Claude key is kept. OpenRouter is asked
        first whether it accepts it (free; nothing is generated): a key it refuses is not kept; one it couldn't
        be asked about (no internet) is, and the page says so. The key is never sent back to the page."""
        core = self.core
        router = getattr(core.agent, "openrouter", None)
        if router is None:
            return 400, {"error": "OpenRouter is switched off in config.yaml (brain.openrouter.enabled)."}
        path = Path(core.agent.ctx.data_dir) / "openrouter.key"
        checked: dict[str, Any] = {"ok": None, "note": "OpenRouter key removed from this PC."}
        if not key:
            path.unlink(missing_ok=True)
        elif not re.fullmatch(r"sk-or-[A-Za-z0-9_\-]{20,300}", key):
            return 400, {"error": "That doesn't look like an OpenRouter API key. It starts with sk-or-."}
        else:
            acct = router.account(key)
            if acct.get("ok") is False:
                return 400, {"error": str(acct.get("note", "OpenRouter does not accept this key."))}
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(key)
            router.key_file = path
            checked = {"ok": acct.get("ok"), "note": "OpenRouter key saved on this PC. " + str(acct.get("note", ""))}
        info = core.agent.brain_info()
        core.hub.publish({"type": "brain", **info})
        return 200, {**info, "checked": checked}

    def _phone(self):
        from .. import phone

        return phone.line_for(self.core.agent.ctx.data_dir, self.core.cfg)

    def _phone_post(self, body: dict[str, Any]) -> tuple[int, Any]:
        """Connect the Twilio keys (checked with Twilio first) or {"forget": true}; {"answering": bool};
        {"settings": {...}}; {"azure": {"key": .., "region": ..}} for the Bulgarian voice; {"stop": true}."""
        from .. import phone

        line = self._phone()
        try:
            if body.get("forget"):
                line.forget()
                return 200, line.status()
            if "account_sid" in body:
                line.connect(str(body.get("account_sid", "")), str(body.get("auth_token", "")), str(body.get("number", "")))
            if "answering" in body:
                line.set_answering(bool(body["answering"]))
            if isinstance(body.get("settings"), dict):
                line.save_settings(**body["settings"])
            if isinstance(body.get("azure"), dict):
                line.set_azure(str(body["azure"].get("key", "")), str(body["azure"].get("region", "")))
            if body.get("stop"):
                if line.busy():
                    return 400, {"error": "A call is going on; the line closes when it ends."}
                line.stop()
        except (phone.PhoneError, ValueError) as e:
            return 400, {"error": str(e)}
        return 200, line.status()

    def quit(self, keep_servers: bool = False) -> None:
        """Turn JARVIS off: finish cleanly, stop the helper servers it runs, then end the program.
        With keep_servers the servers stay up, so the next start is quick (used to restart after an update)."""
        self.closing = True
        if self.tray is not None:
            self.tray.stop()
        self.hub.publish({"type": "quit"})
        time.sleep(0.3)  # let the page hear it before the connection goes
        try:  # the phone line's tunnel is a program of its own: never leave it running
            from .. import phone

            if phone._LINE is not None:
                phone._LINE.stop()
        except Exception:
            pass
        if self.core is not None:
            if not keep_servers:
                self.core.settle_memory()  # the memory server is about to stop: let it finish learning
            self.core.close()
        if not keep_servers:
            try:
                self.power.sleep()
            except Exception:
                pass
        self.quitting = True
        self.stop()

    def _power(self, wake: bool) -> None:
        self.power.changing = True
        self.hub.publish({"type": "power", "changing": True, "wake": wake})
        try:
            if wake:
                self.power.wake()
                if self.core is not None:
                    self.core.warm_up()
            else:
                self.core.settle_memory()  # the memory server is about to stop: let it finish learning
                self.power.sleep()
        finally:
            self.power.changing = False
            self.hub.publish({"type": "power", "changing": False, "wake": wake})

    # ---- HTTP ----------------------------------------------------------------------
    def _handler(self):
        dash = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "JARVIS"
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:  # keep the console quiet
                pass

            def _local(self) -> bool:
                if self.headers.get("Host", "") not in dash.hosts:
                    return False
                origin = self.headers.get("Origin")
                return not origin or origin in {f"http://{h}" for h in dash.hosts}

            def _authed(self, query: dict) -> bool:
                given = self.headers.get("X-JARVIS-Token") or (query.get("token") or [""])[0]
                return secrets.compare_digest(given.encode(), dash.token.encode())

            def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in {**PAGE_HEADERS, **(extra or {})}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj: Any) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json")

            def do_GET(self) -> None:
                url = urlparse(self.path)
                query = parse_qs(url.query)
                if not self._local():
                    return self._json(403, {"error": "forbidden"})
                if url.path == "/health":
                    return self._json(200, {"status": "quitting" if dash.closing else "ok", "app": "jarvis-dashboard"})
                if url.path in ("/", "/index.html"):
                    page = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", dash.token)
                    page = page.replace("__V__", dash.static_version())
                    return self._send(200, page.encode(), "text/html; charset=utf-8")
                if url.path.startswith("/static/"):
                    return self._static(url.path[len("/static/"):])
                if not url.path.startswith("/api/"):
                    return self._json(404, {"error": "not found"})
                if not self._authed(query):
                    return self._json(401, {"error": "unauthorized"})
                if url.path == "/api/events":
                    return self._events()
                if url.path == "/api/file":
                    return self._file(query)
                try:
                    code, obj = dash.get(url.path, query)
                except Exception as e:
                    code, obj = 500, {"error": f"{type(e).__name__}: {e}"}
                self._json(code, obj)

            def _static(self, rel: str) -> None:
                """Fonts and other page assets. Only files that really live inside the static folder."""
                target = (STATIC / rel).resolve()
                ctype = STATIC_TYPES.get(target.suffix.lower())
                try:
                    target.relative_to(STATIC.resolve())
                except ValueError:
                    return self._json(404, {"error": "not found"})
                if not ctype or not target.is_file():
                    return self._json(404, {"error": "not found"})
                self._send(200, target.read_bytes(), ctype, {"Cache-Control": "max-age=86400"})

            def _file(self, query: dict) -> None:
                """A picture, sound, clip or text from your folders. Videos come in ranges, so they can be scrubbed;
                pictures can come as small previews (thumb=1)."""
                try:
                    found = dash.file_target((query.get("path") or [""])[0])
                except Exception:
                    found = None
                if not found:
                    return self._json(404, {"error": "not found"})
                p, ctype = found
                if (query.get("thumb") or [""])[0] and ctype.startswith("image/"):
                    data = dash.core.thumbs.get(p)
                    if data:
                        return self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=300"})
                from .apps import CHUNK

                size = p.stat().st_size
                start, end = 0, size - 1
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
                ranged = bool(m and (m.group(1) or m.group(2)))
                if ranged:
                    if m.group(1):
                        start, end = int(m.group(1)), min(int(m.group(2) or size - 1), size - 1)
                    else:
                        start = max(0, size - int(m.group(2)))
                    if start > end or start >= size:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, start + CHUNK - 1)
                length = end - start + 1
                self.send_response(206 if ranged else 200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "private, max-age=300")
                if ranged:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                for k, v in PAGE_HEADERS.items():
                    if k != "Cache-Control":
                        self.send_header(k, v)
                self.end_headers()
                try:
                    with p.open("rb") as f:
                        f.seek(start)
                        left = length
                        while left > 0:
                            chunk = f.read(min(256 * 1024, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                except (BrokenPipeError, ConnectionError, OSError):
                    pass

            def do_POST(self) -> None:
                url = urlparse(self.path)
                if not self._local():
                    return self._json(403, {"error": "forbidden"})
                if not self._authed(parse_qs(url.query)):
                    return self._json(401, {"error": "unauthorized"})
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._json(413, {"error": "too large"})
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._json(400, {"error": "bad json"})
                try:
                    code, obj = dash.post(url.path, body)
                except Exception as e:
                    code, obj = 500, {"error": f"{type(e).__name__}: {e}"}
                self._json(code, obj)

            def _events(self) -> None:
                """Server-sent events: one long response that carries live updates to the page."""
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.close_connection = True
                q = dash.hub.subscribe()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            event = q.get(timeout=15)
                            data = json.dumps(event, ensure_ascii=False, default=str)
                            self.wfile.write(f"data: {data}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionError, OSError):
                    pass
                finally:
                    dash.hub.unsubscribe(q)

        return Handler
