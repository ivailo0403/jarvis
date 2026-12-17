"""The tray icon: shows JARVIS is running when its window is closed, and gives the everyday switches
(open, voice replies, sleep/wake, start with Windows, quit) one right-click away. Windows only;
needs pystray (in requirements.txt). Reminders use it for their notification when it is there.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)
ICON = Path(__file__).parent / "static" / "jarvis.ico"


class Tray:
    def __init__(self, dash, open_window: Callable[[], None], pystray: Any = None) -> None:
        self.dash, self.open_window = dash, open_window
        if pystray is None:
            import pystray  # noqa: F811
        self.ps = pystray
        from PIL import Image

        from .. import autostart

        self.autostart = autostart
        item, menu = pystray.MenuItem, pystray.Menu
        items = [
            item("Open JARVIS", lambda *_: self.open_window(), default=True),
            item("Voice replies", lambda *_: self._voice(), checked=lambda _: self._speaking()),
            item(lambda _: "Wake" if self._asleep() else "Sleep (free the graphics card)", lambda *_: self._sleep_or_wake(),
                 enabled=lambda _: self.dash.core is not None and not self.dash.power.changing and bool(self.dash.power.services)),
        ]
        if autostart.available():
            items.append(item("Start with Windows", lambda *_: self._autostart(), checked=lambda _: autostart.enabled()))
        items += [menu.SEPARATOR, item("Quit JARVIS", lambda *_: self._quit())]
        self.icon = pystray.Icon("jarvis", Image.open(ICON), "JARVIS", menu(*items))
        self.thread = threading.Thread(target=self.icon.run, name="jarvis-tray", daemon=True)

    # ---- what the menu does ----------------------------------------------------------
    def _speaking(self) -> bool:
        return bool(self.dash.core and self.dash.core.speak_enabled)

    def _voice(self) -> None:
        if self.dash.core:
            self.dash.core.speak_enabled = not self.dash.core.speak_enabled

    def _asleep(self) -> bool:
        try:
            status = self.dash.power.service_status()
        except Exception:
            return False
        return bool(status) and not any(s.get("up") for s in status)

    def _sleep_or_wake(self) -> None:
        threading.Thread(target=self.dash._power, args=(self._asleep(),), daemon=True).start()

    def _autostart(self) -> None:
        note = self.autostart.set_enabled(not self.autostart.enabled())
        self.notify("JARVIS", note)

    def _quit(self) -> None:
        self.stop()
        threading.Thread(target=self.dash.quit, daemon=True).start()

    # ---- running ------------------------------------------------------------------
    def start(self) -> "Tray":
        self.thread.start()
        return self

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass

    def notify(self, title: str, text: str, silent: bool = False) -> None:
        if silent:  # the tray's own balloon always chimes; the toast can be quiet
            from ..reminders import notify

            notify(title, text, silent=True)
            return
        try:
            self.icon.notify(text[:250], title[:60])
        except Exception as e:  # no tray notifications on this PC: fall back to the PowerShell one
            log.debug("tray notification failed: %s", e)
            from ..reminders import notify

            notify(title, text)


def start(dash, open_window: Callable[[], None], cfg: dict) -> Tray | None:
    """The tray icon, on Windows, unless dashboard.tray is false in config.yaml."""
    if os.name != "nt" or (cfg.get("dashboard") or {}).get("tray") is False:
        return None
    try:
        return Tray(dash, open_window).start()
    except Exception as e:  # pystray missing or no tray on this desktop: JARVIS works without it
        log.warning("no tray icon: %s", e)
        return None
