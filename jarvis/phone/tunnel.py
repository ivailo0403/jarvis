"""A public https address for the phone line, through a Cloudflare quick tunnel (cloudflared, no account).

Twilio has to reach JARVIS from the internet: it fetches what to do with a call and streams the
call's audio over a WebSocket. cloudflared makes an address like https://some-words.trycloudflare.com
that leads to 127.0.0.1:<port> on this PC, and nothing else. The address changes every time the
tunnel starts, so JARVIS tells Twilio the new one each time.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def find_cloudflared(root: Path) -> str | None:
    for p in (root / "tools" / "cloudflared" / "cloudflared.exe", root / "tools" / "cloudflared" / "cloudflared"):
        if p.is_file():
            return str(p)
    return shutil.which("cloudflared")


class Tunnel:
    def __init__(self, exe: str, port: int, log_path: Path | None = None):
        self.exe, self.port, self.log_path = exe, port, log_path
        self.proc: subprocess.Popen | None = None
        self.url = ""

    def start(self, timeout: float = 40) -> str:
        if self.proc and self.proc.poll() is None and self.url:
            return self.url
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            [self.exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", creationflags=flags)
        found = threading.Event()
        log = open(self.log_path, "a", encoding="utf-8") if self.log_path else None

        def read() -> None:
            for line in self.proc.stderr:  # type: ignore[union-attr]
                if log:
                    log.write(line)
                    log.flush()
                m = URL.search(line)
                if m and not self.url:
                    self.url = m.group(0)
                    found.set()
            if log:
                log.close()

        threading.Thread(target=read, name="cloudflared", daemon=True).start()
        end = time.time() + timeout
        while time.time() < end and not found.is_set():
            if self.proc.poll() is not None:
                break
            found.wait(0.25)
        if not self.url:
            self.stop()
            raise RuntimeError("The tunnel (cloudflared) didn't give a public address. Is the internet up?")
        time.sleep(2)  # the address answers a moment after it's printed
        return self.url

    def up(self) -> bool:
        return bool(self.proc and self.proc.poll() is None and self.url)

    def stop(self) -> None:
        p, self.proc, self.url = self.proc, None, ""
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
