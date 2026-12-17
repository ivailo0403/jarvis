"""WhatsApp messages and phone calls through the apps on this PC.

- send_whatsapp: WhatsApp Desktop (signed in with your phone, that's your step) opens the chat
  with the message written in, and JARVIS presses Enter, checking first that the WhatsApp window
  is the one in front. It goes by phone number (or a contact's number), never by guessing a chat
  from a name, so it can't land in the wrong chat.
- phone_call: rings a number through whatever answers tel: links on this PC, normally Phone Link
  with your phone paired over Bluetooth.

Who JARVIS may message or call without asking: numbers in your own words, and contacts you named.
Anyone else is shown to you first.
"""

from __future__ import annotations

import os
import time
import urllib.parse
from typing import Any, Callable

from .registry import Registry, Risk, Tool, ToolContext, params

LOAD_SECONDS = 2.5  # WhatsApp needs a moment to open the chat and put the text in


def _book(ctx: ToolContext):
    from ..contacts import book

    return book(ctx)


def number_for(ctx: ToolContext, to: str) -> tuple[str, str]:
    """'+359 888 123 456', '0888123456' or a contact's name -> (+359888123456, who). Raises ValueError."""
    from ..contacts import digits, norm_phone

    cb = _book(ctx)
    raw = str(to).strip()
    if len(digits(raw)) >= 6 and not any(ch.isalpha() for ch in raw):
        return norm_phone(raw, cb.country), raw
    found = [c for c in cb.find(raw) if c.get("phone")]
    if not found:
        raise ValueError(f"I have no phone number for {raw}. Give me the number, or save it with the contacts tool.")
    exact = [c for c in found if c["name"].lower() == raw.lower()]
    if len(found) > 1 and len(exact) != 1:
        raise ValueError(f"More than one contact matches {raw}: " + ", ".join(f"{c['name']} ({c['phone']})" for c in found[:6])
                         + ". Say which one.")
    c = (exact or found)[0]
    return c["phone"], c["name"]


def _risk(args: dict, ctx: ToolContext) -> Risk:
    req = getattr(ctx, "request", "") or ""
    try:
        phone, _ = number_for(ctx, str(args.get("to", "")))
    except ValueError:
        return Risk.SAFE  # nothing will be sent: the tool says it has no number
    return Risk.SAFE if _book(ctx).phone_ok(phone, req) else Risk.CONFIRM


# ---- Windows plumbing (swapped out in tests) --------------------------------------------------------
def _open(uri: str) -> None:
    os.startfile(uri)  # type: ignore[attr-defined]


def _front_title() -> str:
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _activate(title: str) -> bool:
    try:
        import pygetwindow as gw

        wins = [w for w in gw.getAllWindows() if title.lower() in (w.title or "").lower()]
        if not wins:
            return False
        if wins[0].isMinimized:
            wins[0].restore()
        wins[0].activate()
        return True
    except Exception:
        return False


def _enter() -> None:
    import pyautogui

    pyautogui.press("enter")


PLUMBING: dict[str, Callable[..., Any]] = {"open": _open, "front": _front_title, "activate": _activate, "enter": _enter,
                                           "sleep": time.sleep}


def _wait_front(word: str, seconds: float) -> bool:
    p = PLUMBING
    for _ in range(max(1, int(seconds / 0.4))):
        try:
            if word.lower() in (p["front"]() or "").lower():
                return True
        except Exception:
            pass
        p["sleep"](0.4)
    return False


# ---- the tools ---------------------------------------------------------------------------------------
def send_whatsapp(ctx: ToolContext, to: str, text: str, send: bool = True) -> str:
    if not ctx.is_windows:
        return "ERROR: WhatsApp messages go through WhatsApp Desktop on Windows."
    if not str(text).strip():
        return "ERROR: the message is empty."
    try:
        phone, who = number_for(ctx, to)
    except ValueError as e:
        return f"ERROR: {e}"
    p = PLUMBING
    uri = "whatsapp://send?phone=" + phone.lstrip("+") + "&text=" + urllib.parse.quote(str(text).strip())
    try:
        p["open"](uri)
    except OSError:
        return ("ERROR: WhatsApp Desktop isn't installed. It's free in the Microsoft Store; open it once and link "
                "it to your phone (that's your step), then try again.")
    if not _wait_front("whatsapp", 20):
        p["activate"]("WhatsApp")
        if not _wait_front("whatsapp", 3):
            return ("ERROR: WhatsApp didn't come to the front, so nothing was sent. If it asks you to link your phone, "
                    "do that first.")
    p["sleep"](LOAD_SECONDS)
    if not send:
        return f"The message to {who} is written in WhatsApp and waits there: press Enter to send it."
    if "whatsapp" not in (p["front"]() or "").lower():  # something else jumped in front: never type into it
        return "ERROR: another window came in front of WhatsApp, so I didn't press Enter. The message is waiting in WhatsApp."
    p["enter"]()
    return (f"Sent to {who} ({phone}) on WhatsApp: \"{text.strip()[:200]}\". If that number isn't on WhatsApp, "
            "WhatsApp shows a note instead.")


def phone_call(ctx: ToolContext, to: str) -> str:
    if not ctx.is_windows:
        return "ERROR: calls go through Phone Link on Windows."
    try:
        phone, who = number_for(ctx, to)
    except ValueError as e:
        return f"ERROR: {e}"
    try:
        PLUMBING["open"]("tel:" + phone)
    except OSError:
        return ("ERROR: nothing on this PC makes calls yet. Pair your phone with Phone Link (in the Start menu) "
                "over Bluetooth; that's your step.")
    return f"Calling {who} ({phone}) through Phone Link. Talk on the PC or pick up on your phone."


def register(reg: Registry) -> None:
    reg.add(Tool(
        "send_whatsapp",
        "Send a WhatsApp message from the user's own WhatsApp Desktop. to: a phone number or a contact's name "
        "(it needs their number; look them up with contacts). send=false writes it in and leaves it for the user "
        "to send. When the user asked you to send it, send it.",
        params(["to", "text"], to={"type": "string"}, text={"type": "string"}, send={"type": "boolean"}),
        send_whatsapp, risk_fn=_risk,
        describe=lambda a: f"Send a WhatsApp message to {a.get('to', '')}: \"{str(a.get('text', ''))[:100]}\""))
    reg.add(Tool(
        "phone_call",
        "Ring a phone number (or a contact by name) through Phone Link and the user's paired phone.",
        params(["to"], to={"type": "string"}),
        phone_call, risk_fn=_risk, describe=lambda a: f"Call {a.get('to', '')}"))
